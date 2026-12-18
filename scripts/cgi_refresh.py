"""
cgi_refresh.py -- the deterministic half of the daily manual-series refresh.

WHY THIS EXISTS

The refresh routine has to be an LLM session, because the symbols it keeps
current come from TradingView and TradingView has no server-side API -- it is
reachable only through an MCP, and only a model can call one. That makes the
routine the one part of CGI that stops when the token budget does, which it
did on 2026-10-01.

Tokens cannot be removed from the loop, but almost everything the loop does
is deterministic: read the worklist, decide what is genuinely new, post it,
report. Only the fetch needs the model. So the model now runs two commands
and makes the MCP calls in between, instead of reasoning its way through
fifty-six symbols.

  plan   -- print the symbols that need a source check, with their tickers
  referee-- print the ~15 benchmarks to fetch from TradingView as a second source
  apply  -- read fetched bars on stdin, post only what is new, heartbeat (with "_referee" bars, if fetched)

  lists plan             -- compare /api/watchlists with what was last written to the three
                            TradingView lists; print remove/add only for lists that differ
  lists done ID=HASH ... -- record that those lists were written (refuses if the API moved)
  lists verify           -- weekly: stdin {id: [symbols TradingView holds]}; reports drift

USAGE (from the scheduled task)

  python3 scripts/cgi_refresh.py plan
  # ... model fetches each listed ticker via the TradingView MCP ...
  echo '{"HIGQ": [["2026-10-01", 41]], ...}' | python3 scripts/cgi_refresh.py apply

`apply` takes {SYMBOL: [[ISO date, value], ...]} -- whatever was fetched,
including bars we already hold. It works out what is new; the API rejects
anything at or before the last stored row anyway, so re-sending is safe.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

# Through VERCEL, not Render. This routine runs on the user's own machine, and the networks
# that machine sits on sinkhole *.onrender.com (DNS answers with a private 192.168.x address)
# while vercel.app stays reachable. The first weekday run, 2026-10-05, failed with "Network
# is unreachable" on every call and wrote no heartbeat. Every endpoint used here has a
# same-origin proxy under web/app/api: /api/freshness, /api/freshness/heartbeat,
# /api/series/<symbol> and /api/watchlists.
API = os.environ.get("CGI_API_URL", "https://cgi-vercel.vercel.app").rstrip("/")
TIMEOUT = 180
MAX_ROWS_PER_CALL = 24          # the endpoint's own cap


def _get(path: str) -> dict:
    with urllib.request.urlopen(f"{API}{path}", timeout=TIMEOUT) as r:
        return json.loads(r.read().decode())


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{API}{path}", method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode())


# Days between checks, by cadence. A series is re-checked when its source
# could plausibly have published again -- not when our copy got old.
#
# The difference matters enormously. PHCBBS has been CORRECT and 243 days
# old since BSP stopped publishing; judged on the age of our data it is
# overdue every day forever, and the routine would fetch all 56 symbols
# daily to learn nothing. Judged on when we last ASKED the source, it is
# checked once a month like any other monthly series.
#
# That is the difference between ~56 fetches a day and ~12.
# Weekly was 7: a weekly bar that was still forming when we asked (Fri) was recorded as "asked", so the next ask came a
# week later and the PH yields sat 2 weeks behind (2026-10-13). Weekly series are 5 cheap fetches; ask every other day.
CHECK_EVERY_DAYS = {"daily": 1, "weekly": 2, "monthly": 31,
                    "quarterly": 92, "annual": 366, "unknown": 7}

# ...but "once a month since we last asked" can miss a print by a whole month: ISM services was asked on
# 2026-10-03, printed on 2026-10-05, and would not have been asked again until ~2026-11-03. So each series is
# matched to its release calendar: while its NEXT print is normally due it is checked every run until it lands,
# then it goes quiet. The 31/92-day rule above stays as the backstop for anything that misses its window.
#
# Windows are (first, last) days after the NEXT period's stamp date (a September print is stamped 2026-09-01),
# taken from each source's usual schedule with a few days' margin either side. Policy rates move only at
# meetings, so they are asked weekly (see plan()) instead of waiting for the monthly backstop.
RELEASE_WINDOW = {
    # US surveys
    "ISM_MFG_PMI": (29, 36), "ISM_MFG_PRICES": (29, 36),          # 1st business day of next month
    "ISM_SVC_ACTIVITY": (31, 38), "ISM_SVC_PRICES": (31, 38),     # 3rd business day of next month
    "CHALLENGER": (29, 40),                                       # first week of next month
    # CPI
    "KR_CPI_YOY": (29, 35),   # 1st-2nd of next month
    "EU_CPI_YOY": (28, 35),   # flash, last day of the month / 1st of next
    "PH_CPI_YOY": (32, 39),   # ~5th of next month
    "CN_CPI_YOY": (36, 45),   # ~9th-11th of next month
    "GB_CPI_YOY": (44, 53),   # ~3rd Wednesday of next month
    "JP_CPI_YOY": (46, 55),   # ~3rd Friday of next month
    # Money and credit
    "JP_M2": (36, 43), "JP_LOAN_GROWTH_YOY": (36, 43),            # ~8th-10th of next month
    "CN_M2": (37, 48), "CN_LOAN_GROWTH_YOY": (37, 48),            # ~10th-15th of next month
    "EU_M2": (54, 63), "EU_LOAN_GROWTH_YOY": (54, 63),            # ~27th-29th of next month
    "GB_M2": (56, 64),                                            # ~end of next month
    "PH_M2": (54, 64), "PH_LOANS_PRIVATE": (54, 64),              # ~end of next month
    "KR_M2": (68, 82), "KR_LOANS_PRIVATE": (68, 82),              # ~mid month+2
    # Central bank balance sheets
    "CN_CB_ASSETS": (48, 66), "KR_CB_ASSETS": (68, 82),
    # GDP (quarterly; next stamp = 3 months on)
    "CN_GDP_YOY": (44, 53),   # ~mid month after quarter end
    "KR_GDP_YOY": (51, 60),   # advance, ~4 weeks after quarter end
    "EU_GDP_YOY": (57, 65),   # flash, ~30 days after quarter end
    "PH_GDP_YOY": (63, 72),   # ~5-6 weeks after quarter end
    "GB_GDP_YOY": (70, 80), "JP_GDP_YOY": (70, 80),               # ~mid second month after quarter end
}


def _in_release_window(sym: str, ours_date: str | None, today: dt.date, cadence: str = "monthly") -> bool:
    win = RELEASE_WINDOW.get(sym)
    if not win or not ours_date:
        return False
    d = dt.date.fromisoformat(ours_date).replace(day=1)
    months = 3 if cadence == "quarterly" else 1
    y, m = divmod(d.month - 1 + months, 12)
    next_stamp = dt.date(d.year + y, m + 1, 1)
    return win[0] <= (today - next_stamp).days <= win[1]


def _state() -> dict:
    """Per-symbol record of when we last asked the source, from the heartbeat."""
    try:
        return (_get("/api/freshness").get("refresh_routine") or {}).get("ran_detail") or {}
    except Exception:  # noqa: BLE001 -- no state means check everything, which is safe
        return {}


# ── Release calendar (rates, inflation, GDP for the Countries page countries) ───────────────────────────────────────
# TradingView's economic calendar looks ~31 days ahead and carries the ticker of every series it releases. Once a week the
# routine reads it and posts compact rows to /api/country_calendar (the API classifies and validates). plan() then uses the
# stored rows: a series whose release has PASSED and is not loaded is due now; one whose next release is still ahead is left
# alone until then. Series the calendar does not list keep the old cadence rules and RELEASE_WINDOW. Found 2026-10-27: PH's
# policy rate sat at 5.0% for 5 days after the 22 Oct hike because it was only asked monthly.
CAL_COUNTRIES = "PH,CN,JP,KR,GB,EU,IN,ID,TW,HK,SG,MY,VN,AU,CA,CH,BR,MX,ZA,US"   # US: the API keeps only GDP/CPI rows, as the consensus history (api/us_consensus.py)
CAL_REFRESH_DAYS = 6
CAL_ROW = "[country, date, title, indicator, category, period, previous, forecast, importance, ticker, actual]"


def _period_stamp(kind: str, release: dt.date) -> str:
    """Date stamp the stored series should reach once this release is loaded. Keep in step with
    api/country_calendar._period_stamp (a test compares them)."""
    if kind == "rate":
        return release.replace(day=1).isoformat()
    if kind == "gdp":
        ends = [m for m in (3, 6, 9, 12) if m < release.month]
        return (dt.date(release.year, ends[-1], 1) if ends else dt.date(release.year - 1, 12, 1)).isoformat()
    return (release.replace(day=1) - dt.timedelta(days=1)).replace(day=1).isoformat()


# TradingView stamps events in UTC. A release at 23:30 UTC on the 19th is the 20th in Tokyo, so the calendar uses the country's
# own date (a fixed offset; an hour of daylight-saving error cannot move a release across midnight in practice).
CAL_UTC_OFFSET = {"PH": 8, "CN": 8, "HK": 8, "SG": 8, "MY": 8, "TW": 8, "JP": 9, "KR": 9, "VN": 7, "ID": 7, "IN": 5.5, "AU": 11,
                  "GB": 0, "EU": 1, "CH": 1, "ZA": 2, "CA": -4, "MX": -6, "BR": -3, "US": -4}


def localize_calendar_row(row: list) -> list:
    """Row date -> the country's local calendar date (YYYY-MM-DD). A date without a time is left as it is."""
    try:
        country, stamp = row[0], str(row[1])
        if "T" not in stamp:
            return row
        utc = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        local = utc + dt.timedelta(hours=CAL_UTC_OFFSET.get(country, 0))
        return [row[0], local.date().isoformat()] + list(row[2:])
    except (IndexError, ValueError, TypeError):
        return row


