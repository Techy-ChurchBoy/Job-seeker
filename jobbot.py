"""
Job matcher, steps 1-2: fetch jobs from allowed sources, score against your profile with Gemini,
write matches to matches.csv. Nothing is sent anywhere.

Setup:
    pip install requests
    export GEMINI_API_KEY=...
    python jobbot.py
"""
import csv, json, os, re, sys, time
import records
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser
import requests

MODEL = None  # set at startup by pick_model()
GEMINI_KEY = os.getenv("GEMINI_API_KEY")
MIN_SCORE = 55          # only keep jobs scoring at least this
MAX_AGE_DAYS = 30       # skip jobs posted longer ago than this
MAX_TO_SCORE = 80       # cap per run to control cost

PROFILE = open("profile.txt", encoding="utf-8").read()

# Words that must appear in title or description to be worth scoring
ROLE_WORDS = [
    # accounting and finance
    "accountant", "accounting", "finance", "financial", "bookkeeper", "bookkeeping", "accounts", "audit",
    "reconciliation", "payroll", "treasury", "fp&a", "controller", "tax", "credit", "risk", "compliance", "reporting",
    # operations, process, data and product
    "operations", "analyst", "business analyst", "data", "process", "product", "project", "coordinator",
    "implementation", "erp", "dynamics", "power bi", "excel", "documentation", "customer success", "fintech", "payments",
    # admin, procurement and support
    "admin", "administrat", "procurement", "purchasing", "inventory", "stores", "storekeeper", "logistics",
    "supply chain", "office manager", "bursary", "revenue", "officer", "assistant", "executive",
    # entry level
    "graduate", "trainee", "intern", "internship", "entry", "junior", "associate",
]
import keywords as _kw
ROLE_WORDS = _kw.title_words(ROLE_WORDS)

# Company boards on Greenhouse / Lever. Add slugs of companies you want to watch.


def to_dt(v):
    """Parse a posting date from any of the sources' formats. Returns None if it can't."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).strip().isdigit():
            n = float(v)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
        s = str(v).strip()
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            dt = parsedate_to_datetime(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def remotive():
    seen_ids = set()
    for q in ["accountant", "finance", "bookkeeper", "accounts"]:
        r = requests.get("https://remotive.com/api/remote-jobs", params={"search": q, "limit": 50}, timeout=30)
        for j in r.json().get("jobs", []):
            if j["id"] in seen_ids:
                continue
            seen_ids.add(j["id"])
            yield dict(posted=to_dt(j.get("publication_date")), source="Remotive", title=j["title"], company=j["company_name"],
                       location=j.get("candidate_required_location", ""), url=j["url"],
                       description=strip_html(j.get("description")))


def himalayas():
    """Himalayas public jobs API. One request per run, because its robots.txt does not allow paging.
    Applicants must use the job's own link, so these jobs are never emailed or sent to other boards."""
    r = requests.get("https://himalayas.app/jobs/api", params={"limit": 20}, timeout=30,
                     headers={"User-Agent": "jobbot-personal-job-search/1.0 (one request per run)"})
    r.raise_for_status()
    for j in r.json().get("jobs", []):
        yield dict(posted=to_dt(j.get("pubDate")), source="Himalayas", title=j.get("title", ""),
                   company=j.get("companyName", ""),
                   location=", ".join(j.get("locationRestrictions") or []) or "Worldwide",
                   url=j.get("applicationLink") or j.get("guid", ""),
                   description=strip_html(j.get("description") or j.get("excerpt")))


def workingnomads():
    r = requests.get("https://www.workingnomads.com/api/exposed_jobs/", timeout=30)
    for j in r.json():
        yield dict(posted=to_dt(j.get("pub_date")), source="WorkingNomads", title=j.get("title", ""), company=j.get("company_name", ""),
                   location=j.get("location", ""), url=j.get("url", ""),
                   description=strip_html(j.get("description")))


def jobicy():
    r = requests.get("https://jobicy.com/api/v2/remote-jobs", params={"count": 50, "industry": "accounting-finance"}, timeout=30)
    for j in r.json().get("jobs", []):
        yield dict(posted=to_dt(j.get("pubDate")), source="Jobicy", title=j.get("jobTitle", ""), company=j.get("companyName", ""),
                   location=j.get("jobGeo", ""), url=j.get("url", ""),
                   description=strip_html(j.get("jobDescription")))


