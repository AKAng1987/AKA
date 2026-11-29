"""Tests: futures bars on US holidays wait for the next session (cgi_refresh), the restate guard (tv_restate), the repair class."""
import datetime as dt
import os
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cgi_refresh as R  # noqa: E402
import cgi_repair as CR  # noqa: E402
import tv_restate as TR  # noqa: E402

ET = ZoneInfo("America/New_York")
fails = 0


def ok(cond, msg):
    global fails
    if not cond:
        fails += 1
        print("FAIL", msg)


def stamp(y, m, d):  # TradingView futures bar: session opens 18:00 ET the evening before
    return int(dt.datetime(y, m, d, 18, 0, tzinfo=ET).timestamp())


h26, h27 = R.us_holidays(2026), R.us_holidays(2027)
for d in ["2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
          "2026-09-07", "2026-11-26", "2026-12-25"]:
    ok(dt.date.fromisoformat(d) in h26, f"2026 holiday {d}")
ok(len(h26) == 10, f"2026 has 10 holidays, got {len(h26)}")
for d in ["2027-01-01", "2027-01-18", "2027-03-26", "2027-07-05", "2027-11-25", "2027-12-24"]:
    ok(dt.date.fromisoformat(d) in h27, f"2027 holiday {d}")
ok(R.next_trading_day(dt.date(2026, 11, 26)) == dt.date(2026, 11, 27), "day after Thanksgiving")
ok(R.next_trading_day(dt.date(2026, 12, 24)) == dt.date(2026, 12, 28), "Christmas Eve -> Monday 28 Dec")

# Thanksgiving replay: the routine ran 19:15 ET Thu 26 Nov. The bar stamped Wed 18:00 ET maps to 26 Nov.
bars = [[stamp(2026, 11, 24), 84.0], [stamp(2026, 11, 25), 85.14]]
rows = R.futures_rows(bars, dt.datetime(2026, 11, 26, 19, 15, tzinfo=ET))
ok([d for d, _ in rows] == ["2026-11-25"], f"holiday bar held back on Thanksgiving evening: {rows}")
rows = R.futures_rows(bars, dt.datetime(2026, 11, 27, 10, 0, tzinfo=ET))
ok("2026-11-26" not in [d for d, _ in rows], "still held Friday morning (Friday not final)")
rows = R.futures_rows([[stamp(2026, 11, 25), 83.08]], dt.datetime(2026, 11, 27, 19, 15, tzinfo=ET))
ok(rows == [["2026-11-26", 83.08]], f"stored once Friday is final: {rows}")
# an ordinary day is unchanged
rows = R.futures_rows([[stamp(2026, 12, 1), 80.0]], dt.datetime(2026, 12, 2, 19, 15, tzinfo=ET))
ok(rows == [["2026-12-02", 80.0]], f"ordinary day final after 17:30 ET: {rows}")
rows = R.futures_rows([[stamp(2026, 12, 1), 80.0]], dt.datetime(2026, 12, 2, 12, 0, tzinfo=ET))
ok(rows == [], "ordinary day not final at noon")

# restate guard
line = "referee referee_mismatch USOIL: 2026-11-26: we hold 85.14, NYMEX:CL1! has 83.08 (2.48% apart)"
p = TR.parse(line)
ok(p == {"sym": "USOIL", "date": "2026-11-26", "ours": 85.14, "tv": "NYMEX:CL1!", "theirs": 83.08}, f"parse {p}")
allowed = {"USOIL": ("tradingview", "1D", 1.0, 300.0, "NYMEX:CL1!"), "GDP": ("fred", "1Q", 0, 1, "X")}
row = {"source": {"S": "tradingview"}, "close": {"S": "85.14"}}
today = dt.date(2026, 11, 30)
ok(TR.check(p, allowed, row, today) is None, "allowed case")
ok("source" in (TR.check(p, allowed, {"source": {"S": "yahoo_finance"}, "close": {"S": "85.14"}}, today) or ""), "other source refused")
ok("changed" in (TR.check(p, allowed, {"source": {"S": "tradingview"}, "close": {"S": "84"}}, today) or ""), "moved value refused")
ok("days old" in (TR.check(p, allowed, row, dt.date(2026, 12, 20)) or ""), "old date refused")
ok("too large" in (TR.check(dict(p, theirs=60.0), allowed, row, today) or ""), "big gap refused")
ok("loaded from" in (TR.check(dict(p, tv="NYMEX:BZ1!"), allowed, row, today) or ""), "other TV symbol refused")
ok(TR.check(dict(p, sym="SPX"), allowed, row, today) is not None, "non-TV series refused")
ok(TR.check(p, allowed, None, today) is not None, "missing row refused")
ok(TR.parse("referee referee_behind USOIL: we hold 2026-11-25") is None, "other referee lines not parsed")

# repair class
ok(CR.classify(line) == ("fix", "tv_restate"), "futures mismatch -> fix")
ok(CR.classify("referee referee_mismatch SPX: 2026-11-26: we hold 1, TVC:SPX has 2 (1% apart)")[0] == "claude", "SPX -> claude")
ok(CR.classify("referee referee_behind USOIL: we hold 2026-11-25; NYMEX:CL1! already has 2026-11-27")[0] == "claude", "behind -> claude")

print("ALL OK" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