def _calendar() -> dict:
    try:
        return _get("/api/country_calendar")
    except Exception:  # noqa: BLE001 -- no calendar means the old rules apply, which is safe
        return {"at": None, "rows": []}


# The ISM Services headline PMI has no TradingView ticker, only calendar rows, so it is read from the calendar this routine
# already fetches and posted like any other series. The day window covers the release plus a week's margin.
ISM_SVC_WINDOW = (31, 45)


def ism_services_rows(cal_rows: list) -> list[list]:
    """[[YYYY-MM-01, value]] for each printed US "ISM Services PMI" calendar row ([country, date, title, ..., period@5, ..., actual@10])."""
    out = {}
    for row in cal_rows:
        try:
            if row[0] != "US" or row[2] != "ISM Services PMI" or row[10] is None:
                continue
            stamp = dt.datetime.strptime(str(row[5]).replace(".", ""), "%b %Y").date()
            value = float(row[10])
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        if 0 < value < 100:
            out[stamp.isoformat()] = value
    return [[d, out[d]] for d in sorted(out)]


def ism_services_due(last: str | None, today: dt.date) -> bool:
    """True while the next headline print is normally out and we do not hold it yet."""
    if not last:
        return False
    d = dt.date.fromisoformat(last)
    nxt = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    return ISM_SVC_WINDOW[0] <= (today - nxt).days <= ISM_SVC_WINDOW[1]


