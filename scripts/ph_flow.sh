#!/bin/bash
# Philippines foreign flow only, run by launchd (com.arvin.ph-flow), zero tokens. Prices and filings are in ph_daily.sh.
# Slots (Manila): weekdays 16:15 (PSE posts the day's report about 15:45-15:50) and 20:30 as a retry (PSE's CDN holds a "not found" for 4 hours); Monday to Saturday 08:30 as a last catch.
# Each run fills the last 8 weekdays not held yet, so a missed or early slot is picked up by the next one.
set -u
cd /Users/christinatan/cgi-vercel || exit 1
for i in $(seq 1 40); do /usr/bin/host -W 3 documents.pse.com.ph >/dev/null 2>&1 && break; sleep 15; done
echo "=== $(date '+%Y-%m-%d %H:%M:%S') ph_flow"
if /usr/bin/perl -e 'alarm 900; exec @ARGV' /Users/christinatan/cgi-vercel/api/.venv/bin/python -u /Users/christinatan/market-dashboard/scripts/ph_flow_build.py --days 8 --upload; then
  echo "ph_flow done"
else
  echo "ph_flow FAILED"
  /usr/bin/osascript -e 'display notification "Foreign flow did not update. See ~/.cgi/ph_flow.log" with title "CGI Philippines"'
fi
# Per-stock history: adds any day whose daily report it has not read yet.
/usr/bin/perl -e 'alarm 900; exec @ARGV' /Users/christinatan/cgi-vercel/api/.venv/bin/python -u /Users/christinatan/market-dashboard/scripts/ph_flow_stocks.py --upload || {
  echo "ph_flow_stocks FAILED"
  /usr/bin/osascript -e 'display notification "Per-stock foreign flow did not update. See ~/.cgi/ph_flow.log" with title "CGI Philippines"'
}
# Forced index flow: what the index funds hold in each announced MSCI name against normal volume. Runs before the log, which copies its numbers.
PH_API_DIR=/Users/christinatan/cgi-vercel-sector-corr/api /usr/bin/perl -e 'alarm 600; exec @ARGV' /Users/christinatan/cgi-vercel/api/.venv/bin/python -u /Users/christinatan/market-dashboard/scripts/ph_forced_flow.py --upload || {
  echo "ph_forced_flow FAILED"
  /usr/bin/osascript -e 'display notification "Forced index flow did not update. See ~/.cgi/ph_flow.log" with title "CGI Philippines"'
}
# Rebalance-close market log (handoff 23): every announced name of each PH index-review session, from the reports above. Local file only.
# Reads ph_index from the main-branch checkout (fast-forwarded after each push). A failure here never touches the flow data.
PH_API_DIR=/Users/christinatan/cgi-vercel-sector-corr/api /usr/bin/perl -e 'alarm 300; exec @ARGV' /Users/christinatan/cgi-vercel/api/.venv/bin/python -u /Users/christinatan/market-dashboard/scripts/ph_rebalance_log.py || echo "ph_rebalance_log FAILED"
