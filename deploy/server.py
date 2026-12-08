"""
Self-hosted dashboard server. Replaces the Netlify and Vercel functions, so actions run on this server's own
files instead of starting GitHub workflows. Standard library only.

Serves dashboard/ as the site, and these endpoints (same request shapes as the old functions):
  GET  /api/feed                      header x-dashboard-password  -> feed/feed.json
  POST /api/outreach  {password, action, ...}
       action = pause (state), handled (url, state), retry (url), run, boards
Needs env: APPLY_PASSWORD. Optional: PORT (default 8080).
"""
import hmac, json, os, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DASH = os.path.join(ROOT, "dashboard")
PASSWORD = os.getenv("APPLY_PASSWORD", "")
_busy = {}
_lock = threading.Lock()


def ok_password(value):
    return bool(PASSWORD) and hmac.compare_digest(str(value or ""), PASSWORD)


def start(name, cmd, env_extra=None):
    """Runs one long task in the background, one at a time per kind, with its output in logs/."""
    with _lock:
        if _busy.get(name) and _busy[name].poll() is None:
            return f"{name} is already running."
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        log = open(os.path.join(ROOT, "logs", f"{name}.log"), "a", encoding="utf-8")
        env = dict(os.environ, **(env_extra or {}))
        _busy[name] = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env)
        return f"{name} started."


def persist(rel, data):
    """Writes a state file locally, and to the database when one is configured."""
    full = os.path.join(ROOT, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)
    if os.getenv("DATABASE_URL"):
        sys.path.insert(0, os.path.join(ROOT, "deploy"))
        import store
        store.put(rel, data)


def start_shell(name, shell):
    """Background task. With a database, it is queued for the worker instead of run inside the web server."""
    if os.getenv("DATABASE_URL"):
        sys.path.insert(0, os.path.join(ROOT, "deploy"))
        import jobqueue as jq
        jq.enqueue(name)
        return f"{name} queued. The worker picks it up within a minute."
    return start(name, ["bash", "-lc", shell])


class Handler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/feed":
            if not ok_password(self.headers.get("x-dashboard-password")):
                return self._json(401, {"error": "Wrong password."})
            data = None
            if os.getenv("DATABASE_URL"):
                import sys
                sys.path.insert(0, os.path.join(ROOT, "deploy"))
                import store
                data = store.get("feed/feed.json")
            else:
                try:
                    data = open(os.path.join(ROOT, "feed", "feed.json"), "rb").read()
                except OSError:
                    data = None
            if data is None:
                return self._json(502, {"error": "The feed has not been built yet."})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        # everything else: the dashboard files
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.abspath(os.path.join(DASH, rel))
        if not full.startswith(DASH) or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        ctype = {"html": "text/html", "js": "text/javascript", "json": "application/json",
                 "css": "text/css", "png": "image/png"}.get(full.rsplit(".", 1)[-1], "application/octet-stream")
        data = open(full, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if urlparse(self.path).path != "/api/outreach":
            return self._json(404, {"error": "Not found."})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self._json(400, {"error": "Bad request."})
        if not ok_password(body.get("password")):
            return self._json(401, {"error": "Wrong password."})
        action = body.get("action")
        if action == "pause":
            state = "paused" if body.get("state") != "running" else "running"
            persist("paused.json", json.dumps({"paused": state == "paused"}).encode("utf-8"))
            return self._json(200, {"message": f"Bot is now {state}."})
        if action == "handled":
            url, state = str(body.get("url", "")).strip(), body.get("state")
            if not url.startswith("http") or state not in ("handled", "open"):
                return self._json(400, {"error": "Need a draft link and a state."})
            path = os.path.join(ROOT, "handled.json")
            items = set(json.load(open(path))) if os.path.exists(path) else set()
            items.add(url) if state == "handled" else items.discard(url)
            persist("handled.json", json.dumps(sorted(items), indent=1).encode("utf-8"))
            return self._json(200, {"message": "Saved. Refresh to see it in its new list."})
        if action == "retry":
            url = str(body.get("url", "")).strip()
            if not url.startswith("http"):
                return self._json(400, {"error": "That draft has no link to retry."})
            if os.getenv("DATABASE_URL"):
                sys.path.insert(0, os.path.join(ROOT, "deploy"))
                import jobqueue as jq
                jq.enqueue("retry", {"url": url})
                return self._json(200, {"message": "Retry queued. The worker fetches the posting and sends if it finds a contact."})
            return self._json(200, {"message": start("retry", ["python3", "-u", "retry.py"], {"JOB_URL": url})})
        if action == "keywords":
            sys.path.insert(0, ROOT)
            import keywords
            try:
                clean = keywords.validate(body.get("payload"))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            persist("keywords.json", json.dumps(clean, indent=1, ensure_ascii=False).encode("utf-8"))
            return self._json(200, {"message": "Keywords saved. The next job search uses them."})
        if action in ("interview_start", "interview_answer", "interview_summary"):
            job = {"action": action.replace("interview_", ""), "url": str(body.get("url", "")),
                   "count": body.get("count"), "session": str(body.get("session", "")),
                   "index": body.get("index", 0), "text": str(body.get("text", ""))[:3000]}
            if not os.getenv("DATABASE_URL"):
                return self._json(400, {"error": "Interviews run on the server with a database."})
            sys.path.insert(0, os.path.join(ROOT, "deploy"))
            import jobqueue as jq
            jq.enqueue("interview", job)
            return self._json(200, {"message": "Queued. The result appears on the Interview tab in about a minute."})
        if action == "suggest":
            return self._json(200, {"message": start_shell("suggest", "python3 -u suggest.py")})
        if action == "run":
            return self._json(200, {"message": start_shell("run", "bash deploy/run_pipeline.sh")})
        if action == "boards":
            return self._json(200, {"message": start_shell("boards", "python3 -u board_finder.py")})
        return self._json(400, {"error": "Action not available on the self-hosted server yet."})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    print(f"Dashboard server on port {port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
