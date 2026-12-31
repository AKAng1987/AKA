"""Checks for ph_forced_flow.py. Offline. Run with the CGI venv."""
import datetime as dt
import ph_forced_flow as F

n = 0
def ok(c, what):
    global n
    n += 1
    assert c, what

CSV = '\ufeffiShares X\nFund Holdings as of,"Dec 30, 2026"\n\nTicker,Name,Asset Class,Quantity,Location\n"MER","M","Equity","1,000.00","Philippines"\n"PHP","CASH","Cash","9","Philippines"\n"2330","T","Equity","5","Taiwan"\n'
ok(F.parse_holdings(CSV) == ("2026-12-30", {"MER": 1000.0}), "parse: PH equities only, no cash")
try:
    F.parse_holdings("<!DOCTYPE html>"); ok(False, "html accepted")
except ValueError:
    ok(True, "")

ev = lambda k, i, *s: {"provider": "MSCI", "kind": k, "index": i, "symbols": list(s), "date": "2026-11-11"}
mv = F.moves([ev("delete", "MSCI Philippines Standard", "MER", "TEL"), ev("add", "MSCI Philippines Small Cap", "TEL"), ev("delete", "MSCI Philippines Small Cap", "MEG")])
ok(F.direction(mv["MER"]) == {"std": "sell", "imi": "sell"}, "full exit")
ok(F.direction(mv["TEL"]) == {"std": "sell", "small": "buy"}, "a move down leaves the combined index alone")
ok(F.direction(mv["MEG"]) == {"small": "sell", "imi": "sell"}, "small-cap exit")
ok(F.direction({"std": "add", "small": "delete", "imi": None}) == {"std": "buy", "small": "sell"}, "a move up")

snaps = {"2026-11-20": {"MER": 5}, "2026-11-27": {}}
ok(F.snapshot_before(snaps, "2026-11-27")[0] == "2026-11-20", "the session's own file is not used")
funds = {f: {"2026-11-20": {"MER": 100, "A": 10, "B": 20, "C": 30, "D": 40}} for f in F.FUNDS}
fl = {"A": 1000, "B": 2000, "C": 3000, "D": 4000, "NEW": 5000}
e = F.estimate("MER", mv["MER"], "2026-11-27", funds, fl, {"MER"})
ok(e["shares"] == -900 and e["basis"] == "counted", "nine std+imi funds sell what they held")
e = F.estimate("NEW", {"std": None, "small": "add", "imi": None}, "2026-11-27", funds, fl, {"NEW"})
ok(e["shares"] == 200 and e["basis"] == "estimated", "1% slice of 5000 x 4 funds")
e = F.estimate("NEW", {"std": None, "small": "add", "imi": None}, "2026-11-27", funds, {"A": 1}, {"NEW"})
ok(e["basis"] == "none" and len(e["unread"]) == 4, "no float: not estimated, and said so")
ok("EEM" in F.estimate("MER", mv["MER"], "2026-11-27", {}, fl, set())["unread"], "a fund with no file is named")

days = [(dt.date(2026, 10, 1) + dt.timedelta(days=i)).isoformat() for i in range(58)]
hist = {"MER": {d: [10.0, 50.0 if d <= "2026-11-11" else 9999.0, -1.0] for d in days}}
ses = [{"provider": "MSCI", "session": "2026-11-27"}]
r = F.build(dt.date(2026, 11, 20), ses, [ev("delete", "MSCI Philippines Standard", "MER")], funds, hist, fl, {})[0]
ok(r["normal_value"] == 50 and r["value"] == -9000 and r["days"] == 180, "volume after the announcement is left out")
r = F.build(dt.date(2026, 11, 20), ses, [ev("delete", "MSCI Philippines Standard", "ZZZ")], funds, hist, fl, {})[0]
ok(r["days"] is None and r["missing"], "nothing known shows as missing, not 0")
old = {"2026-11-27|MER": {"session": "2026-11-27", "symbol": "MER", "days": 7, "actual_foreign_net": -3}}
ok(F.build(dt.date(2026, 12, 5), ses, [ev("delete", "MSCI Philippines Standard", "MER")], funds, hist, fl, old)[0]["days"] == 7, "finished rows stay frozen")
print(f"check_ph_forced_flow: {n} checks PASS")
