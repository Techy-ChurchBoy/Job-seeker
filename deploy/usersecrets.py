"""
Per-user settings (Gmail, AI key, name, phone). They are saved as one encrypted file in the user's own Google Drive,
in the JobBot folder. The server keeps only the Drive access key (refresh token), encrypted, to reach that file.
The owner's jobs keep using the server's own environment settings.

Encryption key: MASTER_KEY (a Fernet key on the server). Create one with:
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""
import json, os
import psycopg
from cryptography.fernet import Fernet
import auth
import drive_store

SETTABLE = {"GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "GEMINI_API_KEY", "CANDIDATE_NAME", "CANDIDATE_PHONE",
            "TELEGRAM_CHAT_ID", "TELEGRAM_BOT_TOKEN", "GEMINI_KEY_SCORING", "GEMINI_KEY_LETTERS",
            "GEMINI_KEY_DEADLINES", "GEMINI_KEY_WEB_SEARCH", "GEMINI_KEY_BOARD_FINDER", "GEMINI_KEY_SUGGESTIONS",
            "JOOBLE_KEY", "THE_MUSE_KEY", "OPENTRAIN_API_KEY"}
SETTINGS_FILE = "jobbot-settings.enc"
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


def _db():
    c = psycopg.connect(os.getenv("DATABASE_URL", "").strip(), autocommit=True)
    c.execute(SCHEMA)
    return c


def _refresh_token(user_id):
    """The Drive access key for this user, decrypted. None if they have not connected Google Drive."""
    row = _db().execute("select value from user_secrets where user_id = %s and name = 'GOOGLE_REFRESH_TOKEN'",
                        (user_id,)).fetchone()
    return _fernet().decrypt(bytes(row[0])).decode() if row else None


def set_refresh_token(user_id, token):
    value = _fernet().encrypt(token.encode())
    _db().execute("insert into user_secrets (user_id, name, value, updated_at) values (%s, 'GOOGLE_REFRESH_TOKEN', %s, now()) "
                  "on conflict (user_id, name) do update set value = excluded.value, updated_at = now()",
                  (user_id, value))


def has_drive(user_id):
    return _refresh_token(user_id) is not None


def user_secrets(user_id):
    """The user's settings, read from their Drive. Empty if none saved yet."""
    if user_id == "owner":
        return {}
    refresh = _refresh_token(user_id)
    if not refresh:
        return {}
    _, file_id = auth.get_store_ids(user_id)
    if not file_id:
        return {}
    token = auth.drive_access_token(refresh)
    data = drive_store.read_file(token, file_id)
    return json.loads(_fernet().decrypt(data).decode())


def set_secret(user_id, name, value):
    if name not in SETTABLE:
        raise ValueError(f"{name} is not a setting users can store.")
    if not value:
        raise ValueError("The value is empty.")
    refresh = _refresh_token(user_id)
    if not refresh:
        raise ValueError("Connect Google Drive first, so your settings can be saved there.")
    token = auth.drive_access_token(refresh)
    folder_id, file_id = auth.get_store_ids(user_id)
    current = user_secrets(user_id) if file_id else {}
    current[name] = value
    folder_id = drive_store.ensure_folder(token, folder_id)
    file_id = drive_store.save_file(token, folder_id, file_id, SETTINGS_FILE,
                                    _fernet().encrypt(json.dumps(current).encode()))
    auth.set_store_ids(user_id, folder_id, file_id)


def saved_names(user_id):
    return sorted(user_secrets(user_id).keys())


def build_env(user_id):
    """The environment a job for this user runs in."""
    if user_id == "owner":
        return {k: v for k, v in os.environ.items() if k not in WITHHELD}
    env = {k: os.environ[k] for k in BASE_KEYS if k in os.environ}
    env.update(user_secrets(user_id))
    return env
