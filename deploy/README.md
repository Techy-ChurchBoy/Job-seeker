# Job search service: setup

This is the current version. It runs on Render (dashboard, background worker and scheduling), with Neon Postgres for state.

## What runs where
- **Dashboard (web service):** `deploy/server.py`. Serves the dashboard and its actions. Users sign in with Google.
- **Worker (background service):** `deploy/worker.py`. Runs queued jobs, one user's folder at a time. A scheduler inside it queues each active user's job search every 6 hours.
- **Database (Neon):** holds each user's state, the job queue, and the encrypted Drive access keys.
- **User settings and documents:** kept in each user's own Google Drive (an encrypted settings file, and the documents they pick).

## Settings on Render
- `DATABASE_URL`, from the Neon connection string (with `sslmode=require`).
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
The GitHub Actions and Netlify/Vercel version is kept under the tag `legacy-github-version`.
