"""
Location outreach. Finds organisations in a town or area that publish a contact email, drafts an open application,
waits for your approval, and sends at most DAILY_CAP a day.

  search : OpenStreetMap (free) finds the area and its banks and finance offices. Each one's website is read for a
           contact address. Only organisations with an address are kept. Saved as outreach/<batch>.json.
  send   : sends the approved items not yet sent, within the daily cap. Nothing else is sent.
Run by the worker with OUTREACH_JOB (JSON). Approval is recorded by the server (see approve()).
"""
import csv, io, json, os, re, smtplib, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit
from datetime import datetime, timezone
from email.message import EmailMessage
import requests
import contacts
import jobbot as jb
import paused
import sentlog

DAILY_CAP = 20
UA = "jobbot-personal-job-search/1.0 (one request per run)"
DEFAULT_CATEGORIES = ["bank", "financial", "insurance", "consulting"]
BATCH_DIR = "outreach"
SENT_LOG = os.path.join(BATCH_DIR, "sent_log.json")
PREFERRED = ("careers", "hr", "recruit", "jobs", "info", "contact", "hello")


def _get(url, **kw):
    kw.setdefault("headers", {"User-Agent": UA})
    kw.setdefault("timeout", 60)
    return requests.get(url, **kw)


CACHE_DAYS = {"geo": 30, "map": 7, "site": 30}
_polite = {}          # host -> [lock, time of last request]
_guard = threading.Lock()


def _load_cache(name):
    path = os.path.join(BATCH_DIR, name + "_cache.json")
    return json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}


def _save_cache(name, data):
    os.makedirs(BATCH_DIR, exist_ok=True)
    json.dump(data, open(os.path.join(BATCH_DIR, name + "_cache.json"), "w", encoding="utf-8"))


def _fresh(entry, kind):
    if not entry:
        return False
    age = datetime.now(timezone.utc) - datetime.fromisoformat(entry["at"])
    return age.days < CACHE_DAYS[kind]


def _polite_get(url, timeout=20):
    """One request at a time per website, and at least two seconds between them."""
    host = urlsplit(url).netloc.lower()
    with _guard:
        slot = _polite.setdefault(host, [threading.Lock(), 0.0])
    with slot[0]:
        wait = 2.0 - (time.time() - slot[1])
        if wait > 0:
            time.sleep(wait)
        try:
            return _get(url, timeout=timeout)
        finally:
            slot[1] = time.time()


def geocode(location):
    cache = _load_cache("geo")
    hit = cache.get(location.lower())
    if _fresh(hit, "geo"):
        return tuple(hit["bbox"])
    time.sleep(1)  # the free map service asks for one request a second
    r = _get("https://nominatim.openstreetmap.org/search", params={"q": location, "format": "json", "limit": 1})
    r.raise_for_status()
    hits = r.json()
    if not hits:
        raise RuntimeError(f"Could not find '{location}' on the map. Try a larger town or area.")
    south, north, west, east = [float(x) for x in hits[0]["boundingbox"]]
    cache[location.lower()] = {"bbox": [south, west, north, east], "at": datetime.now(timezone.utc).isoformat()}
    _save_cache("geo", cache)
    return south, west, north, east


def organisations(bbox, categories):
    s, w, n, e = bbox
    kinds = "|".join(re.escape(c) for c in categories)
    key = f"{s},{w},{n},{e}|{kinds}"
    cache = _load_cache("map")
    if _fresh(cache.get(key), "map"):
        return cache[key]["elements"]
    query = (f'[out:json][timeout:90];(nwr["amenity"="bank"]({s},{w},{n},{e});'
             f'nwr["office"~"{kinds}"]({s},{w},{n},{e}););out center tags 200;')
    last = None
    for wait in (0, 5, 15):  # retry only after a failure, with a longer pause each time
        if wait:
            time.sleep(wait)
        try:
            r = requests.post("https://overpass-api.de/api/interpreter", data={"data": query},
                              headers={"User-Agent": UA}, timeout=120)
            r.raise_for_status()
            elements = r.json().get("elements", [])
            cache[key] = {"elements": elements, "at": datetime.now(timezone.utc).isoformat()}
            _save_cache("map", cache)
            return elements
        except (requests.RequestException, ValueError) as e:
            last = e
    raise RuntimeError(f"The map service did not answer ({str(last)[:80]}). Try again in a few minutes.")


