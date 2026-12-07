-- Multi-user schema (PostgreSQL, e.g. Supabase). Not used by the current bot yet.
-- Principles:
--   * Every personal row belongs to exactly one user (user_id) and is protected by row-level security.
--   * CVs and certificates are NOT stored here. Only the Google Drive file ID is kept.
--   * The user's optional Gemini key is stored encrypted (app-level encryption, key held outside the database).
--   * Shared job data (postings) holds no personal information.

create extension if not exists pgcrypto;

-- Accounts ------------------------------------------------------------------
create table users (
  id            uuid primary key default gen_random_uuid(),
  google_sub    text unique not null,          -- Google account ID from sign-in
  email         text not null,
  created_at    timestamptz not null default now(),
  paused        boolean not null default false,
  daily_ai_cap  integer not null default 50,   -- calls per day on the owner's key
  deleted_at    timestamptz                    -- set when the user asks for deletion
);

create table consents (
  user_id       uuid not null references users(id) on delete cascade,
  policy_version text not null,
  accepted_at   timestamptz not null default now(),
  primary key (user_id, policy_version)
);

-- Profile ----------------------------------------------------------------------
create table profiles (
  user_id       uuid primary key references users(id) on delete cascade,
  full_name     text,
  phone         text,
  location      text,
  degree        text,
  degree_class  text,
  date_of_birth date,                          -- needed for age-limit checks; kept private
  skip_list     text[] not null default '{}',
  updated_at    timestamptz not null default now()
);

-- Documents: Drive references only -----------------------------------------------
create table user_documents (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references users(id) on delete cascade,
  kind          text not null,                 -- cv, nin, wassce, nysc, leaving, oau_result, transcript, other
  label         text,
  drive_file_id text not null,                 -- the file stays in the user's Drive
  created_at    timestamptz not null default now()
);

-- Optional own Gemini key (encrypted) --------------------------------------------
create table user_keys (
  user_id       uuid primary key references users(id) on delete cascade,
  gemini_key_encrypted bytea not null,         -- encrypted by the app; never stored in plain text
  created_at    timestamptz not null default now()
);

-- Shared job data (no personal information) --------------------------------------
create table postings (
  id            uuid primary key default gen_random_uuid(),
  url_key       text unique not null,          -- normalised link
  title         text,
  company       text,
  source        text,
  description   text,
  contact_emails text[] not null default '{}',
  fetched_at    timestamptz not null default now()
);

-- A user's view of a posting: score, status, and what was done -------------------
create table user_postings (
  user_id       uuid not null references users(id) on delete cascade,
  posting_id    uuid not null references postings(id) on delete cascade,
  score         integer,
  reason        text,
  blockers      text,
  skill_gaps    text[] not null default '{}',
  status        text not null default 'found'
                check (status in ('found','scored','drafted','approved','sent','held','rejected','handled')),
  updated_at    timestamptz not null default now(),
  primary key (user_id, posting_id)
);

create table drafts (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references users(id) on delete cascade,
  posting_id    uuid not null references postings(id) on delete cascade,
  letter        text not null,
  drive_file_id text,                          -- the letter saved in the user's Drive
  created_at    timestamptz not null default now(),
  approved_at   timestamptz
);

-- Every send: one row per message, linked by Message-ID for reply matching ------
create table sends (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references users(id) on delete cascade,
  posting_id    uuid not null references postings(id) on delete cascade,
  to_email      text not null,
  subject       text not null,
  message_id    text unique not null,
  attachments   jsonb not null default '[]',   -- Drive file IDs used, not file contents
  sent_at       timestamptz not null default now(),
  unique (user_id, posting_id, to_email)       -- never send twice to the same address for the same posting
);

create table replies (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references users(id) on delete cascade,
  send_id       uuid references sends(id) on delete set null,
  message_id    text unique not null,
  received_at   timestamptz,
  from_email    text,
  subject       text,
  kind          text not null check (kind in ('reply','alert')),
  match_basis   text                           -- threading, address, domain, subject or body
);

-- AI usage for the daily cap (owner's key) -----------------------------------------
create table ai_usage (
  user_id       uuid not null references users(id) on delete cascade,
  day           date not null,
  calls         integer not null default 0,
  primary key (user_id, day)
);

-- Row-level security: a user sees only their own rows ------------------------------
alter table users enable row level security;
alter table consents enable row level security;
alter table profiles enable row level security;
alter table user_documents enable row level security;
alter table user_keys enable row level security;
alter table user_postings enable row level security;
alter table drafts enable row level security;
alter table sends enable row level security;
alter table replies enable row level security;
alter table ai_usage enable row level security;

create policy own_user on users for all using (id = auth.uid());
create policy own_consents on consents for all using (user_id = auth.uid());
create policy own_profile on profiles for all using (user_id = auth.uid());
create policy own_documents on user_documents for all using (user_id = auth.uid());
create policy own_keys on user_keys for all using (user_id = auth.uid());
create policy own_user_postings on user_postings for all using (user_id = auth.uid());
create policy own_drafts on drafts for all using (user_id = auth.uid());
create policy own_sends on sends for all using (user_id = auth.uid());
create policy own_replies on replies for all using (user_id = auth.uid());
create policy own_ai_usage on ai_usage for all using (user_id = auth.uid());
-- postings is shared job data with no personal fields, so it has no row-level policy.

-- Deletion: deleting a user removes all their rows through the cascades above.
-- The Drive files themselves are not on our side, so the user removes those, or we revoke access.