def _ism_services_last() -> str | None:
    try:
        return next((r["last_date"] for r in _get("/api/series")["external"] if r["symbol"] == "ISM_SVC_PMI"), None)
    except Exception:  # noqa: BLE001 -- unknown means the weekly calendar fetch picks it up
        return None


def calendar_due(cal: dict, today: dt.date) -> bool:
    # A US CPI or GDP-advance print is within 4 days and its consensus is not stored yet: TradingView posts it only a few days
    # ahead, so fetch again (the figure is pre-registered before the release, never after).
    if cal.get("us_forecast_missing"):
        return True
    at = cal.get("at")
    if not at:
        return True
    try:
        return (today - dt.date.fromisoformat(at[:10])).days >= CAL_REFRESH_DAYS
    except ValueError:
        return True


def calendar_say(sym: str, ours: str | None, cal_rows: list[dict], today: dt.date) -> tuple[str, str] | None:
    """('due', why) when a release for this series has passed and is not loaded; ('wait', why) when its next release is
    still ahead and nothing passed is outstanding; None when the calendar says nothing about the series."""
    evs = [r for r in cal_rows if r.get("series") == sym]
    if not evs:
        return None
    due = []
    for r in evs:
        try:
            d = dt.date.fromisoformat(r["date"])
        except (KeyError, ValueError):
            continue
        # forced for 10 days after the release only: a source that never posts the print must not be asked daily forever
        if d <= today and (today - d).days <= 10 and (ours is None or ours < _period_stamp(r.get("kind", ""), d)):
            due.append((d, r))
    if due:
        d, r = max(due, key=lambda x: x[0])
        return "due", f"released {d.isoformat()} ({r.get('title', '')[:40]}), we hold {ours}"
    nxt = sorted(r["date"] for r in evs if r.get("date", "") > today.isoformat())
    return ("wait", f"next release {nxt[0]}") if nxt else None


