"""
Keyword suggestions. Two sources:
  industry : the industries you picked, from a curated table in keywords.py (no AI).
  cv       : the AI reads your CV and proposes terms. Each proposal must share a word with the CV text,
             so an invented skill is dropped, and the proposal is listed as coming from the CV.
Nothing is used until you accept it. Accepted and declined items are kept in keywords.json.
Writes suggestions.json. Needs env GEMINI_KEY_SUGGESTIONS (or GEMINI_API_KEY) for the CV step.
"""
import json, os, re
import keywords

OUT = "suggestions.json"
CV = "cv/cv.txt"
STOP = {"and", "the", "for", "with", "job", "role", "from", "this", "that", "work", "years", "experience"}


def industry_suggestions():
    out = []
    for name in keywords.industries():
        spec = keywords.INDUSTRIES.get(name, {})
        for term in spec.get("terms", []):
            out.append({"term": term, "kind": "search", "source": f"industry: {name}"})
        for word in spec.get("title_words", []):
            out.append({"term": word, "kind": "title", "source": f"industry: {name}"})
    return out


def grounded(term, cv_text):
    words = [w for w in re.findall(r"[a-z]+", term.lower()) if len(w) > 3 and w not in STOP]
    low = cv_text.lower()
    return bool(words) and any(w in low for w in words)


def cv_suggestions(cv_text):
    if not cv_text.strip():
        return []
    import jobbot as jb
    model = jb.pick_model()
    prompt = ("Read this CV. Propose up to 10 job search terms this person could sensibly search for, "
              "based ONLY on the skills, qualifications and experience written in the CV. Do not add skills "
              "that are not in it. Return ONLY JSON: {\"terms\": [\"...\"]}.\n\nCV:\n" + cv_text[:6000])
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
    res = jb.gemini_post("suggestions", model, body, 60)
    res.raise_for_status()
    terms = json.loads(res.json()["candidates"][0]["content"]["parts"][0]["text"]).get("terms", [])
    out = []
    for t in terms:
        t = re.sub(r"\s+", " ", str(t)).strip().lower()
        if t and grounded(t, cv_text):
            out.append({"term": t, "kind": "search", "source": "your CV"})
    return out


def main():
    cv_text = open(CV, encoding="utf-8").read() if os.path.exists(CV) else ""
    skip = set(keywords.declined()) | set(keywords.search_terms()) | set(keywords.title_words([]))
    found = industry_suggestions()
    try:
        found += cv_suggestions(cv_text)
    except Exception as e:
        print(f"CV suggestions skipped: {str(e)[:120]}")
    seen, clean = set(), []
    for s in found:
        key = (s["kind"], s["term"])
        if key in seen or s["term"] in skip:
            continue
        seen.add(key)
        clean.append(s)
    json.dump(clean, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"{len(clean)} suggestions written.")


if __name__ == "__main__":
    main()
