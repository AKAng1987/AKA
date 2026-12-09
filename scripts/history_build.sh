#!/bin/bash
# Themes-in-play and countries-in-force month-end history (Backtest and Countries tabs), run by launchd (com.arvin.history-build), zero tokens.
# Replays the theme and country detectors at every month end from 2020 plus the latest bar, reading prices from DynamoDB (read-only),
# and stores the two results in S3 (Cache/history/), where /api/history serves them. Daily at 11:30 (Manila): after the 03:00 UTC
# Yahoo run, so the newest bar is yesterday's US close. Takes a few minutes. themes_history_report.py --upload refuses a worse result.
set -u
PY=/Users/christinatan/cgi-vercel/api/.venv/bin/python
cd /Users/christinatan/cgi-vercel || exit 1
for i in $(seq 1 40); do /usr/bin/host -W 3 dynamodb.ap-southeast-1.amazonaws.com >/dev/null 2>&1 && break; sleep 15; done
echo "=== $(date '+%Y-%m-%d %H:%M:%S') history_build"
if $PY -u scripts/themes_history_report.py --upload; then
  echo "history_build: OK"
else
  echo "history_build: FAILED"
  /usr/bin/osascript -e 'display notification "Themes and countries history did not update (see ~/.cgi/history_build.log)" with title "CGI history"' >/dev/null 2>&1
  exit 1
fi
