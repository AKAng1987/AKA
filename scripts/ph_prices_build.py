"""Build the PH price snapshot (returns, trend, liquidity, float, market cap, PSEi) for the CGI Philippines tab, from EDGE's
own daily bars (the chart on each company's Stock Data page) plus the PSEi from Yahoo. Zero tokens: runs unattended.

Run from ~/cgi-vercel with its venv (storage lives in api/ph_data.py):

    api/.venv/bin/python ~/market-dashboard/scripts/ph_prices_build.py --out /tmp/prices.json            # daily set, local file only
    api/.venv/bin/python ~/market-dashboard/scripts/ph_prices_build.py --upload                          # daily: build and store
    api/.venv/bin/python ~/market-dashboard/scripts/ph_prices_build.py --full --upload                   # every listed company (first run, weekly)

One chart request per company (two seconds apart): the daily set is the names that traded at least PHP 1M a day on average
at the last full run, about 5 minutes; --full is all 284 companies, about 10 minutes. Float and outstanding shares come from the
Stock Data page of the liquid names, refreshed weekly. Keeps numbers only, never a copy of an EDGE page (EDGE terms).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.expanduser("~/cgi-vercel/api"))
import ph_edge as E  # noqa: E402
import ph_live as LV  # noqa: E402

HISTORY_DAYS = 560           # EMA200 and a year-to-date base need about 14 months of sessions
LIQ_KEEP = 1_000_000         # rows kept in the snapshot (the page shows >= 5M; the floor lets a name enter the list)
LIQ_PAGE = 5_000_000
BARS_KEEP = 300              # sessions of daily bars kept for the page's chart dock (EMA200 needs the warm-up)
# Names Arvin asked for by name: always in the snapshot and in the page's lists (leaderboard, segments, scanner), whatever they trade
# (COL Financial, CTS Global Equity). The row carries extra=1; the page tags them "below the liquid line" in the scanner.
EXTRA_NAMES = ("COL", "CTS", "DNL")
TRADING_CLOSE_MANILA = dt.time(15, 5)      # the PSE closes at 15:00 (closing auction 14:57-15:00): a run before this must not store today's bar
STOCK_PAGE_DAYS = 7
a_notify = False

# PSEi members as of 2026-11-01 (TradingView index set SYML:PSE;PSEI, read 2026-11-01). PSE reviews the list twice a year
# (February and August), so this is updated by hand after each review; the rebalance screen on the page exists to see it coming.
PSEI_MEMBERS = ("ICT SM BDO BPI SMPH MER AC MBT TEL EMI GLO ALI AEV LTG JFC SMC AREIT CBC MYNLD URC RCR JGS PGOLD MONDE ACEN CNPF GTCAP DMC SCC PLUS").split()


def ema(values: list[float], n: int) -> float | None:
    if len(values) < max(5, n // 3):
        return None
    k = 2.0 / (n + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def months_back(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    m += 1
    import calendar

    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def calendar_returns(dates: list[str], closes: list[float]) -> dict:
    """1W / 1M / 3M / YTD the way TradingView counts them: against the last close on or before the same calendar day a week, a
    month, three months earlier, and the last close of the previous year (not N sessions back, which drifts around holidays)."""
    if not dates:
        return {}
    last = dt.date.fromisoformat(dates[-1])
    c = closes[-1]

    def base(target: dt.date, strict: bool = False):
        iso = target.isoformat()
        for d, v in zip(reversed(dates), reversed(closes)):
            if (d < iso) if strict else (d <= iso):
                return v
        return None

    def ret(b):
        return round((c / b - 1) * 100, 2) if b else None
    prev_close = closes[-2] if len(closes) > 1 else None
    return {"d": round((c / prev_close - 1) * 100, 2) if prev_close else None, "w": ret(base(last - dt.timedelta(days=7))), "m": ret(base(months_back(last, 1))), "q": ret(base(months_back(last, 3))),
            "y": ret(base(dt.date(last.year, 1, 1), strict=True))}


def drop_open_session(bars: list[dict], now_manila: dt.datetime) -> list[dict]:
    """On a weekday before 15:05 Manila the day's bar is a session in progress, not a close: leave it out."""
    if bars and now_manila.weekday() < 5 and now_manila.time() < TRADING_CLOSE_MANILA and bars[-1]["date"] == now_manila.date().isoformat():
        return bars[:-1]
    return bars


