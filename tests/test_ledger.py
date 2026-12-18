"""Tests fuer das Ledger (Plantag-Scoping, Rebuild-Idempotenz,
Host-Attribution v2, Running-Gag-Zaehler)."""

import os
import sys
import tempfile
import time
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


class TestHostAttribution(unittest.TestCase):
    """v2 (M0.5.4): Host-ID je Zeile, zwei Prompt-Sichten (SPEC 1.5)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_line_host_attribution(self):
        led = _ledger(self.tmp.name)
        led.add_line("Zeile A", kind="intro", host="marlow")
        led.add_line("Zeile B", kind="news", host="june")
        led.add_line("Zeile C", kind="outro")     # unattribuiert (alt)
        rows = led.data["recent_lines"]
        self.assertEqual(rows[0]["text"], "Zeile C")
        self.assertEqual(rows[1]["host"], "june")
        self.assertEqual(rows[2]["host"], "marlow")

    def test_recent_lines_sichten(self):
        led = _ledger(self.tmp.name)
        led.add_line("Marlow sagt was", kind="intro", host="marlow")
        led.add_line("June sagt was", kind="news", host="june")
        # host-Sicht: nur eigene Zeilen
        own = led.recent_lines(12, host="marlow")
        self.assertEqual(own, ["Marlow sagt was"])
        # thematische Sicht: alle
        allv = led.recent_lines(12)
        self.assertEqual(set(allv), {"Marlow sagt was", "June sagt was"})
        # kind-Sicht (M0.5.7): nur News-Zeilen, fuer das
        # Generator-seitige Story-Dedupe des News-Prompts
        only_news = led.recent_lines(12, kind="news")
        self.assertEqual(only_news, ["June sagt was"])

    def test_digest_zwei_sichten(self):
        led = _ledger(self.tmp.name)
        led.add_line("Marlow-Phrasen", kind="intro", host="marlow")
        led.add_line("June-Phrasen", kind="news", host="june")
        d = led.digest(host="marlow")
        self.assertIn("Marlow-Phrasen", d)
        self.assertIn("eigene", d)                  # Phrasen-Sicht
        self.assertIn("June-Phrasen", d)            # Themen-Sicht
        self.assertIn("anderen Stimmen", d)
        # host=None: altes Format (eine Liste)
        d0 = led.digest()
        self.assertIn("Marlow-Phrasen", d0)
        self.assertNotIn("anderen Stimmen", d0)


class TestRunningGags(unittest.TestCase):
    """Gag-Zaehler: max. 1x pro Sendung (Datum, Fenster) je Gag."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_gag_nur_1x_pro_sendung(self):
        led = _ledger(self.tmp.name)
        self.assertFalse(led.gag_used_in_show("kaffee", "afternoon",
                                              "2027-01-15"))
        led.record_gag_use("kaffee", "afternoon", "2027-01-15")
        self.assertTrue(led.gag_used_in_show("kaffee", "afternoon",
                                             "2027-01-15"))
        # gleiche Sendung am naechsten Tag: wieder erlaubt (pro Tag)
        self.assertFalse(led.gag_used_in_show("kaffee", "afternoon",
                                              "2027-01-16"))
        # anderes Fenster am selben Tag: wieder erlaubt (pro Programm)
        self.assertFalse(led.gag_used_in_show("kaffee", "evening",
                                             "2027-01-15"))
        # anderer Gag in derselben Sendung: erlaubt
        self.assertFalse(led.gag_used_in_show("vinyl", "afternoon",
                                              "2027-01-15"))

    def test_gag_use_liste_gedeckelt(self):
        led = _ledger(self.tmp.name)
        for i in range(220):
            led.record_gag_use(f"g{i}", "w", "2027-01-15", ts=i)
        self.assertLessEqual(len(led.data["gag_uses"]),
                             200)   # MAX_GAG_USES


if __name__ == "__main__":
    unittest.main()
