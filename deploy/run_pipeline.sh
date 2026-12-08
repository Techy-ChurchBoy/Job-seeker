#!/usr/bin/env bash
# Runs the same steps as the GitHub workflow, in the same order. Each step is optional: a failing step is
# logged and the next one still runs. The pause switch still stops every sending step.
# On Render, state lives in the database: pull at the start, push at the end.
set -u
cd "${WORKDIR:-/app}"
step() { echo "== $1"; shift; "$@" || echo "!! step failed: $*"; }

# when the worker runs this, it copies the user's files in and out itself
if [ -n "${DATABASE_URL:-}" ] && [ -z "${WORKER_SYNCS:-}" ]; then step "restore state" python deploy/store.py pull; fi

step "job search"        python -u jobbot.py
step "letters"           python -u prepare.py
step "direct apply"      python -u direct_apply.py
step "form filler"       python -u generic_apply.py
step "send"              python -u send_applications.py
step "replies"           python -u replies.py
step "daily plan"        python -u productivity.py
step "OpenTrain scout"   python -u opentrain_scout.py
step "dashboard"         python -u dashboard.py

if [ -n "${DATABASE_URL:-}" ] && [ -z "${WORKER_SYNCS:-}" ]; then step "save state" python deploy/store.py push; fi
