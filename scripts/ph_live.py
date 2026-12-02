"""Live (same-day) PSE prices from TradingView's public scanner, independent of PSE EDGE. Zero tokens, no key, one call a run.

POST https://scanner.tradingview.com/philippines/scan returns open/high/low/close/volume for every PSE stock (15-minute delayed, so
final once the 15:00 close and closing auction are 15 minutes behind). Personal use, one request per run. Value traded is NOT taken:
the scanner's Value.Traded is close x volume, not pesos traded, so a live bar carries no value and never feeds vt/v30.
Used only by ph_prices_build.py --live; EDGE's own bar for the day replaces the live bar when EDGE publishes it (the next trading day).
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.request

URL = "https://scanner.tradingview.com/philippines/scan"
COLUMNS = ["name", "open", "high", "low", "close", "volume"]
CLOSE_PLUS_DELAY = dt.time(15, 10)      # PSE closes 15:00; the feed is 15 minutes delayed
MIN_COVERAGE = 0.8                      # share of the names we read that the scan must return
STALE_SHARE = 0.8                       # if this share of names repeats the last EDGE bar exactly, the scan is not a new session


def live_session(now: dt.datetime) -> str | None:
    """Today's date once a weekday's close (15:10 Manila) has passed; None otherwise (before, weekend)."""
    if now.weekday() < 5 and now.time() >= CLOSE_PLUS_DELAY:
        return now.date().isoformat()
    return None


def fetch_scan(retries: int = 2) -> dict[str, dict]:
    """{symbol: {open, high, low, close, volume}} for names with a positive close and volume (names that did not trade today are left out)."""
    body = json.dumps({"columns": COLUMNS, "range": [0, 1000]}).encode()
    err = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (cgi-ph-prices, personal use)"})
            js = json.load(urllib.request.urlopen(req, timeout=40))
            out = {}
            for r in js.get("data") or []:
                n, o, h, l, c, v = r["d"]
                if None in (o, h, l, c, v) or c <= 0 or v <= 0 or h < l:
                    continue
                out[n] = {"open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": float(v)}
            if not out:
                raise RuntimeError("empty scan")
            return out
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"TradingView scan: {str(err)[:100]}")


def is_new_session(scan: dict[str, dict], last_bars: dict[str, dict]) -> bool:
    """A holiday (or a scan that has not rolled over) repeats the previous session. True unless STALE_SHARE of the names found in both
    carry exactly the last EDGE bar's open/high/low/close."""
    both = [s for s in last_bars if s in scan]
    if len(both) < 20:
        return False
    same = sum(1 for s in both if all(abs(scan[s][k] - last_bars[s][k]) < 1e-9 for k in ("open", "high", "low", "close")))
    return same / len(both) < STALE_SHARE


def live_bar(date: str, row: dict) -> dict:
    """A live bar: OHLC from the scan, value 0.0 (unknown, never used) and live=True."""
    return {"date": date, "open": row["open"], "high": row["high"], "low": row["low"], "close": row["close"], "value": 0.0, "live": True}
