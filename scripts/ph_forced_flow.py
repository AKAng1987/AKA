"""Forced index flow for MSCI Philippine changes: how much the index funds we can count must trade, in days of normal volume. Zero tokens.

What it does
  1. Reads the daily holdings file of ten iShares funds that track plain MSCI indexes (public CSV on each fund page) and keeps only the share
     count of each Philippine stock, per fund and date, in ~/.cgi/ph_index_funds.json. The first snapshot (seeded from SEC N-PORT filings,
     31 Jul / 31 Aug 2026) is what lets November 2026 be replayed.
  2. For every stored MSCI add / delete, decides which funds must trade (see direction()) and how many shares.
       sell: the shares those funds held on the last snapshot before the session (counted, not estimated)
       buy : each fund's usual slice of a company's free float (median over the Philippine names it could hold) x the new name's free float
  3. Divides by normal volume: average value traded over the 20 sessions up to the announcement.
  4. Stores the rows in S3 ph/forced_flow.json for the Philippines tab, and ~/.cgi/ph_forced_flow.json for the rebalance log.

What it is not: a forecast of price or of total flow. It counts ten iShares funds. Other index funds (Vanguard and SPDR track other
indexes), pension mandates and active funds are not counted. FTSE and PSEi reviews are not estimated. Rows older than the session are frozen.

Run (from ~/cgi-vercel with its venv):  ph_forced_flow.py [--upload] [--no-fetch] [--today YYYY-MM-DD] [--out FILE]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import statistics
import subprocess
import sys

sys.path.insert(0, os.environ.get("PH_API_DIR", os.path.expanduser("~/cgi-vercel/api")))
from ph_rebalance_log import STOCKS, events_for  # noqa: E402

FUNDS_FILE = os.path.expanduser("~/.cgi/ph_index_funds.json")
OUT = os.path.expanduser("~/.cgi/ph_forced_flow.json")
BASE = "https://www.ishares.com/us/products/"
# fund: (family, product page). std = MSCI Standard (large + mid), imi = Standard + Small Cap, small = Small Cap only
FUNDS = {
    "EEM": ("std", "239637/ishares-msci-emerging-markets-etf"),
    "EMXC": ("std", "288504/ishares-msci-emerging-markets-ex-china-etf"),
    "EEMA": ("std", "239629/ishares-msci-emerging-markets-asia-etf"),
    "AAXJ": ("std", "239601/ishares-msci-all-country-asia-ex-japan-etf"),
    "ACWX": ("std", "239594/ishares-msci-acwi-ex-us-etf"),
    "ACWI": ("std", "239600/ishares-msci-acwi-etf"),
    "IEMG": ("imi", "244050/ishares-core-msci-emerging-markets-etf"),
    "EPHE": ("imi", "239675/ishares-msci-philippines-etf"),
    "IXUS": ("imi", "244048/ishares-core-msci-total-international-stock-etf"),
    "EEMS": ("small", "239642/ishares-msci-emerging-markets-smallcap-etf"),
}
VOL_SESSIONS = 20
KEEP_SNAPSHOTS = 90          # per fund; the seed and the last one before each stored session are always kept
STALE_DAYS = 10
MIN_PH_NAMES = {"std": 4, "imi": 12, "small": 12}   # a file with fewer Philippine names than this is a broken read, not a sale


# ── pure helpers (tested in check_ph_forced_flow.py) ─────────────────────────────────────────

def parse_holdings(text: str) -> tuple[str, dict]:
    """(as-of date, {symbol: shares}) of the Philippine equities in an iShares holdings CSV. Raises when it is not that file."""
    lines = text.lstrip("\ufeff").splitlines()
    m = next((re.search(r'"?([A-Z][a-z]{2} \d{1,2}, \d{4})', ln) for ln in lines[:12] if ln.startswith("Fund Holdings as of")), None)
    head = next((i for i, ln in enumerate(lines) if ln.startswith("Ticker,")), None)
    if not m or head is None:
        raise ValueError("not an iShares holdings file")
    asof = dt.datetime.strptime(m.group(1), "%b %d, %Y").date().isoformat()
    out = {}
    for r in csv.DictReader(lines[head:]):
        if (r.get("Location") or "") != "Philippines" or (r.get("Asset Class") or "") != "Equity":
            continue
        q = float((r.get("Quantity") or "0").replace(",", "") or 0)
        if q > 0:
            out[r["Ticker"].strip().upper()] = out.get(r["Ticker"].strip().upper(), 0) + q
    return asof, out


def moves(events: list[dict]) -> dict[str, dict]:
    """{symbol: {"std": add|delete|None, "small": ..., "imi": ...}} from the announced rows of one session."""
    out: dict[str, dict] = {}
    for e in events:
        ix = (e.get("index") or "").lower()
        seg = "small" if "small" in ix else "imi" if "imi" in ix or "investable" in ix else "std" if "standard" in ix else None
        if seg is None:
            continue
        for s in e.get("symbols") or []:
            out.setdefault(s, {"std": None, "small": None, "imi": None})[seg] = e["kind"]
    return out


def direction(mv: dict) -> dict[str, str]:
    """Which fund families must trade: {"std"|"small"|"imi": "buy"|"sell"}. A name that only moves between Standard and Small Cap stays in the
    combined (IMI) index, so the combined funds do not have to trade it."""
    side = {"add": "buy", "delete": "sell"}
    d = {k: side[mv[k]] for k in ("std", "small") if mv.get(k)}
    if mv.get("std") and mv.get("small") and mv["std"] != mv["small"]:
        return d
    one = mv.get("imi") or mv.get("std") or mv.get("small")
    if one:
        d["imi"] = side[one]
    return d


def snapshot_before(snaps: dict, session: str) -> tuple:
    """The last (date, shares) of a fund strictly before the session: funds trade at that close, so the session's own file is already after."""
    days = [d for d in sorted(snaps) if d < session]
    return (days[-1], snaps[days[-1]]) if days else (None, None)


