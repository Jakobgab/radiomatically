"""Tests fuer das Ledger (Plantag-Scoping, Rebuild-Idempotenz)."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src.ledger import Ledger  # noqa: E402


def _ledger(tmp):
    return Ledger(os.path.join(tmp, "ledger.json"))


def _entry(i, ts, plan=""):
    return {"artist": f"A{i}", "title": f"T{i}", "ts": ts,
            "fmt": "x", "plan_date": plan}


class TestLedgerDayScope(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_songs_stores_plan_date(self):
        led = _ledger(self.tmp.name)
        led.add_songs([_entry(1, 100.0, "2027-01-15")])
        self.assertEqual(led.data["recent_songs"][0]["plan_date"], "2027-01-15")

    def test_replace_day_plays_is_idempotent(self):
        led = _ledger(self.tmp.name)
        entries = [_entry(i, 1000.0 + i, "2027-01-15") for i in range(5)]
        led.replace_day_plays("2027-01-15", entries)
        led.replace_day_plays("2027-01-15", entries)   # Rebuild desselben Tags
        day_rows = [s for s in led.data["recent_songs"]
                    if s.get("plan_date") == "2027-01-15"]
        self.assertEqual(len(day_rows), 5)

    def test_replace_day_keeps_other_days(self):
        led = _ledger(self.tmp.name)
        led.add_songs([_entry(1, 500.0, "2027-01-14")])
        led.replace_day_plays("2027-01-15", [_entry(2, 1500.0, "2027-01-15")])
        dates = {s.get("plan_date") for s in led.data["recent_songs"]}
        self.assertEqual(dates, {"2027-01-14", "2027-01-15"})

    def test_recent_plays_excludes_plan(self):
        led = _ledger(self.tmp.name)
        led.add_songs([_entry(1, 9999999999.0, "2027-01-15"),   # ts weit oben, cutoff kein Problem
                       _entry(2, 9999999990.0, "2027-01-14")])
        out = led.recent_plays(window_h=99999, exclude_plan="2027-01-15")
        self.assertEqual([p["artist"] for p in out], ["A2"])


if __name__ == "__main__":
    unittest.main()
