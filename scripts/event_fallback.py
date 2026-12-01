"""event_fallback.py -- the record of last resort when the event log itself cannot be written (handoff 20).

One tab-separated line per failure in events_fallback.log beside events.jsonl. Standard library only and no imports of
our own, so a caller can use it even when events.py failed to import. Never raises."""
from __future__ import annotations

import datetime as dt
import os

NAME = "events_fallback.log"
DEFAULT_EVENTS = os.path.expanduser("~/market-dashboard/out/events.jsonl")


def path(events_file: str | None = None) -> str:
    base = events_file or os.environ.get("EVENTS_FILE") or DEFAULT_EVENTS
    return os.path.join(os.path.dirname(base), NAME)


def note(source: str, kind: str, exc: object, events_file: str | None = None, now: dt.datetime | None = None) -> None:
    try:
        when = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        why = " ".join(f"{type(exc).__name__}: {exc}".split())[:200]
        p = path(events_file)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{when}\t{source}\t{kind}\t{why}\n")
    except Exception:  # noqa: BLE001 -- the last resort must never break a job
        pass


def recent(hours: int = 48, events_file: str | None = None, now: dt.datetime | None = None) -> int:
    """How many failures were recorded in the last `hours`. A missing or empty file is 0; an unreadable one raises."""
    p = path(events_file)
    if not os.path.exists(p):
        return 0
    since = ((now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(p, encoding="utf-8", errors="ignore") as f:
        return sum(1 for line in f if line.split("\t", 1)[0] >= since and "\t" in line)
