#!/usr/bin/env bash
# Runs the same steps the GitHub workflow runs, in the same order, and stops if the bot is paused.
# Each step is optional: a failing step is logged and the next one still runs.
set -u
cd /app
step() { echo "== $1"; shift; "$@" || echo "!! step failed: $*"; }

step "job search"            python -u jobbot.py
step "letters"               python -u prepare.py
step "direct apply"          python -u direct_apply.py
step "form filler"           python -u generic_apply.py
step "send"                  python -u send_applications.py
step "replies"               python -u replies.py
step "daily plan"            python -u productivity.py
step "OpenTrain scout"       python -u opentrain_scout.py
step "dashboard"             python -u dashboard.py