def metrics(bars: list[dict], today: dt.date, max_stale: int = 10) -> dict | None:
    """Numbers from one company's daily bars (oldest first). None when the stock has not traded for 10 days (suspended)."""
    if not bars:
        return None
    last = bars[-1]
    if (today - dt.date.fromisoformat(last["date"])).days > max_stale:
        return None
    final = [b for b in bars if not b.get("live")]          # a live (provisional) bar has no value traded: vt and v30 come from final bars only
    if not final:
        return None
    dates = [b["date"] for b in bars]
    closes = [b["close"] for b in bars]
    c = closes[-1]
    e50, e200 = ema(closes, 50), ema(closes, 200)
    v30 = sum(b["value"] for b in final[-30:]) / min(30, len(final))
    last63 = bars[-63:]
    return {"c": c, **calendar_returns(dates, closes), "vt": final[-1]["value"], "v30": round(v30, 0),
            "e50": round(e50, 4) if e50 else None, "e200": round(e200, 4) if e200 else None,
            "h3": max(b["high"] for b in last63), "l3": min(b["low"] for b in last63), "last_date": last["date"], "n_bars": len(bars),
            **({"live": 1, "final_date": final[-1]["date"]} if last.get("live") else {})}


BREADTH_LABELS = {"PHFD": "PSE above 5d", "PHTW": "PSE above 20d", "PHFI": "PSE above 50d", "PHTH": "PSE above 200d"}


def breadth_blob(all_bars: dict[str, list[dict]], universe: list[str], built_at: str) -> dict | None:
    """PH breadth from the EDGE bars of the liquid names, same arithmetic as Pulse's phBreadthCalc (desk.html): the share of names
    above their 5/20/50/200-day averages, net new 52-week highs minus lows (a close above the highest, or below the lowest, of the prior
    251 closes), its 8 and 20 day EMAs, and the colour after three days of the same sign. Output has the shape of web/data/ph_breadth.json."""
    acc: dict[str, dict] = {}
    for sym in universe:
        b = all_bars.get(sym) or []
        c = [z["close"] for z in b]
        cs = [0.0]
        for v in c:
            cs.append(cs[-1] + v)
        for i, z in enumerate(b):
            o = acc.setdefault(z["date"], {"n": 0, "a": {5: 0, 20: 0, 50: 0, 200: 0}, "v": {5: 0, 20: 0, 50: 0, 200: 0}, "nh": 0, "nl": 0, "vh": 0})
            o["n"] += 1
            for k in (5, 20, 50, 200):
                if i >= k - 1:
                    o["v"][k] += 1
                    if c[i] > (cs[i + 1] - cs[i + 1 - k]) / k:
                        o["a"][k] += 1
            if i >= 251:
                window = c[i - 251:i]
                o["vh"] += 1
                if c[i] > max(window):
                    o["nh"] += 1
                if c[i] < min(window):
                    o["nl"] += 1
    dates = [d for d in sorted(acc) if acc[d]["n"] >= 0.8 * len(universe)][-260:]
    gauges = {k: [] for k in BREADTH_LABELS}
    series, f, s2, run = [], None, None, []
    for d in dates:
        o = acc[d]
        for nm, k in (("PHFD", 5), ("PHTW", 20), ("PHFI", 50), ("PHTH", 200)):
            if o["v"][k] >= 10:
                gauges[nm].append([d, round(100 * o["a"][k] / o["v"][k], 1)])
        if o["vh"] >= 10:
            n = o["nh"] - o["nl"]
            f = n if f is None else f + (2 / 9) * (n - f)
            s2 = n if s2 is None else s2 + (2 / 21) * (n - s2)
            run.append(n)
            r3 = run[-3:]
            col = "green" if len(r3) == 3 and all(v > 0 for v in r3) else "red" if len(r3) == 3 and all(v < 0 for v in r3) else "white"
            series.append({"date": d, "net": n, "fast": round(f, 1), "slow": round(s2, 1), "colour": col})
    if not series or not all(gauges.values()):
        return None
    series = series[-120:]
    last = series[-1]
    sign = (last["net"] > 0) - (last["net"] < 0)
    streak = 0
    for p in reversed(series):
        if ((p["net"] > 0) - (p["net"] < 0)) == sign and sign != 0:
            streak += 1
        else:
            break
    out_g = []
    for sym in ("PHFD", "PHTW", "PHFI", "PHTH"):
        pts = gauges[sym]
        v = pts[-1][1]
        pv = pts[-2][1] if len(pts) > 1 else None
        out_g.append({"symbol": sym, "label": BREADTH_LABELS[sym], "value": v, "change": None if pv is None else round(v - pv, 1),
                      "zone": "oversold" if v < 30 else "overbought" if v > 70 else "neutral", "days_below_30_of_60": sum(1 for p in pts[-60:] if p[1] < 30)})
    return {"as_of": last["date"], "built": built_at, "source": "PSE EDGE daily bars, computed by CGI", "universe": f"{len(universe)} liquid PSE names at PHP 5M a day or more",
            "streak_days": streak, "net": last["net"], "ema_fast": last["fast"], "ema_slow": last["slow"], "colour": last["colour"],
            "series": series, "gauges": out_g}


