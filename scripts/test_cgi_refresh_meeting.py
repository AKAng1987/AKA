"""python3 -m unittest test_cgi_refresh_meeting -- no network. The PH policy rate is checked after every known BSP meeting,
whatever the posted TradingView calendar says (PH stayed 5.50% after the 17 Dec 2026 hike: found 2026-12-18)."""
import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import cgi_refresh as r

D = dt.date.fromisoformat


class MeetingDue(unittest.TestCase):
    def test_day_after_meeting_old_rate(self):
        self.assertIn("2026-12-17", r.meeting_due("PH_POLICY_RATE", "2026-10-01", D("2026-12-18")))

    def test_same_day(self):
        self.assertIsNotNone(r.meeting_due("PH_POLICY_RATE", "2026-10-01", D("2026-12-17")))

    def test_loaded_month_means_nothing_due(self):
        self.assertIsNone(r.meeting_due("PH_POLICY_RATE", "2026-12-01", D("2026-12-18")))

    def test_before_meeting_and_after_window(self):
        self.assertIsNone(r.meeting_due("PH_POLICY_RATE", "2026-10-01", D("2026-12-16")))
        self.assertIsNone(r.meeting_due("PH_POLICY_RATE", "2026-10-01", D("2026-12-28")))

    def test_other_series_and_no_data(self):
        self.assertIsNone(r.meeting_due("KR_POLICY_RATE", "2026-10-01", D("2026-12-18")))
        self.assertIsNotNone(r.meeting_due("PH_POLICY_RATE", None, D("2026-12-18")))

    def test_hold_in_same_month_as_last_load_is_still_due(self):
        # a meeting in a month whose first-of-month stamp we already hold (Oct hike loaded as 2026-10-01) is not due again
        self.assertIsNone(r.meeting_due("PH_POLICY_RATE", "2026-10-01", D("2026-10-23")))


if __name__ == "__main__":
    unittest.main()
