"""python3 -m unittest test_cgi_refresh_ism_services -- no network. The headline ISM Services PMI from calendar rows."""
import contextlib
import datetime as dt
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import cgi_refresh as r


def row(title="ISM Services PMI", period="Nov. 2026", actual=55.8, country="US"):
    return [country, "2026-12-03T15:00:00.000Z", title, "ISM N-Mfg PMI", "bsnss", period, 54.5, 54.5, 1, None, actual]


class Ism(unittest.TestCase):
    def test_only_the_printed_us_headline_is_taken(self):
        rows = [row(), row("ISM Services Business Activity", actual=59.4), row("S&P Global Services PMI Final", actual=54),
                row(period="Dec. 2026", actual=None), row(country="GB"), row(period="garbled"), ["US"], {"a": 1}]
        self.assertEqual(r.ism_services_rows(rows), [["2026-11-01", 55.8]])

    def test_full_month_names(self):
        self.assertEqual(r.ism_services_rows([row(period="May 2026")]), [["2026-05-01", 55.8]])

    def test_due_only_while_the_next_print_is_out_and_missing(self):
        self.assertFalse(r.ism_services_due("2026-11-01", dt.date(2026, 12, 15)))
        self.assertTrue(r.ism_services_due("2026-11-01", dt.date(2027, 1, 6)))
        self.assertFalse(r.ism_services_due("2026-12-01", dt.date(2027, 1, 7)))
        self.assertFalse(r.ism_services_due(None, dt.date(2027, 1, 6)))

    def test_apply_posts_it(self):
        sent = []
        def post(path, body):
            sent.append((path, body)); return {"report": {}, "last_date_after": "2026-11-01", "written": 1}
        with mock.patch.object(r, "_post", post), mock.patch.object(r, "_get", lambda p: {"manual": {"series": []}}), \
             mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"_calendar": [row()]}))), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(r.apply_(), 0)
        self.assertIn(("/api/series/ISM_SVC_PMI", {"rows": [{"date": "2026-11-01", "value": 55.8}]}), sent)


if __name__ == "__main__":
    unittest.main()
