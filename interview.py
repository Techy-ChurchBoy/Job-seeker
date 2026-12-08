"""
Mock interview sessions. Text-first practice for a posting you're interested in.

  start    : writes questions from the posting and your CV
  answer   : marks one answer: score, what was strong, what was missing, a better outline
  summary  : an overall read at the end, with what to practise next

Everything is saved in interview_sessions/<id>.json in the user's own folder. The feedback is held to the CV
and the posting: a claim that is not in the CV is flagged, and a weak answer is called weak.
Run by the worker. Input comes in the INTERVIEW_JOB environment variable as JSON.
"""
import csv, json, os, re, sys, uuid
from datetime import datetime, timezone
import jobbot as jb

FOLDER = "interview_sessions"
CV_PATH = "cv/cv.txt"
MAX_QUESTIONS = 10


def _ask(prompt):
    model = jb.pick_model()
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    res = jb.gemini_post("interview", model, body, 90)
    res.raise_for_status()
    return json.loads(res.json()["candidates"][0]["content"]["parts"][0]["text"])


def _posting(url):
    if not os.path.exists("matches.csv"):
        return {"title": "the role", "company": "", "description": ""}
    for r in csv.DictReader(open("matches.csv", encoding="utf-8")):
        if r.get("url") == url:
            return r
    return {"title": "the role", "company": "", "description": ""}


def _cv():
    return open(CV_PATH, encoding="utf-8").read()[:6000] if os.path.exists(CV_PATH) else ""


def _load(sid):
    return json.load(open(os.path.join(FOLDER, f"{sid}.json"), encoding="utf-8"))


def _save(session):
    os.makedirs(FOLDER, exist_ok=True)
    json.dump(session, open(os.path.join(FOLDER, f"{session['id']}.json"), "w", encoding="utf-8"),
              indent=1, ensure_ascii=False)


def start(url, count):
    p = _posting(url)
    count = max(3, min(int(count or 5), MAX_QUESTIONS))
    prompt = (f"You are interviewing a candidate for: {p.get('title')} at {p.get('company')}.\n"
              f"Write {count} interview questions. Use ONLY the job posting and the candidate's CV below. "
              "Mix motivation, the skills the posting asks for, and one situation question. Do not assume "
              "experience that is not in the CV. Return ONLY JSON: {\"questions\": [\"...\"]}.\n\n"
              f"POSTING:\n{(p.get('description') or '')[:4000]}\n\nCV:\n{_cv()}")
    qs = [str(q).strip() for q in _ask(prompt).get("questions", []) if str(q).strip()][:count]
    if not qs:
        raise RuntimeError("No questions could be written from this posting.")
    session = {"id": uuid.uuid4().hex[:12], "url": url, "title": p.get("title", ""),
               "company": p.get("company", ""), "created": datetime.now(timezone.utc).isoformat(timespec="minutes"),
               "questions": [{"q": q, "answer": None, "feedback": None} for q in qs], "summary": None}
    _save(session)
    print(f"Session {session['id']} started with {len(qs)} questions.")


def answer(sid, idx, text):
    session = _load(sid)
    item = session["questions"][int(idx)]
    if not text.strip():
        raise ValueError("The answer is empty.")
    prompt = ("Mark this interview answer honestly. Be direct: if it is weak, say so plainly. "
              "Flag any claim in the answer that is not supported by the CV. Return ONLY JSON: "
              "{\"score\": 1-5, \"strengths\": \"short\", \"missing\": \"short\", "
              "\"better_outline\": \"short outline of a stronger answer, using only facts in the CV\", "
              "\"claims_not_in_cv\": [\"...\"]}.\n\n"
              f"QUESTION: {item['q']}\nANSWER: {text.strip()[:3000]}\n\n"
              f"POSTING:\n{(_posting(session['url']).get('description') or '')[:3000]}\n\nCV:\n{_cv()}")
    item["answer"] = text.strip()[:3000]
    item["feedback"] = _ask(prompt)
    session["summary"] = None
    _save(session)
    print(f"Answer marked: score {item['feedback'].get('score')}.")


def summary(sid):
    session = _load(sid)
    marked = [q for q in session["questions"] if q.get("feedback")]
    if not marked:
        raise ValueError("Answer at least one question first.")
    digest = "\n".join(f"Q: {q['q']}\nScore: {q['feedback'].get('score')}\nMissing: {q['feedback'].get('missing')}"
                       for q in marked)
    prompt = ("Summarise this practice interview honestly. Return ONLY JSON: {\"overall\": \"two sentences\", "
              "\"weak_areas\": [\"...\"], \"practise_next\": [\"...\"]}. Do not praise weak answers.\n\n" + digest)
    session["summary"] = _ask(prompt)
    _save(session)
    print("Summary written.")


if __name__ == "__main__":
    job = json.loads(os.getenv("INTERVIEW_JOB", "{}"))
    action = job.get("action")
    if action == "start":
        start(job.get("url", ""), job.get("count"))
    elif action == "answer":
        answer(job.get("session", ""), job.get("index", 0), job.get("text", ""))
    elif action == "summary":
        summary(job.get("session", ""))
    else:
        sys.exit("Unknown interview action.")
