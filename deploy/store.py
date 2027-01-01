"""
Keeps the bot's state files in Render's Postgres database, so they survive restarts and can be shared between
the scheduled job and the dashboard web service.

  python deploy/store.py pull   copy every saved file from the database into the working folder
  python deploy/store.py push   save the files that changed during the run back to the database
  python deploy/store.py seed   upload the local files listed in SEED_PATTERNS (run once, from your own machine)
  python deploy/store.py get PATH   print one saved file (used by the dashboard server)

Needs env DATABASE_URL. Files are never stored in the container image.
"""
import fnmatch, hashlib, json, os, sys
import psycopg

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MANIFEST = os.path.join(ROOT, ".store_manifest.json")
# Files the bot keeps between runs. Anything not matching is ignored.
STATE_PATTERNS = ["*.json", "*.csv", "*.txt", "*.jsonl", "feed/*", "applications/*.md", "cv/*.txt",
                  "applications/prep/*.md", "logs/*.log"]
SEED_PATTERNS = ["profile.txt", "cv/cv.txt", "cv/cv.pdf", "documents/*"]
MAX_BYTES = 5 * 1024 * 1024


def conn():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        sys.exit("DATABASE_URL is not set.")
    c = psycopg.connect(url, autocommit=True)
    c.execute("create table if not exists bot_files (path text primary key, content bytea not null, "
              "sha text not null, updated_at timestamptz not null default now())")
    return c


def rel_files(patterns):
    out = []
    for dirpath, _, names in os.walk(ROOT):
        if os.sep + ".git" in dirpath:
            continue
        for n in names:
            full = os.path.join(dirpath, n)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            if rel.startswith(".git/") or rel == ".store_manifest.json":
                continue
            if any(fnmatch.fnmatch(rel, p) for p in patterns):
                out.append(rel)
    return out


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prefix_for(user_id):
    """The owner keeps files at the top level (as before). Other users get their own folder in the database."""
    return "" if user_id in ("", "owner") else f"users/{user_id}/"


def pull_into(workdir, prefix):
    """Copies one user's saved files into their working folder. Returns what was copied, to spot changes later."""
    c = conn()
    manifest = {}
    for path, content in c.execute("select path, content from bot_files where path like %s", (prefix + "%",)):
        rel = path[len(prefix):]
        full = os.path.join(workdir, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        data = bytes(content)
        open(full, "wb").write(data)
        manifest[rel] = sha(data)
    return manifest


def push_from(workdir, prefix, before):
    """Saves the files that changed in the user's working folder back to the database."""
    c = conn()
    saved = 0
    for rel in rel_files_in(workdir, STATE_PATTERNS):
        data = open(os.path.join(workdir, rel), "rb").read()
        if len(data) > MAX_BYTES or before.get(rel) == sha(data):
            continue
        c.execute("insert into bot_files (path, content, sha, updated_at) values (%s, %s, %s, now()) "
                  "on conflict (path) do update set content = excluded.content, sha = excluded.sha, "
                  "updated_at = now()", (prefix + rel, data, sha(data)))
        saved += 1
    return saved


def rel_files_in(root, patterns):
    out = []
    for dirpath, _, names in os.walk(root):
        for n in names:
            rel = os.path.relpath(os.path.join(dirpath, n), root).replace(os.sep, "/")
            if any(fnmatch.fnmatch(rel, p) for p in patterns):
                out.append(rel)
    return out


def pull():
    prefix = os.getenv("STORE_PREFIX", "")
    manifest = pull_into(ROOT, prefix)
    json.dump(manifest, open(MANIFEST, "w"))
    print(f"Pulled {len(manifest)} files.")


def push():
    prefix = os.getenv("STORE_PREFIX", "")
    before = json.load(open(MANIFEST)) if os.path.exists(MANIFEST) else {}
    print(f"Saved {push_from(ROOT, prefix, before)} changed files.")


def seed():
    c = conn()
    count = 0
    for path in rel_files(SEED_PATTERNS):
        data = open(os.path.join(ROOT, path), "rb").read()
        c.execute("insert into bot_files (path, content, sha) values (%s, %s, %s) on conflict (path) "
                  "do update set content = excluded.content, sha = excluded.sha, updated_at = now()",
                  (path, data, sha(data)))
        count += 1
    print(f"Seeded {count} personal files into the database.")


def put(path, data):
    """Saves one file to the database (used by the dashboard server when a user changes something)."""
    c = conn()
    c.execute("insert into bot_files (path, content, sha) values (%s, %s, %s) on conflict (path) "
              "do update set content = excluded.content, sha = excluded.sha, updated_at = now()",
              (path, data, sha(data)))


def list_under(prefix):
    """Every saved file under a folder (for example one user's outreach batches)."""
    c = conn()
    return {p[len(prefix):]: bytes(v) for p, v in c.execute(
        "select path, content from bot_files where path like %s", (prefix + "%",))}


def list_with_age(prefix):
    """Saved files under a folder, with the time each was last changed: {relative path: (bytes, updated_at)}."""
    c = conn()
    return {p[len(prefix):]: (bytes(v), u) for p, v, u in c.execute(
        "select path, content, updated_at from bot_files where path like %s", (prefix + "%",))}


def delete_paths(prefix, rels):
    c = conn()
    for rel in rels:
        c.execute("delete from bot_files where path = %s", (prefix + rel,))
    return len(rels)


def get(path):
    c = conn()
    row = c.execute("select content from bot_files where path = %s", (path,)).fetchone()
    if not row:
        return None
    return bytes(row[0])


def backup(folder="backups"):
    """Writes every saved file to a local folder, so the state survives the database expiring."""
    c = conn()
    os.makedirs(folder, exist_ok=True)
    count = 0
    for path, content in c.execute("select path, content from bot_files"):
        full = os.path.join(folder, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "wb").write(bytes(content))
        count += 1
    print(f"Backed up {count} files to {folder}/")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "pull":
        pull()
    elif cmd == "push":
        push()
    elif cmd == "seed":
        seed()
    elif cmd == "backup":
        backup()
    elif cmd == "get" and len(sys.argv) > 2:
        data = get(sys.argv[2])
        if data is None:
            sys.exit(1)
        sys.stdout.buffer.write(data)
    else:
        sys.exit("Use: pull | push | seed | backup | get PATH")
