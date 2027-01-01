# Job search service: setup

This is the current version. The website is hosted on Vercel. The bot runs on Render: the dashboard server, the background worker (which also runs the scheduled searches), and Supabase Postgres for state. There are no GitHub workflows and no external cron.

## How the pieces connect
- **Vercel** serves the dashboard pages (`dashboard-new/`). Every `/api/` and `/auth/` request is forwarded to Render by `api/proxy.js`, and cookies pass through unchanged.
- **Render** runs the dashboard server (web service) and the worker (background service). The worker queues each active user's job search every 6 hours.
- **Google sign-in** redirects to the Vercel address, so the redirect address must be `https://<your-vercel-domain>/auth/callback`.

## What runs where
- **Dashboard (web service):** `deploy/server.py`. Serves the dashboard and its actions. Users sign in with Google.
- **Worker (background service):** `deploy/worker.py`. Runs queued jobs, one user's folder at a time. A scheduler inside it queues each active user's job search every 6 hours.
- **Database (Supabase):** holds each user's state, the job queue, and the encrypted Drive access keys.
- **User settings and documents:** kept in each user's own Google Drive (an encrypted settings file, and the documents they pick).

## Settings on Render
- `RENDER_URL` is set on Vercel, not Render: it's the Render web service address.
- `PUBLIC_URL` on Render is the Vercel address, for example `https://roi.vercel.app`.
- `DATABASE_URL`, from the Supabase connection string (with `sslmode=require`; use the session pooler on port 5432).
- `MASTER_KEY`: a Fernet key. Keep a copy somewhere safe. Without it, saved settings cannot be read.
- `SESSION_SECRET`: a long random value (the blueprint generates it).
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `PUBLIC_URL` (your https address), `OWNER_EMAIL` (your Google account).
- `GOOGLE_API_KEY` and `GOOGLE_APP_ID`, for the Drive file picker.
- `APPLY_PASSWORD`: optional fallback for the owner's dashboard.
- Gemini and other keys for the owner's jobs (`GEMINI_API_KEY` and the optional `GEMINI_KEY_*`), plus `INTERVIEW_API_URL`, `INTERVIEW_API_KEY` and `INTERVIEW_MODEL` for the voice interview.

Google redirect address to register: `https://<your-domain>/auth/callback`.

## Your own files
Personal files (CV, certificates, profile, the application history) are not in the repo. They are kept in the database. To load them from your own computer:
1. Restore the files from the `legacy-github-version` tag (`git checkout legacy-github-version -- profile.txt cv documents`).
2. Run `DATABASE_URL=<connection string> python deploy/store.py seed`.
3. Delete the restored files from the working copy.

## Backups
`python deploy/store.py backup` writes every saved file to a local `backups/` folder. Do this regularly.

## Older version
The GitHub Actions version is kept under the tag `legacy-github-version`. It is no longer used.
