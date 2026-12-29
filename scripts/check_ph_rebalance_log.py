"""Offline checks for ph_rebalance_log.py (fixtures only, no network, nothing written outside a temp folder).
Run: python3 scripts/check_ph_rebalance_log.py"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ph_rebalance_log as L  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(("ok  " if ok else "FAIL"), name, "" if ok else f"got {got!r} want {want!r}")


days = ["2026-11-26", "2026-11-27", "2026-12-01", "2026-12-02", "2026-12-03"]
sessions = [{"provider": "MSCI", "session": "2026-08-28"}, {"provider": "MSCI", "session": "2026-11-27"},
            {"provider": "FTSE", "session": "2026-12-18"}, {"provider": "MSCI", "session": "2027-02-26"}]
events = [{"provider": "MSCI", "date": "2026-11-11", "kind": "delete", "index": "Std", "symbols": ["AAA", "BBB"]},
          {"provider": "MSCI", "date": "2026-11-11", "kind": "add", "index": "Small", "symbols": ["BBB"]},
          {"provider": "MSCI", "date": "2026-08-12", "kind": "add", "index": "Std", "symbols": ["OLD"]},
          {"provider": "MSCI", "date": "2026-11-11", "kind": "note", "symbols": []},
          {"provider": "FTSE", "date": "2026-11-20", "kind": "add", "symbols": ["FFF"]}]
check("events: an announcement feeds only its own session", sorted(s for e in L.events_for(sessions[1], events, sessions) for s in e["symbols"]), ["AAA", "BBB", "BBB"])
check("events: a later session of another provider does not take MSCI names", L.events_for(sessions[2], events, sessions)[0]["symbols"], ["FFF"])
closes = {"AAA": {"2026-11-27": 100.0, "2026-12-01": 110.0, "2026-12-02": None}, "BBB": {"2026-11-27": 10.0}}
opens = {"AAA": {"2026-12-01": 101.0}}
psei = {"2026-11-27": 5000.0, "2026-12-01": 5050.0, "2026-12-02": 5000.0}
flow = {"2026-11-27": {"stocks": {"AAA": [1000.0, -400.0], "BBB": [50.0, 10.0], "CCC": [500.0, -900.0], "DDD": [10.0, -1.0]}}}
r = L.row_numbers("AAA", 1, days, closes["AAA"], opens["AAA"], psei, flow["2026-11-27"]["stocks"])
check("numbers: next open, +1 close, minus PSEi", (r["ret_next_open"], r["ret_c1"], r["ex_c1"], r["net_share_of_value"]), (1.0, 10.0, 9.0, -40.0))
check("numbers: a missing close says missing, not 0; beyond the data is pending", (r["ret_c3"], "ret_c3" in r["missing"], r["pending"]), (None, True, ["ret_c10", "ret_c5"]))
rows = L.build_rows(dt.date(2026, 12, 29), sessions, events, days, closes, opens, psei, flow)
named = sorted((v["symbol"], v["kind"]) for v in rows.values() if v["session"] == "2026-11-27" and v["kind"] in ("add", "delete"))
check("rows: one per announced name and kind", named, [("AAA", "delete"), ("BBB", "add"), ("BBB", "delete")])
tops = [v["symbol"] for v in sorted(rows.values(), key=lambda v: v.get("rank", 0)) if v["kind"] == "top_seller" and v["session"] == "2026-11-27"]
check("rows: top foreign net sellers, largest first, marked known after the close", (tops, rows["MSCI|2026-11-27|CCC|top_seller"]["note"]), (["CCC", "AAA", "DDD"], "known only after the close"))
check("rows: a session with no stored report is a visible 'missing' row", rows["MSCI|2026-08-28|-|missing"]["kind"], "missing")
check("rows: future sessions are not logged", any(v["session"] == "2027-02-26" for v in rows.values()), False)
check("rows: a rerun gives the same keys (no duplicates)", sorted(rows) == sorted(L.build_rows(dt.date(2026, 12, 29), sessions, events, days, closes, opens, psei, flow)), True)
print("FAILS:", fails)
sys.exit(1 if fails else 0)