def remoteok():
    r = requests.get("https://remoteok.com/api", headers={"User-Agent": "jobbot"}, timeout=30)
    for j in r.json()[1:]:
        yield dict(posted=to_dt(j.get("date")), source="RemoteOK", title=j.get("position", ""), company=j.get("company", ""),
                   location=j.get("location") or "Remote", url=j.get("url", ""),
                   description=strip_html(j.get("description")))


def load_watchlist():
    """companies.json: {"greenhouse": [{"name": ..., "board": ...}], "lever": [...], "ashby": [...]}"""
    if os.path.exists("companies.json"):
        return json.load(open("companies.json", encoding="utf-8"))
    return {"greenhouse": [], "lever": [], "ashby": []}


BOARD_LOG = []  # per-company results, shown in the run summary


def board_jobs(kind, name, url, parse):
    try:
        data = requests.get(url, timeout=30).json()
        items = parse(data)
        BOARD_LOG.append(f"{kind} {name}: {len(items)} jobs")
        yield from items
    except Exception as e:
        BOARD_LOG.append(f"{kind} {name}: FAILED ({str(e)[:80]})")


def place_name(loc):
    """Greenhouse gives location as an object, sometimes as plain text."""
    if isinstance(loc, dict):
        return loc.get("name", "")
    return loc or ""


def greenhouse():
    for c in load_watchlist().get("greenhouse", []):
        def parse(data, c=c):
            return [dict(posted=to_dt(j.get("updated_at")), source=f"Greenhouse:{c['name']}",
                         title=j["title"], company=c["name"],
                         location=place_name(j.get("location")),
                         url=j["absolute_url"], description=strip_html(j.get("content")))
                    for j in data["jobs"]]
        yield from board_jobs("Greenhouse", c["name"],
                              f"https://boards-api.greenhouse.io/v1/boards/{c['board']}/jobs?content=true", parse)


def lever():
    for c in load_watchlist().get("lever", []):
        def parse(data, c=c):
            if not isinstance(data, list):
                raise ValueError("unexpected response, check the board name")
            return [dict(posted=to_dt(j.get("createdAt")), source=f"Lever:{c['name']}",
                         title=j["text"], company=c["name"],
                         location=(j.get("categories") or {}).get("location", ""),
                         url=j["hostedUrl"], description=j.get("descriptionPlain", ""))
                    for j in data]
        yield from board_jobs("Lever", c["name"],
                              f"https://api.lever.co/v0/postings/{c['board']}?mode=json", parse)


def ashby():
    for c in load_watchlist().get("ashby", []):
        def parse(data, c=c):
            return [dict(posted=to_dt(j.get("publishedAt")), source=f"Ashby:{c['name']}",
                         title=j.get("title", ""), company=c["name"],
                         location=j.get("location") or "", url=j.get("jobUrl", ""),
                         description=strip_html(j.get("descriptionPlain") or j.get("descriptionHtml")))
                    for j in data["jobs"]]
        yield from board_jobs("Ashby", c["name"],
                              f"https://api.ashbyhq.com/posting-api/job-board/{c['board']}", parse)


def smartrecruiters():
    """SmartRecruiters public postings API, one company board at a time (companies.json: smartrecruiters)."""
    for c in load_watchlist().get("smartrecruiters", []):
        try:
            r = requests.get(f"https://api.smartrecruiters.com/v1/companies/{c['board']}/postings", timeout=30,
                             headers={"User-Agent": "jobbot-personal-job-search/1.0 (one request per run)"})
            r.raise_for_status()
            for p in r.json().get("content", [])[:40]:
                loc = p.get("location") or {}
                desc = ""
                try:
                    d = requests.get(f"https://api.smartrecruiters.com/v1/companies/{c['board']}/postings/{p['id']}",
                                     timeout=30, headers={"User-Agent": "jobbot-personal-job-search/1.0"}).json()
                    desc = strip_html((d.get("jobAd") or {}).get("sections", {}).get("jobDescription", {}).get("text"))
                except (requests.RequestException, ValueError):
                    pass
                yield dict(posted=to_dt(p.get("releasedDate")), source=f"SmartRecruiters:{c['name']}",
                           title=p.get("name", ""), company=c["name"],
                           location=", ".join(x for x in [loc.get("city"), loc.get("country")] if x),
                           url=p.get("ref") or f"https://jobs.smartrecruiters.com/{c['board']}/{p.get('id')}",
                           description=desc)
        except (requests.RequestException, ValueError) as e:
            BOARD_LOG.append(f"SmartRecruiters {c['name']}: FAILED ({str(e)[:80]})")