def calendar_plan() -> int:
    cal, today = _calendar(), dt.date.today()
    print(json.dumps({"calendar_stored_at": cal.get("at"), "rows_stored": len(cal.get("rows", [])), "fetch_now": calendar_due(cal, today) or ism_services_due(_ism_services_last(), today),
                      "fetch_with": "mcp-tv-get-economic-calendar", "countries": CAL_COUNTRIES,
                      "date_from": (today - dt.timedelta(days=7)).isoformat(), "date_to": (today + dt.timedelta(days=31)).isoformat(), "min_importance": 0,
                      "also_for_philippines": {"countries": "PH", "min_importance": -1, "same_dates": True,
                                               "why": "the Philippines tab tracks PMI, core inflation, m/m, industrial production, remittances and reserves, which TradingView rates below medium importance; add these rows to the same _calendar list (duplicates are dropped by the API)"},
                      "send_in_apply_as": f'"_calendar": [{CAL_ROW}, ...]  # one row per event, fields copied exactly, no filtering: the API classifies',
                      "note": "date_from is a week back so a release that just printed can be checked against what CGI holds, and so the US actual is stored. The last field is the event's actual (null before it prints). TradingView lags official releases; the window is ~31 days; do not invent rows. Large results are saved to a file: build the rows from that file with a script, do not retype them."}, indent=1))
    return 0


# ── BSP decision notes ──────────────────────────────────────────────────────
# The BSP's site refuses scripts, so what the Monetary Board said is read by the model from TradingView. This only decides WHEN:
# a meeting 0-10 days old with no stored note makes `plan` print a "bsp_note_due" item; otherwise nothing, so quiet days cost no tokens.
# Keep BSP_MEETINGS in step with api/release_calendar._BSP (bsp.gov.ph schedule; 2027 not published yet).
BSP_MEETINGS = ["2026-02-19", "2026-04-23", "2026-06-18", "2026-08-27", "2026-10-22", "2026-12-17"]
BSP_NOTE_WINDOW_DAYS = 10


def bsp_note_due(today: dt.date, note_dates: list[str], meetings: list[str] = BSP_MEETINGS) -> dict | None:
    """The newest meeting 0-10 days old that has no note within a day of it, or None."""
    for d in sorted(meetings, reverse=True):
        try:
            age = (today - dt.date.fromisoformat(d)).days
        except ValueError:
            continue
        if not 0 <= age <= BSP_NOTE_WINDOW_DAYS:
            continue
        if any(abs((dt.date.fromisoformat(n[:10]) - dt.date.fromisoformat(d)).days) <= 1 for n in note_dates):
            return None
        return {"meeting": d, "age_days": age}
    return None


def bsp_plan_item(today: dt.date) -> dict | None:
    try:
        notes = [n["date"] for n in (_get("/api/ph").get("bsp") or {}).get("notes", [])]
    except Exception as exc:  # noqa: BLE001
        print(f"# bsp: could not read stored notes ({type(exc).__name__}); skipping", file=sys.stderr)
        return None
    due = bsp_note_due(today, notes)
    if not due:
        return None
    return {**due,
            "do": ("TradingView (verified 2026-11-02): mcp-tv-get-news with symbol ECONOMICS:PHINTR, limit 5; take the Trading Economics headline "
                   "dated the meeting day (e.g. 'Philippine Central Bank Hikes Interest Rate to 5.5%'); read it with mcp-tv-get-news-story "
                   "(parameter: id, e.g. te_news:594086:0). Rate, change and decision come from its first sentence; lines = 1-3 of the other "
                   "sentences (inflation outlook, risks, activity), each under 160 characters, copied or shortened, not added to. "
                   "source_url = the headline's link. If no story is dated the meeting day yet, skip: this item returns tomorrow."),
            "send_in_apply_as": '"_bsp_notes": [{"date": "YYYY-MM-DD", "decision": "hike|cut|hold", "rate": 5.5, "change_bp": 50, '
                                '"lines": ["..."], "source_url": "https://..."}]',
            "note": "decision/rate/change must agree with PH_POLICY_RATE; if the story is not found yet, skip: this item returns tomorrow"}


def clean_bsp_post(rows) -> list[dict]:
    """Same limits as api/ph_data.clean_bsp_notes, so a bad row is dropped here with a reason rather than refused by the API."""
    out = []
    for r in rows if isinstance(rows, list) else []:
        try:
            dec = str(r["decision"]).lower()
            rate, bp = float(r["rate"]), float(r["change_bp"])
            dt.date.fromisoformat(str(r["date"])[:10])
        except (KeyError, TypeError, ValueError):
            continue
        if dec not in ("hike", "cut", "hold") or not 0 <= rate <= 25 or abs(bp) > 300:
            continue
        if (dec == "hold") != (bp == 0) or (dec == "hike" and bp < 0) or (dec == "cut" and bp > 0):
            continue                      # decision word and sign of the change must agree
        lines = [str(x).strip()[:160] for x in (r.get("lines") or []) if str(x).strip()][:3]
        url = str(r.get("source_url") or "")
        out.append({"date": str(r["date"])[:10], "decision": dec, "rate": rate, "change_bp": int(bp), "lines": lines,
                    "source_url": url if url.startswith("https://") else ""})
    return out


