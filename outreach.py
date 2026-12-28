"""
Location outreach. Finds organisations in a town or area that publish a contact email, drafts an open application,
waits for your approval, and sends at most DAILY_CAP a day.

  search : OpenStreetMap (free) finds the area and its banks and finance offices. Each one's website is read for a
           contact address. Only organisations with an address are kept. Saved as outreach/<batch>.json.
  send   : sends the approved items not yet sent, within the daily cap. Nothing else is sent.
Run by the worker with OUTREACH_JOB (JSON). Approval is recorded by the server (see approve()).
"""
import csv, io, json, os, re, smtplib, time, uuid
from datetime import datetime, timezone
from email.message import EmailMessage
import requests
import contacts
import jobbot as jb
import paused
import sentlog

DAILY_CAP = 20
UA = "jobbot-personal-job-search/1.0 (one request per run)"
DEFAULT_CATEGORIES = ["bank", "accountant", "financial", "insurance", "consulting"]
BATCH_DIR = "outreach"
SENT_LOG = os.path.join(BATCH_DIR, "sent_log.json")
PREFERRED = ("careers", "hr", "recruit", "jobs", "info", "contact", "hello")


def _get(url, **kw):
    kw.setdefault("headers", {"User-Agent": UA})
    kw.setdefault("timeout", 60)
    return requests.get(url, **kw)


def geocode(location):
    time.sleep(1)  # the free map service asks for one request a second
    r = _get("https://nominatim.openstreetmap.org/search", params={"q": location, "format": "json", "limit": 1})
    r.raise_for_status()
    hits = r.json()
    if not hits:
        raise RuntimeError(f"Could not find '{location}' on the map. Try a larger town or area.")
    south, north, west, east = [float(x) for x in hits[0]["boundingbox"]]
    return south, west, north, east


def organisations(bbox, categories):
    s, w, n, e = bbox
    kinds = "|".join(re.escape(c) for c in categories)
    query = (f'[out:json][timeout:90];(nwr["amenity"="bank"]({s},{w},{n},{e});'
             f'nwr["office"~"{kinds}"]({s},{w},{n},{e}););out center tags 200;')
    last = None
    for wait in (0, 5, 15):  # the free map service often times out; try again with a pause
        time.sleep(wait)
        try:
            r = requests.post("https://overpass-api.de/api/interpreter", data={"data": query},
                              headers={"User-Agent": UA}, timeout=120)
            r.raise_for_status()
            return r.json().get("elements", [])
        except (requests.RequestException, ValueError) as e:
            last = e
    raise RuntimeError(f"The map service did not answer ({str(last)[:80]}). Try again in a few minutes.")


def website_of(element):
    tags = element.get("tags", {})
    return tags.get("website") or tags.get("contact:website") or tags.get("url") or ""


def email_on_site(website):
    """Reads the home page and the contact page (robots.txt first) and returns the best address, if any."""
    if not website.startswith("http"):
        website = "https://" + website
    base = website.rstrip("/")
    found = []
    for path in ("", "/contact", "/contact-us"):
        url = base + path
        if not jb.allowed_by_robots(url):
            continue
        time.sleep(2)
        try:
            r = _get(url, timeout=20)
            if r.ok:
                found += contacts.find(r.text)
        except requests.RequestException:
            continue
    found = [e for e in dict.fromkeys(found) if not any(x in e.lower() for x in ("example", "sentry", "wixpress"))]
    found.sort(key=lambda e: next((i for i, p in enumerate(PREFERRED) if e.lower().startswith(p)), 99))
    return found[0] if found else ""


def search(location, categories=None, limit=25):
    categories = categories or DEFAULT_CATEGORIES
    bbox = geocode(location)
    items = []
    for el in organisations(bbox, categories)[:limit * 3]:
        name = el.get("tags", {}).get("name", "").strip()
        site = website_of(el)
        if not name or not site or len(items) >= limit:
            continue
        email = email_on_site(site)
        if email:
            items.append({"id": uuid.uuid4().hex[:8], "name": name, "website": site, "email": email,
                          "category": el.get("tags", {}).get("amenity") or el.get("tags", {}).get("office", ""),
                          "status": "found", "sent_at": ""})
    batch = {"id": uuid.uuid4().hex[:8], "location": location, "categories": categories,
             "created": datetime.now(timezone.utc).isoformat(timespec="minutes"), "items": items,
             "note": "" if items else "No organisations with a published contact address were found here."}
    os.makedirs(BATCH_DIR, exist_ok=True)
    json.dump(batch, open(os.path.join(BATCH_DIR, batch["id"] + ".json"), "w", encoding="utf-8"),
              indent=1, ensure_ascii=False)
    print(f"{len(items)} organisations with a contact address in {location}.")
    return batch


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


def _letter(name):
    return (f"Dear Hiring Team at {name},\n\n"
            "I am a recent B.Sc. Accounting graduate with practical experience in reconciliations, records and "
            "administrative support. I am writing to ask whether there may be an opening for someone with this "
            "background, now or in the future.\n\n"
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
                body = _letter(it["name"]).replace("{FULL NAME}", name).replace("{PHONE}", phone).replace("{EMAIL}", gmail)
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
