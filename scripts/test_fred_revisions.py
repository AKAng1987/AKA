"""python -m unittest test_fred_revisions -- fake table, no network, no AWS. Needs boto3 (for Key)."""
import contextlib
import io
import pathlib
import sys
import tempfile
import types
import unittest
from decimal import Decimal as D

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import fred_revisions as f


class Conflict(Exception):
    pass


class Table:
    meta = types.SimpleNamespace(client=types.SimpleNamespace(exceptions=types.SimpleNamespace(ConditionalCheckFailedException=Conflict)))

    def __init__(self, rows):
        self.rows = {s: dict(v) for s, v in rows.items()}
        self.writes = 0

    def query(self, KeyConditionExpression, **_):
        s = KeyConditionExpression.get_expression()["values"][1]
        return {"Items": [{"date": d, "close": v} for d, v in self.rows.get(s, {}).items()]}

    def update_item(self, Key, ExpressionAttributeValues, **_):
        row = self.rows[Key["symbol"]]
        if row.get(Key["date"]) != ExpressionAttributeValues[":o"]:
            raise Conflict()
        row[Key["date"]] = ExpressionAttributeValues[":n"]
        self.writes += 1


OLD = {"2026-08-01": D("100"), "2026-09-01": D("101"), "2026-10-01": D("99")}
NEW = {"2026-08-01": D("98"), "2026-09-01": D("98.5"), "2026-10-01": D("99"), "2026-11-01": D("99.2")}


class T(unittest.TestCase):
    def go(self, table, fred, apply):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = f.run(table, apply, None, lambda s: dict(fred.get(s, table.rows.get(s, {}))), self.tmp)
        return code, out.getvalue()

    def test_dry_run_writes_nothing(self):
        t = Table({"INDPRO": OLD})
        code, out = self.go(t, {"INDPRO": NEW}, False)
        self.assertEqual((code, t.writes, t.rows["INDPRO"], list(self.tmp.iterdir())), (0, 0, OLD, []))
        self.assertIn("2 rows would change", out)

    def test_apply_corrects_backs_up_and_restores(self):
        t = Table({"INDPRO": OLD})
        self.go(t, {"INDPRO": NEW}, True)
        self.assertEqual(t.rows["INDPRO"], {d: NEW[d] for d in OLD})      # corrected, and the new month is not inserted
        t.rows["INDPRO"]["2026-09-01"] = D("98.7")                        # revised again after the backup
        with contextlib.redirect_stdout(io.StringIO()):
            f.restore(t, next(self.tmp.glob("*.json")), True)
        self.assertEqual(t.rows["INDPRO"], {**OLD, "2026-09-01": D("98.7")})

    def test_bad_series_is_stopped_and_others_go_through(self):
        for bad in ({"2026-10-01": D("99")}, {k: v * 2 for k, v in OLD.items()}, {k: v * D("1.07") for k, v in OLD.items()}, {k: D("0") for k in OLD}):
            t = Table({"INDPRO": OLD, "RSXFS": OLD})
            code, out = self.go(t, {"INDPRO": bad, "RSXFS": NEW}, True)
            self.assertEqual((code, t.rows["INDPRO"], t.writes), (1, OLD, 2))
            self.assertIn("STOPPED", out)

    def test_sign_crossing_index_is_judged_in_points(self):
        old, new = {"2026-10-01": D("-0.01")}, {"2026-10-01": D("0.02")}
        self.assertIsNone(f.problem("CFNAI", old, new, f.diff(old, new)))
        new = {"2026-10-01": D("5")}
        self.assertIn("limit", f.problem("CFNAI", old, new, f.diff(old, new)))

    def test_regime_inputs_can_never_be_written(self):
        self.assertFalse(f.PROTECTED & set(f.SERIES))
        self.assertTrue({"CPIAUCSL", "GDP", "DFEDTARU", "DRTSCILM"} <= f.PROTECTED)

    def test_parse(self):
        self.assertEqual(f.parse_fred("observation_date,IR\n2026-10-01,1.50\n2026-11-01,.\n", "IR"), {"2026-10-01": D("1.5")})
        for bad in ("<html>", "observation_date,IR\n2026-10-01,abc\n", "observation_date,IR\n2026-10-01,NaN\n"):
            with self.assertRaises(ValueError):
                f.parse_fred(bad, "IR")


if __name__ == "__main__":
    unittest.main()
