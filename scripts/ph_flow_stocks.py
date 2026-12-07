"""Per-stock foreign flow history, from the PSE Daily Quotation Report (the same PDFs ph_flow_build.py reads). Numbers only.

Reads the trading days already in ph/flow.json, fetches the daily report of each day not yet done, and keeps for every stock that traded
[date, close, value traded, net foreign] (PHP). Close is the price printed that day, not adjusted for splits. Net is main-board.
Stores one file per stock (ph/flow_stock/<SYM>.json) so the data server loads only the one asked for; the whole set is kept in
~/.cgi/ph_flow_stocks.json (copy in ph/flow_stocks_master.json). The first run is the backfill from 2023; later runs add the new day.

  python ph_flow_stocks.py                 # fetch and keep locally, upload nothing
  python ph_flow_stocks.py --upload        # also store in S3
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import ph_flow_build as f

LOCAL = os.path.expanduser("~/.cgi/ph_flow_stocks.json")
START = "2023-01-01"
GIVE_UP = 6          # a day whose report is still missing after this many tries is left alone


def s3():
    sys.path.insert(0, os.environ.get("PH_API_DIR", os.path.expanduser("~/cgi-vercel/api")))
    import cache
    return cache


def load() -> dict:
    if os.path.exists(LOCAL):
        return json.load(open(LOCAL))
    c = s3()
    try:
        return json.loads(c._s3.get_object(Bucket=c.BUCKET, Key=c.PREFIX + "ph/flow_stocks_master.json")["Body"].read())
    except Exception as e:  # noqa: BLE001
        if "NoSuchKey" not in type(e).__name__ + str(e):
            raise        # never rebuild over a stored history because of a network error
        return {"done": [], "missing": {}, "stocks": {}, "unsent": []}


def save(m: dict) -> None:
    with open(LOCAL + ".tmp", "w") as out:
        json.dump(m, out, separators=(",", ":"))
    os.replace(LOCAL + ".tmp", LOCAL)


def one(iso: str):
    d = dt.date.fromisoformat(iso)
    pdf = f.fetch(d, tries=3)
    if pdf is None:
        return iso, None, "no report"
    day = f.parse(f.to_text(pdf))
    if not day or day["date"] != iso:
        return iso, None, "did not parse as that date"
    if day["n"] < 100:
        return iso, None, f"only {day['n']} stocks read"
    return iso, day, None


def upload(m: dict) -> None:
    c = s3()

    def put(sym: str):
        rows = [[d, *v] for d, v in sorted(m["stocks"][sym].items())]
        c._s3.put_object(Bucket=c.BUCKET, Key=c.PREFIX + f"ph/flow_stock/{sym}.json",
                         Body=json.dumps({"symbol": sym, "rows": rows}, separators=(",", ":")).encode(), ContentType="application/json")

    unsent = sorted(m.get("unsent", []))
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(put, unsent))
    m["unsent"] = []
    c._s3.put_object(Bucket=c.BUCKET, Key=c.PREFIX + "ph/flow_stocks_master.json", Body=json.dumps(m, separators=(",", ":")).encode(), ContentType="application/json")
    save(m)
    print(f"stored {len(unsent)} stock files")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--limit", type=int, help="newest N days only (for a test)")
    a = ap.parse_args()
    market = (f._s3_read() or {}).get("days")
    if not market:
        print("no ph/flow.json to take the trading days from")
        return 1
    m = load()
    done = set(m["done"])
    todo = [d for d in sorted(market) if d >= START and d not in done and m["missing"].get(d, 0) < GIVE_UP]
    if a.limit:
        todo = todo[-a.limit:]
    print(f"{len(done)} days held, {len(todo)} to read")
    unsent = set(m.get("unsent", []))
    got = differ = 0
    t0 = time.time()
    with ThreadPoolExecutor(2) as ex:
        def safe(iso):
            try:
                return one(iso)
            except Exception as e:  # noqa: BLE001
                return iso, None, f"error: {str(e)[:80]}"
        for i, (iso, day, why) in enumerate(ex.map(safe, todo), 1):
            if day is None:
                print(f"{iso}: {why}")
                if not why.startswith("error"):
                    m["missing"][iso] = m["missing"].get(iso, 0) + 1
                continue
            # cross-check against the market total already stored (weekly report rounds to thousands)
            a_net, b_net = day["mkt"].get("net"), (market[iso].get("mkt") or {}).get("net")
            if a_net is None or b_net is None or abs(a_net - b_net) > 10000:
                differ += 1
                print(f"{iso}: market net in the daily report {a_net} vs stored {b_net}")
            for sym, (value, net) in day["stocks"].items():
                m["stocks"].setdefault(sym, {})[iso] = [day["closes"].get(sym), value, net]
                unsent.add(sym)
            done.add(iso)
            m["missing"].pop(iso, None)
            got += 1
            if i % 25 == 0:
                m["done"], m["unsent"] = sorted(done), sorted(unsent)
                save(m)
                print(f"  {i}/{len(todo)} ({time.time() - t0:.0f}s)")
    m["done"], m["unsent"] = sorted(done), sorted(unsent)
    save(m)
    print(f"read {got} days; {differ} with a different market total; {len(m['stocks'])} stocks held, {len(done)} days")
    if a.upload and m["unsent"]:
        upload(m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
