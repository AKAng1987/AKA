"""
tv_restate.py -- correct ONE recent TradingView-sourced futures close that TradingView itself has since finalised differently.

  api/.venv/bin/python scripts/tv_restate.py "<referee mismatch line>"            # dry run: print what would change
  api/.venv/bin/python scripts/tv_restate.py "<referee mismatch line>" --apply    # back up, rewrite, read back, drop caches

Why this is allowed when other price rewrites are not: the stored row came from the same TradingView symbol the referee reads
(series_write.ALLOWED), so a mismatch means the routine stored a bar that was still forming (26 Nov 2026, Thanksgiving), not that
two vendors disagree. Every condition below must hold or nothing is written:
  - the symbol is a 1D TradingView series in series_write.ALLOWED and the line names that same TradingView symbol;
  - the stored row's source is "tradingview" and its close equals the "we hold" value in the line;
  - the date is a weekday no more than MAX_AGE_DAYS old;
  - the two values are less than MAX_GAP apart (a bigger gap is a different problem and stays with Claude / Arvin).
The old row goes to ~/.cgi/price_restate_backup.jsonl before the conditional update. Exit 0 = rewritten (or would be), 3 = refused.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys

API_DIR = os.path.expanduser("~/cgi-vercel/api")
TABLE = "cmon-stage-backend-price-history"
BACKUP = os.path.expanduser("~/.cgi/price_restate_backup.jsonl")
MAX_AGE_DAYS = 10
MAX_GAP = 0.15

LINE = re.compile(r"referee_mismatch\s+(?P<sym>[A-Z0-9_]+):\s*(?P<date>\d{4}-\d{2}-\d{2}):\s*we hold\s+(?P<ours>[-\d.eE+]+),\s*"
                  r"(?P<tv>[A-Z0-9_]+:[A-Z0-9_!]+)\s+has\s+(?P<theirs>[-\d.eE+]+)")


def parse(line: str) -> dict | None:
    m = LINE.search(line)
    if not m:
        return None
    return {"sym": m["sym"], "date": m["date"], "ours": float(m["ours"]), "tv": m["tv"], "theirs": float(m["theirs"])}


def check(p: dict, allowed: dict, stored: dict | None, today: dt.date) -> str | None:
    """Pure: None when the rewrite is allowed, else the reason it is refused."""
    spec = allowed.get(p["sym"])
    if not spec or spec[0] != "tradingview" or spec[1] != "1D":
        return f"{p['sym']} is not a daily TradingView series"
    if spec[4] != p["tv"]:
        return f"{p['sym']} is loaded from {spec[4]}, the referee read {p['tv']}"
    d = dt.date.fromisoformat(p["date"])
    if d.weekday() >= 5 or not (0 <= (today - d).days <= MAX_AGE_DAYS):
        return f"{p['date']} is a weekend or more than {MAX_AGE_DAYS} days old"
    if not stored:
        return "no stored row for that date"
    src = stored.get("source", {}).get("S")
    if src != "tradingview":
        return f"stored row source is {src}, not tradingview"
    cell = stored.get("close", {})
    try:
        held = float(next(iter(cell.values())))
    except (StopIteration, ValueError, TypeError):
        return "stored row has no readable close"
    if abs(held - p["ours"]) > 1e-9 * max(1.0, abs(held)):
        return f"stored close is {held:g}, the line says {p['ours']:g} (changed since the check)"
    if not p["theirs"] > 0 or abs(p["theirs"] / held - 1) >= MAX_GAP:
        return f"gap {abs(p['theirs'] / held - 1):.1%} is too large to be a forming bar"
    return None


def aws(*args):
    out = subprocess.run(["aws", "dynamodb", *args, "--output", "json"], capture_output=True, text=True, check=True).stdout
    return json.loads(out) if out.strip() else {}


def key(p):
    return json.dumps({"symbol": {"S": p["sym"]}, "date": {"S": p["date"]}})


def main(argv: list[str]) -> int:
    p = parse(argv[0]) if argv else None
    if not p:
        print("refused: not a referee_mismatch line")
        return 3
    sys.path.insert(0, API_DIR)
    import series_write  # noqa: E402

    stored = aws("get-item", "--table-name", TABLE, "--key", key(p)).get("Item")
    why = check(p, series_write.ALLOWED, stored, dt.date.today())
    if why:
        print(f"refused: {why}")
        return 3
    typ = next(iter(stored["close"].keys()))
    if "--apply" not in argv:
        print(f"would rewrite {p['sym']} {p['date']} close {p['ours']:g} -> {p['theirs']:g} (TradingView final, {p['tv']})")
        return 0
    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    with open(BACKUP, "a") as f:
        f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "row": stored, "new": p["theirs"]}) + "\n")
    aws("update-item", "--table-name", TABLE, "--key", key(p), "--update-expression", "SET #c = :c",
        "--condition-expression", "#c = :o AND #s = :t",
        "--expression-attribute-names", json.dumps({"#c": "close", "#s": "source"}),
        "--expression-attribute-values", json.dumps({":c": {typ: repr(p["theirs"])}, ":o": stored["close"],
                                                     ":t": {"S": "tradingview"}}))
    after = aws("get-item", "--table-name", TABLE, "--key", key(p)).get("Item", {}).get("close", {})
    dropped = series_write._invalidate(p["sym"])
    try:
        import cache  # noqa: E402
        cache.invalidate("freshness")
    except Exception:  # noqa: BLE001
        pass
    print(f"rewrote {p['sym']} {p['date']} close {p['ours']:g} -> {next(iter(after.values()), '?')} "
          f"(backup in {BACKUP}; caches dropped: {len(dropped)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
