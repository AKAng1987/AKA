#!/bin/bash
# Daily 08:30 Manila (launchd com.arvin.fred-revisions), after the 08:05 FRED Lambda: bring the stored driver series in line
# with FRED's revised figures. Old values are saved to ~/.cgi/fred_revisions first. Alerts on this Mac if anything was stopped.
# FRED_REVISIONS_DRY=1 runs it without writing to AWS.
cd "$(dirname "$0")" || exit 1
PY="$HOME/cgi-vercel/api/.venv/bin/python"
MODE="--apply"; [ -n "$FRED_REVISIONS_DRY" ] && MODE=""
# the Mac may have just woken up: wait for the network, up to about 10 minutes
for i in $(seq 1 40); do /usr/bin/host -W 3 fred.stlouisfed.org >/dev/null 2>&1 && break; sleep 15; done
echo "== $(date '+%Y-%m-%d %H:%M') fred_revisions $MODE"
OUT=$("$PY" -W ignore fred_revisions.py $MODE 2>&1); CODE=$?
echo "$OUT"
if [ $CODE -ne 0 ]; then
  NAMES=$(echo "$OUT" | awk '/STOPPED:/ {printf "%s%s", s, $1; s=", "}')
  /usr/bin/osascript -e "display notification \"Not corrected: ${NAMES:-the job failed}. See ~/.cgi/fred_revisions.log\" with title \"CGI FRED revisions\"" >/dev/null 2>&1
fi
exit $CODE