def workable():
    """Workable public widget API, one account at a time (companies.json: workable)."""
    for c in load_watchlist().get("workable", []):
        try:
            r = requests.get(f"https://apply.workable.com/api/v1/widget/accounts/{c['board']}", params={"details": "true"},
                             timeout=30, headers={"User-Agent": "jobbot-personal-job-search/1.0 (one request per run)"})
            r.raise_for_status()
            for j in r.json().get("jobs", [])[:40]:
                yield dict(posted=to_dt(j.get("published")), source=f"Workable:{c['name']}",
                           title=j.get("title", ""), company=c["name"],
                           location=", ".join(x for x in [j.get("city"), j.get("country")] if x),
                           url=j.get("url") or f"https://apply.workable.com/{c['board']}/j/{j.get('shortcode', '')}/",
                           description=strip_html(j.get("description") or j.get("requirements")))
        except (requests.RequestException, ValueError) as e:
            BOARD_LOG.append(f"Workable {c['name']}: FAILED ({str(e)[:80]})")


def arbeitnow():
    """Arbeitnow public job board API. Mostly European roles, so most will be filtered out."""
    r = requests.get("https://www.arbeitnow.com/api/job-board-api", timeout=30,
                     headers={"User-Agent": "jobbot-personal-job-search/1.0 (one request per run)"})
    r.raise_for_status()
    for j in (r.json().get("data") or [])[:50]:
        yield dict(posted=to_dt(j.get("created_at")), source="Arbeitnow", title=j.get("title", ""),
                   company=j.get("company_name", ""), location=j.get("location", ""), url=j.get("url", ""),
                   description=strip_html(j.get("description")))


def themuse():
    """The Muse public jobs API. An optional free key (THE_MUSE_KEY) raises its limits."""
    params = {"page": 0, "descending": "true"}
    key = os.getenv("THE_MUSE_KEY", "").strip()
    if key:
        params["api_key"] = key
    r = requests.get("https://www.themuse.com/api/public/jobs", params=params, timeout=30,
                     headers={"User-Agent": "jobbot-personal-job-search/1.0 (one request per run)"})
    r.raise_for_status()
    for j in r.json().get("results", []):
        locations = ", ".join(x.get("name", "") for x in j.get("locations", []))
        yield dict(posted=to_dt(j.get("publication_date")), source="The Muse", title=j.get("name", ""),
                   company=(j.get("company") or {}).get("name", ""), location=locations,
                   url=(j.get("refs") or {}).get("landing_page", ""), description=strip_html(j.get("contents")))


def weworkremotely():
    """We Work Remotely publishes an RSS feed. Titles usually read 'Company: Job title'."""
    import xml.etree.ElementTree as ET
    r = requests.get("https://weworkremotely.com/remote-jobs.rss", timeout=30,
                     headers={"User-Agent": "jobbot-personal-job-search/1.0 (one request per run)"})
    r.raise_for_status()
    for item in ET.fromstring(r.content).iter("item"):
        raw = (item.findtext("title") or "").strip()
        company, _, title = raw.partition(":")
        if not title:
            company, title = "", raw
        yield dict(posted=to_dt(item.findtext("pubDate")), source="We Work Remotely", title=title.strip(),
                   company=company.strip(), location="Remote", url=(item.findtext("link") or "").strip(),
                   description=strip_html(item.findtext("description")))