def meeting_due(sym: str, ours: str | None, today: dt.date, meetings: list[str] = BSP_MEETINGS) -> str | None:
    """Why the PH policy rate must be checked now: a BSP meeting 0-10 days old whose month we do not hold yet (else None).
    Independent of the TradingView calendar: PH sat at 5.50% after the 17 Dec 2026 hike because the posted calendar had no row
    for the meeting and the weekly safety check was not due until 22 Dec (found 2026-12-18)."""
    if sym != "PH_POLICY_RATE":
        return None
    for d in sorted(meetings, reverse=True):
        try:
            md = dt.date.fromisoformat(d)
        except ValueError:
            continue
        if 0 <= (today - md).days <= BSP_NOTE_WINDOW_DAYS and (ours is None or ours < md.replace(day=1).isoformat()):
            return f"BSP meeting {d} has passed and we hold {ours}"
    return None


def plan() -> int:
    """What to fetch. Everything else the model would have had to work out."""
    f = _get("/api/freshness")
    checked = _state()
    cal = _calendar()
    today = dt.date.today()
    out, skipped = [], 0
    for r in f["manual"]["series"]:
        sym = r["symbol"]
        said = calendar_say(sym, r.get("ours_date"), cal.get("rows", []), today)
        weekly_ok = sym.endswith("_POLICY_RATE") and checked.get(sym, {}).get("at") and \
            (today - dt.date.fromisoformat(checked[sym]["at"])).days < 7
        mdue = meeting_due(sym, r.get("ours_date"), today)
        if mdue and not (said and said[0] == "due"):
            if checked.get(sym, {}).get("at") == today.isoformat():
                skipped += 1            # already asked today and the source did not have it yet
                continue
            out.append({"symbol": sym, "fetch": r["source_symbol"], "we_hold": r["ours_date"], "cadence": r["cadence"], "why": mdue})
            continue
        if said and said[0] == "due":
            if checked.get(sym, {}).get("at") == today.isoformat():
                skipped += 1            # already asked today and the source did not have it yet
                continue
            out.append({"symbol": sym, "fetch": r["source_symbol"], "we_hold": r["ours_date"], "cadence": r["cadence"], "why": said[1]})
            continue
        if said and said[0] == "wait" and (weekly_ok or not sym.endswith("_POLICY_RATE")):
            skipped += 1                # its next release is still ahead; policy rates also get the weekly safety check below
            continue
        every = CHECK_EVERY_DAYS.get(r.get("cadence") or "unknown", 7)
        if sym.endswith("_POLICY_RATE"):
            every = min(every, 7)   # a rate move can land any week; asked monthly, PH sat at 5.0% for 5 days after the 22 Oct hike (found 2026-10-27)
        last = checked.get(sym, {}).get("at")
        if r["action"] != "load" and last and not _in_release_window(sym, r.get("ours_date"), today, r.get("cadence") or "monthly"):
            try:
                if (today - dt.date.fromisoformat(last)).days < every:
                    skipped += 1
                    continue
            except ValueError:
                pass
        out.append({"symbol": sym, "fetch": r["source_symbol"],
                    "we_hold": r["ours_date"], "cadence": r["cadence"]})
    result = {"api": API, "n": len(out), "skipped_checked_recently": skipped, "fetch": out}
    bsp = bsp_plan_item(today)
    if bsp:
        result["bsp_note_due"] = bsp
    print(json.dumps(result, indent=1))
    if not out:
        print("\n# nothing due -- still run `apply` with {} to record the heartbeat",
              file=sys.stderr)
    return 0


# The referee: ~15 benchmarks the morning run also fetches from TradingView (a second vendor), sent with the
# heartbeat and compared server-side against what is stored (/api/freshness -> "referee"). Symbols are the
# verified ones from api/tv_symbols; keep in step with REFEREE in api/freshness.py.
REFEREE = {
    "SPX": "TVC:SPX", "DJI": "TVC:DJI", "IXIC": "NASDAQ:IXIC", "RUT": "TVC:RUT", "SPY": "AMEX:SPY",
    "QQQ": "NASDAQ:QQQ", "DBA": "AMEX:DBA", "UUP": "AMEX:UUP", "MAGS": "CBOE:MAGS", "VIX": "TVC:VIX",
    "USOIL": "NYMEX:CL1!", "XAUUSD": "COMEX:GC1!", "NATGAS": "NYMEX:NG1!", "US10Y": "TVC:US10Y", "USDJPY": "FX:USDJPY",
}


