-- Cloudflare D1 (SQLite) version of multiuser/schema.sql.
-- D1 has no row-level security, so every query must filter by user_id in the application code.
-- CVs and certificates are never stored here, only Google Drive file IDs.

CREATE TABLE users (
  id            TEXT PRIMARY KEY,              -- random ID
  google_sub    TEXT UNIQUE NOT NULL,          -- Google account ID from sign-in
  email         TEXT NOT NULL,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  paused        INTEGER NOT NULL DEFAULT 0,
  daily_ai_cap  INTEGER NOT NULL DEFAULT 50,   -- calls per day on the owner's key
  deleted_at    TEXT
);

CREATE TABLE consents (
  user_id        TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  policy_version TEXT NOT NULL,
  accepted_at    TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (user_id, policy_version)
);

CREATE TABLE profiles (
  user_id       TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  full_name     TEXT,
  phone         TEXT,
  location      TEXT,
  degree        TEXT,
  degree_class  TEXT,
  date_of_birth TEXT,                          -- needed for age-limit checks; kept private
  skip_list     TEXT NOT NULL DEFAULT '[]',    -- JSON array
  updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE user_documents (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind          TEXT NOT NULL,                 -- cv, nin, wassce, nysc, leaving, oau_result, transcript, other
  label         TEXT,
  drive_file_id TEXT NOT NULL,                 -- the file stays in the user's Drive
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE user_keys (
  user_id              TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  gemini_key_encrypted BLOB NOT NULL,          -- encrypted by the app; key held as a Worker secret
  created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Shared job data, no personal information
CREATE TABLE postings (
  id             TEXT PRIMARY KEY,
  url_key        TEXT UNIQUE NOT NULL,         -- normalised link
  title          TEXT,
  company        TEXT,
  source         TEXT,
  description    TEXT,
  contact_emails TEXT NOT NULL DEFAULT '[]',   -- JSON array
  fetched_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE user_postings (
  user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  posting_id  TEXT NOT NULL REFERENCES postings(id) ON DELETE CASCADE,
  score       INTEGER,
  reason      TEXT,
  blockers    TEXT,
  skill_gaps  TEXT NOT NULL DEFAULT '[]',
  status      TEXT NOT NULL DEFAULT 'found'
              CHECK (status IN ('found','scored','drafted','approved','sent','held','rejected','handled')),
  updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (user_id, posting_id)
);

CREATE TABLE drafts (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  posting_id    TEXT NOT NULL REFERENCES postings(id) ON DELETE CASCADE,
  letter        TEXT NOT NULL,
  drive_file_id TEXT,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  approved_at   TEXT
);

CREATE TABLE sends (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  posting_id  TEXT NOT NULL REFERENCES postings(id) ON DELETE CASCADE,
  to_email    TEXT NOT NULL,
  subject     TEXT NOT NULL,
  message_id  TEXT UNIQUE NOT NULL,            -- used to match replies by threading headers
  attachments TEXT NOT NULL DEFAULT '[]',      -- Drive file IDs used, not contents
  sent_at     TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (user_id, posting_id, to_email)       -- never send twice to the same address for the same posting
);

CREATE TABLE replies (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  send_id     TEXT REFERENCES sends(id) ON DELETE SET NULL,
  message_id  TEXT UNIQUE NOT NULL,
  received_at TEXT,
  from_email  TEXT,
  subject     TEXT,
  kind        TEXT NOT NULL CHECK (kind IN ('reply','alert')),
  match_basis TEXT                             -- threading, address, domain, subject or body
);

CREATE TABLE ai_usage (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  day     TEXT NOT NULL,                       -- YYYY-MM-DD
  calls   INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, day)
);

CREATE INDEX idx_user_postings_user ON user_postings(user_id);
CREATE INDEX idx_sends_user ON sends(user_id);
CREATE INDEX idx_replies_user ON replies(user_id);
