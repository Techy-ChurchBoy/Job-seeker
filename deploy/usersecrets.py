"""
Per-user credentials. Each user's own details (Gmail, Gemini key, Telegram chat, name and phone) are stored
encrypted in the database. Each job receives only its own user's details.

Encryption key: MASTER_KEY, a Fernet key held as a server secret, never in the database or the repo.
Create one with:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

Set a value (the value is read from the keyboard, not typed on the command line):
  python deploy/usersecrets.py set <user-id> <NAME>
"""
import os, sys
import psycopg
from cryptography.fernet import Fernet

ALLOWED = {"GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "GEMINI_API_KEY", "CANDIDATE_NAME", "CANDIDATE_PHONE",
           "TELEGRAM_CHAT_ID", "TELEGRAM_BOT_TOKEN", "GEMINI_KEY_SCORING", "GEMINI_KEY_LETTERS",
           "GEMINI_KEY_DEADLINES", "GEMINI_KEY_WEB_SEARCH", "GEMINI_KEY_BOARD_FINDER", "GEMINI_KEY_SUGGESTIONS",
           "JOOBLE_KEY", "THE_MUSE_KEY", "OPENTRAIN_API_KEY", "GOOGLE_REFRESH_TOKEN"}
# Only these come from the server for a user's job. Everything else in the server's environment is withheld.
BASE_KEYS = ["PATH", "HOME", "LANG", "LC_ALL", "TZ", "PYTHONUNBUFFERED", "PLAYWRIGHT_BROWSERS_PATH"]
WITHHELD = {"DATABASE_URL", "MASTER_KEY"}
SCHEMA = """create table if not exists user_secrets (
  user_id text not null, name text not null, value bytea not null,
  updated_at timestamptz not null default now(), primary key (user_id, name))"""


def _fernet():
    key = os.getenv("MASTER_KEY", "").strip()
    if not key:
        raise RuntimeError("MASTER_KEY is not set on the server.")
    return Fernet(key.encode())


def _conn():
    c = psycopg.connect(os.getenv("DATABASE_URL", "").strip(), autocommit=True)
    c.execute(SCHEMA)
    return c


def set_secret(user_id, name, value):
    if name not in ALLOWED:
        raise ValueError(f"{name} is not a setting users can store.")
    if not value:
        raise ValueError("The value is empty.")
    token = _fernet().encrypt(value.encode())
    _conn().execute("insert into user_secrets (user_id, name, value, updated_at) values (%s, %s, %s, now()) "
                    "on conflict (user_id, name) do update set value = excluded.value, updated_at = now()",
                    (user_id, name, token))


def user_secrets(user_id):
    f = _fernet()
    rows = _conn().execute("select name, value from user_secrets where user_id = %s", (user_id,)).fetchall()
    return {name: f.decrypt(bytes(value)).decode() for name, value in rows}


def build_env(user_id):
    """The environment a job for this user runs in."""
    if user_id == "owner":
        # the owner's own jobs keep the server's settings, minus the database and key secrets
        return {k: v for k, v in os.environ.items() if k not in WITHHELD}
    env = {k: os.environ[k] for k in BASE_KEYS if k in os.environ}
    env.update(user_secrets(user_id))
    return env


if __name__ == "__main__":
    import getpass
    if len(sys.argv) != 4 or sys.argv[1] != "set":
        sys.exit("Use: python deploy/usersecrets.py set <user-id> <NAME>")
    value = getpass.getpass(f"Value for {sys.argv[3]}: ")
    set_secret(sys.argv[2], sys.argv[3], value)
    print(f"Saved {sys.argv[3]} for {sys.argv[2]}.")
