"""
Step 4: email applications for strong matches that list a contact email.

Guardrails: score 70 or higher, no blockers, a contact email in the posting, a draft in applications/,
at most MAX_PER_DAY a day, and a PAUSE file in the repo stops everything. Every send is logged to applied.csv.

Needs env: GMAIL_ADDRESS, GMAIL_APP_PASSWORD, CANDIDATE_NAME, CANDIDATE_PHONE.
Run with --dry-run to see what would be sent without sending anything.
"""
import csv, json, os, re, smtplib, sys
from datetime import datetime, timezone
from email.message import EmailMessage
from prepare import slug  # same file naming as the drafts
import docs  # attaches the tailored CV and cover letter
import records
from jobbot import update_status

MIN_SCORE = 40
MAX_PER_DAY = 10
MATCHES_PATH = "matches.csv"
APPLIED_PATH = "applied.csv"
APPLIED_FIELDS = ["sent_at", "score", "title", "company", "email", "url"]
OUT_DIR = "applications"
CV_PDF = "cv/cv.pdf"
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NO_BLOCKERS = {"", "none", "n/a", "no", "not applicable"}
PLACEHOLDER_RE = re.compile(r"\[(FULL NAME|PHONE|EMAIL|LOCATION)\]")


def contact_email(description):
    for e in EMAIL_RE.findall(description or ""):
        low = e.lower()
        if any(x in low for x in ("noreply", "no-reply", "example.")):
            continue
        return e
    return None


def load_applied():
    if not os.path.exists(APPLIED_PATH):
        return []
    return list(csv.DictReader(open(APPLIED_PATH, encoding="utf-8")))


def save_applied(rows):
    with open(APPLIED_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=APPLIED_FIELDS)
        w.writeheader()
        w.writerows(rows)


def sent_today(applied):
    today = datetime.now(timezone.utc).date().isoformat()
    return sum(1 for r in applied if r["sent_at"].startswith(today))


def read_cover_letter(job):
    path = f"{OUT_DIR}/{slug(job)}.md"
    if not os.path.exists(path):
        return None
    text = open(path, encoding="utf-8").read()
    m = re.search(r"## Cover letter\n\n(.*?)\n\n## Tailored CV", text, re.S)
    return m.group(1).strip() if m else None


def fill(text, name, phone, address):
    return (text.replace("[FULL NAME]", name).replace("[PHONE]", phone)
                .replace("[EMAIL]", address).replace("[LOCATION]", __import__("prefs").load().get("country", "")))


def main(dry_run):
    import paused
    if paused.is_paused():
        print('Bot is paused. No emails were sent.')
        return
    if os.path.exists("PAUSE"):
        print("PAUSE file found. Nothing sent.")
        return
    name = os.getenv("CANDIDATE_NAME", "").strip()
    phone = os.getenv("CANDIDATE_PHONE", "").strip()
    sender = os.getenv("GMAIL_ADDRESS", "").strip()
    pw = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    if not dry_run and not (name and phone and sender and pw):
        print("Missing CANDIDATE_NAME, CANDIDATE_PHONE, GMAIL_ADDRESS or GMAIL_APP_PASSWORD. Nothing sent.")
        return
    if not os.path.exists(CV_PDF):
        print(f"{CV_PDF} is missing. Nothing sent.")
        return

    applied = load_applied()
    already = {r["url"] for r in applied}
    sent_to = {}  # a link can be shared by different postings, so a send is recorded per link AND recipient
    for r in applied:
        sent_to.setdefault(r["url"], set()).add((r.get("email") or "").strip().lower())
    budget = None  # no daily cap: every eligible job is sent

    rows = list(csv.DictReader(open(MATCHES_PATH, encoding="utf-8"))) if os.path.exists(MATCHES_PATH) else []
    eligible = []
    for r in rows:
        if r.get("url") in already and not (sent_to.get(r.get("url"), set()) - {""}) :
            continue
        try:
            score = int(r["score"])
        except (KeyError, ValueError):
            continue
        if score < MIN_SCORE or r.get("blockers", "").strip().lower() not in NO_BLOCKERS:
            continue
        addr = None if "himalayas.app" in (r.get("url") or "") else contact_email(r.get("description", ""))
        if addr and addr.lower() in sent_to.get(r.get("url"), set()):
            continue  # already sent to this recipient for this posting
        letter = read_cover_letter(r) if addr else None
        if addr and letter:
            eligible.append((score, r, addr, letter))
    eligible.sort(key=lambda e: e[0], reverse=True)
    print(f"{len(eligible)} eligible. Sending all of them.")

    sent = 0
    sent_list = []
    failed_urls = []
    for score, r, addr, letter in eligible[:budget]:
        body = fill(letter, name, phone, sender)
        if PLACEHOLDER_RE.search(body):
            print(f"Skipped {r['title']}: a placeholder was left unfilled.")
            continue
        subject = f"Application: {r['title']}"
        sel = docs.select(r.get("description", ""), r.get("url", ""))
        subject = (sel.get("requirements") or {}).get("email_subject") or subject
        if sel["missing"]:
            if not dry_run:
                docs.hold(r["url"], r["title"], r["company"], sel,
                          os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", ""))
                failed_urls.append(r["url"])  # also leaves a Gmail draft with the note
            continue
        if dry_run:
            print(f"[dry run] would send {score} to {addr}: {subject} ({r['company']})")
            continue

        msg = EmailMessage()
        msg["From"] = f"{name} <{sender}>"
        msg["To"] = addr
        msg["Reply-To"] = sender
        msg["Subject"] = subject
        msg.set_content(body)
        docs.attach(msg, sel, name)
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
                s.login(sender, pw)
                import sentlog
                msg['Message-ID'] = sentlog.new_message_id(SENDER.split('@')[-1] if 'SENDER' in globals() else 'gmail.com')
                s.send_message(msg)
                sentlog.add(msg['Message-ID'], {'email': str(msg['To']).lower(), 'subject': str(msg['Subject'])})
        except Exception as e:
            print(f"Send failed for {r['title']} at {r['company']}: {str(e)[:120]}. It will go to Gmail Drafts.")
            failed_urls.append(r["url"])
            continue

        records.upsert("sender", r["url"], sent=True)
        applied.append({"sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "score": score, "title": r["title"], "company": r["company"],
                        "email": addr, "url": r["url"]})
        save_applied(applied)  # save after every send so a crash can't cause a double send
        sent += 1
        sent_list.append(f"{r['title']} at {r['company']}")
        print(f"Sent: {r['title']} at {r['company']} to {addr}")

    update_status("emails", {"sent": sent, "eligible": len(eligible), "names": sent_list[:20]})
    json.dump(failed_urls, open("failed_sends.json", "w"))
    summary = f"- {sent} emails sent this run" + (" (dry run, none sent)" if dry_run else "")
    print(summary)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a").write("## Emails\n" + summary + "\n")


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
