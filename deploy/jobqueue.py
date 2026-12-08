"""
A job queue in the same Postgres database (Neon). Workers claim jobs with SKIP LOCKED, so several workers can
run at once without taking the same job. Failed jobs retry with a delay, up to MAX_ATTEMPTS. A job left
'running' by a crashed worker is taken back after STALE_MINUTES.

  enqueue(kind, payload)  add a job
  claim()                 take the next job (or None)
  finish(id) / fail(id, error)
"""
import json, os
import psycopg

MAX_ATTEMPTS = 3
STALE_MINUTES = 30
SCHEMA = """
create table if not exists jobs (
  id bigserial primary key,
  kind text not null,
  payload jsonb not null default '{}',
  status text not null default 'queued' check (status in ('queued','running','done','failed')),
  attempts integer not null default 0,
  run_after timestamptz not null default now(),
  locked_at timestamptz,
  error text,
  created_at timestamptz not null default now()
);
create index if not exists jobs_ready on jobs (status, run_after);
"""


def conn():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL is not set.")
    c = psycopg.connect(url, autocommit=True)
    c.execute(SCHEMA)
    return c


import contextlib

STATE_LOCK_ID = 727272


@contextlib.contextmanager
def state_lock():
    """One job at a time touches the shared state files. Other workers wait here instead of overwriting them."""
    c = psycopg.connect(os.getenv("DATABASE_URL", "").strip(), autocommit=True)
    try:
        c.execute("select pg_advisory_lock(%s)", (STATE_LOCK_ID,))
        yield
    finally:
        try:
            c.execute("select pg_advisory_unlock(%s)", (STATE_LOCK_ID,))
        finally:
            c.close()


def enqueue(kind, payload=None):
    c = conn()
    row = c.execute("insert into jobs (kind, payload) values (%s, %s) returning id",
                    (kind, json.dumps(payload or {}))).fetchone()
    return row[0]


def claim():
    c = conn()
    # take back jobs a crashed worker left running
    c.execute("update jobs set status = 'queued', locked_at = null "
              "where status = 'running' and locked_at < now() - make_interval(mins => %s)", (STALE_MINUTES,))
    row = c.execute(
        "update jobs set status = 'running', attempts = attempts + 1, locked_at = now() "
        "where id = (select id from jobs where status = 'queued' and run_after <= now() "
        "            order by id for update skip locked limit 1) "
        "returning id, kind, payload, attempts").fetchone()
    if not row:
        return None
    return {"id": row[0], "kind": row[1], "payload": row[2], "attempts": row[3]}


def finish(job_id):
    conn().execute("update jobs set status = 'done', locked_at = null, error = null where id = %s", (job_id,))


def fail(job_id, error):
    c = conn()
    row = c.execute("select attempts from jobs where id = %s", (job_id,)).fetchone()
    attempts = row[0] if row else MAX_ATTEMPTS
    if attempts >= MAX_ATTEMPTS:
        c.execute("update jobs set status = 'failed', locked_at = null, error = %s where id = %s",
                  (str(error)[:500], job_id))
    else:
        delay = 60 * (2 ** (attempts - 1))  # 1, 2, 4 minutes
        c.execute("update jobs set status = 'queued', locked_at = null, error = %s, "
                  "run_after = now() + make_interval(secs => %s) where id = %s",
                  (str(error)[:500], delay, job_id))