def home_session(now: dt.datetime) -> str:
    """The session EDGE's home page should show: today once the close has passed (15:10 Manila) on a weekday, else the last weekday before today.
    The home page runs ahead of the stock bars (EDGE publishes the day's bars a day later), so this can be later than the bars' asof."""
    d = now.date()
    if not (now.weekday() < 5 and now.time() >= dt.time(15, 10)):
        d -= dt.timedelta(days=1)
        while d.weekday() >= 5:
            d -= dt.timedelta(days=1)
    return d.isoformat()


def psei_from_edge(hist: dict, asof: str) -> float | None:
    """PSEi close from EDGE's home page (the Lambda has no Yahoo library). The page shows no date, so it is accepted only when its own
    % change agrees with the move from the previous stored close (before `asof`, the session being tested) to this value: a page still
    showing yesterday's close fails that test."""
    try:
        h = E.parse_home_psei(E.get("/"))
    except Exception as e:  # noqa: BLE001
        print("PSEi from EDGE home failed:", str(e)[:100])
        return None
    prevs = [(d, v) for d, v in sorted(hist.items()) if d < asof]
    if not h or not prevs:
        return None
    expect = (h["value"] / prevs[-1][1] - 1) * 100
    if abs(expect - h["pct"]) > 0.03:
        print(f"PSEi on the EDGE home page ({h['value']}, {h['pct']:+.2f}%) does not match the move from {prevs[-1][0]} ({expect:+.2f}%): not stored")
        return None
    return h["value"]


def psei_index(prev: dict | None, seed: dict | None, asof: str | None = None, now: dt.datetime | None = None) -> tuple[dict, dict]:
    """PSEi: the history is kept in the snapshot (seeded once from data_manual/psei_history_seed_*.json) and extended each run with the close for `asof`,
    read from EDGE's home page (checked against the previous close), or from Yahoo PSEI.PS when the Yahoo library is installed. Returns (summary, history)."""
    hist = dict((prev or {}).get("psei_history") or {})
    hist.update((seed or {}).get("psei_history") or {})
    # Try the session the page should show now (it runs ahead of the bars), then the bars' own date (a holiday today leaves the page on the last session).
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    got, day = None, None
    for day in dict.fromkeys([home_session(now), asof] if asof else []):
        if asof and day < asof:
            continue
        got = psei_from_edge(hist, day)
        if got is not None:
            break
    if got is not None:
        hist[day] = round(got, 2)
    else:
        try:
            import yfinance as yf

            h = yf.Ticker("PSEI.PS").history(period="5d", interval="1d")["Close"].dropna()
            for d, v in zip(h.index, h):
                hist[d.date().isoformat()] = round(float(v), 2)
        except Exception as e:  # noqa: BLE001
            print("PSEi from Yahoo not available:", str(e)[:80])
    # never keep a value dated after the last finished session: before the close Yahoo (and the home page) show today's session in progress
    done = home_session(now)
    hist = dict(sorted((d, v) for d, v in hist.items() if d <= done)[-420:])
    if not hist:
        return {}, hist
    dates = list(hist)
    return {"c": hist[dates[-1]], **calendar_returns(dates, list(hist.values())), "date": dates[-1], "n_history": len(dates)}, hist


