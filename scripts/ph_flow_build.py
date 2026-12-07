"""Build PH foreign-flow numbers (net foreign buying/selling, per stock and market-wide) from the PSE Daily Quotation Report.

Source: https://documents.pse.com.ph/market_report/<Month D, YYYY>-EOD.pdf, one PDF per trading day, published after the close. It carries
"Net Foreign Buying/(Selling), PHP" for every stock and the market totals (foreign buying, selling, net, PSEi). The PDF is read with
`pdftotext -layout`; only numbers are kept (value traded and net foreign per stock, the market totals), never a copy of the report.

Output (ph/flow.json): {"built", "source", "days": {"YYYY-MM-DD": {"mkt": {"buy","sell","net","total","board_value"}, "psei": {...},
"n": stocks, "stocks": {SYM: [value, net_foreign]}}}}. Market rows are kept for good; "stocks" only for the last KEEP sessions. Descriptive only: net foreign flow is what foreigners
bought less what they sold on that day, in PHP; it is not a forecast. A day whose PDF is missing (404: holiday or not yet published) is skipped.

  python3 ph_flow_build.py --out flow.json                 # fetch the missing recent days into a local file (no upload)
  python3 ph_flow_build.py --prev flow.json --out flow.json --days 10
  python3 ph_flow_build.py --since 2023-01-02 --days 0 --upload   # one-off backfill from the weekly reports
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
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
NUM = re.compile(r"^\(?-?[\d,]+(\.\d+)?\)?$")


def num(tok: str) -> float | None:
    t = tok.strip()
    if t in ("-", ""):
        return None
    neg = t.startswith("(") and t.endswith(")")
    v = float(t.strip("()").replace(",", ""))
    return -v if neg else v


def pdf_urls(d: dt.date) -> list[str]:
    """PSE writes the day with two digits ("December 07, 2026"); the one-digit spelling is kept as a second try."""
    names = [f"{d.strftime('%B')} {d.day:02d}, {d.year}-EOD.pdf"]
    if d.day < 10:
        names.append(f"{d.strftime('%B')} {d.day}, {d.year}-EOD.pdf")
    # keep the comma as PSE's own links do: its CDN holds a "not found" for 4 hours per exact address
    return [BASE + urllib.parse.quote(n, safe=",") for n in names]


def fetch(d: dt.date, tries: int = 4, timeout: int = 60) -> bytes | None:
    """The PDF bytes, or None when PSE answers 404 (holiday / not published). Slow answers are retried; a host that stays down raises."""
    for url in pdf_urls(d):
        body = _fetch_url(url, d, tries, timeout)
        if body is not None:
            return body
    return None


def _fetch_url(url: str, d: dt.date, tries: int, timeout: int) -> bytes | None:
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout) as r:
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


def pdftotext_bin() -> str:
    """launchd jobs get a short PATH without Homebrew, so look in the usual places too."""
    import os
    import shutil
    for p in (shutil.which("pdftotext"), "/opt/homebrew/bin/pdftotext", "/usr/local/bin/pdftotext"):
        if p and os.path.exists(p):
            return p
    raise RuntimeError("pdftotext not found (brew install poppler)")


def to_text(pdf: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(pdf)
        f.flush()
        return subprocess.run([pdftotext_bin(), "-layout", f.name, "-"], capture_output=True, text=True, check=True).stdout


def parse(text: str) -> dict | None:
    """One day's numbers from the report text, or None when the text is not a Daily Quotation Report."""
    m = re.search(r"Daily Quotation Report\s+([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    if not m:
        return None
    date = dt.datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
    stocks: dict[str, list] = {}
    closes: dict[str, float] = {}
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
            closes[sym] = num(tok[-4])

    def money(label: str) -> float | None:
        mm = re.search(label + r"[^\n]*?PHP\s+(\(?[\d,]+(?:\.\d+)?\)?)", text, re.I)   # reports before late 2026 print "Php"
        return num(mm.group(1)) if mm else None

    mkt = {"buy": money(r"FOREIGN BUYING:"), "sell": money(r"FOREIGN SELLING:"), "net": money(r"NET FOREIGN BUYING/\(SELLING\):"),
           "total": money(r"TOTAL FOREIGN:")}
    tb = re.search(r"TOTAL MAIN BOARD\s+([\d,]+)\s+([\d,]+)", text)
    mkt["board_value"] = num(tb.group(2)) if tb else None
    mkt = {k: (round(v) if v is not None else None) for k, v in mkt.items()}
    N = r"(\(?-?[\d,]+(?:\.\d+)?\)?)"
    ps = re.search(r"^PSEi\s+" + r"\s+".join([N] * 6), text, re.M)      # open high low close, % change, point change
    psei = {"close": num(ps.group(4)), "pct": num(ps.group(5)), "chg": num(ps.group(6))} if ps else None
    return {"date": date, "mkt": mkt, "psei": psei, "n": len(stocks), "stocks": stocks, "closes": closes,
            "stock_net_sum": round(sum(v[1] for v in stocks.values()))}


WEEKLY = "https://documents.pse.com.ph/wp-content/uploads/sites/15/{fy}/{fm:02d}/page01_PSEWeeklyReport{y}_wk{w:02d}.pdf"


def fetch_weekly(d: dt.date, tries: int = 3, timeout: int = 60) -> bytes | None:
    """The PSE Weekly Report that covers the week of `d` (ISO week). It is filed under the month it was uploaded: the month of that
    week's Friday, else the month after, else the month of its Monday."""
    y, w, wd = d.isocalendar()
    monday = d - dt.timedelta(days=wd - 1)
    friday = monday + dt.timedelta(days=4)
    after = (friday.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    folders = list(dict.fromkeys((x.year, x.month) for x in (friday, after, monday)))
    last = None
    for fy, fm in folders:
        url = WEEKLY.format(fy=fy, fm=fm, y=y, w=w)
        for i in range(tries):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout) as r:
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


def ytd_net(text: str) -> float | None:
    """The weekly report's own year-to-date foreign net, in PHP. It does not equal the sum of the daily rows (2026 to 4 Dec: -46.0B
    against -52.4B), for a reason PSE does not state, so it is stored and shown beside the sum, never in place of it."""
    for line in text.splitlines():
        m = re.match(r"^\s*YTD\d?\s+(.*)$", line)
        if m:
            tok = m.group(1).split()
            if len(tok) >= 5 and all(NUM.match(t) for t in tok[-5:]):
                return round(num(tok[-3]) * 1000)
    return None


def parse_weekly(text: str, hint: dt.date) -> tuple[dict[str, dict], float | None]:
    """({date: day}, the report's own week net in PHP or None) from the weekly report's index table: PSEi close and the Daily Foreign
    Transactions (thousand PHP, here in PHP). Rows are dated 06-Mar (older reports) or 01-Dec-26; `hint` is a date in that week and
    supplies the year. Market-wide only: the weekly report has no per-stock figures."""
    out: dict[str, dict] = {}
    week_net = None
    for line in text.splitlines():
        wk = re.match(r"^\s*Week \d+\s+(.*)$", line)
        if wk and week_net is None:
            tok = wk.group(1).split()
            if len(tok) >= 5 and all(NUM.match(t) for t in tok[-5:]):
                week_net = round(num(tok[-3]) * 1000)
            continue
        m = re.match(r"^\s*(\d{1,2})-([A-Z][a-z]{2})(?:-\d{2})?\s+(.*)$", line)
        if not m:
            continue
        tok = m.group(3).split()
        if len(tok) < 11 or not all(NUM.match(t) for t in tok[:11]):
            continue
        if m.group(2) not in MONTHS:
            continue
        near = []
        for k in (-1, 0, 1):   # one year at a time: 29-Feb only exists in the leap year
            try:
                near.append(dt.date(hint.year + k, MONTHS.index(m.group(2)) + 1, int(m.group(1))))
            except ValueError:
                pass
        if not near:
            continue
        day = min(near, key=lambda x: abs((x - hint).days))
        if abs((day - hint).days) > 7:
            continue
        v = [num(t) for t in tok[:11]]
        buy, sell, net, total = (round(x * 1000) for x in v[6:10])
        if abs((buy - sell) - net) > 5000:
            continue
        iso = day.isoformat()
        if iso not in out:
            out[iso] = {"mkt": {"buy": buy, "sell": sell, "net": net, "total": total, "board_value": None},
                        "psei": {"close": v[3], "pct": v[5], "chg": v[4]}, "n": 0, "stocks": {}, "src": "weekly"}
    return out, week_net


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
    ap.add_argument("--since", help="also fill every weekday from this date (YYYY-MM-DD) from the weekly reports")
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
        # a day filled from the weekly report has no per-stock figures: ask for its daily report again
        if d.isoformat() in days and days[d.isoformat()].get("src") != "weekly":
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
    wanted = set(want)
    if a.since:
        d = dt.date.fromisoformat(a.since)
        while d <= today:
            if d.weekday() < 5:
                wanted.add(d)
            d += dt.timedelta(days=1)
    gaps = sorted(d for d in wanted if d.isoformat() not in days)
    seen: set = set()
    missing, unchecked, mismatched = [], [], []
    for d in gaps:
        key = d.isocalendar()[:2]
        if key in seen:
            continue
        seen.add(key)
        try:
            wk = fetch_weekly(d)
        except Exception as e:  # noqa: BLE001
            print(f"weekly report for {key}: {e}")
            missing.append(key)
            continue
        if wk is None:
            print(f"weekly report for {key}: none posted")
            missing.append(key)
            continue
        text = to_text(wk)
        got, week_net = parse_weekly(text, d)
        ytd = ytd_net(text)
        if got and ytd is not None and max(got) >= (blob.get("pse_ytd") or {}).get("d", ""):
            blob["pse_ytd"] = {"d": max(got), "net": ytd}
        total = sum(x["mkt"]["net"] for x in got.values())
        if not got:
            print(f"weekly report for {key}: table did not parse")
            missing.append(key)
        elif week_net is None:
            unchecked.append(key)
        elif abs(total - week_net) > 10000:
            print(f"weekly report for {key}: daily rows sum to {total:,}, report says {week_net:,}; week not stored")
            mismatched.append(key)
            continue
        added = [iso for iso in got if iso not in days]
        for iso in added:
            days[iso] = got[iso]
        if added:
            print(f"weekly {key[0]}-wk{key[1]:02d}: +{len(added)} days, week foreign net {total:,} PHP")
        if a.since:
            time.sleep(1)
    if a.since:
        print(f"backfill: {len(seen)} weeks asked, {len(missing)} missing {missing}, {len(mismatched)} mismatched {mismatched}, {len(unchecked)} without a week total {unchecked}")
    ordered = sorted(days)
    for k in ordered[:-KEEP]:
        days[k]["stocks"] = {}
    blob["days"] = {k: days[k] for k in ordered}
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
