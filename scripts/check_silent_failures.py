"""check_silent_failures.py -- handoff 20: failures that used to vanish now leave a trace. Temp files only, no network."""
import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
d = tempfile.mkdtemp()
os.environ["EVENTS_FILE"] = os.path.join(d, "events.jsonl")   # before any import that logs

import cgi_health as H  # noqa: E402
import cgi_repair as R  # noqa: E402
import event_fallback as F  # noqa: E402
import events as E  # noqa: E402
import positions_calendar as P  # noqa: E402
import task_watch as W  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     got  {got!r}\n     want {want!r}"))


def health_items():
    lines, amber = [], []
    H.fallback_check(lines, amber)
    return amber


# event log
check("no fallback file -> health says nothing", health_items(), [])
check("a good write leaves no fallback", (E.log_event("x", "y", "info", "t", key="1"), os.path.exists(F.path())), (True, False))
real_open = open


def broken_open(file, *a, **k):
    if str(file).endswith("events.jsonl"):
        raise PermissionError("read-only")
    return real_open(file, *a, **k)


with mock.patch("builtins.open", broken_open):
    out = E.log_event("mirror", "stale", "alert", "x", key="2")
check("failed write still returns False and does not raise", out, False)
rows = real_open(F.path()).read().splitlines()
check("one fallback line with source and kind", (len(rows), rows[0].split("\t")[1:3]), (1, ["mirror", "stale"]))
check("health is told, with the count", health_items(), ["event log write failed 1 times in 48h; see out/events_fallback.log"])
os.remove(F.path())
F.note("x", "y", RuntimeError("old"), now=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=72))
check("a 72h-old failure is ignored", health_items(), [])
real_open(F.path(), "w").close()
check("an empty file is ignored", health_items(), [])
check("fallback itself never raises", F.note("x", "y", RuntimeError("z"), events_file="/proc/nope/events.jsonl"), None)

# repair does not spend Claude tokens on a first sighting
check("repair: data load waits first", R.classify("data load NCFD: load failed in technicals: X", 0)[0], "wait")
check("repair: data load goes to Claude if it persists", R.classify("data load NCFD: load failed", 1)[0], "claude")
check("repair: event log failure waits", R.classify("event log write failed 3 times in 48h", 5)[0], "wait")
lines, amber = [], []
H.extra_sections({"loads": {"n_problems": 1, "checked": 2, "problems": [{"symbol": "NCFD", "detail": "load failed in technicals: boom"}]}}, lines, amber)
check("health shows a data load problem", amber, ["data load NCFD: load failed in technicals: boom"])

# watchdog
s = pathlib.Path(tempfile.mkdtemp())
(s / "a" / "b").mkdir(parents=True)
(s / "a" / "b" / "local_good.json").write_text(json.dumps({"scheduledTaskId": "t", "createdAt": 1}))
(s / "a" / "b" / "local_bad.json").write_text("{not json")
with mock.patch.object(W, "SESSIONS", s):
    W.SKIPPED.clear()
    got = W.sessions()
    check("watchdog: readable session kept", list(got), ["t"])
    check("watchdog: one file counted as skipped", len(W.SKIPPED), 1)
    buf = io.StringIO()
    with mock.patch.object(W, "log_problems", lambda *a: None), mock.patch.object(sys, "argv", ["task_watch.py"]), contextlib.redirect_stdout(buf):
        W.main()
    check("watchdog: prints the skipped line", "skipped 1 unreadable session files" in buf.getvalue(), True)


# calendar
def boom(path):
    raise OSError("unreachable")


with mock.patch.object(P, "fetch_json", boom):
    errs = []
    check("calendar: regime still None", P.current_regime(errs), None)
    check("calendar: says why", (len(errs), errs[0].startswith("regime check skipped (/api/brief: unreachable)")), (1, True))
    check("calendar: old call form still works", P.current_regime(), None)
with mock.patch.object(P, "fetch_json", lambda p: {"sections": [{"name": "regime", "headline": "C1 G2 since"}]}):
    errs = []
    check("calendar: good read adds no error", (P.current_regime(errs), errs), ("C1G2", []))

print("FAILS:", fails)
sys.exit(1 if fails else 0)
