import os
import random
import sys
import tempfile
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import schedule


CFG = {
    "planner": {"seed_prefix": "test"},
    "mood_grid": [
        {"key": "morning", "start_hour": 6, "end_hour": 9,
         "mood": "m", "energy": "high", "density": "high",
         "formats": ["a1", "a2", "a3"]},
        {"key": "prime", "start_hour": 17, "end_hour": 20,
         "mood": "p", "energy": "epic", "density": "low",
         "formats": ["b1", "b2"]},
    ],
    "formats": {
        "a1": {"name": "A eins"}, "a2": {"name": "A zwei"}, "a3": {"name": "A drei"},
        "b1": {"name": "B eins"}, "b2": {"name": "B zwei"},
        "marathon": {"name": "Marathon"},
    },
    "anchors": {"saturday": {"prime": "marathon"}},
}


class TestSchedule(unittest.TestCase):

    def setUp(self):
        self.state = tempfile.mkdtemp()

    def test_deterministic(self):
        """Gleiches Datum -> identischer Plan (Seed = Datum)."""
        p1 = schedule.plan_day(date(2026, 12, 18), CFG, self.state)
        p2 = schedule.plan_day(date(2026, 12, 18), CFG, self.state)
        self.assertEqual([w["format"] for w in p1["windows"]],
                         [w["format"] for w in p2["windows"]])

    def test_no_repeat_of_yesterday(self):
        d1 = date(2026, 12, 17)
        schedule.plan_day(d1, CFG, self.state)
        first = schedule.load_plan(self.state, d1)["windows"][0]["format"]
        p2 = schedule.plan_day(d1 + timedelta(days=1), CFG, self.state)
        second = p2["windows"][0]["format"]
        self.assertNotEqual(first, second)

    def test_anchor_saturday(self):
        plan = schedule.plan_day(date(2026, 12, 19), CFG, self.state)  # Samstag
        prime = next(w for w in plan["windows"] if w["key"] == "prime")
        self.assertEqual(prime["format"], "marathon")
        self.assertTrue(prime["anchored"])

    def test_sunday_quota_rescue(self):
        """Ein Format, das die Woche nie lief, gewinnt am Sonntag."""
        d = date(2026, 12, 14)  # Montag
        # Sechs Tage so planen, dass a3 moeglichst nie gezogen wird:
        # einfach real planen lassen und zaehlen, dann sicherstellen,
        # dass der Sonntag-Rescue ein ungespieltes Format waehlt.
        week_formats = set()
        for i in range(6):
            p = schedule.plan_day(d + timedelta(days=i), CFG, self.state)
            week_formats |= {w["format"] for w in p["windows"] if w["key"] == "morning"}
        sun = schedule.plan_day(d + timedelta(days=6), CFG, self.state)
        morning = next(w for w in sun["windows"] if w["key"] == "morning")
        # Wenn in der Woche nicht alle Formate liefen, muss der Sonntag
        # eines der ungespielten nehmen (harte Regel SPEC 1.2).
        missing = {"a1", "a2", "a3"} - week_formats
        if missing:
            self.assertIn(morning["format"], missing)

    def test_plan_written_and_loadable(self):
        d = date(2026, 12, 20)
        plan = schedule.plan_day(d, CFG, self.state)
        loaded = schedule.load_plan(self.state, d)
        self.assertEqual(loaded["version"], 2)
        self.assertEqual(loaded["date"], d.isoformat())
        self.assertEqual(len(loaded["windows"]), 2)
        self.assertTrue(os.path.exists(schedule.plan_path(self.state, d)))

    def test_choose_format_respects_rng(self):
        rng = random.Random(1)
        win = CFG["mood_grid"][0]
        fmt, anchored = schedule.choose_format(
            date(2026, 12, 18), win, CFG, history=[], yesterday=None, rng=rng)
        self.assertIn(fmt, win["formats"])
        self.assertFalse(anchored)


if __name__ == "__main__":
    unittest.main()