SMARTYACAD_SKIP = ("scholarship", "grant", "bootcamp")
FOLLOW_CAP = 50  # linked pages opened per run
FOLLOW_UA = "jobbot-personal-job-search/1.0 (one request per run)"
NO_FOLLOW_HOSTS = ("whatsapp.com", "t.me", "telegram.me", "facebook.com", "instagram.com", "x.com",
                   "twitter.com", "linkedin.com", "youtube.com", "tiktok.com", "selar.co", "dixcoverhub.com",
                   "smartyacad.com")
_robots = {}
_follow_count = 0


def _host_skipped(url):
    host = urlparse(url).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in NO_FOLLOW_HOSTS)


def allowed_by_robots(url):
    """Check the site's robots.txt once per domain. Unreadable robots.txt means stay out."""
    host = urlparse(url).netloc
    if host not in _robots:
        rp = RobotFileParser()
        try:
            r = requests.get(f"https://{host}/robots.txt", timeout=15, headers={"User-Agent": FOLLOW_UA})
            if r.status_code == 404:
                rp.parse([])
            elif r.ok:
                rp.parse(r.text.splitlines())
            else:
                rp.parse(["User-agent: *", "Disallow: /"])
        except requests.RequestException:
            rp.parse(["User-agent: *", "Disallow: /"])
        _robots[host] = rp
    return _robots[host].can_fetch("jobbot", url)


def follow_page(url):
    """Open a page a Dixcover post links to. Returns its text, or None if it should be skipped."""
    global _follow_count
    if _follow_count >= FOLLOW_CAP or _host_skipped(url):
        return None
    if re.search(r"log-?in|sign-?in|whatsapp", url, re.I):
        return None
    if not allowed_by_robots(url):
        return None
    _follow_count += 1
    time.sleep(2)
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": FOLLOW_UA})
        if not r.ok:
            return None
        raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", r.text, flags=re.S | re.I)
        text = strip_html(raw)
    except requests.RequestException:
        return None
    return text if len(text) >= 300 else None


def destination_links(html_text):
    found = []
    for link in re.findall(r"href=[\"'](https?://[^\"'\s>]+)", html_text or ""):
        if not _host_skipped(link) and link not in found:
            found.append(link)
    return found


def smartyacad():
    """Dixcover Hub (jobs.smartyacad.com) is a WordPress site, so its public post feed is JSON.
    For strong-looking posts, the bot opens the linked job page for the full details."""
    r = requests.get("https://jobs.smartyacad.com/wp-json/wp/v2/posts",
                     params={"per_page": 50, "orderby": "date"}, timeout=30,
                     headers={"User-Agent": FOLLOW_UA})
    r.raise_for_status()
    for p in r.json():
        heading = strip_html(p.get("title", {}).get("rendered", ""))
        if any(w in heading.lower() for w in SMARTYACAD_SKIP):
            continue
        m = re.match(r"(.+?)\s+(?:at|@)\s+(.+)", heading)
        title, company = (m.group(1), m.group(2)) if m else (heading, "Dixcover Hub listing")
        content_html = p.get("content", {}).get("rendered", "")
        url, text = p.get("link", ""), strip_html(content_html)[:6000]
        protected = __import__("contacts").decode_cfemail(content_html)
        if protected:
            text = " ".join(protected) + " " + text
        if prefilter({"title": title}):
            for dest in destination_links(content_html):
                page = follow_page(dest)
                if page:
                    url, text = dest, page[:6000]
                    break
        yield dict(posted=to_dt(p.get("date_gmt") or p.get("date")), source="Dixcover Hub",
                   title=title, company=company, location="", url=url, description=text)
    BOARD_LOG.append(f"Dixcover Hub: opened {_follow_count} linked pages")


JOOBLE_ERRORS = []


def jooble():
    """Optional: free API key from jooble.org/api/about. Covers Nigerian listings."""
    key = os.getenv("JOOBLE_KEY")
    if not key:
        return
    for loc in __import__("prefs").search_locations():
        for kw in __import__("keywords").search_terms():
            try:
                r = requests.post(f"https://jooble.org/api/{key}", json={"keywords": kw, "location": loc}, timeout=30)
                for j in r.json().get("jobs", []):
                    yield dict(posted=to_dt(j.get("updated")), source="Jooble", title=j["title"], company=j.get("company", ""),
                               location=j.get("location", ""), url=j["link"],
                               description=strip_html(j.get("snippet")))
            except Exception as e:
                JOOBLE_ERRORS.append(str(e)[:200])


