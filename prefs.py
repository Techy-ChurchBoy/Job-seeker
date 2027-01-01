"""
Location and work-mode preferences, set by each user. A user with no preferences gets every posting (the owner's
existing behaviour).

  remote  : kept whatever the location. The residency check in scoring still applies.
  hybrid  : kept only if it is in the user's city. Other places in the user's country go to suggestions.
  onsite  : kept only if it is in the user's city. Other places in the user's country go to suggestions.
Anything else is dropped. Suggestions are saved for the user to look at, and are never applied automatically.
"""
import json, os
PATH = "prefs.json"
SUGGESTIONS = "location_suggestions.json"
MODES = ("onsite", "hybrid", "remote")
DEFAULT_LOCATIONS = ["Lagos", "Abuja", "Nigeria", "Remote", "Philippines", "United Kingdom", "Canada", "United States"]


def load():
    if not os.path.exists(PATH):
        return {"city": "", "country": "", "modes": []}
    return json.load(open(PATH, encoding="utf-8"))


def validate(p):
    city = str(p.get("city", "")).strip()[:60]
    country = str(p.get("country", "")).strip()[:60]
    modes = [m for m in (p.get("modes") or []) if m in MODES]
    if not modes:
        raise ValueError("Choose at least one work mode: onsite, hybrid or remote.")
    if not city and not country:
        raise ValueError("Give your city or country, or use your location.")
    return {"city": city, "country": country, "modes": modes}


def search_locations():
    """The places to search for. The owner's default list applies only when the user has set no location."""
    p = load()
    if not (p.get("city") or p.get("country")):
        return DEFAULT_LOCATIONS if os.getenv("CV_USER", "owner") in ("", "owner") else []
    return [x for x in (p.get("city"), p.get("country")) if x]


def classify(job):
    text = " ".join(str(job.get(k) or "") for k in ("title", "location", "description")).lower()
    if "hybrid" in text:
        return "hybrid"
    if "remote" in text:
        return "remote"
    return "onsite"


def decide(job, p):
    if not p.get("modes"):
        return "keep"
    mode = classify(job)
    loc = str(job.get("location") or "").lower()
    city, country = (p.get("city") or "").lower(), (p.get("country") or "").lower()
    if mode not in p["modes"]:
        return "drop"
    if mode == "remote":
        return "keep"
    if city and city in loc:
        return "keep"
    if country and country in loc:
        return "suggest"
    return "drop"


def suggest(job):
    items = json.load(open(SUGGESTIONS, encoding="utf-8")) if os.path.exists(SUGGESTIONS) else []
    if not any(i.get("url") == job.get("url") for i in items):
        items.append({"title": job.get("title", ""), "company": job.get("company", ""),
                      "location": job.get("location", ""), "url": job.get("url", "")})
        json.dump(items[-100:], open(SUGGESTIONS, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