def slice_of_float(shares: dict, floats: dict, skip: set) -> float | None:
    """The fund's usual slice of a company's free float: median of held shares / free-float shares over the names it holds."""
    v = [q / floats[s] for s, q in shares.items() if floats.get(s) and s not in skip]
    return statistics.median(v) if len(v) >= 4 else None


def estimate(sym: str, mv: dict, session: str, funds: dict, floats: dict, changed: set) -> dict:
    """Net shares the counted funds must trade in one name (minus = sell), with how it was reached."""
    net, sell, buy, used, unread = 0.0, 0.0, 0.0, [], []
    for fam, side in direction(mv).items():
        for f, (fam_f, _) in FUNDS.items():
            if fam_f != fam:
                continue
            d, sh = snapshot_before((funds.get(f) or {}), session)
            if sh is None:
                unread.append(f)
                continue
            if side == "sell":
                q = -float(sh.get(sym, 0))
                sell += q
            else:
                if sh.get(sym):           # already owned before the session: nothing forced
                    continue
                part = slice_of_float(sh, floats, changed)
                if part is None or not floats.get(sym):
                    unread.append(f)
                    continue
                q = part * floats[sym]
                buy += q
            if q:
                used.append([f, d, round(q)])
            net += q
    return {"shares": round(net), "sell_shares": round(sell), "buy_shares": round(buy), "funds": used, "unread": sorted(set(unread)),
            "basis": "counted" if sell and not buy else "estimated" if buy and not sell else "mixed" if buy and sell else "none"}


def normal_value(hist: dict, announced: str, n: int = VOL_SESSIONS) -> float | None:
    """Average value traded over the n sessions up to the announcement date (MSCI announces after the PSE close)."""
    v = [hist[d][1] for d in sorted(hist) if d <= announced][-n:]
    return sum(v) / len(v) if len(v) >= n // 2 else None


def build(today: dt.date, sessions: list[dict], events: list[dict], funds: dict, stocks: dict, floats: dict, old: dict) -> list[dict]:
    rows = []
    for s in sessions:
        if s["provider"] != "MSCI":
            continue
        got = events_for(s, events, sessions)
        mv = moves(got)
        ann = min((e["date"][:10] for e in got), default=None)
        for sym, m in sorted(mv.items()):
            key = f"{s['session']}|{sym}"
            if s["session"] < today.isoformat() and key in old and old[key].get("actual_foreign_net") is not None:
                rows.append(old[key])        # finished: frozen as it stood
                continue
            hist = stocks.get(sym) or {}
            before = [d for d in sorted(hist) if d < s["session"]]
            px = hist[before[-1]][0] if before else None
            nv = normal_value(hist, ann)
            e = estimate(sym, m, s["session"], funds, floats, set(mv))
            val = e["shares"] * px if px is not None and e["basis"] != "none" else None
            act = (hist.get(s["session"]) or [None, None, None])[2]
            missing = [k for k, x in (("price", px), ("normal volume", nv), ("fund holdings", None if e["basis"] == "none" else 1)) if x is None]
            rows.append({"session": s["session"], "announced": ann, "symbol": sym,
                         "change": ", ".join(f"{'added to' if v == 'add' else 'removed from'} {({'std': 'Standard', 'small': 'Small Cap', 'imi': 'IMI'})[k]}"
                                             for k, v in m.items() if v),
                         **e, "price": px, "value": round(val) if val is not None else None, "normal_value": round(nv) if nv else None,
                         "days": round(abs(val) / nv, 2) if val is not None and nv else None,
                         "actual_foreign_net": act, "missing": missing})
    rows.sort(key=lambda r: r["session"], reverse=True)
    return sorted(rows, key=lambda r: (r["session"], abs(r["days"] or 0)), reverse=True)