def prefilter(j):
    """Only checks the job title is finance/accounting or an entry-level role. No location restriction."""
    title = j["title"].lower()
    return any(w in title for w in ROLE_WORDS)


PROMPT = """You screen jobs for a candidate. Candidate profile:
{profile}

Score how well this job uses the candidate's skills, including transferable fit. Accounting and finance roles fit best. Operations, reporting, data, process, product, admin, ERP and fintech roles can score well when the skills transfer. Entry-level, graduate trainee, internship and junior roles are welcome. Senior roles score low.
Job:
Title: {title}
Company: {company}
Location: {location}
Description: {description}

Return ONLY JSON: {{"score": 0-100, "reason": "one sentence", "blockers": "hard requirements the candidate lacks, e.g. ACA/ACCA required, 5+ years experience, or empty", "skill_gaps": "skills or tools this job asks for that the candidate lacks, as short phrases separated by semicolons, or empty"}}.
Check hard eligibility before scoring. If the candidate fails any of these, score 0-20 and list the failure in blockers: an age limit the candidate is over (use the date of birth in the profile); a degree class higher than the candidate has; a required degree type the candidate does not hold (for example OND, HND, or a named discipline); a requirement to be a current employee of the organisation; a mandatory prior experience in a named industry or role that the profile does not show; a professional qualification (ACA, ACCA, CPA, ICAN) or 5+ years experience that is required and missing; or a requirement to be resident in a country the candidate is not in.
Score low if the job's core work does not use the candidate's skills (for example customer support, sales, or design roles with no finance component). Also check any minimum degree classification (for example Merit, First Class or Second Class Upper) against the candidate's degree in the profile. If the posting requires a higher class than the candidate has, list it as a blocker."""