def _trade_date(t: int) -> str:
    """TradingView stamps a daily bar at its session OPEN. Futures, FX and Treasury sessions open the evening
    before (18:00 ET), so the trading date is the New York date 8 hours after the stamp."""
    from zoneinfo import ZoneInfo
    return dt.datetime.fromtimestamp(int(t) + 8 * 3600, ZoneInfo("America/New_York")).date().isoformat()



def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    """n-th weekday (Mon=0) of a month; n=-1 is the last one."""
    if n > 0:
        d = dt.date(year, month, 1)
        d += dt.timedelta(days=(weekday - d.weekday()) % 7)
        return d + dt.timedelta(weeks=n - 1)
    d = dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=1) if d.weekday() == 5 else d + dt.timedelta(days=1) if d.weekday() == 6 else d


def _easter(year: int) -> dt.date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return dt.date(year, month, day + 1)


def us_holidays(year: int) -> set:
    """US exchange holidays (NYSE/CME full-day closures or no-settlement days), by rule."""
    return {
        _observed(dt.date(year, 1, 1)), _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3),
        _easter(year) - dt.timedelta(days=2), _nth_weekday(year, 5, 0, -1), _observed(dt.date(year, 6, 19)),
        _observed(dt.date(year, 7, 4)), _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4),
        _observed(dt.date(year, 12, 25)),
    }


def next_trading_day(d: dt.date) -> dt.date:
    n = d + dt.timedelta(days=1)
    while n.weekday() >= 5 or n in us_holidays(n.year):
        n += dt.timedelta(days=1)
    return n


def futures_rows(bars: list, now_et: dt.datetime) -> list[list]:
    """Finished futures days from TradingView's RAW bars [[t, close], ...] (t exactly as returned).

    TradingView stamps a futures bar at its session OPEN (18:00 ET the evening before), so the trading date is the New
    York date 8 hours later (_trade_date). A trading date D is final from 17:00 ET on D itself; the bar still forming at
    run time has a LATER trading date and must never be stored as a close. Weekend dates are dropped."""
    final = now_et.date() if (now_et.hour, now_et.minute) >= (17, 30) else now_et.date() - dt.timedelta(days=1)
    out: dict[str, float] = {}
    for b in bars:
        try:
            d = _trade_date(b[0])
            v = float(b[1])
        except (TypeError, ValueError, IndexError):
            continue
        day = dt.date.fromisoformat(d)
        if day.weekday() >= 5:
            continue
        # A US holiday (Thanksgiving, MLK, ...) has no CME settlement: TradingView keeps that bar open and folds the next
        # day's trading into it. It is final only once the next trading day is final (26 Nov 2026: stored mid-session).
        if day in us_holidays(day.year) and next_trading_day(day) > final:
            continue
        if day <= final:
            out[d] = v
    return sorted([d, v] for d, v in out.items())


def referee_plan() -> int:
    print(json.dumps({"fetch_with": "mcp-tv-get-ohlcv interval=1D count=5",
                      "send_in_apply_as": '"_referee": {SYMBOL: [[t, c], ...]}',
                      "symbols": REFEREE}, indent=1))
    return 0