def website_of(element):
    tags = element.get("tags", {})
    return tags.get("website") or tags.get("contact:website") or tags.get("url") or ""


def _best(addresses):
    addresses = [e for e in dict.fromkeys(addresses) if not any(x in e.lower() for x in ("example", "sentry", "wixpress"))]
    addresses.sort(key=lambda e: next((i for i, p in enumerate(PREFERRED) if e.lower().startswith(p)), 99))
    return addresses[0] if addresses else ""


def email_on_site(website):
    """Reads the home page first. The contact pages are read only if the home page has no address."""
    if not website.startswith("http"):
        website = "https://" + website
    base = website.rstrip("/")
    for path in ("", "/contact", "/contact-us"):
        url = base + path
        if not jb.allowed_by_robots(url):
            continue
        try:
            r = _polite_get(url)
        except requests.RequestException:
            continue
        if r.ok:
            found = contacts.find(r.text) + contacts.decode_cfemail(r.text)
            if found:
                return _best(found)
    return ""


def search(location, categories=None, limit=25, workers=8):
    categories = categories or DEFAULT_CATEGORIES
    os.makedirs(BATCH_DIR, exist_ok=True)
    bbox = geocode(location)
    elements = organisations(bbox, categories)
    candidates = []
    for el in elements:
        name = el.get("tags", {}).get("name", "").strip()
        site = website_of(el)
        if name and site and len(candidates) < limit * 3:
            candidates.append((name, site, el))
    batch = {"id": uuid.uuid4().hex[:8], "location": location, "categories": categories,
             "created": datetime.now(timezone.utc).isoformat(timespec="minutes"), "items": [],
             "status": "running", "progress": {"done": 0, "total": len(candidates)}, "note": ""}
    path = os.path.join(BATCH_DIR, batch["id"] + ".json")

    def save():
        json.dump(batch, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    save()
    site_cache = _load_cache("site")
    to_check, cached_hits = [], 0
    for name, site, el in candidates:
        host = urlsplit(site if site.startswith("http") else "https://" + site).netloc.lower()
        entry = site_cache.get(host)
        if _fresh(entry, "site"):
            cached_hits += 1
            batch["progress"]["done"] += 1
            if entry.get("email") and len(batch["items"]) < limit:
                batch["items"].append(_item(name, site, el, entry["email"]))
        else:
            to_check.append((name, site, el, host))
    save()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(email_on_site, site): (name, site, el, host) for name, site, el, host in to_check}
        for fut in as_completed(futures):
            name, site, el, host = futures[fut]
            try:
                email = fut.result()
            except Exception:
                email = ""
            site_cache[host] = {"email": email, "at": datetime.now(timezone.utc).isoformat()}
            batch["progress"]["done"] += 1
            if email and len(batch["items"]) < limit:
                batch["items"].append(_item(name, site, el, email))
            save()
    _save_cache("site", site_cache)
    batch["status"] = "done"
    batch["note"] = "" if batch["items"] else "No organisations with a published contact address were found here."
    save()
    print(f"{len(batch['items'])} organisations with a contact address in {location} "
          f"({cached_hits} websites remembered from before).")
    return batch


def _item(name, site, el, email):
    return {"id": uuid.uuid4().hex[:8], "name": name, "website": site, "email": email,
            "category": el.get("tags", {}).get("amenity") or el.get("tags", {}).get("office", ""),
            "status": "found", "sent_at": ""}


