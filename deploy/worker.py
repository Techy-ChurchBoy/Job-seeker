"""
Worker process. Takes jobs from the queue and runs them, several at a time (WORKER_THREADS, default 2).

Each user gets their own working folder (work/<user>/). The code is linked into it, so the bot's scripts run
unchanged and read and write only that user's files. Before a job, the user's saved files are copied in;
after it, the changed files are saved back under that user's name. One job at a time per user.
"""
import json, os, subprocess, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import jobqueue as jq
import store  # noqa: E402

TIMEOUT = 3600
WORK = os.path.join(ROOT, "work")
# code that every user's folder links to (state files are never linked)
CODE_NAMES = ["deploy", "docs.py", "jobbot.py", "prepare.py", "direct_apply.py", "generic_apply.py",
              "send_applications.py", "replies.py", "productivity.py", "opentrain_scout.py", "dashboard.py",
              "retry.py", "board_finder.py", "suggest.py", "keywords.py", "records.py", "paused.py",
              "contacts.py", "requirements.py", "web_search.py", "sentlog.py", "skills_report.py", "tracker.py",
              "interview.py", "outstanding.py", "cv_job.py", "cvmaster.py", "outreach.py", "paused.py", "manual_apply.py", "formtest.py", "prefs.py", "sites.py", "board_finder.py", "web_search.py", "companies.json", "companies_to_find.json", "requirements.txt",
              "dashboard-new"]

HANDLERS = {
    "pipeline": (["bash", "deploy/run_pipeline.sh"], None),
    "retry": (["python3", "-u", "retry.py"], lambda p: {"JOB_URL": p.get("url", "")}),
    "boards": (["python3", "-u", "board_finder.py"], None),
    "suggest": (["python3", "-u", "suggest.py"], None),
    "cv": (["python3", "-u", "cv_job.py"], lambda p: {"CV_JOB": json.dumps(p)}),
    "apply": (["python3", "-u", "manual_apply.py"], lambda p: {"APPLY_JOB": json.dumps(dict(p, action="apply"))}),
    "resend": (["python3", "-u", "manual_apply.py"], lambda p: {"APPLY_JOB": json.dumps(dict(p, action="resend"))}),
    "formtest": (["python3", "-u", "formtest.py"], None),
    "sites": (["python3", "-u", "sites.py"], lambda p: {"SITES_JOB": json.dumps(p)}),
    "outreach": (["bash", "-lc", "python3 -u outreach.py; rc=$?; python3 -u dashboard.py; exit $rc"],
                 lambda p: {"OUTREACH_JOB": json.dumps(p)}),
    "interview": (["bash", "-lc", "python3 -u interview.py; rc=$?; python3 -u dashboard.py; exit $rc"],
                  lambda p: {"INTERVIEW_JOB": __import__("json").dumps(p)}),
}


def workdir_for(user_id):
    folder = os.path.join(WORK, user_id)
    os.makedirs(folder, exist_ok=True)
    for name in CODE_NAMES:
        src, dst = os.path.join(ROOT, name), os.path.join(folder, name)
        if os.path.exists(src) and not os.path.lexists(dst):
            os.symlink(src, dst)
    return folder


def run(job):
    if job["kind"] not in HANDLERS:
        raise ValueError(f"unknown job kind: {job['kind']}")
    user = job.get("user_id") or "owner"
    prefix = store.prefix_for(user)
    cmd, env_for = HANDLERS[job["kind"]]
    folder = workdir_for(user)
    import usersecrets as usec
    env = usec.build_env(user)
    env.update(env_for(job["payload"]) if env_for else {})
    env.update(WORKDIR=folder, WORKER_SYNCS="1", STORE_PREFIX=prefix, CV_USER=user)
    import sitesfile
    sitesfile.write_companies(folder)  # the user's watched boards, for the job search
    sp = os.path.join(folder, "settings.json")
    auto = os.path.exists(sp) and json.load(open(sp, encoding="utf-8")).get("auto_submit") is True
    env["AUTO_SUBMIT"] = "true" if auto else "false"
    with jq.state_lock(user):
        before = store.pull_into(folder, prefix)
        if user != "owner":
            import drive
            drive.fetch_documents(user, folder)
        try:
            res = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, text=True, timeout=TIMEOUT)
        finally:
            store.push_from(folder, prefix, before)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout)[-400:])
    return res.stdout[-400:]


def loop(name):
    while True:
        job = jq.claim()
        if not job:
            time.sleep(15)
            continue
        try:
            output = run(job)
            jq.finish(job["id"])
            print(f"[{name}] done #{job['id']} {job['kind']} ({job['user_id']}): {output.strip()[-120:]}", flush=True)
        except Exception as e:
            jq.fail(job["id"], e)
            print(f"[{name}] failed #{job['id']} {job['kind']} ({job['user_id']}): {str(e)[:120]}", flush=True)


SCHEDULE_HOURS = int(os.getenv("SCHEDULE_HOURS", "6"))


def schedule_once():
    """Queues one job search for each user who may run: consented, not deleted, not paused, and with a Gmail
    address set (the owner's comes from the server). Skips a user who already has one waiting or running."""
    c = jq.conn()
    users = c.execute("select id from users where consented_at is not null and deleted_at is null "
                      "and paused = false").fetchall()
    queued = 0
    for (uid,) in users:
        if uid != "owner":
            import usersecrets as usec
            try:
                if "GMAIL_ADDRESS" not in usec.user_secrets(uid):
                    continue
            except Exception:
                continue
        busy = c.execute("select 1 from jobs where user_id = %s and kind = 'pipeline' "
                         "and status in ('queued','running')", (uid,)).fetchone()
        if busy:
            continue
        jq.enqueue("pipeline", {}, user_id=uid)
        queued += 1
    print(f"[scheduler] queued {queued} job searches for {len(users)} active accounts.", flush=True)


def scheduler_loop():
    while True:
        try:
            schedule_once()
        except Exception as e:
            print(f"[scheduler] failed: {str(e)[:150]}", flush=True)
        time.sleep(SCHEDULE_HOURS * 3600)


if __name__ == "__main__":
    threading.Thread(target=scheduler_loop, daemon=True).start()
    threads = int(os.getenv("WORKER_THREADS", "2"))
    for i in range(threads):
        threading.Thread(target=loop, args=(f"worker-{i + 1}",), daemon=True).start()
    print(f"Worker running with {threads} threads.", flush=True)
    while True:
        time.sleep(3600)
