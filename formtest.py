"""
Tests the automatic form filler end to end, on this server, with no employer involved. It starts a local test
form (name, email, phone, CV upload, letter), fills it with the same code the bot uses, submits it if the
Form submission switch is on, and reports what happened. The result is printed and sent to Telegram.
"""
import http.server, json, os, threading
from playwright.sync_api import sync_playwright
import docs
import generic_apply

FORM = b"""<!doctype html><html><body><form method="post" enctype="multipart/form-data" action="/submit">
<label>Name <input name="name" id="name"></label>
<label>Email <input name="email" id="email" type="email"></label>
<label>Phone <input name="phone" id="phone" type="tel"></label>
<label>CV <input name="cv" id="cv" type="file" accept="application/pdf"></label>
<label>Letter <textarea name="letter" id="letter"></textarea></label>
<button type="submit">Submit application</button></form></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(FORM)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<p>Thank you for applying. We have received your application.</p>")


def main():
    os.makedirs("documents", exist_ok=True)
    cv = os.path.join("documents", "formtest_cv.pdf")
    open(cv, "wb").write(b"%PDF-1.4\n% formtest CV\n")
    docs.DOCS = {"cv": cv}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    sel = {"attach": ["cv"], "single": False, "missing": []}
    letter = "Formtest letter from the bot."
    report = {"auto_submit_switch": generic_apply.AUTO}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(url, timeout=30000)
        report["fill"] = generic_apply.fill_form(page, generic_apply.fill_placeholders(letter), sel)
        report["fields"] = {k: page.input_value(f"#{k}") for k in ("name", "email", "phone")}
        report["cv_attached"] = page.evaluate("document.getElementById('cv').files.length") == 1
        report["letter_text_present"] = page.input_value("#letter") != ""
        if report["fill"] == "filled":
            report["submit"] = generic_apply.submit(page) if generic_apply.AUTO else "not submitted (switch is off)"
        else:
            report["submit"] = "skipped: the form could not be filled"
        browser.close()
    server.shutdown()
    text = "Form test: " + json.dumps(report, ensure_ascii=False)
    print(text, flush=True)
    json.dump(report, open("formtest_result.json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    try:
        generic_apply.telegram(text)
    except Exception:
        pass


if __name__ == "__main__":
    main()