def build(prev: dict | None, directory: dict, full: bool, seed: dict | None = None, psei_members: list[str] | None = None, log=print, live: bool = False,
          prev_bars: dict | None = None, live_seed: tuple[str, dict] | None = None) -> tuple[dict, dict, dict | None]:
    """directory: the EDGE snapshot's {symbol: {cmpy_id, security_id, name, sector, subsector}}."""
    now_manila = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    today = now_manila.date()
    prev_rows = {r["s"]: r for r in (prev or {}).get("rows", [])}
    if full or not prev_rows:
        todo = sorted(directory)
    else:
        # plus the names the last run failed to read: a timeout must not drop a name until the Saturday full read
        prev_failed = {f["s"] for f in ((prev or {}).get("last_run") or {}).get("failed") or []}
        todo = sorted({s for s, r in prev_rows.items() if (r.get("v30") or 0) >= LIQ_KEEP * 0.5 and s in directory} | {p for p in EXTRA_NAMES if p in directory}
                      | {s for s in prev_failed if s in directory})
    log(f"{len(todo)} companies to read ({'full' if full or not prev_rows else 'daily set'})")
    rows, failed, suspended = [], [], 0
    live_scan, live_date, live_n = {}, None, 0
    if live_seed:
        live_date, live_scan = live_seed                        # recovery: replay a saved scan for a past session (--live-scan-file)
        log(f"live prices replayed from a saved scan for {live_date} ({len(live_scan)} names)")
    elif live:
        live_date = LV.live_session(now_manila)
        if live_date:
            try:
                live_scan = LV.fetch_scan()
            except Exception as e:  # noqa: BLE001
                log(f"live prices unavailable, EDGE bars only: {e}")
        else:
            log("live prices: only after the close (15:10 Manila on a weekday): EDGE bars only")
    bars_out: dict[str, list] = {}
    full_bars: dict[str, list] = {}
    start = today - dt.timedelta(days=HISTORY_DAYS)
    raw: dict[str, list[dict]] = {}
    for i, sym in enumerate(todo):
        d = directory[sym]
        if not d.get("security_id"):
            continue
        try:
            raw[sym] = drop_open_session(E.fetch_chart(d["cmpy_id"], d["security_id"], start, today), now_manila)
        except Exception as e:  # noqa: BLE001
            failed.append({"s": sym, "why": str(e)[:80]})
        if i % 25 == 24:
            log(f"  {i + 1}/{len(raw) + len(failed)} read")
    # one retry for names that timed out or lost the connection (EDGE is often slow in the evening)
    if failed:
        time.sleep(10)
        again, failed = [f["s"] for f in failed], []
        for sym in again:
            d = directory[sym]
            try:
                raw[sym] = drop_open_session(E.fetch_chart(d["cmpy_id"], d["security_id"], start, today), now_manila)
            except Exception as e:  # noqa: BLE001
                failed.append({"s": sym, "why": str(e)[:80]})
        log(f"retried {len(again)} failed reads: {len(again) - len(failed)} recovered")
    # Carry forward: a live bar stored by an earlier run stays until EDGE publishes its own bar for that day. A rebuild before the next
    # 15:10 has no scan to add (the scanner then shows the new session in progress), and EDGE publishes the day's bars name by name.
    carried = 0
    for sym, b in raw.items():
        pb = (prev_bars or {}).get(sym) or []
        if b and pb and len(pb[-1]) > 6 and pb[-1][6] == "L" and pb[-1][0] > b[-1]["date"]:
            d_, o_, h_, l_, c_ = pb[-1][:5]
            b.append({"date": d_, "open": o_, "high": h_, "low": l_, "close": c_, "value": 0.0, "live": True})
            carried += 1
    if carried:
        log(f"carried forward {carried} live bars from the last run (EDGE has not published those days yet)")
    # Live bars (--live): the scan's same-day OHLC is appended to a name whose EDGE bars stop before today. Skipped as a whole when the scan
    # covers too few of the names or repeats the previous session (a holiday), so a stale scan never becomes a close.
    live_info = None
    if live_scan:
        edge_last = {s: b[-1] for s, b in raw.items() if b}
        cover = sum(1 for s in raw if s in live_scan) / max(len(raw), 1)
        if cover < LV.MIN_COVERAGE:
            log(f"live prices skipped: scan covers {cover:.0%} of the names read")
        elif not LV.is_new_session(live_scan, {s: z for s, z in edge_last.items() if z["date"] < live_date}):
            log("live prices skipped: the scan repeats the last EDGE session (holiday or not rolled over)")
        else:
            for s, b in raw.items():
                if b and b[-1]["date"] < live_date and s in live_scan:
                    b.append(LV.live_bar(live_date, live_scan[s]))
                    live_n += 1
            live_info = {"date": live_date, "n": live_n, "scan": len(live_scan)}
    for sym, bars in raw.items():
        d = directory[sym]
        m = metrics(bars, today, 400 if sym in EXTRA_NAMES else 10)       # a pinned name that trades once a fortnight still shows
        if m is None:
            suspended += 1
            continue
        if m["v30"] >= LIQ_KEEP or sym in EXTRA_NAMES:
            rows.append({"s": sym, **m, "ind": d.get("subsector"), "sec": d.get("sector"), "psei": 1 if sym in (psei_members or PSEI_MEMBERS) else 0,
                         "extra": 1 if sym in EXTRA_NAMES else 0})
            full_bars[sym] = bars
            bars_out[sym] = [[b["date"], b["open"], b["high"], b["low"], b["close"], round(b["value"])] + (["L"] if b.get("live") else []) for b in bars[-BARS_KEEP:]]
    # Reconcile: names the last snapshot stored as live whose real EDGE bar has now arrived (the gate: how far the live close was from the final)
    recon = None
    diffs, rdate = [], None
    for sym, o in prev_rows.items():
        if o.get("live") and sym in raw:
            real = next((z for z in raw[sym] if z["date"] == o["last_date"] and not z.get("live")), None)
            if real:
                diffs.append((sym, o["c"], real["close"]))
                rdate = o["last_date"]
    if diffs:
        bad = sorted(((s_, a_, b_) for s_, a_, b_ in diffs if abs(a_ - b_) > 1e-9), key=lambda t: -abs(t[1] / t[2] - 1))
        recon = {"date": rdate, "n": len(diffs), "n_differ": len(bad), "worst": bad[:5]}
        log(f"live vs final close for {rdate}: {len(diffs)} names compared, {len(bad)} differ" + (f", worst {bad[0]}" if bad else ""))
    # float and shares outstanding from the Stock Data page, liquid names only, refreshed weekly
    nstock = 0
    for r in rows:
        old = prev_rows.get(r["s"], {})
        fresh = old.get("float_at") and (today - dt.date.fromisoformat(old["float_at"])).days < STOCK_PAGE_DAYS
        if fresh or (r["v30"] < LIQ_PAGE and not r.get("extra")):
            r.update({k: old.get(k) for k in ("fl", "outstanding", "float_at")})
        else:
            try:
                sp = E.parse_stock_page(E.get(f"/companyPage/stockData.do?cmpy_id={directory[r['s']]['cmpy_id']}"))
                r.update({"fl": sp["free_float"], "outstanding": sp["outstanding"], "float_at": today.isoformat()})
                nstock += 1
            except Exception as e:  # noqa: BLE001
                failed.append({"s": r["s"], "why": "stock page: " + str(e)[:60]})
                r.update({k: old.get(k) for k in ("fl", "outstanding", "float_at")})
        r["mc"] = round(r["c"] * r["outstanding"], 0) if r.get("outstanding") else None
        r.setdefault("fl", None)
    asof = max((r["last_date"] for r in rows), default=None)
    final_asof = max((r.get("final_date") or r["last_date"] for r in rows), default=None)
    index, index_history = psei_index(prev, seed, asof)
    snap = {"built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "asof": asof, "final_asof": final_asof,
            "price_source": "tradingview-live" if live_info else "edge", "psei_index": index, "psei_history": index_history,
            "rows": sorted(rows, key=lambda r: -(r["v30"] or 0)),
            "last_run": {"mode": "full" if full or not prev_rows else "daily", "tried": len(todo), "kept": len(rows), "suspended": suspended,
                         "stock_pages": nstock, "live": live_info, "reconcile": recon,
                    # the last comparison that happened, kept across runs: a late run (the Mac was asleep) or a second run can consume the
                    # live rows before the logged one, and the comparison must not vanish with it
                    "reconcile_last": recon or ((prev or {}).get("last_run") or {}).get("reconcile_last"), "failed": failed[:20], "n_failed": len(failed)}}
    universe = [r["s"] for r in rows if r["v30"] >= LIQ_PAGE]
    breadth = breadth_blob(full_bars, universe, snap["built_at"]) if len(universe) >= 40 else None
    if breadth:
        breadth["final_as_of"] = final_asof
        breadth["live"] = asof != final_asof     # the last point uses live closes and is replaced when EDGE publishes the day
    return snap, {"built_at": snap["built_at"], "asof": asof, "bars": bars_out}, breadth