def apply_() -> int:
    """Post what is genuinely new, then report. Never invents a bar."""
    try:
        fetched = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        print(f"stdin was not JSON: {exc}", file=sys.stderr)
        return 2

    raw_ref = fetched.pop("_referee", None) or {}
    cal_rows = fetched.pop("_calendar", None)
    cal_note = ""
    if isinstance(cal_rows, list) and cal_rows:
        cal_rows = [localize_calendar_row(r) if isinstance(r, list) else r for r in cal_rows]
        ism = ism_services_rows(cal_rows)
        if ism:
            fetched["ISM_SVC_PMI"] = ism   # posted below with the other series; the API skips dates it already holds
        try:
            res = _post("/api/country_calendar", {"rows": cal_rows})
            rep = res.get("report", {})
            cal_note = f"calendar: {rep.get('kept', '?')} of {rep.get('received', '?')} rows kept"
        except urllib.error.HTTPError as exc:
            cal_note = f"calendar FAILED: HTTP {exc.code} {exc.read().decode()[:120]}"
        except Exception as exc:  # noqa: BLE001
            cal_note = f"calendar FAILED: {type(exc).__name__} {exc}"
    bsp_rows = fetched.pop("_bsp_notes", None)
    if isinstance(bsp_rows, list) and bsp_rows:
        good = clean_bsp_post(bsp_rows)
        if not good:
            cal_note += (" | " if cal_note else "") + "bsp note FAILED: no valid row (decision word, sign of change, rate)"
        else:
            try:
                res = _post("/api/ph/bsp_notes", {"notes": good})
                cal_note += (" | " if cal_note else "") + f"bsp notes: {res.get('report', {}).get('kept', '?')} stored"
            except urllib.error.HTTPError as exc:
                cal_note += (" | " if cal_note else "") + f"bsp note FAILED: HTTP {exc.code} {exc.read().decode()[:120]}"
            except Exception as exc:  # noqa: BLE001
                cal_note += (" | " if cal_note else "") + f"bsp note FAILED: {type(exc).__name__} {exc}"
    referee = {}
    for sym, bars in raw_ref.items():
        if sym in REFEREE and isinstance(bars, list):
            try:
                referee[sym] = [[_trade_date(b[0]), float(b[1])] for b in bars[-5:]]
            except (TypeError, ValueError, IndexError):
                print(f"referee: could not read bars for {sym}", file=sys.stderr)

    # Futures arrive as raw bars under "_futures" and are dated here, never by the model: see futures_rows().
    from zoneinfo import ZoneInfo
    now_et = dt.datetime.now(ZoneInfo("America/New_York"))
    for sym, bars in (fetched.pop("_futures", None) or {}).items():
        rows_f = futures_rows(bars, now_et) if isinstance(bars, list) else []
        if rows_f:
            fetched[sym] = rows_f
            # The same finished bars referee what we already hold (no extra TradingView call): a close stored while its
            # bar was still forming shows up as a mismatch the next morning and the Mac repair job corrects it.
            referee.setdefault(sym, rows_f[-5:])

    held = {r["symbol"]: r["ours_date"]
            for r in _get("/api/freshness")["manual"]["series"]}

    checked = _state()
    today = dt.date.today().isoformat()
    updated, current, failed = [], [], []
    for sym, bars in sorted(fetched.items()):
        # Record that we ASKED, and what the source said, whether or not
        # anything was new. This is what stops a correct-but-old series
        # being re-fetched every day.
        newest = max((d for d, _ in bars), default=None)
        checked[sym] = {"at": today, "source_newest": newest}
        last = held.get(sym)
        rows = sorted(
            ({"date": d, "value": float(v)} for d, v in bars
             if last is None or d > last),
            key=lambda r: r["date"],
        )
        if not rows:
            current.append(sym)
            continue
        try:
            for i in range(0, len(rows), MAX_ROWS_PER_CALL):
                res = _post(f"/api/series/{sym}", {"rows": rows[i:i + MAX_ROWS_PER_CALL]})
            updated.append(f"{sym}->{res['last_date_after']}({res['written']})")
        except urllib.error.HTTPError as exc:
            failed.append(f"{sym}: HTTP {exc.code} {exc.read().decode()[:90]}")
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{sym}: {type(exc).__name__} {exc}")

    summary = (f"{len(updated)} updated, {len(current)} already current, "
               f"{len(failed)} failed")
    if updated:
        summary += " | " + ", ".join(updated[:12])
    if cal_note:
        summary += " | " + cal_note
    if failed:
        summary += " | FAILED: " + "; ".join(failed[:5])

    # The heartbeat records that the routine RAN, not that everything
    # succeeded -- a run that found three failures is still a live routine,
    # and the failures are reported separately. Only a run that never
    # happens should read as dead.
    try:
        _post("/api/freshness/heartbeat", {"summary": summary, "checked": checked, "referee": referee})
    except Exception as exc:  # noqa: BLE001
        print(f"heartbeat failed: {exc}", file=sys.stderr)

    print(summary)
    for f_ in failed:
        print("  FAIL", f_, file=sys.stderr)
    return 1 if failed else 0


# ── TradingView list sync: write only on change ─────────────────────────────
#
# The three CGI watchlists change a few times a month, so the routine must not re-write
# them daily. The API cannot see TradingView, so this keeps a small local record of what
# was LAST WRITTEN and diffs the API's desired lists against it: nothing changed means no
# TradingView call at all. The model only runs the remove/add arrays printed here.
#
# The tools do not replace a list, so a rewrite is remove(everything we last wrote) then
# add(desired) -- not atomic, which is why `verify` exists: weekly, the model reads the lists
# back and drift (a manual edit, an interrupted rewrite) is caught and repaired.
STATE_PATH = pathlib.Path(os.environ.get("CGI_LISTS_STATE", "~/.cgi/tv_lists_state.json")).expanduser()


