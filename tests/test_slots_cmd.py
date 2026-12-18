"""Funktionale Tests fuer 'directorctl slots' (Slot-Logik v2, M0.5.4).

Bug-Basis (22aa8dd): cmd_slots war implementiert, fehlte aber im
fn-Dispatch - die Parser-Tests deckten 'slots' nicht ab und der
Befehl wurde nie einmal ausgefuehrt. Diese Tests laufen den Kommando-
pfad ENDE ZU ENDE: echter Parser, echte main()-Dispatch, echter
State-Dir (Plan + Wahrheit), Ausgabe wird geprueft - Prognose wie
Marker-Sicht. Netz bleibt draussen (kein cfg.load_configs auf echte
YAML: das Config-Laden wird auf Dicts gepatcht).
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

import directorctl  # noqa: E402
from src import schedule, voice  # noqa: E402

TZ = ZoneInfo("Europe/Vienna")
DAY = date(2027, 1, 15)


def dt(h, m, s=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, s, tzinfo=TZ)


def song(artist, title, dur):
    return {"artist": artist, "title": title, "duration_s": dur}


# Grenzen (Ende - 8 s Overlap): 14:03:00, 14:25:00, 14:57:00
SONGS = [song("Fleetwood Mac", "Dreams", 188.0),
         song("AC/DC", "Highway to Hell", 1328.0),
         song("Tame Impala", "The Less I Know The Better", 1928.0),
         song("Eagles", "Take It Easy", 2432.0)]

PLAN = {
    "version": 2, "date": DAY.isoformat(),
    "windows": [{
        "key": "afternoon", "format": "drive",
        "format_name": "The Afternoon Drive", "mood": "rock",
        "start_hour": 14, "end_hour": 18,
        "hours": [{"hour": 14, "day_offset": 0, "blocks": [
            {"start": "14:00", "songs": SONGS}]}],
    }],
}

STATION = {
    "station_name": "The B-Side",
    "audio": {"crossfade_s": 8},
    "hosts": {"default_host": "marlow",
              "news_hosts": ["marlow", "june"],
              "definitions": {"marlow": {"speaker_ref": "spk_m"},
                              "june": {"speaker_ref": ""}}},
}

FORMATS = {"formats": {"drive": {"name": "The Afternoon Drive"}}}


class SlotsEnv:
    """State-Dir mit Plan + Wahrheit, Config via Patch."""

    def __init__(self, pos=0, pos_at=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.onair = os.path.join(self.tmp.name, "onair")
        os.makedirs(self.onair, exist_ok=True)
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(PLAN, f)
        truth = {"position": pos,
                 "pos_at": (pos_at or dt(14, 0)).isoformat()}
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump(truth, f)

    def run(self, *argv):
        """Echten Parser + main()-Dispatch laufen lassen."""
        argv = ["slots", "--state-dir", self.state,
                "--onair-dir", self.onair] + list(argv)
        buf = io.StringIO()
        with mock.patch.object(directorctl.cfg, "load_configs",
                               return_value={"station": STATION,
                                             "formats": FORMATS}), \
             mock.patch("sys.argv",
                        ["directorctl.py"] + argv), \
             redirect_stdout(buf):
            try:
                directorctl.main()
                rc = 0
            except SystemExit as e:
                rc = int(e.code or 0)
        return rc, buf.getvalue()

    def data(self, *argv):
        rc, out = self.run(*argv, "--json")
        return rc, json.loads(out)


class SlotsCmdTest(unittest.TestCase):
    def test_prognose_ohne_marker(self):
        """Alles ohne Marker: Uhr-Prognose, forecast=True."""
        env = SlotsEnv()
        rc, d = env.data("--at", "2027-01-15T14:20", "--hours", "2")
        self.assertEqual(rc, 0)
        self.assertFalse(d.get("error"))
        self.assertEqual(d["songs_total"], 4)
        self.assertEqual(d["crossfade_s"], 8)
        h0 = d["hours"][0]
        self.assertEqual(h0["hour"], "14:00")
        self.assertEqual(h0["show"]["name"], "The Afternoon Drive")
        news = h0["news"]
        # 14:00: keine Grenze in der Grace-Minute -> Interrupt,
        # Rest 180 s (Dreams 188 - 8 Overlap) -> Resume-Prognose
        self.assertTrue(news["enabled"])
        self.assertTrue(news["forecast"])
        self.assertEqual(news["mode"], "interrupt")
        self.assertEqual(news["target"], dt(14, 0).isoformat())
        self.assertAlmostEqual(news["rest_s"], 180.0)
        self.assertTrue(news["resume"])
        self.assertEqual(news["song"]["artist"], "Fleetwood Mac")
        self.assertEqual(news["hosts"], ["marlow", "june"])
        # Intro wartet auf den News-Render (noch kein Marker)
        self.assertEqual(h0["intro"]["reason"], "wartet auf News-Render")
        # Backannounce 14:25: Grenze exakt 14:25:00 (Song 1 endet)
        ba = next(s for s in h0["slots"] if s["type"] == "backannounce")
        self.assertTrue(ba["forecast"])
        self.assertEqual(ba["idx"], 1)
        self.assertEqual(ba["delta_s"], 0.0)
        self.assertEqual(ba["host"], "marlow")
        self.assertTrue(ba["allowed"])
        self.assertEqual(ba["song"]["artist"], "AC/DC")
        # Outro 14:57 -> Grenze 14:57:00 (Song 2 endet)
        outro = next(s for s in h0["slots"] if s["type"] == "outro")
        self.assertEqual(outro["idx"], 2)
        # Songliste der Stunde: 4 Songs ab 14:00
        self.assertEqual(len(h0["songs"]), 4)
        self.assertEqual(h0["songs"][0]["artist"], "Fleetwood Mac")
        # 15:00: Grenze 15:29:32 (Take It Easy endet) - Backannounce
        # 15:25 liegt im +-60s-Fenster KEINER Grenze -> erste danach
        # ist 15:29:32, jenseits der 10-Min-Obergrenze -> entfaellt
        h1 = d["hours"][1]
        ba1 = next(s for s in h1["slots"] if s["type"] == "backannounce")
        self.assertIn("dropped", ba1)

    def test_marker_vorrang_vor_prognose(self):
        """Gerenderter News-Marker friert die Entscheidung ein."""
        env = SlotsEnv()
        marker = {"status": "rendered", "type": "news",
                  "slot": dt(14, 0).isoformat(),
                  "target": dt(14, 0).isoformat(),
                  "mode": "interrupt", "idx": 0,
                  "rest_s": 180.0, "resume": True,
                  "program_change": False,
                  "blocks": [{"host": "marlow", "duration_s": 20.0,
                              "text": "a"},
                             {"host": "june", "duration_s": 22.0,
                              "text": "b"}],
                  "intro_dur": 4.0, "total_dur": 46.0, "pushed": False}
        voice.write_marker(env.state, "news", dt(14, 0), marker)
        rc, d = env.data("--at", "2027-01-15T14:20")
        h0 = d["hours"][0]
        news = h0["news"]
        self.assertFalse(news["forecast"])
        self.assertEqual(news["status"], "rendered")
        self.assertEqual(news["total_dur"], 46.0)
        self.assertEqual(news["hosts"], ["marlow", "june"])
        # Intro-Prognose aus dem Marker: after_resume =
        # News-Ende (14:00:46) + Rest (180 s) = 14:03:46
        intro = h0["intro"]
        self.assertTrue(intro["forecast"])
        self.assertEqual(intro["case"], "after_resume")
        self.assertEqual(intro["target"],
                         dt(14, 3, 46).isoformat())

    def test_marker_ohne_idx_leitet_grenze_ab(self):
        """Alte/kurz geschriebene Marker ohne idx: Anzeige leitet die
        Songgrenze aus dem Target ab (22aa8dd-Follow-up)."""
        env = SlotsEnv()
        voice.write_marker(env.state, "backannounce", dt(14, 25),
                           {"status": "rendered", "type": "backannounce",
                            "slot": dt(14, 25).isoformat(),
                            "target": dt(14, 25).isoformat(),
                            "text": "Das war AC/DC.",
                            "duration_s": 7.4, "pushed": False})
        rc, d = env.data("--at", "2027-01-15T14:20")
        ba = next(s for s in d["hours"][0]["slots"]
                  if s["type"] == "backannounce")
        self.assertEqual(rc, 0)
        self.assertEqual(ba["idx"], 1)
        self.assertEqual(ba["song"]["artist"], "AC/DC")
        self.assertEqual(ba["host"], "marlow")

    def test_menschenlesbar_ohne_json(self):
        rc, out = SlotsEnv().run("--at", "2027-01-15T14:20")
        self.assertEqual(rc, 0)
        self.assertIn("Playout-Uhr", out)
        self.assertIn("14:00 The Afternoon Drive [drive]", out)
        self.assertIn("Interrupt 14:00:00", out)
        self.assertIn("Resume", out)
        self.assertIn("backannounce", out)
        self.assertIn("Fleetwood Mac - Dreams", out)
        self.assertIn(" wartet auf News-Render", out)
        # --no-songs: Songliste weg, Rest bleibt
        rc2, out2 = SlotsEnv().run("--at", "2027-01-15T14:20",
                                   "--no-songs")
        self.assertEqual(rc2, 0)
        self.assertNotIn("Songs (", out2)
        self.assertIn("Interrupt", out2)

    def test_kein_plan_rc1(self):
        env = SlotsEnv()
        os.remove(schedule.plan_path(env.state, DAY))
        rc, out = env.run("--at", "2027-01-15T14:20")
        self.assertEqual(rc, 1)
        self.assertIn("Kein Plan", out)

    def test_autopilot_stunde_ohne_news(self):
        """05:00 liegt vor den News-Stunden (06-23): Autopilot."""
        env = SlotsEnv()
        plan = dict(PLAN)
        plan["date"] = DAY.isoformat()
        # Wahrheit 05:00, Plan startet 05:00 (gleicher Trick wie oben:
        # wir schieben einfach den Zeitpunkt, News-Stunde 05 gibt's nicht)
        rc, d = env.data("--at", "2027-01-15T05:30", "--hours", "1")
        self.assertEqual(rc, 0)
        h0 = d["hours"][0]
        self.assertEqual(h0["hour"], "05:00")
        self.assertFalse(h0["news"]["enabled"])
        self.assertIsNone(h0["intro"])


if __name__ == "__main__":
    unittest.main()
