"""
Master CV. One structured CV per user, kept encrypted in their Google Drive (JobBot folder).

Rules that keep it honest:
  * Every entry comes from the uploaded CV, or from something the user typed or accepted.
  * A skill, certificate or project the bot suggests is a PROPOSAL. It is added only when the user accepts it,
    and only if it is written in the CV text. Skill gaps shown for a job never change the CV.
  * Every change is logged with its source and time.
  * A tailored CV for one posting is a copy: it reorders and rewords the master, and every item in it must exist
    in the master, or it is refused.
"""
import io, json, re, uuid
from datetime import datetime, timezone
import auth, drive_store, usersecrets

MASTER_FILE = "master-cv.enc"
SECTIONS = ("skills", "certificates", "projects", "experience", "education")


def empty():
    return {"name": "", "summary": "", "skills": [], "certificates": [], "projects": [],
            "experience": [], "education": [], "log": [], "proposals": []}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="minutes")


def _log(master, action, section, detail, source):
    master["log"].append({"at": _now(), "action": action, "section": section, "detail": detail, "source": source})


def grounded(text, cv_text):
    """True if the key words of the text appear in the CV text. Used to refuse invented items."""
    words = [w for w in re.findall(r"[a-z0-9+#]+", text.lower()) if len(w) > 2]
    low = cv_text.lower()
    return bool(words) and all(w in low for w in words)


def add_item(master, section, item, source):
    """Adds an entry the user has stated (source 'user') or accepted. Skills are plain strings."""
    if section not in SECTIONS:
        raise ValueError("Unknown section.")
    key = item if isinstance(item, str) else json.dumps(item, sort_keys=True)
    existing = [x if isinstance(x, str) else json.dumps(x, sort_keys=True) for x in master[section]]
    if key in existing:
        return
    master[section].append(item)
    _log(master, "added", section, key[:200], source)


def propose(master, section, item, reason, cv_text):
    """A suggested addition. It must be grounded in the CV text, or it is refused outright."""
    if section not in SECTIONS:
        raise ValueError("Unknown section.")
    text = item if isinstance(item, str) else json.dumps(item)
    if not grounded(text, cv_text):
        raise ValueError("That is not written in your CV, so it cannot be suggested.")
    master["proposals"].append({"id": uuid.uuid4().hex[:10], "section": section, "item": item,
                                "reason": reason[:200]})


def accept(master, proposal_id):
    p = next((x for x in master["proposals"] if x["id"] == proposal_id), None)
    if not p:
        raise ValueError("That suggestion no longer exists.")
    master["proposals"] = [x for x in master["proposals"] if x["id"] != proposal_id]
    add_item(master, p["section"], p["item"], "accepted suggestion")


def decline(master, proposal_id):
    master["proposals"] = [x for x in master["proposals"] if x["id"] != proposal_id]
    _log(master, "declined", "proposal", proposal_id, "user")


def validate(master):
    """Checks the shape of a master CV before it is saved."""
    for key in ("skills", "certificates", "projects", "experience", "education"):
        if not isinstance(master.get(key, []), list):
            raise ValueError(f"{key} must be a list.")
    return master


def tailor_check(tailored, master):
    """Every skill and every entry in a tailored CV must exist in the master, word for word."""
    skills_ok = all(s in master["skills"] for s in tailored.get("skills", []))
    entries = [json.dumps(x, sort_keys=True) for k in ("experience", "education", "certificates", "projects")
               for x in master.get(k, [])]
    chosen = [json.dumps(x, sort_keys=True) for k in ("experience", "education", "certificates", "projects")
              for x in tailored.get(k, [])]
    return skills_ok and all(c in entries for c in chosen)


def render_pdf(cv):
    """A plain, clean PDF of a CV (one page per section group)."""
    from fpdf import FPDF
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.multi_cell(0, 8, cv.get("name", ""))
    pdf.set_font("Helvetica", "", 10)
    if cv.get("summary"):
        pdf.multi_cell(0, 5, cv["summary"])
    for title, key in [("Skills", "skills"), ("Experience", "experience"), ("Education", "education"),
                       ("Certificates", "certificates"), ("Projects", "projects")]:
        items = cv.get(key) or []
        if not items:
            continue
        pdf.ln(3)
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 6, title, ln=1)
        pdf.set_font("Helvetica", "", 10)
        for it in items:
            if isinstance(it, str):
                pdf.multi_cell(0, 5, "- " + it)
            else:
                pdf.multi_cell(0, 5, " | ".join(str(v) for k, v in it.items() if k != "bullets" and v))
                for b in it.get("bullets", []):
                    pdf.multi_cell(0, 5, "   - " + str(b))
    return bytes(pdf.output())


# ----- storage in the user's Drive -----
def _drive(user):
    refresh = usersecrets._refresh_token(user)
    if not refresh:
        raise RuntimeError("Connect Google Drive first.")
    return auth.drive_access_token(refresh)


def load(user):
    """The user's master CV, decrypted from their Drive. An empty CV if none has been built yet."""
    file_id = auth.get_master_file(user)
    if not file_id:
        return empty()
    raw = drive_store.read_file(_drive(user), file_id)
    master = json.loads(usersecrets._fernet().decrypt(raw).decode("utf-8"))
    for key, value in empty().items():
        master.setdefault(key, value)
    return master


def save(user, master):
    """Saves the master CV, encrypted, next to the settings file in the JobBot folder."""
    validate(master)
    folder_id, _ = auth.get_store_ids(user)
    token = _drive(user)
    folder_id = drive_store.ensure_folder(token, folder_id)
    cv_id = auth.get_master_file(user)
    data = usersecrets._fernet().encrypt(json.dumps(master, ensure_ascii=False).encode("utf-8"))
    new_id = drive_store.save_file(token, folder_id, cv_id, MASTER_FILE, data)
    _, settings_file = auth.get_store_ids(user)
    auth.set_store_ids(user, folder_id, settings_file)
    auth.set_master_file(user, new_id)
    return new_id
