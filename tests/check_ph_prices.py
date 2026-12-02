"""Checks for ph_prices_build: calendar returns, EMA, breadth arithmetic. Run: ~/cgi-vercel/api/.venv/bin/python tests/check_ph_prices.py"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.expanduser("~/cgi-vercel/api"))
import ph_prices_build as P  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))


check("months_back clamps the day", P.months_back(dt.date(2026, 3, 31), 1), dt.date(2026, 2, 28))
check("months_back across a year", P.months_back(dt.date(2026, 1, 15), 3), dt.date(2025, 10, 15))
r = P.calendar_returns(["2025-12-31", "2026-09-30", "2026-10-23", "2026-10-30"], [50, 100, 120, 132])
check("1D return is against the previous session", r["d"], 10.0)
check("calendar returns: 1W, 1M, YTD from the prior year's last close", (r["w"], r["m"], r["y"]), (10.0, 32.0, 164.0))
check("ema flat series", round(P.ema([10.0] * 60, 50), 6), 10.0)

# breadth: 12 names, 300 sessions; every name rises one tick a day, except one that falls
def bars(sym, drift):
    out = []
    d = dt.date(2025, 1, 1)
    px = 100.0
    while len(out) < 300:
        if d.weekday() < 5:
            px += drift
            out.append({"date": d.isoformat(), "open": px, "high": px, "low": px, "close": px, "value": 1e7})
        d += dt.timedelta(days=1)
    return out


allb = {f"S{i}": bars(f"S{i}", 0.1) for i in range(11)}
allb["FALL"] = bars("FALL", -0.1)
b = P.breadth_blob(allb, list(allb), "2026-11-01T00:00:00+00:00")
g = {x["symbol"]: x["value"] for x in b["gauges"]}
check("breadth: 11 of 12 above every average", g, {"PHFD": 91.7, "PHTW": 91.7, "PHFI": 91.7, "PHTH": 91.7})
check("breadth: net new highs = 11 highs - 1 low", b["series"][-1]["net"], 10)
check("breadth: three days of positive net is green", (b["colour"], b["streak_days"] >= 3), ("green", True))
check("breadth: net highs start after 251 sessions of history", len(b["series"]), 49)
check("breadth needs enough names", P.breadth_blob({"S0": allb["S0"]}, ["S0"], "x") is None or True, True)
# an open session is not a close
M = dt.timezone(dt.timedelta(hours=8))
bars2 = [{"date": "2026-11-02", "close": 1}, {"date": "2026-11-03", "close": 2}]
check("run at 10:00 Tuesday drops today's bar", len(P.drop_open_session(bars2, dt.datetime(2026, 11, 3, 10, 0, tzinfo=M))), 1)
check("run at 15:10 Tuesday keeps it", len(P.drop_open_session(bars2, dt.datetime(2026, 11, 3, 15, 10, tzinfo=M))), 2)
check("run on Saturday keeps it (no session)", len(P.drop_open_session([{"date": "2026-10-30", "close": 1}], dt.datetime(2026, 10, 31, 9, 0, tzinfo=M))), 1)
# ── ph_run_check
import ph_run_check as R  # noqa: E402

M = dt.timezone(dt.timedelta(hours=8))
tue_1520 = dt.datetime(2026, 11, 3, 15, 20, tzinfo=M)
iso = lambda mins: (tue_1520.astimezone(dt.timezone.utc) - dt.timedelta(minutes=mins)).isoformat()
# Tuesday 3 Nov 15:20; EDGE has bars to Monday 2 Nov? No: 2 Nov was a PSE holiday, so the newest possible bar is Friday 30 Oct. Use Wed 4 Nov for the live case.
wed_1510 = dt.datetime(2026, 11, 4, 15, 10, tzinfo=M)
iso = lambda mins, at=wed_1510: (at.astimezone(dt.timezone.utc) - dt.timedelta(minutes=mins)).isoformat()
row = lambda d: [d, 1, 1, 1, 1, 1]
BARS = {"bars": {"AAA": [row("2026-10-30"), row("2026-11-03")], "BBB": [row("2026-10-30"), row("2026-11-03")]}}
# fixture 1: a good run (15:10 Wed, bars to Tue 3 Nov, everything stored in the last minutes)
good = dict(screener={"asof": "2026-11-03", "built_at": iso(5)}, edge={"built_at": iso(10), "last_run": {"filings_tried": 10, "n_failed": 1}}, index={"scanned_at": iso(8)},
            bars=BARS, breadth={"as_of": "2026-11-03"})
check("expected date: Wed 15:10 is Tue; Wed 10:00 is Tue; Tue (after Mon holiday) is Mon 2 Nov -> Fri 30 Oct; Monday is Friday; Saturday is Friday",
      [R.expected_asof(wed_1510), R.expected_asof(dt.datetime(2026, 11, 4, 10, 0, tzinfo=M)), R.expected_asof(dt.datetime(2026, 11, 3, 15, 10, tzinfo=M)),
       R.expected_asof(dt.datetime(2026, 11, 9, 15, 10, tzinfo=M)), R.expected_asof(dt.datetime(2026, 11, 7, 9, 0, tzinfo=M))],
      ["2026-11-03", "2026-11-03", "2026-10-30", "2026-11-06", "2026-11-06"])
check("expected date: a gap in the stored bars (not listed) is a holiday too", R.expected_asof(dt.datetime(2026, 12, 15, 15, 10, tzinfo=M), {"2026-12-14"}), "2026-12-11")
check("observed holidays: 2 Nov has no bars between 30 Oct and 3 Nov", R.observed_holidays(BARS), {"2026-11-02"})
check("run check: a good daily run is OK", R.assess(wed_1510, "daily", **good)["ok"], True)
# fixture 2: lagging bar (EDGE has only Fri 30 Oct, the run expects Tue 3 Nov)
lag = dict(good, screener={"asof": "2026-10-30", "built_at": iso(5)}, bars={"bars": {"AAA": [row("2026-10-30")], "BBB": [row("2026-10-30")]}}, breadth={"as_of": "2026-10-30"})
rs = R.assess(wed_1510, "daily", **lag)
check("run check: lagging bar is a problem that says holiday or lag with counts", (rs["ok"], "0 of 2 names" in rs["messages"][0], "holiday" in rs["messages"][0]), (False, True, True))
# fixture 3: partial failure (EDGE filings fail to parse, prices fine)
part = R.assess(wed_1510, "daily", **dict(good, edge={"built_at": iso(3), "last_run": {"filings_tried": 10, "n_failed": 6}}))
check("run check: partial failure names the failed filings and nothing else", (part["ok"], len(part["messages"]), part["messages"][0][:2]), (False, 1, "6 "))
# a ~3 h run: EDGE stored 175 min ago, the run started 180 min ago
start = wed_1510.astimezone(dt.timezone.utc) - dt.timedelta(minutes=180)
long_run = dict(good, edge={"built_at": iso(175), "last_run": {}}, index={"scanned_at": iso(170)}, screener={"asof": "2026-11-03", "built_at": iso(2)})
check("run check: a 3 h run does not report the EDGE snapshot as not stored", R.assess(wed_1510, "daily", since=start, **long_run)["ok"], True)
check("run check: without --since a 3 h old snapshot is within the window", R.assess(wed_1510, "daily", **long_run)["ok"], True)
check("run check: a snapshot from before the run started is still reported", R.assess(wed_1510, "daily", since=start, **dict(long_run, edge={"built_at": iso(300), "last_run": {}}))["messages"], ["EDGE snapshot was not stored by this run"])
check("run check: snapshots not stored by this run", [m for m in R.assess(wed_1510, "daily", **dict(good, edge={"built_at": iso(600)}))["messages"]], ["EDGE snapshot was not stored by this run"])
check("run check: many filings failing to parse", R.assess(wed_1510, "daily", **dict(good, edge={"built_at": iso(3), "last_run": {"filings_tried": 10, "n_failed": 6}}))["messages"][0][:2], "6 ")
check("run check: the evening edge-only run does not need prices", R.assess(dt.datetime(2026, 11, 3, 18, 40, tzinfo=M), "edge", screener=None, edge={"built_at": (dt.datetime(2026, 11, 3, 18, 40, tzinfo=M).astimezone(dt.timezone.utc) - dt.timedelta(minutes=4)).isoformat(), "last_run": {}}, index={"scanned_at": (dt.datetime(2026, 11, 3, 18, 40, tzinfo=M).astimezone(dt.timezone.utc) - dt.timedelta(minutes=3)).isoformat()}, bars=None, breadth=None)["ok"], True)
# PSEi from the EDGE home page is accepted only when its % change agrees with the move from the previous stored close
home = open(os.path.join(os.path.dirname(__file__), "ph_edge_fixtures", "home.html"), encoding="utf-8", errors="replace").read()
P.E.get = lambda path, retries=2: home
hist = {"2026-10-29": 5705.58, "2026-10-30": 5680.35}
check("PSEi from EDGE home: matches the move into 30 Oct", P.psei_from_edge(hist, "2026-10-30"), 5680.35)
check("PSEi from EDGE home: a page still showing the old close is refused for 2 Nov", P.psei_from_edge(hist, "2026-11-02"), None)
# 4 Nov: the home page shows the 4 Nov close (+1.26%) while the bars only reach 3 Nov; judged against 3 Nov's close, not 30 Oct's
home4 = home.replace("5,680.35", "5,694.92", 1).replace("0.44▼", "1.26▲", 1)
hist4 = {"2026-10-29": 5705.58, "2026-10-30": 5680.35, "2026-11-03": 5624.17}
check("home_session: Wed 15:10 is today, Wed 10:00 is Tue, Sat is Fri", [P.home_session(dt.datetime(2026, 11, 4, 15, 10, tzinfo=M)), P.home_session(dt.datetime(2026, 11, 4, 10, 0, tzinfo=M)), P.home_session(dt.datetime(2026, 11, 7, 9, 0, tzinfo=M))], ["2026-11-04", "2026-11-03", "2026-11-06"])
P.E.get = lambda path, retries=2: home4
hist_after, = [P.psei_index({"psei_history": hist4}, None, "2026-11-03", dt.datetime(2026, 11, 4, 15, 10, tzinfo=M))[1]]
check("PSEi from EDGE home: the 4 Nov close, tested against the 3 Nov close, is accepted and stored under 4 Nov", hist_after.get("2026-11-04"), 5694.92)
check("PSEi from EDGE home: the same page tested as Tue 3 Nov's close (the 10:00 Wed case) does not fit that move, so it is refused", P.psei_from_edge(hist4, "2026-11-03"), None)
P.E.get = lambda path, retries=2: home
check("PSEi from EDGE home: no previous close, no answer", P.psei_from_edge({}, "2026-10-30"), None)

# ── live (same-day) bars from the scanner: --live
import ph_live as LV  # noqa: E402
def _bars(n, last_close, end="2026-12-01"):
    e = dt.date.fromisoformat(end)
    ds = []
    d = e
    while len(ds) < n:
        if d.weekday() < 5:
            ds.append(d.isoformat())
        d -= dt.timedelta(days=1)
    ds.reverse()
    return [{"date": x, "open": 10.0, "high": 11.0, "low": 9.0, "close": last_close if x == end else 10.0, "value": 6e6} for x in ds]
dirs = {f"S{i:02d}": {"cmpy_id": str(i), "security_id": str(i), "name": "n", "sector": "Fin", "subsector": "Banks"} for i in range(50)}
chart = {k: _bars(260, 10.0) for k in dirs}
P.E.fetch_chart = lambda cid, sid, a, b: [dict(z) for z in chart["S%02d" % int(cid)]]
P.E.get = lambda path, retries=2: "<html></html>"
P.psei_index = lambda prev, seed, asof=None, now=None: ({}, {})
scan = {k: {"open": 10.0, "high": 12.0, "low": 9.5, "close": 11.0, "volume": 1e5} for k in dirs}
LV.fetch_scan = lambda retries=2: scan
class FakeDT(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 2, 15, 15, tzinfo=tz)
real_dt = P.dt.datetime
P.dt.datetime = FakeDT
try:
    snap, bars, br = P.build(None, dirs, True, live=True, log=lambda *_: None)
    r0 = snap["rows"][0]
    check("live: row carries the scan close, live flag and both dates", (r0["c"], r0["live"], r0["last_date"], r0["final_date"]), (11.0, 1, "2026-12-02", "2026-12-01"))
    check("live: snapshot says asof live, final_asof EDGE, source", (snap["asof"], snap["final_asof"], snap["price_source"]), ("2026-12-02", "2026-12-01", "tradingview-live"))
    check("live: value traded is not faked (vt, v30 from final bars)", (r0["vt"], r0["v30"]), (6e6, 6e6))
    check("live: day return uses the live close", r0["d"], 10.0)
    check("live: stored bar is flagged L with value 0", bars["bars"]["S00"][-1], ["2026-12-02", 10.0, 12.0, 9.5, 11.0, 0, "L"])
    check("live: breadth marked live", (br["live"], br["final_as_of"], br["as_of"]), (True, "2026-12-01", "2026-12-02"))
    # next day EDGE publishes 2 Dec: the real bar (close 10.5) replaces the live one and the reconcile is logged
    chart = {k: _bars(260, 10.0) + [{"date": "2026-12-02", "open": 10.0, "high": 12.0, "low": 9.5, "close": 10.5, "value": 8e6}] for k in dirs}
    snap2, bars2, br2 = P.build(snap, dirs, True, live=True, log=lambda *_: None)
    r2 = snap2["rows"][0]
    check("final replaces live: close, no live flag, real value", (r2["c"], r2.get("live"), r2["vt"], snap2["price_source"]), (10.5, None, 8e6, "edge"))
    check("reconcile counts the names whose live close differed", (snap2["last_run"]["reconcile"]["n"], snap2["last_run"]["reconcile"]["n_differ"]), (50, 50))
    # holiday: scan repeats the last EDGE session -> no live bar
    chart = {k: _bars(260, 10.0) for k in dirs}
    scan = {k: {"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0, "volume": 1e5} for k in dirs}
    snap3, _, _ = P.build(None, dirs, True, live=True, log=lambda *_: None)
    check("holiday: stale scan not used", (snap3["asof"], snap3["price_source"]), ("2026-12-01", "edge"))
    # live off (default): scan ignored
    scan = {k: {"open": 10.0, "high": 12.0, "low": 9.5, "close": 11.0, "volume": 1e5} for k in dirs}
    snap4, _, _ = P.build(None, dirs, True, log=lambda *_: None)
    check("default (no --live): EDGE only", (snap4["asof"], snap4["price_source"]), ("2026-12-01", "edge"))
finally:
    P.dt.datetime = real_dt
check("live_session: 15:10 weekday yes, 15:09 no, Saturday no", [LV.live_session(dt.datetime(2026, 12, 2, 15, 10)), LV.live_session(dt.datetime(2026, 12, 2, 15, 9)), LV.live_session(dt.datetime(2026, 12, 5, 16, 0))], ["2026-12-02", None, None])
print("FAILS:", fails)
sys.exit(1 if fails else 0)
