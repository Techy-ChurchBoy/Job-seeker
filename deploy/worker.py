"""
Worker process. Takes jobs from the queue and runs them, several at a time (WORKER_THREADS, default 2).
Each job kind maps to one existing script. Nothing here runs from a web request.
"""
import os, subprocess, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jobqueue as jq

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TIMEOUT = 3600

HANDLERS = {
    "pipeline": (["bash", "deploy/run_pipeline.sh"], None),
    "retry": (["python3", "-u", "retry.py"], lambda p: {"JOB_URL": p.get("url", "")}),
    "boards": (["python3", "-u", "board_finder.py"], None),
    "suggest": (["python3", "-u", "suggest.py"], None),
}


def run(job):
    if job["kind"] not in HANDLERS:
        raise ValueError(f"unknown job kind: {job['kind']}")
    cmd, env_for = HANDLERS[job["kind"]]
    env = dict(os.environ, **(env_for(job["payload"]) if env_for else {}))
    # the state files are shared, so only one job runs at a time
    with jq.state_lock():
        res = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=TIMEOUT)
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
            print(f"[{name}] done #{job['id']} {job['kind']}: {output.strip()[-120:]}", flush=True)
        except Exception as e:
            jq.fail(job["id"], e)
            print(f"[{name}] failed #{job['id']} {job['kind']}: {str(e)[:120]}", flush=True)


if __name__ == "__main__":
    threads = int(os.getenv("WORKER_THREADS", "2"))
    for i in range(threads):
        threading.Thread(target=loop, args=(f"worker-{i + 1}",), daemon=True).start()
    print(f"Worker running with {threads} threads.", flush=True)
    while True:
        time.sleep(3600)