# ── I/O ──────────────────────────────────────────────────────────────────────────────────────

def fetch(page: str) -> str:
    """curl, not urllib: the site answers curl's TLS. A generic client name; nothing personal is sent."""
    r = subprocess.run(["/usr/bin/curl", "-sSfL", "-m", "45", "--retry", "2", "-A", "Mozilla/5.0", BASE + page + "/latest-holdings.csv"],
                       capture_output=True, text=True)
    if r.returncode:
        raise OSError(r.stderr.strip()[:120])
    return r.stdout


def refresh(funds: dict, sessions: list[dict]) -> list[str]:
    bad = []
    for f, (fam, page) in FUNDS.items():
        try:
            asof, sh = parse_holdings(fetch(page))
            if len(sh) < MIN_PH_NAMES[fam]:
                raise ValueError(f"only {len(sh)} Philippine names")
            funds.setdefault(f, {})[asof] = sh
        except Exception as e:  # noqa: BLE001 -- one fund failing keeps its older snapshot and is named in the output
            bad.append(f"{f}: {e}")
        snaps = funds.get(f) or {}
        keep = set(sorted(snaps)[-KEEP_SNAPSHOTS:]) | {snapshot_before(snaps, s["session"])[0] for s in sessions}
        funds[f] = {d: v for d, v in snaps.items() if d in keep}
    return bad


def save(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(obj, open(path + ".tmp", "w"), separators=(",", ":"), sort_keys=True)
    os.replace(path + ".tmp", path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--today", default=None)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args(argv)
    import ph_data
    import ph_index

    today = dt.date.fromisoformat(a.today) if a.today else dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    sessions = ph_index.rebalance_sessions(today)
    ix, shot = ph_data.read_blob("index"), ph_data.read_blob("screener")
    if not ix or not shot or not os.path.exists(STOCKS):
        print("ph_forced_flow: index events, screener or volume history could not be read: nothing written")
        return 1
    funds = json.load(open(FUNDS_FILE)) if os.path.exists(FUNDS_FILE) else {}
    bad = [] if a.no_fetch else refresh(funds, sessions)
    if not a.no_fetch:
        save(FUNDS_FILE, funds)
    floats = {r["s"]: r["outstanding"] * r["fl"] / 100 for r in shot["rows"] if r.get("outstanding") and r.get("fl")}
    old = {f"{r['session']}|{r['symbol']}": r for r in (json.load(open(a.out)).get("rows") if os.path.exists(a.out) else [])}
    rows = build(today, sessions, ix.get("events") or [], funds, json.load(open(STOCKS))["stocks"], floats, old)
    newest = {f: max(v) for f, v in funds.items() if v}
    stale = sorted(f for f in FUNDS if f not in newest or (today - dt.date.fromisoformat(newest[f])).days > STALE_DAYS)
    obj = {"built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "rows": rows, "n_funds": len(FUNDS),
           "funds_as_of": max(newest.values(), default=None), "stale_funds": stale,
           "method": "shares held by ten iShares funds that track plain MSCI indexes, against average value traded over the 20 sessions up to the "
                     "announcement. Removals are counted from the funds' own files; additions are estimated from their usual slice of free float. "
                     "Other index funds are not counted, so the real flow is usually larger"}
    save(a.out, obj)
    if a.upload:
        ph_data.write_blob("forced_flow", obj)
    print(f"ph_forced_flow: {len(rows)} rows, fund files to {obj['funds_as_of']}, {len(FUNDS) - len(stale)} of {len(FUNDS)} funds current"
          + (", uploaded" if a.upload else "") + ("; NOT read this run: " + "; ".join(bad) if bad else ""))
    return 2 if len(stale) > len(FUNDS) // 2 else 0


if __name__ == "__main__":
    sys.exit(main())
