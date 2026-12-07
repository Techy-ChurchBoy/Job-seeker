"""
Reply tracking. Looks in your Gmail inbox for replies to applications the bot sent.

A message counts as a reply when it comes from an address you emailed, from the same company's domain,
or its subject names a role you applied for. Replies are kept in replies.json, linked to the posting.
Job alerts (for example LinkedIn) are kept separately in job_alerts.json, so they don't crowd out replies.

Read-only. It reads only the sender, subject and date headers, never the message body, and it never marks
mail as read or replies to anything. Needs env: GMAIL_ADDRESS, GMAIL_APP_PASSWORD.
"""
import csv, email, imaplib, json, os, re
import sentlog
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime

REPLIES_PATH = "replies.json"
ALERTS_PATH = "job_alerts.json"
SENT_FILES = ["applied.csv", "outreach_sent.csv"]
GENERIC = ("gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "proton.me")
AUTOMATED = ("noreply", "no-reply", "donotreply", "mailer-daemon")
JOB_DOMAINS = ("linkedin.com", "greenhouse.io", "lever.co", "ashbyhq.com", "ashby.com", "indeed.com",
               "jobicy.com", "himalayas.app", "workable.com", "smartrecruiters.com", "myworkdayjobs.com",
               "icims.com", "teamtailor.com", "recruitee.com")
JOB_WORDS = ("application", "applied", "interview", "assessment", "shortlist", "offer", "unfortunately",
             "regret", "thank you for applying", "next steps", "recruit", "vacancy", "candidate")
LOOKBACK_DAYS = 120   # replies to earlier applications can arrive weeks later
MAX_MESSAGES = 500


def sent_index():
    """Recipients the bot emailed, with the posting each one belongs to."""
    by_addr, by_domain, titles = {}, {}, []
    for path in SENT_FILES:
        if not os.path.exists(path):
            continue
        for r in csv.DictReader(open(path, encoding="utf-8")):
            addr = (r.get("email") or "").strip().lower()
            if "@" not in addr:
                continue
            info = {"company": (r.get("company") or r.get("org") or "").strip(),
                    "title": (r.get("title") or "open application").strip(),
                    "url": (r.get("url") or "").strip()}
            by_addr[addr] = info
            domain = addr.split("@")[-1]
            if domain not in GENERIC:
                by_domain[domain] = info
            if len(info["title"]) >= 6 and info["title"].lower() != "open application":
                titles.append(info)
    return by_addr, by_domain, titles


def text(value):
    if not value:
        return ""
    return "".join(p.decode(enc or "utf-8", "ignore") if isinstance(p, bytes) else p
                   for p, enc in decode_header(value))


def fetch_headers(mail, msg_id):
    _, data = mail.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)])")
    raw = next((part[1] for part in data if isinstance(part, tuple)), b"")
    return email.message_from_bytes(raw)


def threaded(msg, sent_ids):
    """A reply quotes our Message-ID in its In-Reply-To or References header. Strongest evidence there is."""
    refs = " ".join([msg.get("In-Reply-To", "") or "", msg.get("References", "") or ""])
    for mid in sent_ids:
        if mid and mid in refs:
            return sent_ids[mid]
    return None


def body_mentions(mail, msg_id, names):
    """Reads the first part of the body only, in memory, to see whether it names one of our companies or roles.
    Only the match is returned. The text is not stored."""
    try:
        _, data = mail.fetch(msg_id, "(BODY.PEEK[TEXT]<0.2000>)")
    except imaplib.IMAP4.error:
        return None
    raw = next((part[1] for part in data if isinstance(part, tuple)), b"")
    low = raw.decode("utf-8", "ignore").lower()
    for name in names:
        if name and name in low:
            return name
    return None


def classify(addr, domain, subject, by_addr, by_domain, titles):
    """Returns (kind, info). kind is 'reply' or 'alert', or None if it is neither."""
    info = by_addr.get(addr)
    if info:
        return "reply", info
    info = by_domain.get(domain)
    if info and not any(x in addr for x in AUTOMATED):
        return "reply", info
    low = subject.lower()
    for t in titles:
        if t["title"].lower() in low:
            return "reply", t
    job_sender = any(domain == d or domain.endswith("." + d) for d in JOB_DOMAINS)
    if job_sender or any(w in low for w in JOB_WORDS):
        return "alert", {"company": domain, "title": "", "url": ""}
    return None, None


def main():
    sender = os.getenv("GMAIL_ADDRESS", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    if not (sender and password):
        print("Gmail secrets missing. Replies not checked.")
        return
    by_addr, by_domain, titles = sent_index()
    if not by_addr:
        print("Nothing sent yet, so there are no replies to look for.")
        return
    replies = json.load(open(REPLIES_PATH, encoding="utf-8")) if os.path.exists(REPLIES_PATH) else []
    alerts = json.load(open(ALERTS_PATH, encoding="utf-8")) if os.path.exists(ALERTS_PATH) else []
    seen = {r["message_id"] for r in replies + alerts}
    sent_ids = sentlog.load()
    body_check = os.getenv("BODY_CHECK", "true").lower() == "true"
    names = sorted({(i.get("company") or "").lower() for i in list(by_addr.values())} |
                   {(t["title"]).lower() for t in titles}, key=len, reverse=True)
    names = [n for n in names if len(n) >= 6]
    since = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).strftime("%d-%b-%Y")

    mail = imaplib.IMAP4_SSL("imap.gmail.com")
    mail.login(sender, password)
    mail.select("INBOX", readonly=True)
    _, data = mail.search(None, f'(SINCE "{since}")')
    new_replies, new_alerts = [], []
    for msg_id in data[0].split()[-MAX_MESSAGES:]:
        msg = fetch_headers(mail, msg_id)
        message_id = (msg.get("Message-ID") or "").strip()
        addr = parseaddr(msg.get("From", ""))[1].lower()
        if not message_id or message_id in seen or not addr:
            continue
        domain = addr.split("@")[-1]
        subject = text(msg.get("Subject"))
        kind, info = None, None
        hit = threaded(msg, sent_ids)
        if hit:
            kind, info = "reply", {"company": hit.get("company", ""), "title": hit.get("title", ""), "url": hit.get("url", "")}
        else:
            kind, info = classify(addr, domain, subject, by_addr, by_domain, titles)
        if kind is None and body_check and re.search(r"\\bre:|application|interview|shortlist|unfortunately", subject.lower()):
            named = body_mentions(mail, msg_id, names)
            if named:
                kind, info = "reply", {"company": named, "title": "", "url": ""}
        if kind is None:
            continue
        try:
            when = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).isoformat(timespec="minutes")
        except (TypeError, ValueError):
            when = ""
        row = {"message_id": message_id, "received": when, "from": addr, "subject": subject,
               "company": info["company"] or domain, "application": info["title"] or "your application",
               "url": info["url"]}
        (new_replies if kind == "reply" else new_alerts).append(row)
    mail.logout()

    replies = sorted(new_replies + replies, key=lambda r: r.get("received") or "", reverse=True)[:300]
    alerts = sorted(new_alerts + alerts, key=lambda r: r.get("received") or "", reverse=True)[:200]
    json.dump(replies, open(REPLIES_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(alerts, open(ALERTS_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{len(new_replies)} new replies, {len(new_alerts)} new job alerts.")


if __name__ == "__main__":
    main()
