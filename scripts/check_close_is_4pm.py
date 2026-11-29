"""
check_close_is_4pm.py -- does CGI's stored daily close still equal the 4 pm ET regular-session close? (23/5 guard)

  ~/cgi-vercel/api/.venv/bin/python -I scripts/check_close_is_4pm.py          # check, print, write ~/.cgi/close_guard.json
  ~/cgi-vercel/api/.venv/bin/python -I scripts/check_close_is_4pm.py --quiet  # same, one summary line

From 6 Dec 2026 US equities trade 23 hours a day. CGI keeps the 4 pm ET close (decided 28 Oct). If a vendor starts folding the
late or overnight session into its daily bar, every equity close shifts quietly. This compares, for the last few sessions, the
stored close with Yahoo's last regular-session minute (the bar 15:59-16:00 ET). The closing cross can differ from that last
minute by a few basis points, so a single name off is noise; PROBLEM_NAMES or more names off by more than TOL is a problem.
Read-only on prices. Zero tokens. cgi_health.py reads the JSON; cgi_repair.py runs this at each slot.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")
API_DIR = os.path.expanduser("~/cgi-vercel/api")
OUT = os.path.expanduser("~/.cgi/close_guard.json")
TABLE = "cmon-stage-backend-price-history"
NAMES = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV", "XLY", "SMH", "GLD", "TLT"]
SESSIONS = 5
TOL = 0.003          # 0.30%: the closing cross vs the last regular minute is normally a few bp for these liquid ETFs
PROBLEM_NAMES = 3


def judge(stored: dict, minute: dict) -> dict:
    """Pure. stored/minute: {symbol: {date: close}}. Compares dates both hold."""
    rows, off_names = [], set()
    for sym, s in stored.items():
        m = minute.get(sym, {})
        for d in sorted(set(s) & set(m)):
            gap = s[d] / m[d] - 1
            rows.append({"symbol": sym, "date": d, "stored": s[d], "minute_1600": m[d], "gap_pct": round(100 * gap, 3)})
            if abs(gap) > TOL:
                off_names.add(sym)
    compared = sorted({r["symbol"] for r in rows})
    problem = len(off_names) >= PROBLEM_NAMES
    detail = (f"{len(off_names)} of {len(compared)} names have a stored close more than {TOL:.2%} from the 4 pm minute: "
              f"{', '.join(sorted(off_names))}" if off_names else f"all {len(compared)} names match the 4 pm close")
    return {"problem": problem, "detail": detail, "off": sorted(off_names), "compared": compared, "rows": rows}


def stored_closes(sym: str, n: int) -> dict:
    import boto3
    ddb = boto3.client("dynamodb", region_name=os.environ.get("AWS_REGION", "ap-southeast-1"))
    r = ddb.query(TableName=TABLE, KeyConditionExpression="#s = :s", ExpressionAttributeNames={"#s": "symbol"},
                  ExpressionAttributeValues={":s": {"S": sym}}, ScanIndexForward=False, Limit=n)
    out = {}
    for i in r.get("Items", []):
        c = i.get("close")
        if c:
            out[i["date"]["S"]] = float(next(iter(c.values())))
    return out


def minute_closes(sym: str) -> dict:
    """{date: close of the last regular-session minute} from Yahoo 1-minute bars (kept about 7 days)."""
    import yfinance as yf
    df = yf.Ticker(sym).history(period="7d", interval="1m", prepost=False)
    out = {}
    if df is None or df.empty:
        return out
    idx = df.index.tz_convert("America/New_York")
    for d in sorted(set(idx.date)):
        mins = idx.hour * 60 + idx.minute
        day = df[(idx.date == d) & (mins <= 15 * 60 + 59)]
        # only a full session whose minute data reaches 15:59: half days (13:00 close) and gaps in Yahoo's minute feed
        # (27 Nov 2026 stopped at 12:45) cannot be compared and are skipped
        if len(day) and (day.index[-1].tz_convert("America/New_York").hour, day.index[-1].tz_convert("America/New_York").minute) == (15, 59):
            out[d.isoformat()] = float(day["Close"].iloc[-1])
    return out


def main(argv: list[str]) -> int:
    stored, minute, errors = {}, {}, []
    for sym in NAMES:
        try:
            stored[sym] = stored_closes(sym, SESSIONS + 2)
            minute[sym] = minute_closes(sym)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{sym}: {type(exc).__name__} {str(exc)[:60]}")
    res = judge(stored, minute)
    res.update({"checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "errors": errors})
    if len(res["compared"]) < 6:
        res["problem"] = True
        res["detail"] = f"could only compare {len(res['compared'])} of {len(NAMES)} names ({'; '.join(errors)[:120]})"
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(res, open(OUT, "w"), indent=1)
    print(("PROBLEM: " if res["problem"] else "ok: ") + res["detail"])
    if "--quiet" not in argv:
        for r in res["rows"]:
            mark = "!" if abs(r["gap_pct"]) > 100 * TOL else " "
            print(f" {mark} {r['symbol']:4} {r['date']}  stored {r['stored']:<10g} 4pm minute {r['minute_1600']:<10g} {r['gap_pct']:+.3f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
