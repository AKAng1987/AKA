"""Tests for the 23/5 close guard's pure core and its repair class."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_close_is_4pm as G  # noqa: E402
import cgi_repair as CR  # noqa: E402

m = {s: {"2026-12-07": 100.0, "2026-12-08": 100.0} for s in "ABCDEF"}
r = G.judge({s: {"2026-12-07": 100.01, "2026-12-08": 99.98} for s in "ABCDEF"}, m)
assert not r["problem"] and r["off"] == [], r
r = G.judge({"A": {"2026-12-07": 101.0}, **{s: {"2026-12-07": 100.0} for s in "BCDEF"}}, m)
assert not r["problem"] and r["off"] == ["A"], "one name off is noise"
r = G.judge({s: {"2026-12-08": 100.5} for s in "ABCDEF"}, m)
assert r["problem"] and len(r["off"]) == 6, "a late-session close on every name is a problem"
r = G.judge({"A": {"2026-12-09": 105.0}}, m)
assert r["rows"] == [], "dates without a 15:59 minute are not compared"
assert CR.classify("close guard: 6 of 12 names ...") == ("claude", "close_guard")
print("ALL OK")