def pick_model():
    """Use GEMINI_MODEL if set, else ask Gemini which Flash models this key can use and take the newest stable one."""
    if os.getenv("GEMINI_MODEL"):
        return os.getenv("GEMINI_MODEL")
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                     headers={"x-goog-api-key": GEMINI_KEY}, timeout=30)
    r.raise_for_status()
    names = [m["name"].split("/")[-1] for m in r.json().get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    flash = [n for n in names if "flash" in n and not any(x in n for x in ("preview", "image", "tts", "live", "exp"))]
    if not flash:
        raise RuntimeError(f"no Flash model available to this key. Models: {names[:20]}")
    # Prefer Flash-Lite: much higher free daily limits, good enough for screening. Newest first.
    lite = [n for n in flash if "lite" in n]
    chosen = sorted(lite or flash, reverse=True)[0]
    print(f"Using model: {chosen}")
    return chosen


class QuotaError(Exception):
    pass


def parse_reply(text):
    """Turn Gemini's text into a dict. Accepts a single object or a list containing one."""
    parsed = json.loads(text.strip().replace("```json", "").replace("```", ""))
    if isinstance(parsed, list):
        parsed = next((x for x in parsed if isinstance(x, dict)), {})
    if not isinstance(parsed, dict) or "score" not in parsed:
        raise ValueError(f"unexpected reply: {str(parsed)[:120]}")
    return parsed


def norm(text):
    return re.sub(r"[-_]+", " ", text.lower())


USAGE_LOG = "usage.jsonl"


def gemini_keys(process):
    """Keys to try, in order. Sources, first match wins for the order:
    GEMINI_KEY_<PROCESS>, then GEMINI_API_KEY, then GEMINI_API_KEYS (comma-separated extras).
    Duplicates are removed. Keys from the same Google project share one quota."""
    raw = [os.getenv(f"GEMINI_KEY_{process.upper()}", ""), GEMINI_KEY or ""]
    raw += os.getenv("GEMINI_API_KEYS", "").split(",")
    keys = []
    for k in raw:
        k = k.strip()
        if k and k not in keys:
            keys.append(k)
    return keys


def gemini_post(process, model, body, timeout=60):
    """Every Gemini call goes through here. If a key hits its quota (429) or is refused (403),
    the next key is tried. Each call is logged to usage.jsonl for the dashboard (keys are never logged)."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    keys = gemini_keys(process)
    if not keys:
        raise QuotaError("No Gemini key is set (GEMINI_API_KEY or GEMINI_API_KEYS).")
    res = None
    for n, key in enumerate(keys, 1):
        res = requests.post(url, headers={"x-goog-api-key": key}, json=body, timeout=timeout)
        usage = {}
        if res.ok:
            try:
                usage = res.json().get("usageMetadata", {})
            except ValueError:
                usage = {}
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "process": process,
                 "model": model, "status": res.status_code, "key_number": n,
                 "prompt_tokens": usage.get("promptTokenCount", 0), "output_tokens": usage.get("candidatesTokenCount", 0)}
        with open(USAGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        if res.status_code in (429, 403) and n < len(keys):
            print(f"Gemini key {n} refused ({res.status_code}). Trying key {n + 1}.")
            continue
        return res
    return res


def skip_check(result, j):
    """Postings you have ruled out (skip_companies.json) score 0, so no path will apply to them."""
    if os.path.exists("skip_companies.json"):
        skip = json.load(open("skip_companies.json", encoding="utf-8"))
        text = norm(f"{j.get('company', '')} {j.get('title', '')} {j.get('url', '')}")
        if any(norm(s) in text for s in skip):
            result["score"] = 0
            result["blockers"] = "Ruled out by you (skip_companies.json)"
    return result


def score(j):
    base = PROMPT.format(profile=PROFILE, title=j["title"], company=j["company"],
                         location=j["location"], description=j["description"][:3000])
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    last = None
    for attempt in range(3):
        prompt = base if attempt == 0 else base + (
            "\n\nReturn ONLY one JSON object with the keys score, reason and blockers. No list, no other text.")
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2,
                                     "maxOutputTokens": 1024}}
        r = gemini_post("scoring", MODEL, body, 60)
        if r.status_code == 429:
            raise QuotaError("Gemini quota or rate limit hit (429). Daily free quota may be used up.")
        if r.status_code == 503:
            time.sleep(10)
            last = "503 from Gemini"
            continue
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        time.sleep(6)
        try:
            return skip_check(parse_reply(text), j)
        except ValueError as e:
            last = e
            time.sleep(2)
    raise ValueError(f"no usable answer after 3 tries: {last}")


def main():
    import paused
    if paused.is_paused():
        print('Bot is paused. Nothing was sent or scouted.')
        return
    seen_path = "seen.json"
    seen = set(json.load(open(seen_path))) if os.path.exists(seen_path) else set()

    from web_search import web_search_jobs  # loaded here: web_search imports this module
    jobs, lines, source_report = [], [], []
    for src in (remotive, himalayas, workingnomads, jobicy, remoteok, greenhouse, lever, ashby, smartrecruiters, workable, smartyacad, jooble, arbeitnow, themuse, weworkremotely, web_search_jobs):
        try:
            got = list(src())
        except Exception as e:
            got = []
            lines.append(f"- {src.__name__}: FAILED ({e})")
            source_report.append({"name": src.__name__, "ok": False, "fetched": 0, "passed": 0})
        else:
            lines.append(f"- {src.__name__}: {len(got)} fetched, {sum(prefilter(j) for j in got)} passed filter")
            source_report.append({"name": src.__name__, "ok": True, "fetched": len(got),
                                  "passed": sum(prefilter(j) for j in got)})
        jobs += got
    lines.extend(f"  - {b}" for b in BOARD_LOG)
    if JOOBLE_ERRORS:
        lines.append(f"- jooble errors ({len(JOOBLE_ERRORS)}). First: {JOOBLE_ERRORS[0]}")
    if not os.getenv("JOOBLE_KEY"):
        lines.append("- jooble: skipped (no JOOBLE_KEY, so no Nigerian listings)")

    cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    too_old = sum(1 for j in jobs if j.get("posted") and j["posted"] < cutoff)
    fresh = [j for j in jobs if not (j.get("posted") and j["posted"] < cutoff)
             and j["url"] not in seen and prefilter(j)]
    fresh.sort(key=lambda j: j.get("posted") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    import prefs as _prefs
    _p = _prefs.load()
    kept = []
    for _j in fresh:
        _d = _prefs.decide(_j, _p)
        if _d == "keep":
            kept.append(_j)
        elif _d == "suggest":
            _prefs.suggest(_j)
    fresh = kept
    jobs = fresh[:MAX_TO_SCORE]
    lines.append(f"- {too_old} jobs older than {MAX_AGE_DAYS} days skipped")
    lines.append(f"- {len(jobs)} new jobs sent to scoring")
    print("\n".join(lines))

    results, score_errors, scored = [], [], []
    for j in jobs:
        try:
            s = score(j)
        except QuotaError as e:
            print(f"stopping: {e}", file=sys.stderr)
            score_errors.append(str(e))
            break
        except Exception as e:
            print(f"score failed for {j['title']}: {e}", file=sys.stderr)
            score_errors.append(str(e))
            continue
        seen.add(j["url"])
        scored.append((s["score"], j["title"], j["company"], s.get("blockers", ""), j["url"]))
        results.append({**{k: j[k] for k in ("source", "title", "company", "location", "url")},
                            "description": __import__("contacts").with_contacts(j["description"], j["description"][:2500]), **s})

    results.sort(key=lambda r: r["score"], reverse=True)
    new_file = not os.path.exists("matches.csv")
    with open("matches.csv", "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["score", "title", "company", "location", "source", "url", "reason", "blockers", "description", "skill_gaps"])
        if new_file:
            w.writeheader()
        for r in results:
            w.writerow({k: r.get(k, "") for k in w.fieldnames})
            records.upsert("scoring", r["url"], **{k: r.get(k, "") for k in
                           ("score", "reason", "blockers", "skill_gaps", "title", "company", "source")})
    json.dump(sorted(seen), open(seen_path, "w"))
    if scored:
        lines.append("- Top scores (threshold is %d):" % MIN_SCORE)
        for sc, title, company, blockers, url in sorted(scored, reverse=True)[:5]:
            lines.append(f"  - {sc}: {title} at {company}. Blockers: {blockers or 'none'}")
    if score_errors:
        lines.append(f"- {len(score_errors)} jobs FAILED scoring. First error: {score_errors[0][:300]}")
    strong = sum(1 for r in results if int(r["score"]) >= MIN_SCORE)
    msg = f"- {len(results)} scored and saved to matches.csv, {strong} at {MIN_SCORE}+"
    print(msg)
    json.dump({"last_run": datetime.now(timezone.utc).isoformat(timespec="minutes"),
               "summary": lines,
               "report": {"sources": source_report,
                          "new_to_score": len(jobs),
                          "scored": len(results),
                          "scoring_failed": len(score_errors),
                          "boards_failed": [b for b in BOARD_LOG if "FAILED" in b]}},
              open("status.json", "w", encoding="utf-8"), indent=1)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a").write("## jobbot run\n" + "\n".join(lines + [msg]) + "\n")


def selftest():
    """Makes one real Gemini call and one fetch per source. Writes no files. Run with: python jobbot.py --selftest"""
    print("== Gemini check ==")
    sample = dict(title="Accountant", company="Test Co", location="Remote (worldwide)",
                  description="Prepare monthly bank reconciliations and journal entries. Remote, open to all countries.")
    try:
        print("OK:", score(sample))
    except Exception as e:
        print("FAILED:", repr(e))
    print("== Sources ==")
    for src in (remotive, himalayas, workingnomads, jobicy, remoteok, greenhouse, lever):
        try:
            got = list(src())
            print(f"{src.__name__}: {len(got)} jobs. Sample: {[g['title'] for g in got[:3]]}")
        except Exception as e:
            print(f"{src.__name__}: FAILED {e!r}")


def update_status(key, value):
    """Add or replace one section of status.json so each step can report what it did."""
    data = {}
    if os.path.exists("status.json"):
        try:
            data = json.load(open("status.json", encoding="utf-8"))
        except ValueError:
            data = {}
    data[key] = value
    json.dump(data, open("status.json", "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    if not GEMINI_KEY:
        sys.exit("Set GEMINI_API_KEY")
    MODEL = pick_model()
    if "--selftest" in sys.argv:
        selftest()
    else:
        main()
