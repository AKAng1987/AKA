"""Build PH foreign-flow numbers (net foreign buying/selling, per stock and market-wide) from the PSE Daily Quotation Report.

Source: https://documents.pse.com.ph/market_report/<Month D, YYYY>-EOD.pdf, one PDF per trading day, published after the close. It carries
"Net Foreign Buying/(Selling), PHP" for every stock and the market totals (foreign buying, selling, net, PSEi). The PDF is read with
`pdftotext -layout`; only numbers are kept (value traded and net foreign per stock, the market totals), never a copy of the report.

Output (ph/flow.json): {"built", "source", "days": {"YYYY-MM-DD": {"mkt": {"buy","sell","net","total","board_value"}, "psei": {...},
"n": stocks, "stocks": {SYM: [value, net_foreign]}}}}, the last KEEP trading days. Descriptive only: net foreign flow is what foreigners
bought less what they sold on that day, in PHP; it is not a forecast. A day whose PDF is missing (404: holiday or not yet published) is skipped.

  python3 ph_flow_build.py --out flow.json                 # fetch the missing recent days into a local file (no upload)
  python3 ph_flow_build.py --prev flow.json --out flow.json --days 10
  python3 ph_flow_build.py --upload                        # also store ph/flow.json (needs "flow" in ph_data.NAMES)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://documents.pse.com.ph/market_report/"
KEEP = 60
NUM = re.compile(r"^\(?-?[\d,]+(\.\d+)?\)?$")


def num(tok: str) -> float | None:
    t = tok.strip()
    if t in ("-", ""):
        return None
    neg = t.startswith("(") and t.endswith(")")
    v = float(t.strip("()").replace(",", ""))
    return -v if neg else v


def pdf_url(d: dt.date) -> str:
    return BASE + urllib.parse.quote(f"{d.strftime('%B')} {d.day}, {d.year}-EOD.pdf")


def fetch(d: dt.date, tries: int = 4, timeout: int = 60) -> bytes | None:
    """The PDF bytes, or None when PSE answers 404 (holiday / not published). Slow answers are retried; a host that stays down raises."""
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(pdf_url(d), headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout) as r:
                body = r.read()
            if body[:4] != b"%PDF":
                raise ValueError("not a PDF")
            return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last = e
        except Exception as e:  # noqa: BLE001 -- timeouts, resets
            last = e
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"PSE report {d} unreachable: {last}")


def to_text(pdf: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(pdf)
        f.flush()
        return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, check=True).stdout


def parse(text: str) -> dict | None:
    """One day's numbers from the report text, or None when the text is not a Daily Quotation Report."""
    m = re.search(r"Daily Quotation Report\s+([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    if not m:
        return None
    date = dt.datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
    stocks: dict[str, list] = {}
    board = text.split("TOTAL MAIN BOARD")[0]
    for line in board.splitlines():
        tok = line.split()
        # name... SYMBOL bid ask open high low close volume value net  (9 numeric-or-dash tokens after the symbol)
        if len(tok) < 10 or not all(NUM.match(t) or t == "-" for t in tok[-9:]) or NUM.match(tok[-10]) or tok[-10] == "-":
            continue
        sym = tok[-10]
        if not re.match(r"^[A-Z0-9]{2,8}$", sym) or sym in stocks:
            continue
        value, net = num(tok[-2]), num(tok[-1])
        if value:
            stocks[sym] = [round(value), round(net or 0)]

    def money(label: str) -> float | None:
        mm = re.search(label + r"[^\n]*?PHP\s+(\(?[\d,]+(?:\.\d+)?\)?)", text)
        return num(mm.group(1)) if mm else None

    mkt = {"buy": money(r"FOREIGN BUYING:"), "sell": money(r"FOREIGN SELLING:"), "net": money(r"NET FOREIGN BUYING/\(SELLING\):"),
           "total": money(r"TOTAL FOREIGN:")}
    tb = re.search(r"TOTAL MAIN BOARD\s+([\d,]+)\s+([\d,]+)", text)
    mkt["board_value"] = num(tb.group(2)) if tb else None
    mkt = {k: (round(v) if v is not None else None) for k, v in mkt.items()}
    N = r"(\(?-?[\d,]+(?:\.\d+)?\)?)"
    ps = re.search(r"^PSEi\s+" + r"\s+".join([N] * 6), text, re.M)      # open high low close, % change, point change
    psei = {"close": num(ps.group(4)), "pct": num(ps.group(5)), "chg": num(ps.group(6))} if ps else None
    return {"date": date, "mkt": mkt, "psei": psei, "n": len(stocks), "stocks": stocks,
            "stock_net_sum": round(sum(v[1] for v in stocks.values()))}


WEEKLY = "https://documents.pse.com.ph/wp-content/uploads/sites/15/{y}/{m:02d}/page01_PSEWeeklyReport{y}_wk{w:02d}.pdf"


def fetch_weekly(d: dt.date, tries: int = 3, timeout: int = 60) -> bytes | None:
    """The PSE Weekly Report that covers the week of `d` (ISO week; filed under the month it was uploaded, so this month and the next are tried)."""
    y, w, _ = d.isocalendar()
    last = None
    for off in (0, 31):
        m = (d + dt.timedelta(days=off))
        for i in range(tries):
            try:
                with urllib.request.urlopen(urllib.request.Request(WEEKLY.format(y=m.year, m=m.month, w=w), headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout) as r:
                    body = r.read()
                if body[:4] == b"%PDF":
                    return body
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break
                last = e
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(3 * (i + 1))
    if last:
        raise RuntimeError(f"PSE weekly report {y}-wk{w} unreachable: {last}")
    return None


def parse_weekly(text: str) -> dict[str, dict]:
    """{date: day} for each row of the weekly report's index table: PSEi close and the Daily Foreign Transactions (thousand PHP, here in PHP).
    Market-wide only: the weekly report has no per-stock figures."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(\d{2}-[A-Z][a-z]{2}-\d{2})\s+(.*)$", line)
        if not m:
            continue
        tok = m.group(2).split()
        if len(tok) < 11 or not all(NUM.match(t) for t in tok):
            continue
        try:
            date = dt.datetime.strptime(m.group(1), "%d-%b-%y").date().isoformat()
        except ValueError:
            continue
        v = [num(t) for t in tok]
        buy, sell, net, total = (round(x * 1000) for x in v[-5:-1])
        if abs((buy - sell) - net) > 5000 or v[-1] is None:
            continue
        out[date] = {"mkt": {"buy": buy, "sell": sell, "net": net, "total": total, "board_value": None},
                     "psei": {"close": v[3], "pct": v[5], "chg": v[4]}, "n": 0, "stocks": {}, "src": "weekly"}
    return out


def check(day: dict) -> list[str]:
    """Problems that mean the parse should not be trusted."""
    out = []
    if day["n"] < 150:
        out.append(f"only {day['n']} stocks parsed (expect ~250)")
    m = day["mkt"]
    if m["net"] is None or m["buy"] is None or m["sell"] is None:
        out.append("market foreign totals not found")
    elif abs((m["buy"] - m["sell"]) - m["net"]) > 5:
        out.append(f"buying {m['buy']} less selling {m['sell']} is not net {m['net']}")
    if day["psei"] is None:
        out.append("PSEi line not found")
    return out


def _s3(*, write: dict | None = None):
    """ph/flow.json through the API's own S3 client (cache.py), so the job needs no "flow" entry in the checkout's ph_data."""
    import os
    sys.path.insert(0, os.environ.get("PH_API_DIR", os.path.expanduser("~/cgi-vercel/api")))
    import cache
    key = cache.PREFIX + "ph/flow.json"
    if write is None:
        try:
            return json.loads(cache._s3.get_object(Bucket=cache.BUCKET, Key=key)["Body"].read())
        except Exception:  # noqa: BLE001 -- first run: nothing stored yet
            return None
    cache._s3.put_object(Bucket=cache.BUCKET, Key=key, Body=json.dumps(write, separators=(",", ":")).encode(), ContentType="application/json")
    try:
        cache.invalidate("ph")
    except Exception as e:  # noqa: BLE001 -- the page cache expires on its own within the hour
        print("could not drop the cached page:", e)


def _s3_read() -> dict | None:
    return _s3()


def _s3_write(blob: dict) -> None:
    _s3(write=blob)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prev", help="existing flow.json to extend")
    ap.add_argument("--out")
    ap.add_argument("--days", type=int, default=10, help="weekdays back from today to fill (default 10)")
    ap.add_argument("--upload", action="store_true")
    a = ap.parse_args()
    blob = {"days": {}}
    if a.prev:
        blob = json.load(open(a.prev))
    elif a.upload:
        blob = _s3_read() or blob
    days = blob.setdefault("days", {})
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    want, d = [], today
    while len(want) < a.days:
        if d.weekday() < 5:
            want.append(d)
        d -= dt.timedelta(days=1)
    bad = 0
    for d in sorted(want):
        if d.isoformat() in days:
            continue
        try:
            pdf = fetch(d)
        except RuntimeError as e:
            print(f"{d}: {e}; skipped, a later run retries")
            continue
        if pdf is None:
            print(f"{d}: no report (holiday or not published yet)")
            continue
        day = parse(to_text(pdf))
        if not day or day["date"] != d.isoformat():
            print(f"{d}: report text did not parse as that date")
            bad += 1
            continue
        probs = check(day)
        print(f"{d}: {day['n']} stocks, foreign net {day['mkt']['net']:,} PHP (stocks sum {day['stock_net_sum']:,}), PSEi {day['psei']}" + (f"  PROBLEM: {probs}" if probs else ""))
        if probs:
            bad += 1
            continue
        days[day["date"]] = {k: day[k] for k in ("mkt", "psei", "n", "stocks")}
        time.sleep(2)
    # days with no daily report (not posted, or the address changed): market-wide numbers from the PSE Weekly Report
    gaps = sorted({d for d in want if d.isoformat() not in days})
    seen: set = set()
    for d in gaps:
        key = d.isocalendar()[:2]
        if key in seen:
            continue
        seen.add(key)
        try:
            wk = fetch_weekly(d)
        except Exception as e:  # noqa: BLE001
            print(f"weekly report for {key}: {e}")
            continue
        if wk is None:
            print(f"weekly report for {key}: none posted")
            continue
        got = parse_weekly(to_text(wk))
        for iso, day in got.items():
            if iso not in days:
                days[iso] = day
                print(f"{iso}: weekly report, foreign net {day['mkt']['net']:,} PHP (market only), PSEi {day['psei']}")
    blob["days"] = {k: days[k] for k in sorted(days)[-KEEP:]}
    blob["built"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    blob["source"] = "PSE Daily Quotation Report; PSE Weekly Report for days without one; numbers only"
    if a.out:
        json.dump(blob, open(a.out, "w"), separators=(",", ":"))
        print("wrote", a.out, f"({len(blob['days'])} days)")
    if a.upload and not bad:
        _s3_write(blob)
        print("stored ph/flow.json")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
