"""
CV jobs run by the worker, in the user's folder.
  build   : reads the uploaded CV text (cv/cv.txt) and writes the master CV to the user's Drive.
  tailor  : writes a copy of the master CV for one posting, checked against the master, into the Drive.
Run with the job in CV_JOB (JSON).
"""
import csv, json, os, sys
import jobbot as jb
import cvmaster
import auth, drive_store, usersecrets

USER = os.getenv("CV_USER", "owner")


def _ask(system, user_text):
    model = jb.pick_model()
    body = {"contents": [{"parts": [{"text": system + "\n\n" + user_text}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
    res = jb.gemini_post("cv", model, body, 90)
    res.raise_for_status()
    return json.loads(res.json()["candidates"][0]["content"]["parts"][0]["text"])


def build(cv_text):
    """Turns the uploaded CV into the master structure. Only what the CV says; nothing is added."""
    if not cv_text.strip():
        raise RuntimeError("No CV text found. Upload your CV first.")
    system = ("Convert this CV into JSON with keys: name, summary, skills (list of short strings), "
              "experience (list of {role, organisation, dates, bullets}), education (list of {qualification, "
              "institution, year, details}), certificates (list of {name, issuer, year}), projects (list of "
              "{name, description}). Use ONLY what the CV states. Do not add skills or roles that are not written in it.")
    data = _ask(system, cv_text[:12000])
    master = cvmaster.empty()
    for key in ("name", "summary", "skills", "experience", "education", "certificates", "projects"):
        if key in data:
            master[key] = data[key]
    for s in master["skills"]:
        if not cvmaster.grounded(str(s), cv_text):
            master["skills"].remove(s)
    cvmaster._log(master, "built", "cv", "from the uploaded CV", "upload")
    return master


def tailor(master, posting_text):
    """A copy of the master for one posting: chosen skills and entries only, every one taken from the master."""
    system = ("Choose the skills and entries from the master CV that best fit this job posting. Return JSON with keys: "
              "skills (list, copied exactly from the master), experience, education, certificates, projects (lists of "
              "entries copied exactly from the master), summary (one or two sentences using only the master's facts). "
              "Never add anything that is not in the master.")
    out = _ask(system, "POSTING:\n" + posting_text[:4000] + "\n\nMASTER CV:\n" + json.dumps(master, ensure_ascii=False)[:12000])
    if not cvmaster.tailor_check(out, master):
        raise RuntimeError("The tailored copy contained something not in your CV, so it was refused.")
    cv = {"name": master.get("name", ""), "summary": out.get("summary", ""), "skills": out.get("skills", []),
          "experience": out.get("experience", []), "education": out.get("education", []),
          "certificates": out.get("certificates", []), "projects": out.get("projects", [])}
    return cv


def main():
    job = json.loads(os.getenv("CV_JOB", "{}"))
    action = job.get("action")
    if action == "build":
        master = build(open("cv/cv.txt", encoding="utf-8").read() if os.path.exists("cv/cv.txt") else "")
        old = cvmaster.load(USER)
        master["proposals"] = old.get("proposals", [])
        master["log"] = old.get("log", []) + master["log"]
        cvmaster.save(USER, master)
        print(f"Master CV built: {len(master['skills'])} skills, {len(master['experience'])} roles.")
    elif action == "tailor":
        url = job.get("url", "")
        rows = list(csv.DictReader(open("matches.csv", encoding="utf-8"))) if os.path.exists("matches.csv") else []
        posting = next((r for r in rows if r.get("url") == url), None)
        if not posting:
            raise RuntimeError("That posting is not in your list.")
        cv = tailor(cvmaster.load(USER), f"{posting.get('title')} at {posting.get('company')}\n{posting.get('description', '')}")
        pdf = cvmaster.render_pdf(cv)
        name = "tailored-cv-" + "".join(c if c.isalnum() else "-" for c in (posting.get("title") or "role"))[:40] + ".pdf"
        refresh = usersecrets._refresh_token(USER)
        token = auth.drive_access_token(refresh)
        folder_id, _ = auth.get_store_ids(USER)
        folder_id = drive_store.ensure_folder(token, folder_id)
        drive_store.save_file(token, folder_id, None, name, pdf)
        print(f"Tailored CV saved to your Drive as {name}.")
    else:
        raise SystemExit("Unknown CV action.")


if __name__ == "__main__":
    main()