def _fail(msg: str) -> int:
    print(msg)
    if a_notify:
        subprocess.run(["osascript", "-e", f'display notification "{msg[:120]}" with title "CGI PH prices"'.replace("'", "")], check=False)
    return 1


def main() -> int:
    global a_notify
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--prev", help="start from this local snapshot (prices) instead of the stored one")
    ap.add_argument("--edge", help="read the company directory from this local EDGE snapshot instead of the stored one")
    ap.add_argument("--psei-seed", help="a data_manual/psei_history_seed_*.json file (first run only)")
    ap.add_argument("--live-scan-file", help="recovery: use this saved TradingView scan (the scanner's JSON) as the live bars")
    ap.add_argument("--live-date", help="with --live-scan-file: the session the saved scan closes, YYYY-MM-DD")
    ap.add_argument("--live", action="store_true", help="after 15:10 Manila add today's close from TradingView's scanner as a provisional (live) bar")
    ap.add_argument("--notify", action="store_true")
    a = ap.parse_args()
    a_notify = a.notify
    import ph_data

    edge = json.load(open(a.edge)) if a.edge else ph_data.read_blob("edge")
    if not edge or not edge.get("directory"):
        return _fail("no EDGE company directory yet: run ph_edge_build.py first")
    prev = json.load(open(a.prev)) if a.prev else ph_data.read_blob("screener") if a.upload else None
    try:
        # the directory file carries cmpy_id only; security_id comes from a fresh directory read when absent
        directory = edge["directory"]
        if not all(d.get("security_id") for d in directory.values()):
            print("directory lacks security ids; reading it once ...")
            for d in E.fetch_directory():
                if d["symbol"] in directory:
                    directory[d["symbol"]]["security_id"] = d["security_id"]
        try:
            members = (ph_data.read_blob("index") or {}).get("psei_members") if a.upload else None      # from the PSE circular watcher
        except Exception:  # noqa: BLE001
            members = None
        prev_bars = (ph_data.read_blob("bars") or {}).get("bars") if a.upload else None
        seed = None
        if a.live_scan_file:
            if not a.live_date:
                return _fail("--live-scan-file needs --live-date")
            seed = (a.live_date, {r["d"][0]: {"open": float(r["d"][1]), "high": float(r["d"][2]), "low": float(r["d"][3]), "close": float(r["d"][4]), "volume": float(r["d"][5])}
                                  for r in json.load(open(a.live_scan_file))["data"] if None not in r["d"][1:6] and r["d"][4] > 0 and r["d"][5] > 0})
        snap, bars_blob, breadth = build(prev, directory, a.full, json.load(open(a.psei_seed)) if a.psei_seed else None, members, live=a.live,
                                         prev_bars=prev_bars, live_seed=seed)
    except Exception as e:  # noqa: BLE001
        return _fail(f"PH prices build failed: {e}")
    lr = snap["last_run"]
    print(f"{lr['kept']} liquid-ish names kept of {lr['tried']} tried, {lr['suspended']} not trading, {lr['n_failed']} failed; asof {snap['asof']}; PSEi {snap['psei_index']}")
    if a.out:
        json.dump(snap, open(a.out, "w"), separators=(",", ":"))
        json.dump(bars_blob, open(a.out.replace(".json", "_bars.json"), "w"), separators=(",", ":"))
        json.dump(breadth, open(a.out.replace(".json", "_breadth.json"), "w"), separators=(",", ":"))
        print("wrote", a.out, "and the bars file beside it")
    if a.upload:
        if lr["kept"] < 40:
            return _fail(f"refusing to upload: only {lr['kept']} names kept (expect 100+)")
        if lr["n_failed"] > 0.3 * max(lr["tried"], 1):
            return _fail(f"refusing to upload: {lr['n_failed']} of {lr['tried']} reads failed")
        ph_data.write_blob("screener", snap)
        ph_data.write_blob("bars", bars_blob)
        if breadth:
            ph_data.write_blob("breadth", breadth)
        print("stored ph/screener.json, ph/bars.json" + (" and ph/breadth.json" if breadth else " (breadth not computed: too few names)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
