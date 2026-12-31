"""Market log of every PH index-review session (handoff 23 part 3). Numbers only, zero tokens, read-only on CGI data.

For each review session that has passed, one row per announced name (traded or not) and one per top-5 foreign net seller of that day:
  provider, kind (add / delete / top seller), index, the official close (PSE Daily Quotation Report), that day's foreign net and its share of
  the name's value traded, then the return from that close to the next open and to the closes 1, 3, 5 and 10 sessions later, each also minus
  the PSEi over the same closes. Rows fill in as days pass. Anything not available says "missing" in the row, never 0.
Top sellers are marked "known only after the close": the report comes out after the session, so they could not be traded in it.

Reads:  ph_index (sessions), S3 ph/index.json (announced names), ph/flow.json (PSEi close, foreign net per name per day), ph/bars.json (opens),
        ~/.cgi/ph_flow_stocks.json (closes per name; same PSE report). Writes: ~/.cgi/ph_rebalance_log.json only (keyed rows: a rerun
        updates rows in place and never duplicates them).
Run (from ~/cgi-vercel with its venv; ph_flow.sh runs it as its last step):
  api/.venv/bin/python ~/market-dashboard/scripts/ph_rebalance_log.py [--today YYYY-MM-DD] [--out FILE]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.environ.get("PH_API_DIR", os.path.expanduser("~/cgi-vercel/api")))
OUT = os.path.expanduser("~/.cgi/ph_rebalance_log.json")
STOCKS = os.path.expanduser("~/.cgi/ph_flow_stocks.json")
FORCED = os.path.expanduser("~/.cgi/ph_forced_flow.json")
HORIZONS = (1, 3, 5, 10)
TOP_SELLERS = 5
ANNOUNCE_WINDOW_DAYS = 35   # an announcement belongs to the first session of its provider within this many days after it


# ── pure helpers (tested in check_ph_rebalance_log.py) ─────────────────────────────────────────

def events_for(session: dict, events: list[dict], sessions: list[dict]) -> list[dict]:
    """Announced adds and deletes of one session: same provider, announced on or before the session and within ANNOUNCE_WINDOW_DAYS, and
    no earlier session of that provider in between (so one announcement never feeds two sessions)."""
    s = dt.date.fromisoformat(session["session"])
    prev = [dt.date.fromisoformat(x["session"]) for x in sessions if x["provider"] == session["provider"] and x["session"] < session["session"]]
    lo = max([s - dt.timedelta(days=ANNOUNCE_WINDOW_DAYS)] + [p + dt.timedelta(days=1) for p in prev])
    out = []
    for e in events:
        if e.get("provider") != session["provider"] or e.get("kind") not in ("add", "delete") or not e.get("date"):
            continue
        d = dt.date.fromisoformat(e["date"][:10])
        if lo <= d <= s:
            out.append(e)
    return out


def ret(a, b):
    return None if a in (None, 0) or b is None else round((b / a - 1) * 100, 3)


def row_numbers(sym: str, i: int, days: list[str], closes: dict, opens: dict, psei: dict, day_flow: dict) -> dict:
    """Numbers for one name on session days[i]. closes/opens: {date: price} for this name; psei: {date: close}; day_flow: {sym: [value, net]}."""
    d0 = days[i]
    c0 = closes.get(d0)
    v = (day_flow or {}).get(sym)
    r = {"close": c0, "foreign_net": v[1] if v else None,
         "net_share_of_value": round(v[1] / v[0] * 100, 2) if v and v[0] else None}
    nxt = days[i + 1] if i + 1 < len(days) else None
    r["ret_next_open"] = ret(c0, opens.get(nxt)) if nxt else None
    for k in HORIZONS:
        dk = days[i + k] if i + k < len(days) else None
        rk = ret(c0, closes.get(dk)) if dk else None
        pk = ret(psei.get(d0), psei.get(dk)) if dk else None
        r[f"ret_c{k}"] = rk
        r[f"ex_c{k}"] = round(rk - pk, 3) if rk is not None and pk is not None else None
    pending = {f"ret_c{k}" for k in HORIZONS if i + k >= len(days)} | ({"ret_next_open"} if nxt is None else set())
    r["missing"] = sorted(k for k, x in r.items() if x is None and k not in pending and not k.startswith("ex_"))
    r["pending"] = sorted(pending)
    return r


def build_rows(today: dt.date, sessions: list[dict], events: list[dict], days: list[str], closes: dict, opens: dict, psei: dict,
               flow_days: dict) -> dict:
    """{key: row} for every passed session. A session with no flow report yet gives one "missing" row so the gap is visible."""
    rows = {}
    for s in sessions:
        if s["session"] > today.isoformat() or s["provider"] == "WISDOMTREE":
            continue
        base = {"provider": s["provider"], "session": s["session"], "session_status": s.get("session_status")}
        if s["session"] not in days:
            rows[f"{s['provider']}|{s['session']}|-|missing"] = dict(base, kind="missing", symbol=None,
                                                                       note="no PSE daily report stored for this session")
            continue
        i = days.index(s["session"])
        names = []
        for e in events_for(s, events, sessions):
            for sym in e.get("symbols") or []:
                names.append((sym, e["kind"], e.get("index") or "", e.get("date")))
        if not names:
            rows[f"{s['provider']}|{s['session']}|-|none"] = dict(base, kind="none", symbol=None, note="no announced names stored")
        for sym, kind, idx, ann in names:
            rows[f"{s['provider']}|{s['session']}|{sym}|{kind}|{idx}"] = dict(
                base, kind=kind, index=idx, announced=ann, symbol=sym,
                **row_numbers(sym, i, days, closes.get(sym, {}), opens.get(sym, {}), psei, (flow_days.get(s["session"]) or {}).get("stocks")))
        st = (flow_days.get(s["session"]) or {}).get("stocks") or {}
        sellers = sorted((k for k, v in st.items() if v and v[1] is not None and v[1] < 0), key=lambda k: st[k][1])[:TOP_SELLERS]
        for rank, sym in enumerate(sellers, 1):
            rows[f"{s['provider']}|{s['session']}|{sym}|top_seller"] = dict(
                base, kind="top_seller", rank=rank, symbol=sym, note="known only after the close",
                **row_numbers(sym, i, days, closes.get(sym, {}), opens.get(sym, {}), psei, st))
    return rows


# ── I/O ──────────────────────────────────────────────────────────────────────────────────────

def add_forced(rows: dict, forced: list[dict]) -> dict:
    """Exploratory (PREREG amendment 1): the counted index-fund flow beside each announced MSCI name. Absent when it was not built."""
    by = {(f["session"], f["symbol"]): f for f in forced}
    for r in rows.values():
        f = by.get((r.get("session"), r.get("symbol")))
        if f and r["provider"] == "MSCI" and r["kind"] in ("add", "delete"):
            r["forced_value"], r["forced_days"], r["forced_basis"] = f["value"], f["days"], f["basis"]
    return rows


def load_inputs():
    import ph_data
    import ph_index

    flow = ph_data.read_blob("flow") or {}
    fdays = flow.get("days") or {}
    days = sorted(fdays)
    psei = {d: (v.get("psei") or {}).get("close") for d, v in fdays.items()}
    stocks = json.load(open(STOCKS)).get("stocks", {}) if os.path.exists(STOCKS) else {}
    closes = {sym: {d: (v[0] if v else None) for d, v in hist.items()} for sym, hist in stocks.items()}
    bars = (ph_data.read_blob("bars") or {}).get("bars") or {}
    opens = {sym: {b[0]: b[1] for b in rows if len(b) > 1} for sym, rows in bars.items()}
    events = (ph_data.read_blob("index") or {}).get("events") or []
    return ph_index, days, closes, opens, psei, fdays, events


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default=None)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.today) if a.today else dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    ph_index, days, closes, opens, psei, fdays, events = load_inputs()
    if not days:
        print("ph_rebalance_log: no flow report stored, nothing written")
        return 1
    if not hasattr(ph_index, "rebalance_sessions"):   # the CGI change (handoff 23 part 1) is not in this checkout yet
        print(f"ph_rebalance_log: {ph_index.__file__} has no rebalance_sessions yet (CGI change not merged): nothing written")
        return 0
    sessions = ph_index.rebalance_sessions(today)
    new = build_rows(today, sessions, events, days, closes, opens, psei, fdays)
    if os.path.exists(FORCED):
        add_forced(new, json.load(open(FORCED)).get("rows") or [])
    else:
        print("ph_rebalance_log: no forced-flow file, those columns left out")
    old = json.load(open(a.out)).get("rows", {}) if os.path.exists(a.out) else {}
    merged = {**old, **new}
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    tmp = a.out + ".tmp"
    json.dump({"built": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "last_report": days[-1],
               "note": "descriptive log; announced names are a list, not a pick; top sellers known only after the close", "rows": merged},
              open(tmp, "w"), indent=1, sort_keys=True)
    os.replace(tmp, a.out)
    n_named = sum(1 for r in new.values() if r["kind"] in ("add", "delete"))
    n_miss = sum(1 for r in new.values() if r.get("missing") or r["kind"] == "missing")
    print(f"ph_rebalance_log: {len(merged)} rows ({n_named} announced-name rows this run, {n_miss} with something missing), last report {days[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
