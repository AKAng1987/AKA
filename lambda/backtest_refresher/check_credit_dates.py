"""check_credit_dates.py -- credit flips move to the survey's release, nothing else moves. No AWS.  python3 check_credit_dates.py"""
import sys, types
try:
    import boto3  # noqa: F401
except ImportError:
    b = types.ModuleType("boto3"); b.client = lambda *a, **k: None; sys.modules["boto3"] = b
    e = types.ModuleType("botocore.exceptions"); e.ClientError = Exception; sys.modules["botocore"] = types.ModuleType("botocore"); sys.modules["botocore.exceptions"] = e
import datetime as dt
import handler as h

R = lambda *x: [{"metrics_date": d, "quadrant": q} for d, q in x]
f = h.credit_when_public
# a credit-only flip moves, and leaves nothing behind that would split the episode
assert f(R(("2013-05-06", 2), ("2014-01-05", 1), ("2014-04-01", 2))) == R(("2013-05-06", 2), ("2014-01-05", 1), ("2014-05-05", 2))
# both halves flip on one row: liquidity keeps the date, credit follows
assert f(R(("2014-01-05", 1), ("2014-04-01", 3))) == R(("2014-01-05", 1), ("2014-04-01", 4), ("2014-05-05", 3))
# a liquidity change between the stamp and the release is kept, on the old credit reading until the release
assert f(R(("2018-12-20", 3), ("2019-01-01", 4), ("2019-01-31", 1))) == R(("2018-12-20", 3), ("2019-01-31", 2), ("2019-02-04", 1))
# real dates and liquidity-only rows are untouched
same = R(("2022-03-17", 4), ("2023-11-06", 3), ("2026-11-02", 4), ("2026-12-10", 4))
assert f(same) == same
for q, d in h.SLOOS_RELEASED.items():
    gap = (dt.date.fromisoformat(d) - dt.date.fromisoformat(q)).days
    assert 25 <= gap <= 55 and q[5:] in ("01-01", "04-01", "07-01", "10-01"), (q, d)
print("credit date checks ok")