def approve(batch_id, item_ids):
    """Marks the chosen items approved. Called by the server; nothing is sent here."""
    path = os.path.join(BATCH_DIR, batch_id + ".json")
    batch = json.load(open(path, encoding="utf-8"))
    chosen = set(item_ids)
    for it in batch["items"]:
        if it["id"] in chosen and it["status"] == "found":
            it["status"] = "approved"
    json.dump(batch, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return batch


def _sent_today():
    if not os.path.exists(SENT_LOG):
        return 0
    today = datetime.now(timezone.utc).date().isoformat()
    return sum(1 for x in json.load(open(SENT_LOG, encoding="utf-8")) if x["at"].startswith(today))


def _letter(name, headline):
    return (f"Dear Hiring Team at {name},\n\n"
            f"I am writing to ask whether there may be an opening for someone with my background: {headline}.\n\n"
            "My CV is attached. I would welcome a short conversation at your convenience.\n\n"
            "Yours sincerely,\n{FULL NAME}\n{PHONE}\n{EMAIL}")


def send():
    if paused.is_paused():
        print("Bot is paused. Nothing was sent.")
        return
    gmail = os.getenv("GMAIL_ADDRESS", "").strip()
    pw = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    if not (gmail and pw):
        raise RuntimeError("Add your Gmail address and app password in Settings first.")
    room = DAILY_CAP - _sent_today()
    if room <= 0:
        print(f"Daily cap of {DAILY_CAP} reached. Nothing sent today.")
        return
    name = os.getenv("CANDIDATE_NAME", "").strip()
    phone = os.getenv("CANDIDATE_PHONE", "").strip()
    import prefs as _pf
    headline = _pf.load().get("headline", "").strip()
    if not headline:
        raise RuntimeError("Add a one-line headline about yourself in Location and work, then send again.")
    cv = next((p for p in ("documents/cv.pdf", "cv/cv.pdf") if os.path.exists(p)), None)
    log = json.load(open(SENT_LOG, encoding="utf-8")) if os.path.exists(SENT_LOG) else []
    sent = 0
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(gmail, pw)
        for fn in sorted(os.listdir(BATCH_DIR)) if os.path.isdir(BATCH_DIR) else []:
            if not fn.endswith(".json") or fn == "sent_log.json":
                continue
            path = os.path.join(BATCH_DIR, fn)
            batch = json.load(open(path, encoding="utf-8"))
            for it in batch["items"]:
                if sent >= room:
                    break
                if it["status"] != "approved" or sentlog.already_sent(it["email"]):
                    continue
                msg = EmailMessage()
                msg["From"] = f"{name} <{gmail}>"
                msg["To"] = it["email"]
                msg["Reply-To"] = gmail
                msg["Subject"] = "Enquiry about opportunities"
                msg["Message-ID"] = sentlog.new_message_id(gmail.split("@")[-1])
                body = _letter(it["name"], headline).replace("{FULL NAME}", name).replace("{PHONE}", phone).replace("{EMAIL}", gmail)
                msg.set_content(body)
                if cv:
                    msg.add_attachment(open(cv, "rb").read(), maintype="application", subtype="pdf",
                                       filename=f"{name.replace(' ', '_') or 'CV'}_CV.pdf")
                smtp.send_message(msg)
                now = datetime.now(timezone.utc).isoformat(timespec="minutes")
                sentlog.add(msg["Message-ID"], {"email": it["email"].lower(), "subject": msg["Subject"], "kind": "outreach"})
                log.append({"email": it["email"], "at": now})
                it["status"], it["sent_at"] = "sent", now
                sent += 1
            json.dump(batch, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
            if sent >= room:
                break
    json.dump(log, open(SENT_LOG, "w", encoding="utf-8"), indent=1)
    print(f"{sent} organisation emails sent (daily cap {DAILY_CAP}).")


if __name__ == "__main__":
    job = json.loads(os.getenv("OUTREACH_JOB", "{}"))
    if job.get("action") == "search":
        search(job.get("location", "").strip(), [c.strip() for c in job.get("categories", "").split(",") if c.strip()] or None)
    elif job.get("action") == "send":
        send()
    else:
        raise SystemExit("Unknown outreach action.")
