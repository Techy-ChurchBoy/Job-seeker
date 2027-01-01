"""
My sites. A user adds a job site or a company. The bot finds the company's job board on a system it can read
(Greenhouse, Lever, Ashby, SmartRecruiters, Workable), checks that the board works through its public API, and
watches it. Anything else is kept as "check by hand". Up to MAX_SITES per user. Company-name searches are limited
to NAME_SEARCHES_PER_DAY a day. Each job search reads the watched boards through companies.json.

Run by the worker with SITES_JOB (JSON): {"action": "add", "input": "..."} or {"action": "remove", "id": "..."}.
"""
import json, os, re, sys, uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit
import requests
import board_finder as bf
import web_search as ws
import jobbot as jb

STATE = "sites.json"
QUOTA = "sites_quota.json"
MAX_SITES = 20
NAME_SEARCHES_PER_DAY = 5
UA = "jobbot-personal-job-search/1.0 (one request per run)"


def load():
    return json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else []


def save(sites):
    json.dump(sites, open(STATE, "w", encoding="utf-8"), indent=1, ensure_ascii=False)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="minutes")


def _name_from_slug(slug):
    return re.sub(r"[-_.]+", " ", slug).strip().title() or slug


def _from_page(url):
    """Looks for a supported board on a page, then on the pages it links to (one level, robots.txt first)."""
    if not jb.allowed_by_robots(url):
        return None
    try:
        html = requests.get(url, headers={"User-Agent": UA}, timeout=20).text
    except requests.RequestException:
        return None
    for system, pattern in bf.PATTERNS:
        for m in pattern.finditer(html):
            if bf.verified(system, m.group(1)):
                return system, m.group(1)
    for href in re.findall(r'href=["\'](https?://[^"\']+)["\']', html)[:15]:
        if re.search(r"career|job|apply|recruit|hiring", href, re.I):
            for system, pattern in bf.PATTERNS:
                m = pattern.search(href)
                if m and bf.verified(system, m.group(1)):
                    return system, m.group(1)
    return None


def detect_link(url):
    final = ws.final_url(url) or url
    for system, pattern in bf.PATTERNS:
        m = pattern.search(final)
        if m and bf.verified(system, m.group(1)):
            return system, m.group(1)
    return _from_page(final)


def _quota_today():
    today = datetime.now(timezone.utc).date().isoformat()
    q = json.load(open(QUOTA, encoding="utf-8")) if os.path.exists(QUOTA) else {}
    return today, q.get(today, 0), q


def detect_name(name):
    today, used, q = _quota_today()
    if used >= NAME_SEARCHES_PER_DAY:
        raise RuntimeError(f"You have used your {NAME_SEARCHES_PER_DAY} company-name searches for today. Paste the site's link instead.")
    q[today] = used + 1
    json.dump(q, open(QUOTA, "w", encoding="utf-8"))
    for uri in bf.search_for(name, ""):
        final = ws.final_url(uri) or uri
        for system, pattern in bf.PATTERNS:
            m = pattern.search(final)
            if m and bf.belongs_to(name, m.group(1)) and bf.verified(system, m.group(1)):
                return system, m.group(1)
    return None


def add(text):
    text = text.strip()
    if not (2 <= len(text) <= 160):
        raise ValueError("Paste a link or a company name.")
    sites = load()
    if len(sites) >= MAX_SITES:
        raise ValueError(f"You can watch up to {MAX_SITES} sites. Remove one first.")
    if any(s["input"].lower() == text.lower() for s in sites):
        raise ValueError("You already have that site.")
    if text.lower().startswith(("http://", "https://")):
        found = detect_link(text)
        name = urlsplit(text).netloc.replace("www.", "")
    else:
        found = detect_name(text)
        name = text
    entry = {"id": uuid.uuid4().hex[:8], "input": text, "name": name, "added": _now(), "last_checked": _now()}
    if found:
        system, board = found
        entry.update({"status": "watching", "system": system, "board": board, "name": _name_from_slug(board)
                      if not text.lower().startswith("http") else name})
        print(f"Watching {entry['name']} on {system}.")
    else:
        entry.update({"status": "check by hand", "system": "", "board": ""})
        print(f"{text}: no readable job board found. Kept as 'check by hand'.")
    sites.append(entry)
    save(sites)
    return entry


def remove(site_id):
    sites = [s for s in load() if s["id"] != site_id]
    save(sites)




if __name__ == "__main__":
    job = json.loads(os.getenv("SITES_JOB", "{}"))
    if job.get("action") == "add":
        add(str(job.get("input", "")))
    elif job.get("action") == "remove":
        remove(str(job.get("id", "")))
    else:
        raise SystemExit("Unknown sites action.")
