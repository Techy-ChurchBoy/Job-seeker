"""
Search keywords you can edit. keywords.json overrides the built-in defaults; if it doesn't exist, the defaults are used.
  search_terms    : searched on Jooble, and turned into web searches (one per term)
  title_words     : a posting must contain one of these in its title to be kept
  opentrain_queries: searches on the OpenTrain listings
Edits go through validate(), so a bad entry is refused rather than saved.
"""
import json, os, re

PATH = "keywords.json"
DEFAULT_SEARCH = ["accountant", "finance officer", "graduate trainee accountant", "accounts assistant"]
DEFAULT_OPENTRAIN = ["finance", "accounting", "legal and finance evaluation"]
MAX_TERMS, MAX_TITLE_WORDS, MAX_LEN = 40, 300, 60


def _load():
    if not os.path.exists(PATH):
        return {}
    try:
        return json.load(open(PATH, encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def search_terms():
    return _load().get("search_terms") or DEFAULT_SEARCH


def title_words(default):
    return _load().get("title_words") or default


def web_queries(default):
    terms = search_terms()
    return [f"{t} job Nigeria 2026 apply" for t in terms] or default


def opentrain_queries(default):
    return _load().get("opentrain_queries") or DEFAULT_OPENTRAIN


def _clean_list(items, limit, what):
    if not isinstance(items, list):
        raise ValueError(f"{what} must be a list.")
    out = []
    for item in items:
        t = re.sub(r"\s+", " ", str(item)).strip().lower()
        if not t:
            continue
        if len(t) > MAX_LEN or not re.match(r"^[a-z0-9&+ .'/-]+$", t):
            raise ValueError(f"'{t[:30]}' is not a valid {what} entry.")
        if t not in out:
            out.append(t)
    if len(out) > limit:
        raise ValueError(f"Too many {what} entries (the limit is {limit}).")
    return out


def validate(payload):
    """Returns cleaned keywords. Raises ValueError with a plain message if something is wrong."""
    if not isinstance(payload, dict):
        raise ValueError("Keywords must be sent as an object.")
    terms = _clean_list(payload.get("search_terms", []), MAX_TERMS, "search term")
    if not terms:
        raise ValueError("Keep at least one search term.")
    words = _clean_list(payload.get("title_words", []), MAX_TITLE_WORDS, "title word")
    ot = _clean_list(payload.get("opentrain_queries", DEFAULT_OPENTRAIN), 10, "OpenTrain query")
    return {"search_terms": terms, "title_words": words, "opentrain_queries": ot}


if __name__ == "__main__":
    payload = json.loads(os.getenv("KEYWORDS_PAYLOAD", "{}"))
    clean = validate(payload)
    json.dump(clean, open(PATH, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"Saved {len(clean['search_terms'])} search terms and {len(clean['title_words'])} title words.")
