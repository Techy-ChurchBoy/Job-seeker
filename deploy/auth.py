"""
Sign-in. Google sign-in (OpenID Connect, basic profile and email only) and a signed session cookie.
Nothing about the user's Gmail or Drive is requested here: that needs separate approval from Google later.

Env: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, PUBLIC_URL (https://your-site), SESSION_SECRET, OWNER_EMAIL.
"""
import base64, hashlib, hmac, json, os, secrets, time
import urllib.parse, urllib.request
import psycopg

SESSION_DAYS = 14
COOKIE = "jb_session"
STORE_SCHEMA = """create table if not exists user_store (
  user_id text primary key, folder_id text, settings_file_id text)"""
DOC_SCHEMA = """create table if not exists user_documents (
  user_id text not null, kind text not null, drive_file_id text not null, label text,
  created_at timestamptz not null default now(), primary key (user_id, kind))"""
SCHEMA = """create table if not exists users (
  id text primary key, google_sub text unique not null, email text not null,
  created_at timestamptz not null default now(), paused boolean not null default false,
  consented_at timestamptz, deleted_at timestamptz)"""


def conn():
    c = psycopg.connect(os.getenv("DATABASE_URL", "").strip(), autocommit=True)
    c.execute(SCHEMA)
    c.execute(DOC_SCHEMA)
    c.execute(STORE_SCHEMA)
    return c


def get_store_ids(user_id):
    row = conn().execute("select folder_id, settings_file_id from user_store where user_id = %s", (user_id,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def get_master_file(user_id):
    conn().execute("alter table user_store add column if not exists master_file_id text")
    row = conn().execute("select master_file_id from user_store where user_id = %s", (user_id,)).fetchone()
    return row[0] if row else None


def set_master_file(user_id, file_id):
    conn().execute("alter table user_store add column if not exists master_file_id text")
    conn().execute("insert into user_store (user_id, master_file_id) values (%s, %s) on conflict (user_id) "
                   "do update set master_file_id = excluded.master_file_id", (user_id, file_id))


def set_store_ids(user_id, folder_id, settings_file_id):
    conn().execute("insert into user_store (user_id, folder_id, settings_file_id) values (%s, %s, %s) "
                   "on conflict (user_id) do update set folder_id = excluded.folder_id, "
                   "settings_file_id = excluded.settings_file_id", (user_id, folder_id, settings_file_id))


def _secret():
    key = os.getenv("SESSION_SECRET", "").strip()
    if len(key) < 32:
        raise RuntimeError("SESSION_SECRET must be set to a long random value on the server.")
    return key.encode()


def make_session(user_id):
    expires = int(time.time()) + SESSION_DAYS * 86400
    body = base64.urlsafe_b64encode(json.dumps({"u": user_id, "e": expires}).encode()).decode()
    sig = hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def read_session(token):
    """Returns the user ID if the cookie is genuine and not expired, otherwise None."""
    try:
        body, sig = token.split(".", 1)
        if not hmac.compare_digest(hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest(), sig):
            return None
        data = json.loads(base64.urlsafe_b64decode(body.encode()))
        return data["u"] if data["e"] > time.time() else None
    except (ValueError, KeyError, RuntimeError):
        return None


DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"


def login_url(redirect_uri, drive=False):
    """Sign-in. With drive=True it also asks for access to the individual files the user picks (drive.file)."""
    state = secrets.token_urlsafe(24)
    scope = "openid email" + (" " + DRIVE_SCOPE if drive else "")
    query = urllib.parse.urlencode({
        "client_id": os.getenv("GOOGLE_CLIENT_ID", ""), "redirect_uri": redirect_uri,
        "response_type": "code", "scope": scope, "state": state,
        "prompt": "consent" if drive else "select_account",
        "access_type": "offline" if drive else "online", "include_granted_scopes": "true"})
    return "https://accounts.google.com/o/oauth2/v2/auth?" + query, state


def finish_login(code, redirect_uri):
    """Exchanges the code for an ID token, checks it was issued to this app, and returns (google_sub, email)."""
    data = urllib.parse.urlencode({
        "code": code, "client_id": os.getenv("GOOGLE_CLIENT_ID", ""),
        "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", ""), "redirect_uri": redirect_uri,
        "grant_type": "authorization_code"}).encode()
    with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=data), timeout=20) as r:
        tokens = json.load(r)
    with urllib.request.urlopen("https://oauth2.googleapis.com/tokeninfo?id_token=" + tokens["id_token"], timeout=20) as r:
        info = json.load(r)
    if info.get("aud") != os.getenv("GOOGLE_CLIENT_ID", "") or info.get("iss") not in (
            "accounts.google.com", "https://accounts.google.com"):
        raise ValueError("The sign-in was not issued for this app.")
    if info.get("email_verified") not in (True, "true"):
        raise ValueError("That Google email address is not verified.")
    return info["sub"], info["email"].lower(), tokens.get("refresh_token")


def drive_access_token(refresh_token):
    """A short-lived access token for the user's Drive, from the refresh token kept for them."""
    data = urllib.parse.urlencode({
        "client_id": os.getenv("GOOGLE_CLIENT_ID", ""), "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", ""),
        "refresh_token": refresh_token, "grant_type": "refresh_token"}).encode()
    with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=data), timeout=20) as r:
        return json.load(r)["access_token"]


def get_documents(user_id):
    return conn().execute("select kind, drive_file_id, label from user_documents where user_id = %s "
                          "order by kind", (user_id,)).fetchall()


def set_document(user_id, kind, file_id, label):
    conn().execute("insert into user_documents (user_id, kind, drive_file_id, label) values (%s, %s, %s, %s) "
                   "on conflict (user_id, kind) do update set drive_file_id = excluded.drive_file_id, "
                   "label = excluded.label", (user_id, kind, file_id, label))


def remove_document(user_id, kind):
    conn().execute("delete from user_documents where user_id = %s and kind = %s", (user_id, kind))


def user_for_login(google_sub, email):
    """Creates the account on first sign-in. The owner's address always maps to the owner account."""
    owner = os.getenv("OWNER_EMAIL", "").strip().lower()
    user_id = "owner" if owner and email == owner else secrets.token_hex(8)
    c = conn()
    row = c.execute("select id, deleted_at from users where google_sub = %s", (google_sub,)).fetchone()
    if row:
        if row[1] is not None:
            raise ValueError("This account was deleted.")
        return row[0]
    c.execute("insert into users (id, google_sub, email) values (%s, %s, %s)", (user_id, google_sub, email))
    return user_id


def record_consent(user_id):
    conn().execute("update users set consented_at = now() where id = %s and consented_at is null", (user_id,))


def delete_account(user_id):
    """Removes the account, its settings, its saved files and its queued jobs. The owner's account cannot be deleted here."""
    if user_id == "owner":
        raise ValueError("The owner account cannot be deleted from the website.")
    c = conn()
    prefix = f"users/{user_id}/"
    c.execute("delete from bot_files where path like %s", (prefix + "%",))
    c.execute("delete from user_secrets where user_id = %s", (user_id,))
    c.execute("delete from user_documents where user_id = %s", (user_id,))
    c.execute("delete from user_store where user_id = %s", (user_id,))
    c.execute("delete from jobs where user_id = %s", (user_id,))
    c.execute("delete from users where id = %s", (user_id,))