def _lists_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def _save_lists_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=1))


def _hash(symbols: list[str]) -> str:
    return hashlib.sha1("\n".join(symbols).encode()).hexdigest()[:10]


def diff_lists(desired: dict[str, list[str]], state: dict) -> list[dict]:
    """Pure: per list, what to do. `desired` = {id: symbols}; `state` = {id: {symbols}}."""
    out = []
    for lid, want in desired.items():
        have = (state.get(lid) or {}).get("symbols")
        if have is None:
            out.append({"id": lid, "action": "read_first", "hash": _hash(want),
                        "why": "no record of what was written; get_watchlist, then `lists verify`"})
        elif have == want:
            out.append({"id": lid, "action": "unchanged"})
        else:
            out.append({"id": lid, "action": "rewrite", "hash": _hash(want),
                        "remove": have, "add": want})
    return out


def _desired_lists() -> tuple[dict[str, list[str]], list[str]]:
    """({id: symbols} for lists that exist on TradingView, [names of lists with no id yet]). A list the API describes but whose
    id is null ("CGI · priced" until Arvin approves creating it) is reported, never written and never keyed as "None"."""
    ok, pending = {}, []
    for w in _get("/api/watchlists")["watchlists"]:
        if w.get("watchlist_id") in (None, "", "None"):
            pending.append(w.get("name", "?"))
        else:
            ok[str(w["watchlist_id"])] = w["symbols"]
    return ok, pending


def lists_plan() -> int:
    desired, pending = _desired_lists()
    plan_ = diff_lists(desired, _lists_state())
    changed = [p for p in plan_ if p["action"] != "unchanged"]
    print(json.dumps({"any_change": bool(changed), "lists": plan_, "needs_creation": pending}, indent=1, ensure_ascii=False))
    if not changed:
        print("\n# all lists match what was last written -- no TradingView call needed",
              file=sys.stderr)
    return 0


def lists_done(args: list[str]) -> int:
    """Record that lists were written. Refuses if the API's lists have moved since `plan`, so
    nothing is ever recorded as written that the model was not actually told to write."""
    desired, _ = _desired_lists()
    state, bad = _lists_state(), []
    for a in args:
        lid, _, h = a.partition("=")
        if lid not in desired or _hash(desired[lid]) != h:
            bad.append(lid)
            continue
        state[lid] = {"symbols": desired[lid], "written": dt.date.today().isoformat()}
    _save_lists_state(state)
    if bad:
        print(f"NOT recorded (API changed since plan, or unknown id): {bad} -- re-run `lists plan`",
              file=sys.stderr)
        return 1
    print("recorded:", ", ".join(a.split("=")[0] for a in args))
    return 0


def lists_verify() -> int:
    """stdin {id: [symbols TradingView holds now]}. Records reality, and reports drift."""
    try:
        held = {str(k): v for k, v in json.loads(sys.stdin.read() or "{}").items()}
    except json.JSONDecodeError as exc:
        print(f"stdin was not JSON: {exc}", file=sys.stderr)
        return 2
    desired, _ = _desired_lists()
    state, out = _lists_state(), []
    for lid, now in held.items():
        want = desired.get(lid)
        prior = (state.get(lid) or {}).get("symbols")
        row = {"id": lid, "matches_desired": now == want, "matches_last_written": now == prior}
        if now != want and want is not None:
            row.update(action="rewrite", hash=_hash(want), remove=now, add=want)
        else:
            row["action"] = "none"
        out.append(row)
        state[lid] = {"symbols": now, "verified": dt.date.today().isoformat()}   # reality, not belief
    _save_lists_state(state)
    print(json.dumps({"drift": any(r["action"] != "none" for r in out), "lists": out},
                     indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "referee":
        raise SystemExit(referee_plan())
    if cmd == "plan":
        raise SystemExit(plan())
    if cmd == "calendar":
        raise SystemExit(calendar_plan())
    if cmd == "apply":
        raise SystemExit(apply_())
    if cmd == "lists":
        sub = sys.argv[2] if len(sys.argv) > 2 else ""
        if sub == "plan":
            raise SystemExit(lists_plan())
        if sub == "done":
            raise SystemExit(lists_done(sys.argv[3:]))
        if sub == "verify":
            raise SystemExit(lists_verify())
    raise SystemExit("usage: cgi_refresh.py plan | calendar | apply | lists plan | lists done ID=HASH... | lists verify")
