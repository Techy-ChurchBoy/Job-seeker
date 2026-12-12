"""
Voice interview. The browser listens and speaks (its built-in speech tools). This module decides what the
interviewer says: the questions, a short spoken response to each answer, and a summary at the end.

The language model is any service with an OpenAI-compatible chat API (for example Groq or OpenRouter), set by:
  INTERVIEW_API_URL   e.g. https://api.groq.com/openai/v1/chat/completions
  INTERVIEW_API_KEY   the provider key (server secret)
  INTERVIEW_MODEL     the model name the provider gives you
Marking stays honest: weak answers are called weak, and claims not in the CV are flagged.
"""
import json, os, urllib.request, uuid
from datetime import datetime, timezone

MAX_QUESTIONS = 10


def chat(messages, json_mode=True):
    url = os.getenv("INTERVIEW_API_URL", "").strip()
    key = os.getenv("INTERVIEW_API_KEY", "").strip()
    model = os.getenv("INTERVIEW_MODEL", "").strip()
    if not (url and key and model):
        raise RuntimeError("The interview model is not set up on the server yet.")
    body = {"model": model, "messages": messages, "temperature": 0.2}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["choices"][0]["message"]["content"]


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return {}


SYSTEM = ("You are a formal interviewer conducting a job interview by voice. Speak in plain, courteous English. "
          "Use ONLY the job posting and the candidate's CV. Never assume experience that is not in the CV. "
          "Be direct: if an answer is weak, say so plainly and kindly.")


def start(posting, cv, count):
    count = max(3, min(int(count or 5), MAX_QUESTIONS))
    text = chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": (
            f"Write {count} interview questions for {posting.get('title', 'this role')} at "
            f"{posting.get('company', 'the company')}. Open with a welcome question, then cover the skills the "
            f"posting asks for, and end with one situation question. Return ONLY JSON: {{\"questions\": [\"...\"]}}.\n\n"
            f"POSTING:\n{(posting.get('description') or '')[:4000]}\n\nCV:\n{cv[:5000]}")}])
    questions = [str(q).strip() for q in _json(text).get("questions", []) if str(q).strip()][:count]
    if not questions:
        raise RuntimeError("No questions could be written from this posting.")
    return {"id": uuid.uuid4().hex[:12], "title": posting.get("title", ""), "company": posting.get("company", ""),
            "url": posting.get("url", ""), "created": datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "questions": questions, "turns": [], "index": 0, "done": False, "summary": None}


def turn(session, answer, posting, cv):
    """Marks the answer to the current question and returns what the interviewer says next."""
    if session.get("done"):
        raise ValueError("This interview has finished.")
    if not answer.strip():
        raise ValueError("I did not catch an answer. Please try again.")
    question = session["questions"][session["index"]]
    text = chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": (
            f"Question: {question}\nCandidate answer (transcribed from speech): {answer.strip()[:3000]}\n\n"
            f"POSTING:\n{(posting.get('description') or '')[:3000]}\n\nCV:\n{cv[:5000]}\n\n"
            "Return ONLY JSON: {\"score\": 1-5, \"spoken_response\": \"one or two sentences the interviewer says aloud, "
            "acknowledging the answer honestly\", \"missing\": \"short\", \"claims_not_in_cv\": [\"...\"]}.")}])
    mark = _json(text)
    session["turns"].append({"q": question, "a": answer.strip()[:3000], "score": mark.get("score"),
                             "missing": mark.get("missing", ""), "claims_not_in_cv": mark.get("claims_not_in_cv", [])})
    session["index"] += 1
    spoken = str(mark.get("spoken_response") or "Thank you.")
    if session["index"] >= len(session["questions"]):
        session["done"] = True
        return spoken, None
    return spoken, session["questions"][session["index"]]


def summarise(session):
    digest = "\n".join(f"Q: {t['q']}\nScore: {t.get('score')}\nMissing: {t.get('missing')}" for t in session["turns"])
    text = chat([{"role": "system", "content": SYSTEM},
                 {"role": "user", "content": "Summarise this interview honestly. Do not praise weak answers. "
                                             "Return ONLY JSON: {\"overall\": \"two sentences\", "
                                             "\"weak_areas\": [\"...\"], \"practise_next\": [\"...\"]}.\n\n" + digest}])
    session["summary"] = _json(text)
    session["done"] = True
    return session["summary"]
