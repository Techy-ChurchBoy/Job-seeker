"""
Apply by hand, and resend.
  apply : from a job link or a pasted description. If a contact address is found, the application is emailed
          with the letter and the documents the posting asks for. If not, the page's form is filled in. It is
          submitted only if the Form submission switch is on.
  resend: sends the saved letter for an earlier application again, to the same address.
Run by the worker with APPLY_JOB (JSON). Every send is logged in applied.csv and for reply tracking.
"""
import csv, json, os, re, smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
import requests
import contacts
import docs
import jobbot as jb
import paused
import sentlog
import direct_apply
import generic_apply
from send_applications import read_cover_letter

JOB = json.loads(os.getenv("APPLY_JOB", "{}"))
NAME = os.getenv("CANDIDATE_NAME", "").strip()
PHONE = os.getenv("CANDIDATE_PHONE", "").strip()
GMAIL = os.getenv("GMAIL_ADDRESS", "").strip()
PW = os.getenv("GMAIL_APP_PASSWORD", "").strip()
APPLIED = "applied.csv"
UA = "jobbot-personal-job-search/1.0 (one request per run)"


def say(text):
    print(text, flush=True)
    try:
        generic_apply.telegram(text)
    except Exception:
        pass


def page_text(url):
    if not jb.allowed_by_robots(url):
        return ""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
        if not r.ok:
            return ""
    except requests.RequestException:
        return ""
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", r.text, flags=re.S | re.I)
    return jb.strip_html(raw) + " " + " ".join(contacts.decode_cfemail(r.text))


def letter_for(desc, title, company):
    cv = open("cv/cv.txt", encoding="utf-8").read()[:6000] if os.path.exists("cv/cv.txt") else ""
    prompt = (f"Write a short, honest cover letter for {title} at {company}. Use ONLY the facts in the CV. "
              "Plain text, no headings. Use the placeholders [FULL NAME], [PHONE] and [EMAIL] for contact details. "
              f"Do not invent experience.\n\nJOB:\n{desc[:3000]}\n\nCV:\n{cv}")
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.3}}
    res = jb.gemini_post("letters", jb.pick_model(), body, 90)
    res.raise_for_status()
    return res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()


def record(url, email, title, company, score=""):
    new = not os.path.exists(APPLIED)
    with open(APPLIED, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["sent_at", "score", "title", "company", "email", "url"])
        w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), score, title, company, email, url])


def send(to, subject, letter, sel, title, company, url):
    msg = EmailMessage()
    msg["From"] = f"{NAME} <{GMAIL}>"
    msg["To"] = to
    msg["Reply-To"] = GMAIL
    msg["Subject"] = subject
    msg["Message-ID"] = sentlog.new_message_id(GMAIL.split("@")[-1])
    msg.set_content(letter.replace("[FULL NAME]", NAME).replace("[PHONE]", PHONE).replace("[EMAIL]", GMAIL))
    docs.attach(msg, sel, NAME)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(GMAIL, PW)
        s.send_message(msg)
    sentlog.add(msg["Message-ID"], {"email": to.lower(), "subject": subject, "url": url, "title": title})
    record(url, to, title, company)


def fill_page(link, letter, sel):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(link, timeout=60000)
        result = generic_apply.fill_form(page, generic_apply.fill_placeholders(letter), sel)
        if result == "filled":
            result = generic_apply.submit(page) if generic_apply.AUTO else "ready_for_review"
        browser.close()
    return result


def apply():
    if paused.is_paused():
        return say("Bot is paused. Nothing was sent.")
    url = str(JOB.get("job_url", "")).strip()
    desc = str(JOB.get("description", "")).strip()
    company = str(JOB.get("company", "")).strip() or "the company"
    title = str(JOB.get("title", "")).strip() or "Job application"
    if url.startswith("http") and not desc:
        desc = page_text(url)
    if not desc:
        return say("Nothing to read. Give a link or paste the job description.")
    email = str(JOB.get("email", "")).strip() or next(iter(contacts.find(desc)), "")
    sel = docs.select(desc, url or "pasted")
    if email:
        letter = letter_for(desc, title, company)
        subject = (sel.get("requirements") or {}).get("email_subject") or f"Application: {title}"
        send(email, subject, letter, sel, title, company, url or f"pasted-{datetime.now().timestamp():.0f}")
        return say(f"Application sent to {email} for {title} at {company}.")
    if url.startswith("http"):
        status, link = direct_apply.find_apply_link(url)
        if status == "generic_form":
            letter = letter_for(desc, title, company)
            result = fill_page(link, letter, sel)
            record(url, link, title, company)
            return say(f"Form at {link}: {result}. "
                       + ("Submitted." if result == "submitted" else "Check it and submit it yourself."))
        return say(f"No contact address and no form found. Apply through the link: {url}")
    return say("No contact address in that description. Give a link or an email address.")


def resend():
    if paused.is_paused():
        return say("Bot is paused. Nothing was sent.")
    url = str(JOB.get("url", "")).strip()
    rows = list(csv.DictReader(open(APPLIED, encoding="utf-8"))) if os.path.exists(APPLIED) else []
    row = next((r for r in reversed(rows) if r.get("url") == url), None)
    if not row:
        return say("That application is not in your sent list.")
    letter = read_cover_letter(row)
    if not letter:
        return say("The cover letter for that application was not found. Run Retry from its draft instead.")
    to = str(JOB.get("email", "")).strip() or row.get("email", "")
    sel = docs.select("", url)
    subject = f"Application: {row.get('title', 'Job application')}"
    send(to, subject, letter, sel, row.get("title", ""), row.get("company", ""), url)
    return say(f"Application resent to {to} for {row.get('title')} at {row.get('company')}.")


if __name__ == "__main__":
    action = JOB.get("action", "apply")
    resend() if action == "resend" else apply()
