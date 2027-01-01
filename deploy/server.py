"""
Web server for the dashboard and its actions. Every request is tied to a user:
  * signed in with Google (a session cookie), or
  * the owner's password (x-dashboard-password), for the owner's own dashboard.
Each user sees only their own feed, settings and jobs. Standard library HTTP server plus the sign-in module.
"""
import hmac, json, os, re, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import urlparse, parse_qs

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DASH = os.path.join(ROOT, "dashboard-new")
sys.path.insert(0, os.path.join(ROOT, "deploy"))
import auth
import store
import jobqueue as jq
import usersecrets

PASSWORD = os.getenv("APPLY_PASSWORD", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://localhost:8080").rstrip("/")
SECURE = PUBLIC_URL.startswith("https://")
ACTIONS = {"run", "retry", "boards", "suggest", "interview_start", "interview_answer", "interview_summary"}


def ok_password(value):
    return bool(PASSWORD) and hmac.compare_digest(str(value or ""), PASSWORD)


def cookies(handler):
    jar = SimpleCookie()
    jar.load(handler.headers.get("Cookie", ""))
    return {k: m.value for k, m in jar.items()}


# Open access is OFF in the code. The login is required. The environment setting is ignored on purpose.
OPEN_ACCESS = False
# While open access is on, these actions stay off: they can send email from the owner's Gmail.
OPEN_BLOCKED = {"outreach_send", "retry", "run", "formtest"}


def open_access():
    return OPEN_ACCESS


def who(handler, password=None):
    """The user making the request, or None. Owner password counts as the owner.
    With OPEN_ACCESS=true there is no login: every request is the owner's."""
    if OPEN_ACCESS:
        return "owner"
    if password is not None and ok_password(password):
        return "owner"
    token = cookies(handler).get(auth.COOKIE)
    user = auth.read_session(token) if token else None
    if not user:
        return None
    return user


def user_row(user_id):
    c = auth.conn()
    return c.execute("select id, email, paused, consented_at, deleted_at from users where id = %s",
                     (user_id,)).fetchone()


def consented(user_id):
    row = user_row(user_id)
    return bool(row and row[3] and row[4] is None)


def persist(user_id, rel, data):
    """Saves a state file for this user: to the database, and to the local folder for the owner."""
    prefix = store.prefix_for(user_id)
    store.put(prefix + rel, data)
    if user_id == "owner":
        full = os.path.join(ROOT, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "wb").write(data)


def _drop_drive_file(user, kind):
    import drive_store
    fid = next((f for k, f, _ in auth.get_documents(user) if k == kind), None)
    refresh = usersecrets._refresh_token(user) if fid else None
    if fid and refresh:
        drive_store.delete_file(auth.drive_access_token(refresh), fid)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location, headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        for k, v in (headers or []):
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self):
        try:
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return None

    def _cookie(self, name, value, max_age):
        flags = f"{name}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        return ("Set-Cookie", flags + ("; Secure" if SECURE else ""))

    def _redirect_uri(self):
        return f"{PUBLIC_URL}/auth/callback"

    # ----- GET -----
    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        if path == "/auth/login":
            if not os.getenv("GOOGLE_CLIENT_ID") or not os.getenv("GOOGLE_CLIENT_SECRET"):
                return self._send(503, {"error": "Google sign-in is not set up on the server yet. "
                                                 "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in Render."})
            target, state = auth.login_url(self._redirect_uri())
            return self._redirect(target, [self._cookie("jb_state", state, 600)])
        if path == "/auth/callback":
            params = parse_qs(url.query)
            state_ok = hmac.compare_digest(cookies(self).get("jb_state", ""), (params.get("state") or [""])[0])
            if not state_ok or "code" not in params:
                return self._send(400, {"error": "The sign-in could not be checked. Try again."})
            try:
                sub, email, refresh = auth.finish_login(params["code"][0], self._redirect_uri())
                user_id = auth.user_for_login(sub, email)
                if refresh and os.getenv("MASTER_KEY"):
                    usersecrets.set_refresh_token(user_id, refresh)
            except (ValueError, KeyError, OSError) as e:
                return self._send(400, {"error": f"Sign-in failed: {str(e)[:120]}"})
            row = user_row(user_id)
            session = auth.make_session(user_id)
            target = "/" if row and row[3] else "/consent.html"
            return self._redirect(target, [self._cookie(auth.COOKIE, session, auth.SESSION_DAYS * 86400),
                                           self._cookie("jb_state", "", 0)])
        if path == "/auth/logout":
            return self._redirect("/", [self._cookie(auth.COOKIE, "", 0)])
        if path == "/api/drive/connect":
            user = who(self)
            if not user:
                return self._send(401, {"error": "Sign in first."})
            target, state = auth.login_url(self._redirect_uri(), drive=True)
            return self._redirect(target, [self._cookie("jb_state", state, 600)])
        if path == "/api/drive/token":
            user = who(self)
            if not user or user == "owner" or not consented(user):
                return self._send(401, {"error": "Sign in first."})
            refresh = usersecrets._refresh_token(user) if os.getenv("MASTER_KEY") else None
            if not refresh:
                return self._send(404, {"error": "Connect Google Drive first."})
            return self._send(200, {"access_token": auth.drive_access_token(refresh),
                                    "api_key": os.getenv("GOOGLE_API_KEY", ""), "app_id": os.getenv("GOOGLE_APP_ID", "")})
        if path == "/api/documents":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._send(200, [{"kind": k, "file_id": f, "label": l or ""} for k, f, l in auth.get_documents(user)])
        if path == "/api/outreach/batches":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            files = store.list_under(store.prefix_for(user) + "outreach/")
            batches = []
            for rel, raw in files.items():
                if rel.endswith(".json") and rel != "sent_log.json" and not rel.endswith("_cache.json"):
                    try:
                        batches.append(json.loads(raw))
                    except ValueError:
                        continue
            batches.sort(key=lambda b: b.get("created", ""), reverse=True)
            return self._send(200, batches[:20])
        if path == "/api/cv":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._cv(user, "/api/cv", {})
        if path == "/api/letter-pdf":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            name = re.sub(r"[^A-Za-z0-9._-]", "", parse_qs(url.query).get("name", [""])[0])
            data = store.get(store.prefix_for(user) + f"applications/pdf/{name}.pdf") if name else None
            if data is None:
                return self._send(404, {"error": "No PDF yet for that letter."})
            return self._send(200, data, "application/pdf")
        if path == "/api/sites":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            raw = store.get(store.prefix_for(user) + "sites.json")
            return self._send(200, json.loads(raw) if raw else [])
        if path == "/api/prefs":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            raw = store.get(store.prefix_for(user) + "prefs.json")
            sug = store.get(store.prefix_for(user) + "location_suggestions.json")
            return self._send(200, {"prefs": json.loads(raw) if raw else {"city": "", "country": "", "modes": [], "headline": ""},
                                    "suggestions": json.loads(sug) if sug else []})
        if path == "/api/mode":
            user = who(self)
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            raw = store.get(store.prefix_for(user) + "settings.json")
            auto = bool(raw and json.loads(raw).get("auto_submit") is True)
            return self._send(200, {"auto": auto, "on": auto})
        if path == "/api/me":
            user = who(self)
            if not user:
                return self._send(401, {"error": "Not signed in."})
            row = user_row(user)
            prefix = store.prefix_for(user)
            try:
                names = usersecrets.saved_names(user) if os.getenv("MASTER_KEY") else []
            except OSError:
                names = []
            return self._send(200, {"owner": user == "owner", "open_access": OPEN_ACCESS, "email": row[1] if row else "",
                                    "consented": bool(row and row[3]), "paused": bool(row and row[2]),
                                    "settings_set": names, "prefix": prefix})
        if path == "/api/feed":
            user = who(self, self.headers.get("x-dashboard-password"))
            if not user:
                return self._send(401, {"error": "Sign in first."})
            if user != "owner" and not consented(user):
                return self._send(403, {"error": "Accept the privacy terms first."})
            data = store.get(store.prefix_for(user) + "feed/feed.json")
            if data is None:
                return self._send(502, {"error": "Your job feed has not been built yet. It appears after the next run."})
            return self._send(200, data)
        # the dashboard files
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.abspath(os.path.join(DASH, rel))
        if not full.startswith(DASH) or not os.path.isfile(full):
            return self._send(404, {"error": "Not found."})
        ctype = {"html": "text/html", "js": "text/javascript", "json": "application/json",
                 "css": "text/css", "png": "image/png"}.get(full.rsplit(".", 1)[-1], "application/octet-stream")
        return self._send(200, open(full, "rb").read(), ctype)

    # ----- POST -----
    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        if body is None:
            return self._send(400, {"error": "Bad request."})
        if path == "/auth/consent":
            user = who(self)
            if not user:
                return self._send(401, {"error": "Sign in first."})
            auth.record_consent(user)
            return self._redirect("/")
        if path == "/api/secrets":
            user = who(self, body.get("password"))
            if not user:
                return self._send(401, {"error": "Sign in first."})
            if user != "owner" and not consented(user):
                return self._send(403, {"error": "Accept the privacy terms first."})
            if not os.getenv("MASTER_KEY"):
                return self._send(500, {"error": "The server is not set up to store settings yet."})
            try:
                usersecrets.set_secret(user, str(body.get("name", "")), str(body.get("value", "")))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            except OSError:
                return self._send(502, {"error": "Could not reach Google Drive. Try again."})
            return self._send(200, {"message": f"{body.get('name')} saved to your Google Drive, encrypted. It is not shown again."})
        if path == "/api/prefs":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            import prefs as _pf
            try:
                clean = _pf.validate(body)
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            persist(user, "prefs.json", json.dumps(clean, ensure_ascii=False).encode("utf-8"))
            return self._send(200, {"message": "Preferences saved. The next job search uses them.", "prefs": clean})
        if path == "/api/mode":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            auto = bool(body.get("auto", body.get("on", False)))
            persist(user, "settings.json", json.dumps({"auto_submit": auto}).encode("utf-8"))
            return self._send(200, {"auto": auto, "on": auto,
                                    "message": "Automatic submission is ON. Forms are submitted without asking you."
                                    if auto else "Review only: nothing is submitted for you."})
        if path in ("/api/apply", "/api/resend"):
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            if OPEN_ACCESS:
                return self._send(403, {"error": "Turned off while open access is on, because it sends email."})
            if path == "/api/apply":
                job = {"job_url": str(body.get("job_url", ""))[:500], "description": str(body.get("description", ""))[:12000],
                       "company": str(body.get("company", ""))[:120], "email": str(body.get("email", ""))[:120],
                       "title": str(body.get("title", ""))[:160]}
                jq.enqueue("apply", job, user_id=user)
                return self._send(200, {"message": "Applying. The result is sent to Telegram and shows in Sent in about a minute."})
            url_ = str(body.get("url", "")).strip()
            if not url_.startswith("http"):
                return self._send(400, {"error": "That application has no link."})
            jq.enqueue("resend", {"url": url_, "email": str(body.get("email", ""))[:120]}, user_id=user)
            return self._send(200, {"message": "Resending the saved letter. It is sent in about a minute."})
        if path == "/api/cleanup":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._cleanup(user, body)
        if path == "/api/sites":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            text = str(body.get("input", "")).strip()
            if not (2 <= len(text) <= 160):
                return self._send(400, {"error": "Paste a link or a company name."})
            jq.enqueue("sites", {"action": "add", "input": text}, user_id=user)
            return self._send(200, {"message": "Checking that site. It appears in your list in about a minute."})
        if path == "/api/sites/remove":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            jq.enqueue("sites", {"action": "remove", "id": str(body.get("id", ""))[:20]}, user_id=user)
            return self._send(200, {"message": "Removed. It disappears from your list in about a minute."})
        if path == "/api/outreach/approve":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._outreach_approve(user, body)
        if path in ("/api/cv/add", "/api/cv/accept", "/api/cv/decline", "/api/cv/build", "/api/cv/tailor"):
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._cv(user, path, body)
        if path == "/api/documents/upload":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._upload(user, body)
        if path == "/api/documents":
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            if body.get("remove"):
                _drop_drive_file(user, str(body["remove"]))
                auth.remove_document(user, str(body["remove"]))
                return self._send(200, {"message": "Removed from the bot and from your Drive."})
            kind = str(body.get("kind", ""))
            file_id = str(body.get("file_id", ""))
            if kind not in ("cv", "national_id", "secondary_cert", "school_leaving", "service_cert", "degree_result", "transcript", "other") or not file_id:
                return self._send(400, {"error": "Choose a document type and a file."})
            auth.set_document(user, kind, file_id, str(body.get("label", ""))[:120])
            return self._send(200, {"message": "Document saved. The bot uses it from your next job search."})
        if path in ("/api/voice/start", "/api/voice/answer", "/api/voice/summary"):
            user = who(self, body.get("password"))
            if not user or (user != "owner" and not consented(user)):
                return self._send(401, {"error": "Sign in first."})
            return self._voice(user, path, body)
        if path == "/api/delete-account":
            user = who(self, body.get("password"))
            if not user:
                return self._send(401, {"error": "Sign in first."})
            if body.get("confirm") != "DELETE":
                return self._send(400, {"error": 'Type DELETE to confirm.'})
            try:
                _, file_id = auth.get_store_ids(user)
                if file_id and user != "owner":
                    import drive_store as ds
                    ds.delete_file(auth.drive_access_token(usersecrets._refresh_token(user)), file_id)
                auth.delete_account(user)
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"message": "Your account and its data have been deleted."},
                              headers=[self._cookie(auth.COOKIE, "", 0)])
        if path == "/api/outreach":
            user = who(self, body.get("password"))
            if not user:
                return self._send(401, {"error": "Sign in first."})
            if user != "owner":
                row = user_row(user)
                if not row or row[3] is None or row[4] is not None:
                    return self._send(403, {"error": "Accept the privacy terms first."})
            return self._action(user, body)
        return self._send(404, {"error": "Not found."})

    def _voice(self, user, path, body):
        import csv, io, voice_interview as vi
        prefix = store.prefix_for(user)
        cv = (store.get(prefix + "cv/cv.txt") or b"").decode("utf-8", "ignore")
        try:
            if path == "/api/voice/start":
                url = str(body.get("url", ""))
                rows = list(csv.DictReader(io.StringIO((store.get(prefix + "matches.csv") or b"").decode("utf-8", "ignore"))))
                posting = next((r for r in rows if r.get("url") == url), {"title": "the role", "url": url})
                session = vi.start(posting, cv, body.get("count"))
                persist(user, f"interview_sessions/{session['id']}.json", json.dumps(session, ensure_ascii=False).encode("utf-8"))
                return self._send(200, {"session": session, "question": session["questions"][0]})
            sid = str(body.get("session", ""))
            raw = store.get(prefix + f"interview_sessions/{sid}.json")
            if raw is None:
                return self._send(404, {"error": "That interview was not found."})
            session = json.loads(raw)
            posting = {"title": session.get("title"), "company": session.get("company"), "url": session.get("url"),
                       "description": ""}
            rows = list(csv.DictReader(io.StringIO((store.get(prefix + "matches.csv") or b"").decode("utf-8", "ignore"))))
            posting["description"] = next((r.get("description", "") for r in rows if r.get("url") == session.get("url")), "")
            if path == "/api/voice/answer":
                spoken, nxt = vi.turn(session, str(body.get("text", "")), posting, cv)
                persist(user, f"interview_sessions/{sid}.json", json.dumps(session, ensure_ascii=False).encode("utf-8"))
                return self._send(200, {"spoken": spoken, "next": nxt, "done": session["done"], "session": session})
            summary = vi.summarise(session)
            persist(user, f"interview_sessions/{sid}.json", json.dumps(session, ensure_ascii=False).encode("utf-8"))
            return self._send(200, {"summary": summary, "session": session})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except RuntimeError as e:
            return self._send(503, {"error": str(e)})

    # what each clean-up choice removes. Sent history, the records that stop repeat sends, and your settings,
    # documents and CV are never in these lists.
    CLEANUP = {
        "drafts": (("applications/",), None),
        "outreach": (("outreach/",), ("outreach/sent_log.json",)),
        "interviews": (("interview_sessions/",), None),
        "replies": (("replies.json", "job_alerts.json"), None),
        "suggestions": (("location_suggestions.json", "suggestions.json"), None),
        "results": (("matches.csv",), None),
        "logs": (("logs/", "usage.jsonl"), None),
    }

    def _cleanup(self, user, body):
        import time
        what = str(body.get("what", ""))
        if what not in self.CLEANUP:
            return self._send(400, {"error": "Choose what to clean up."})
        days = int(body.get("older_than_days") or 0)
        cutoff = time.time() - days * 86400
        prefix = store.prefix_for(user)
        prefixes, keep = self.CLEANUP[what]
        victims = []
        for rel, (data, updated) in store.list_with_age(prefix).items():
            if not any(rel == p or rel.startswith(p) for p in prefixes):
                continue
            if keep and rel in keep:
                continue
            if days and updated.timestamp() > cutoff:
                continue
            victims.append(rel)
        removed = store.delete_paths(prefix, victims)
        return self._send(200, {"message": f"Removed {removed} item{'s' if removed != 1 else ''}. "
                                           "Your sent history and settings were kept."})

    def _outreach_approve(self, user, body):
        import outreach as ot
        batch_id = str(body.get("batch", ""))
        ids = [str(x) for x in body.get("ids", [])]
        if not batch_id.isalnum() or not ids:
            return self._send(400, {"error": "Tick at least one organisation first."})
        raw = store.get(store.prefix_for(user) + f"outreach/{batch_id}.json")
        if raw is None:
            return self._send(404, {"error": "That search was not found."})
        batch = json.loads(raw)
        for it in batch["items"]:
            if it["id"] in ids and it["status"] == "found":
                it["status"] = "approved"
        persist(user, f"outreach/{batch_id}.json", json.dumps(batch, indent=1, ensure_ascii=False).encode("utf-8"))
        n = sum(1 for it in batch["items"] if it["status"] == "approved")
        return self._send(200, {"message": f"{n} approved. They are sent in the next send (up to 20 a day)."})

    def _cv(self, user, path, body):
        import cvmaster
        try:
            if path == "/api/cv":
                master = cvmaster.load(user)
                return self._send(200, master)
            if path == "/api/cv/build":
                jq.enqueue("cv", {"action": "build"}, user_id=user)
                return self._send(200, {"message": "Building your master CV from your uploaded CV. It appears in about a minute."})
            if path == "/api/cv/tailor":
                url = str(body.get("url", "")).strip()
                if not url.startswith("http"):
                    return self._send(400, {"error": "That posting has no link."})
                jq.enqueue("cv", {"action": "tailor", "url": url}, user_id=user)
                return self._send(200, {"message": "Making a tailored CV for this job. It is saved to your Drive in about a minute."})
            master = cvmaster.load(user)
            if path == "/api/cv/add":
                section = str(body.get("section", ""))
                item = str(body.get("item", "")).strip()
                if not item or len(item) > 200:
                    return self._send(400, {"error": "Write the skill, certificate or project in a few words."})
                cvmaster.add_item(master, section, item, "you added it")
            elif path == "/api/cv/accept":
                cvmaster.accept(master, str(body.get("id", "")))
            elif path == "/api/cv/decline":
                cvmaster.decline(master, str(body.get("id", "")))
            cvmaster.save(user, master)
            return self._send(200, {"message": "Saved to your CV.", "cv": master})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except RuntimeError as e:
            return self._send(400, {"error": str(e)})
        except OSError:
            return self._send(502, {"error": "Could not reach Google Drive. Try again."})

    def _upload(self, user, body):
        import base64, binascii, drive_store
        kinds = ("cv", "national_id", "secondary_cert", "school_leaving", "service_cert", "degree_result", "transcript", "other")
        kind = str(body.get("kind", ""))
        if kind not in kinds:
            return self._send(400, {"error": "Choose what the document is."})
        try:
            data = base64.b64decode(str(body.get("data", "")), validate=True)
        except (binascii.Error, ValueError):
            return self._send(400, {"error": "The file could not be read. Try again."})
        if len(data) > 5 * 1024 * 1024:
            return self._send(400, {"error": "That file is over 5 MB. Please make it smaller."})
        if not data.startswith(b"%PDF"):
            return self._send(400, {"error": "Please upload a PDF. Save photos or Word files as PDF first."})
        if not os.getenv("MASTER_KEY") and user != "owner":
            return self._send(500, {"error": "The server is not set up to store documents yet."})
        try:
            refresh = usersecrets._refresh_token(user)
            if not refresh:
                return self._send(400, {"error": "Connect Google Drive first, so your documents can be saved there."})
            token = auth.drive_access_token(refresh)
            folder_id, _ = auth.get_store_ids(user)
            folder_id = drive_store.ensure_folder(token, folder_id)
            old = next((fid for k, fid, _ in auth.get_documents(user) if k == kind), None)
            name = f"{kind}-" + re.sub(r"[^A-Za-z0-9._-]+", "_", str(body.get("filename", "document.pdf")))[:80]
            file_id = drive_store.save_file(token, folder_id, None, name, data)
            if old:
                drive_store.delete_file(token, old)
            auth.set_document(user, kind, file_id, name)
            _, settings_file = auth.get_store_ids(user)
            auth.set_store_ids(user, folder_id, settings_file)
        except OSError:
            return self._send(502, {"error": "Could not reach Google Drive. Try again."})
        return self._send(200, {"message": "Saved to your Google Drive. The bot uses it from your next job search."})

    def _action(self, user, body):
        action = body.get("action")
        if OPEN_ACCESS and action in OPEN_BLOCKED:
            return self._send(403, {"error": "Turned off while open access is on, because it sends email. Turn open access off to use it."})
        if action == "pause":
            paused = body.get("state") != "running"
            c = auth.conn()
            c.execute("update users set paused = %s where id = %s", (paused, user))
            persist(user, "paused.json", json.dumps({"paused": paused}).encode("utf-8"))
            return self._send(200, {"message": f"Bot is now {'paused' if paused else 'running'}."})
        if action == "handled":
            url, state = str(body.get("url", "")).strip(), body.get("state")
            if not url.startswith("http") or state not in ("handled", "open"):
                return self._send(400, {"error": "Need a draft link and a state."})
            current = store.get(store.prefix_for(user) + "handled.json")
            items = set(json.loads(current)) if current else set()
            items.add(url) if state == "handled" else items.discard(url)
            persist(user, "handled.json", json.dumps(sorted(items), indent=1).encode("utf-8"))
            return self._send(200, {"message": "Saved. Refresh to see it in its new list."})
        if action == "keywords":
            try:
                sys.path.insert(0, ROOT)
                import keywords
                clean = keywords.validate(body.get("payload"))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            persist(user, "keywords.json", json.dumps(clean, indent=1, ensure_ascii=False).encode("utf-8"))
            return self._send(200, {"message": "Keywords saved. The next job search uses them."})
        if action == "outreach_search":
            location = str(body.get("location", "")).strip()
            if not 2 <= len(location) <= 80:
                return self._send(400, {"error": "Write the town or area to search."})
            jq.enqueue("outreach", {"action": "search", "location": location,
                                    "categories": str(body.get("categories", ""))[:200]}, user_id=user)
            return self._send(200, {"message": "Searching. The results appear on the Outreach page in a few minutes."})
        if action == "formtest":
            jq.enqueue("formtest", {}, user_id=user)
            return self._send(200, {"message": "Testing form filling on a test form. The result comes to Telegram in about a minute."})
        if action == "outreach_send":
            jq.enqueue("outreach", {"action": "send"}, user_id=user)
            return self._send(200, {"message": "Sending your approved organisations (up to 20 a day)."})
        if action == "suggest":
            jq.enqueue("suggest", {}, user_id=user)
            return self._send(200, {"message": "Working out suggestions. They appear in about a minute."})
        if action == "run":
            jq.enqueue("pipeline", {}, user_id=user)
            return self._send(200, {"message": "Job search queued. Results appear in the feed when it finishes."})
        if action == "boards":
            if user != "owner":
                return self._send(403, {"error": "Finding company boards is for the owner's account."})
            jq.enqueue("boards", {}, user_id=user)
            return self._send(200, {"message": "Board finder queued."})
        if action == "retry":
            url = str(body.get("url", "")).strip()
            if not url.startswith("http"):
                return self._send(400, {"error": "That draft has no link to retry."})
            jq.enqueue("retry", {"url": url}, user_id=user)
            return self._send(200, {"message": "Retry queued. The worker fetches the posting and sends if it finds a contact."})
        if action in ("interview_start", "interview_answer", "interview_summary"):
            job = {"action": action.replace("interview_", ""), "url": str(body.get("url", "")),
                   "count": body.get("count"), "session": str(body.get("session", "")),
                   "index": body.get("index", 0), "text": str(body.get("text", ""))[:3000]}
            jq.enqueue("interview", job, user_id=user)
            return self._send(200, {"message": "Queued. The result appears on the Interview tab in about a minute."})
        return self._send(400, {"error": "Action not available."})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    print(f"Dashboard server on port {port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
