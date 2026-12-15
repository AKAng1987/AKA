#!/usr/bin/env python3
"""
fred_revisions.py -- bring stored FRED history in line with FRED's revised figures.

The nightly FRED Lambda adds the newest month and never goes back, so after a revision the store holds new-basis and
old-basis months side by side and every % change across the join is wrong (2026-12-15: retail sales y/y read 3.79%, true
6.79%). This is a separate script on purpose: the Lambda is not touched.

  fred_revisions.py                  dry run: list what would change, write nothing to AWS
  fred_revisions.py --apply          back up the old values, then correct them
  fred_revisions.py --restore FILE   put a backup's old values back (dry run unless --apply is added)

Only corrects rows that already exist, only for SERIES below. Never inserts or deletes. Deliberately NOT here: CPIAUCSL,
GDP, DFEDTARU, DFEDTARL, DRTSCILM -- the Compass and Grid read those, and past regime calls stay on what was known then.
Run with a Python that has boto3 and requests (~/cgi-vercel/api/.venv/bin/python).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import pathlib
import statistics
import sys
import time
from decimal import Decimal, InvalidOperation

TABLE, REGION = "cmon-stage-backend-price-history", "ap-southeast-1"
BACKUP_DIR = pathlib.Path.home() / ".cgi" / "fred_revisions"
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

# Largest change believed without a person looking. "pct": % of the stored value, for series that are always positive
# (one row, and the typical row). "abs": in points, for indexes that cross zero, where a % means nothing.
SERIES = {
    "INDPRO": ("pct", 10, 5), "RSXFS": ("pct", 10, 5), "DGORDER": ("pct", 10, 5), "NEWORDER": ("pct", 10, 5),
    "ICSA": ("pct", 10, 5), "PCEPILFE": ("pct", 3, 1), "PPIACO": ("pct", 10, 5), "IR": ("pct", 10, 5),
    "BUSLOANS": ("pct", 10, 5), "CFNAI": ("abs", 1.0, 0.3), "NFCICREDIT": ("abs", 0.5, 0.1),
}
PROTECTED = {"CPIAUCSL", "GDP", "DFEDTARU", "DFEDTARL", "DRTSCILM"}
assert not PROTECTED & set(SERIES)


def parse_fred(text: str, symbol: str) -> dict[str, Decimal]:
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or rows[0][:2] != ["observation_date", symbol]:
        raise ValueError("FRED did not return the expected table")
    out = {}
    for r in rows[1:]:
        if len(r) >= 2 and r[1] not in ("", "."):
            dt.date.fromisoformat(r[0])
            try:
                v = Decimal(r[1])
            except InvalidOperation:
                raise ValueError(f"not a number on {r[0]}: {r[1]!r}")
            if not v.is_finite():
                raise ValueError(f"not a number on {r[0]}: {r[1]!r}")
            out[r[0]] = v
    return out


def diff(stored: dict[str, Decimal], fred: dict[str, Decimal]) -> list[tuple[str, Decimal, Decimal]]:
    return [(d, stored[d], fred[d]) for d in sorted(stored) if d in fred and stored[d] != fred[d]]


def problem(symbol: str, stored: dict, fred: dict, changes: list) -> str | None:
    """Why this series must not be written without a person looking; None when it is fine."""
    missing = [d for d in stored if d not in fred]
    if missing:
        return f"FRED lacks {len(missing)} dates we hold (first {min(missing)})"
    if not changes:
        return None
    kind, one, typical = SERIES[symbol]
    if kind == "pct":
        if any(o <= 0 or n <= 0 for _, o, n in changes):
            return "a zero or negative value in a series that is always positive"
        sizes = [abs(float(n / o) - 1) * 100 for _, o, n in changes]
    else:
        sizes = [abs(float(n - o)) for _, o, n in changes]
    unit = "%" if kind == "pct" else " pts"
    if max(sizes) > one:
        return f"largest change {max(sizes):.2f}{unit} is over the {one}{unit} limit"
    if statistics.median(sizes) > typical:
        return f"typical change {statistics.median(sizes):.2f}{unit} is over the {typical}{unit} limit"
    return None


def fetch(symbol: str) -> dict[str, Decimal]:
    import requests
    err = None
    for attempt in range(3):
        try:
            r = requests.get(URL, params={"id": symbol}, timeout=(5, 90))   # no custom User-Agent: FRED refuses it
            r.raise_for_status()
            return parse_fred(r.text, symbol)
        except (requests.RequestException, ValueError) as exc:
            err = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{type(err).__name__}: {err}")


def load(table, symbol: str) -> dict[str, Decimal]:
    from boto3.dynamodb.conditions import Key
    out, kw = {}, {"KeyConditionExpression": Key("symbol").eq(symbol)}
    while True:
        page = table.query(**kw)
        out.update({i["date"]: i["close"] for i in page["Items"] if "close" in i})
        if "LastEvaluatedKey" not in page:
            return out
        kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def write(table, symbol: str, changes: list) -> tuple[int, int]:
    """Change only `close`, and only while it still holds the value we compared. -> (written, skipped)"""
    done = skipped = 0
    for d, old, new in changes:
        try:
            table.update_item(Key={"symbol": symbol, "date": d}, UpdateExpression="SET #c = :n",
                              ConditionExpression="#c = :o", ExpressionAttributeNames={"#c": "close"},
                              ExpressionAttributeValues={":n": new, ":o": old})
            done += 1
        except table.meta.client.exceptions.ConditionalCheckFailedException:
            skipped += 1
    return done, skipped


def save(path: pathlib.Path, changes: dict[str, list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"saved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "table": TABLE,
                               "rows": {s: [[d, str(o), str(n)] for d, o, n in c] for s, c in changes.items()}}))
    tmp.replace(path)


def run(table, apply: bool, report: pathlib.Path | None, fetch_=fetch, backup_dir: pathlib.Path = BACKUP_DIR) -> int:
    good, stopped = {}, 0
    print(f"{'series':12}{'stored':>8}{'change':>8}  {'first':12}{'largest':>10}  status")
    for s in SERIES:
        try:
            stored, fred = load(table, s), fetch_(s)
        except Exception as exc:  # noqa: BLE001 -- one series failing must not stop the rest
            print(f"{s:12}{'':8}{'':8}  STOPPED: {type(exc).__name__} {str(exc)[:120]}")
            stopped += 1
            continue
        ch = diff(stored, fred)
        why = problem(s, stored, fred, ch)
        pct = SERIES[s][0] == "pct"
        big = max((abs(float(n / o) - 1) * 100 if pct and o else abs(float(n - o)) for _, o, n in ch), default=0)
        size = f"{big:.2f}{'%' if pct else 'pt'}"
        print(f"{s:12}{len(stored):>8}{len(ch):>8}  {ch[0][0] if ch else '-':12}{size:>10}  {'STOPPED: ' + why if why else 'ok'}")
        if why:
            stopped += 1
        elif ch:
            good[s] = ch
    n = sum(map(len, good.values()))
    if report:
        with report.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["series", "date", "stored_now", "fred_revised"])
            w.writerows([s, *c] for s, ch in good.items() for c in ch)
        print(f"every row listed in {report}")
    if not apply:
        print(f"DRY RUN: {n} rows would change, {stopped} series stopped. Nothing written to AWS.")
        return 1 if stopped else 0
    if good:
        path = backup_dir / f"backup_{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H%M%S}.json"
        save(path, good)
        print(f"old values saved: {path}")
        for s, ch in good.items():
            done, skipped = write(table, s, ch)
            print(f"  {s}: {done} corrected" + (f", {skipped} skipped (changed meanwhile)" if skipped else ""))
    print(f"{n} rows to correct, {stopped} series stopped")
    return 1 if stopped else 0


def restore(table, path: pathlib.Path, apply: bool) -> int:
    rows = json.loads(path.read_text())["rows"]
    if set(rows) - set(SERIES):
        print("backup names a series this script may not write", file=sys.stderr)
        return 2
    for s, ch in rows.items():
        back = [(d, Decimal(new), Decimal(old)) for d, old, new in ch]
        if apply:
            print(f"  {s}: %d restored, %d skipped (changed since)" % write(table, s, back))
        else:
            print(f"  {s}: {len(back)} rows would be restored")
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    p.add_argument("--restore", type=pathlib.Path)
    p.add_argument("--report", type=pathlib.Path, help="CSV listing every row that would change")
    a = p.parse_args()
    import boto3
    table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
    return restore(table, a.restore, a.apply) if a.restore else run(table, a.apply, a.report)


if __name__ == "__main__":
    raise SystemExit(main())
