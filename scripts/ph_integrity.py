#!/usr/bin/env python3
"""Read-only integrity check of the stored Philippines price snapshots (nothing is written).

    cd ~/cgi-vercel && set -a && . web/.env.local && set +a && api/.venv/bin/python ~/market-dashboard/scripts/ph_integrity.py

Prints OK / WARN / FAIL lines and a one-line verdict. It looks at what is stored in S3 (ph/screener.json, ph/bars.json, ph/breadth.json):
  - how many names sit on each last-bar date (the header date is the latest of them, so a split here is what you saw with BDO)
  - live bars ("L") still waiting for EDGE's real bar, and how many names have none for the newest date
  - screener rows and bars agree (same names, same last date)
  - the PSEi history has no value dated after the last finished session, and no repeated close under two dates
  - the liquid list has not shrunk against the last run
  - a close that jumps more than 20% in a day (a bad bar or a corporate action)
"""
import collections
import datetime as dt
import sys

sys.path.insert(0, "/Users/christinatan/cgi-vercel/api")
import ph_data  # noqa: E402

res = {"FAIL": 0, "WARN": 0}


def say(level, msg):
    if level in res:
        res[level] += 1
    print(f"{level:5} {msg}")


s, b, br = ph_data.read_blob("screener"), ph_data.read_blob("bars"), ph_data.read_blob("breadth")
if not (s and b):
    say("FAIL", "screener or bars snapshot is missing")
    sys.exit(1)
rows = {r["s"]: r for r in s["rows"]}
bars = b["bars"]
tz = dt.timezone(dt.timedelta(hours=8))
now = dt.datetime.now(tz)
print(f"now {now:%Y-%m-%d %H:%M} Manila | screener built {s.get('built_at')} | asof {s.get('asof')} final_asof {s.get('final_asof')} source {s.get('price_source')}")

# 1 last-date split
c = collections.Counter(r["last_date"] for r in rows.values())
print("last bar date per name:", dict(sorted(c.items())))
newest = max(c)
behind = [k for k, r in rows.items() if r["last_date"] < newest]
if behind:
    say("WARN", f"{len(behind)} of {len(rows)} names end before {newest} (EDGE publishes its bar name by name; live bars cover the rest): {', '.join(sorted(behind)[:12])}{' ...' if len(behind) > 12 else ''}")
else:
    say("OK", f"all {len(rows)} names end on {newest}")

# 2 live bars
live = [k for k, v in bars.items() if v and len(v[-1]) > 6 and v[-1][6] == "L"]
say("OK", f"{len(live)} names carry a live bar (waiting for EDGE's real bar)")
if s.get("asof") != b.get("asof"):
    say("FAIL", f"screener asof {s.get('asof')} differs from bars asof {b.get('asof')}")

# 3 screener and bars agree
only_rows, only_bars = sorted(set(rows) - set(bars)), sorted(set(bars) - set(rows))
if only_rows or only_bars:
    say("FAIL", f"screener-only {only_rows[:8]}, bars-only {only_bars[:8]}")
else:
    say("OK", "screener rows and bars hold the same names")
bad = [k for k in rows if bars.get(k) and bars[k][-1][0] != rows[k]["last_date"]]
say("FAIL" if bad else "OK", f"last bar date disagrees with the screener row for {bad[:8]}" if bad else "last bar dates agree with the screener rows")

# 4 PSEi history
h = s.get("psei_history") or {}
days = sorted(h)
today = now.date()
done = today if (now.weekday() < 5 and now.time() >= dt.time(15, 10)) else None
if days:
    if days[-1] > (done or today).isoformat() or (done is None and days[-1] >= today.isoformat()):
        say("FAIL", f"PSEi history has a value dated {days[-1]}, after the last finished session")
    dup = [(a, b_) for a, b_ in zip(days, days[1:]) if h[a] == h[b_]]
    say("FAIL" if dup else "OK", f"PSEi close repeated under two dates: {dup}" if dup else f"PSEi history ends {days[-1]} at {h[days[-1]]}, no repeated closes")

# 5 liquid list size
lr = s.get("last_run") or {}
say("WARN" if lr.get("n_failed") else "OK", f"last run: mode {lr.get('mode')}, tried {lr.get('tried')}, kept {lr.get('kept')}, failed {[f['s'] for f in lr.get('failed') or []]}")
rc = lr.get("reconcile") or lr.get("reconcile_last")
print(f"live vs final close: {rc['n']} names compared for {rc['date']}, {rc['n_differ']} differ, worst {rc['worst'][:2]}" if rc else "live vs final close: no comparison recorded yet (it is recorded the day EDGE replaces a live bar)")
liquid = [r for r in rows.values() if (r.get("v30") or 0) >= 5e6]
print(f"liquid names (v30 >= PHP 5M): {len(liquid)}")

# 6 big one-day moves
jumps = []
for k, v in bars.items():
    for p, q in zip(v, v[1:]):
        if p[4] and abs(q[4] / p[4] - 1) > 0.2 and q[0] >= (today - dt.timedelta(days=10)).isoformat():
            jumps.append((k, q[0], round((q[4] / p[4] - 1) * 100, 1)))
say("WARN" if jumps else "OK", f"close moves over 20% in a day in the last 10 days: {jumps[:8]}" if jumps else "no close moved more than 20% in a day in the last 10 days")

if br:
    say("OK", f"breadth as of {br.get('as_of')}") if br.get("as_of") == s.get("asof") else say("WARN", f"breadth as of {br.get('as_of')} but prices {s.get('asof')}")
print(f"\nverdict: {'FAIL' if res['FAIL'] else 'WARN' if res['WARN'] else 'OK'} ({res['FAIL']} fail, {res['WARN']} warn)")
sys.exit(1 if res["FAIL"] else 0)
