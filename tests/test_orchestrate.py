"""Tests fuer src/orchestrate.py (M0.4: Jobs des Directors, reine Logik).

Sende-Tag-Grenze, Tier-A-Glue (build + Ledger + datierte M3U), Playlist-
Umschaltung, Now-Playing aus Plan v2 inkl. Uebernacht-Verkehr (day_offset).
Ohne Scheduler/Netzwerk: alles gegen Fake-Bibliothek und Mini-Configs.
"""

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

import directorctl  # noqa: E402
from src import cfg, orchestrate, schedule  # noqa: E402
from src.ledger import Ledger  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TZ = orchestrate.TZ
DAY = date(2027, 1, 15)   # Freitag, keine Wochenend-Anker

FORMATS_CFG = {
    "planner": {"seed_prefix": "test"},
    "mood_grid": [
        {"key": "overnight", "start_hour": 2, "end_hour": 6,
         "mood": "deep night", "energy": "minimal", "density": "minimal",
         "formats": ["night"]},
        {"key": "morning", "start_hour": 6, "end_hour": 9,
         "mood": "wake up", "energy": "high", "density": "high",
         "formats": ["drive"]},
    ],
    "formats": {
        "night": {"name": "Night Flow",
                  "seeds": ["Fleetwood Mac - Dreams"]},
        "drive": {"name": "Morning Drive",
                  "seeds": ["Eagles - Take It Easy"]},
    },
    "anchors": {},
}

# Wie cfg.load_configs(): formats = KOMPLETTER formats.yaml-Inhalt
CONF = {"station": {}, "formats": FORMATS_CFG}

LIB = [
    {"path": "/music/a/dreams.mp3", "artist": "Fleetwood Mac",
     "title": "Dreams", "album": "Rumours", "genre": "Rock",
     "year": 2011, "duration_s": 258.0},
    {"path": "/music/a/easy.mp3", "artist": "Eagles",
     "title": "Take It Easy", "album": "Desperado", "genre": "Rock",
     "year": 1990, "duration_s": 212.0},
    {"path": "/music/a/chain.mp3", "artist": "Fleetwood Mac",
     "title": "The Chain", "album": "Rumours", "genre": "Rock",
     "year": 2011, "duration_s": 269.0},
]


def dt(day, h, m=0, s=0):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=TZ)


class TestSendeDay(unittest.TestCase):
    def test_boundary(self):
        """Vorm 02:00 laeuft der Vortag, ab 02:00 der neue Sende-Tag."""
        d = date(2027, 1, 15)
        self.assertEqual(orchestrate.sende_day(dt(d, 1, 59)), date(2027, 1, 14))
        self.assertEqual(orchestrate.sende_day(dt(d, 2, 0)), date(2027, 1, 15))
        self.assertEqual(orchestrate.sende_day(dt(d, 23, 30)), date(2027, 1, 15))


class TestBuildMusicDay(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.onair = tempfile.mkdtemp()
        self.ledger = Ledger(os.path.join(self.state, "ledger.json"))

    def test_build_writes_dated_playlist_and_ledger(self):
        plan, plays, m3u, n = orchestrate.build_music_day(
            DAY, CONF, LIB, self.state, self.ledger, sim={})
        p = orchestrate.dated_playlist_path(self.state, DAY)
        self.assertTrue(os.path.exists(p))
        self.assertEqual(m3u, p)
        self.assertGreater(n, 0)
        # max: so viele Songs wie Bloecke existieren (A/B + F/C-Fuell-
        # Bloecke, M0.5.10) x komplette Bibliothek je Block
        n_blocks = sum(len(h["blocks"]) for w in plan["windows"]
                       for h in w["hours"])
        self.assertLessEqual(n, len(LIB) * n_blocks)
        # Ledger: alle Plays tragen den Plantag (Rebuild-Idempotenz)
        self.assertTrue(plays)
        for entry in plays:
            self.assertEqual(entry["plan_date"], DAY.isoformat())

    def test_rebuild_same_day_is_idempotent(self):
        _plan, plays1, _m, _n = orchestrate.build_music_day(
            DAY, CONF, LIB, self.state, self.ledger, sim={})
        plan2, plays2, _m2, _n2 = orchestrate.build_music_day(
            DAY, CONF, LIB, self.state, self.ledger, sim={})
        # gleiche Songs in gleicher Reihenfolge (Determinismus + replace)
        self.assertEqual([p["artist"] + p["title"] for p in plays1],
                         [p["artist"] + p["title"] for p in plays2])
        # replace_day_plays: der Plantag liegt genau EINMAL im Ledger,
        # nicht doppelt (Rebuild ersetzt statt anzuhaengen)
        in_ledger = [s for s in self.ledger.data["recent_songs"]
                     if s.get("plan_date") == DAY.isoformat()]
        self.assertEqual(len(in_ledger), len(plays2))

    def test_rebuild_laufender_tag_ignoriert_zukunfts_plantag(self):
        # M0.5.12 (On-Air-Fund 19.12.2026, 09:45): Der Plantag des
        # MORGENS (ts in der Zukunft) sperrte via Picker-_played_map
        # jedes seiner Artists auch fuer den HEUTIGEN Rebuild (age < 0
        # ist immer < Separation UND < Song-Cooldown): Rebuild von
        # 19.12. bei vorhandenem 20.12.-Plan -> Overnight und Album
        # Marathon LEER, Morning/Deep Cuts ausgehungert. Beim Rebuild
        # DES LAUFENDEN Tags blockieren Zukunftseintraege nicht mehr
        # (Artist-Wiederholung gegen morgen = kleinere Suende als
        # stumme Fenster). Tier A (morgens, baut den Folgetag) ist
        # unberuehrt.
        today = orchestrate.sende_day(datetime.now(TZ))
        t_future = (datetime.now(TZ) + timedelta(days=1)).timestamp()
        tomorrow = (today + timedelta(days=1)).isoformat()
        self.ledger.add_songs([
            {"artist": "Fleetwood Mac", "title": "Dreams",
             "ts": t_future, "plan_date": tomorrow},
            {"artist": "Eagles", "title": "Take It Easy",
             "ts": t_future, "plan_date": tomorrow},
        ])
        _plan, plays, _m, n = orchestrate.build_music_day(
            today, CONF, LIB, self.state, self.ledger, sim={})
        # Ohne Fix: beide Seed-Artists des Mini-Grids gesperrt ->
        # alle Bloecke LEER (n == 0). Mit Fix: Bloecke fuelhlen.
        self.assertGreater(n, 0)


class TestActivateAndEnsure(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.onair = tempfile.mkdtemp()
        self.ledger = Ledger(os.path.join(self.state, "ledger.json"))

    def test_activate_without_build_fails(self):
        self.assertFalse(orchestrate.activate_playlist(
            DAY, self.state, self.onair))

    def test_activate_copies_dated_to_active(self):
        orchestrate.build_music_day(DAY, CONF, LIB, self.state,
                                    self.ledger, sim={})
        self.assertTrue(orchestrate.activate_playlist(DAY, self.state,
                                                     self.onair))
        active = orchestrate.active_playlist_path(self.onair)
        self.assertTrue(os.path.exists(active))
        self.assertEqual(orchestrate.active_day(self.state),
                         DAY.isoformat())
        with open(orchestrate.dated_playlist_path(self.state, DAY),
                  encoding="utf-8") as f:
            dated = f.read()
        with open(active, encoding="utf-8") as f:
            self.assertEqual(f.read(), dated)
        # keine tmp-Reste (Liquidsoap watch-mode wuerde sie nicht stören,
        # aber sauber ist sauber)
        self.assertEqual([x for x in os.listdir(self.onair)
                          if x.endswith(".tmp")], [])

    def test_ensure_active_day_full_lifecycle(self):
        now = dt(DAY, 12)
        # 1. Cold start: Tag fehlt -> bauen + aktivieren
        day, status = orchestrate.ensure_active_day(
            now, CONF, LIB, self.state, self.ledger, self.onair, sim={})
        self.assertEqual(day, DAY)
        self.assertEqual(status, "gebaut+aktiviert")
        self.assertTrue(os.path.exists(
            orchestrate.active_playlist_path(self.onair)))
        # 2. Erneut: laeuft schon -> aktiv
        _day2, status2 = orchestrate.ensure_active_day(
            now, CONF, LIB, self.state, self.ledger, self.onair, sim={})
        self.assertEqual(status2, "aktiv")
        # 3. Aktive Playlist geloescht (z. B. aufraeumen): nur neu aktivieren
        os.remove(orchestrate.active_playlist_path(self.onair))
        _day3, status3 = orchestrate.ensure_active_day(
            now, CONF, LIB, self.state, self.ledger, self.onair, sim={})
        self.assertEqual(status3, "umschaltet")

    def test_ensure_before_boundary_uses_yesterday(self):
        """01:30 am 16. -> Sende-Tag ist noch der 15."""
        now = dt(DAY + timedelta(days=1), 1, 30)
        orchestrate.build_music_day(DAY, CONF, LIB, self.state,
                                    self.ledger, sim={})
        day, status = orchestrate.ensure_active_day(
            now, CONF, LIB, self.state, self.ledger, self.onair, sim={})
        self.assertEqual(day, DAY)
        self.assertEqual(status, "umschaltet")


class TestNowPlaying(unittest.TestCase):
    def _plan(self):
        """Fenster 2-6 mit zwei festen Bloecken + Uebernacht-Fenster 23-26."""
        return {
            "version": 2, "date": DAY.isoformat(),
            "windows": [
                {"key": "overnight", "start_hour": 2, "end_hour": 6,
                 "format": "night", "format_name": "Night Flow",
                 "mood": "deep night",
                 "hours": [{"hour": 2, "day_offset": 0, "blocks": [
                     {"start": "02:05", "end": "02:25", "songs": [
                         {"artist": "Fleetwood Mac", "title": "Dreams",
                          "album": "Rumours", "duration_s": 258.0},
                         {"artist": "Eagles", "title": "Take It Easy",
                          "album": "Desperado", "duration_s": 212.0}]}]}]},
                {"key": "latenight", "start_hour": 23, "end_hour": 26,
                 "format": "night", "format_name": "Night Flow",
                 "mood": "deep night",
                 "hours": [{"hour": 23, "day_offset": 0, "blocks": [
                     {"start": "23:05", "end": "23:25", "songs": [
                         {"artist": "Fleetwood Mac", "title": "The Chain",
                          "album": "Rumours", "duration_s": 269.0}]}]},
                    {"hour": 0, "day_offset": 1, "blocks": [
                        {"start": "00:05", "end": "00:25", "songs": [
                            {"artist": "Eagles", "title": "Take It Easy",
                             "album": "Desperado", "duration_s": 212.0}]}]}]},
            ],
        }

    def _plan_latenight(self):
        """Nur das Uebernacht-Fenster 23-26h: erster Block nominal 23:05,
        der 00:05-Block (day_offset 1) ketten dahinter (M0.5.8)."""
        plan = self._plan()
        plan["windows"] = [w for w in plan["windows"]
                           if w["key"] == "latenight"]
        return plan

    def test_song_mid_block(self):
        state = orchestrate.now_playing_from_plan(self._plan(), dt(DAY, 2, 9))
        self.assertEqual(state["now"]["title"], "Dreams")
        self.assertEqual(state["show"]["show"], "Night Flow")
        self.assertEqual(state["next"][0]["title"], "Take It Easy")

    def test_gap_before_block(self):
        """02:00-02:05 ist News-Slot: now=None, aber next/Show bekannt."""
        state = orchestrate.now_playing_from_plan(self._plan(), dt(DAY, 2, 1))
        self.assertIsNone(state["now"])
        self.assertEqual(state["next"][0]["title"], "Dreams")
        self.assertEqual(state["show"]["window"], "overnight")

    def test_second_song_boundary(self):
        state = orchestrate.now_playing_from_plan(self._plan(), dt(DAY, 2, 11))
        # Dreams 02:05-02:09:18 -> 02:11 laeuft Take It Easy; danach
        # kommen noch die Songs des Late-Night-Fensters (23:05 etc.)
        self.assertEqual(state["now"]["title"], "Take It Easy")
        self.assertEqual(state["next"][0]["title"], "The Chain")

    def test_overnight_day_offset(self):
        """M0.5.8: Der 00:05-Block (day_offset 1) verkettet direkt hinter
        den 23:05-Block statt auf die nominelle Mitternachtsminute zu
        warten - die M3U laeuft kontinuierlich. 00:07 am Folgetag ist
        die Kette lngst durch (now=None), Datum/Show loesen trotzdem
        ueber den Sende-Tag (23-26h-Fenster, hod_abs=24)."""
        state = orchestrate.now_playing_from_plan(
            self._plan_latenight(), dt(DAY, 23, 11))
        self.assertEqual(state["now"]["title"], "Take It Easy")
        self.assertEqual(state["date"], DAY.isoformat())
        self.assertEqual(state["show"]["window"], "latenight")
        state = orchestrate.now_playing_from_plan(
            self._plan_latenight(), dt(DAY + timedelta(days=1), 0, 7))
        self.assertIsNone(state["now"])
        self.assertEqual(state["date"], DAY.isoformat())
        self.assertEqual(state["show"]["window"], "latenight")


    def _plan_chain(self, dur1, block2_start="07:05"):
        """Fenster 6-9h mit zwei Bloecken: 06:05 (dur1 s) und 07:05."""
        return {
            "version": 2, "date": DAY.isoformat(),
            "windows": [
                {"key": "early", "start_hour": 6, "end_hour": 9,
                 "hours": [
                     {"hour": 6, "day_offset": 0, "blocks": [
                         {"start": "06:05", "end": "06:25", "songs": [
                             {"artist": "A", "title": "Long Song",
                              "duration_s": dur1}]}]},
                     {"hour": 7, "day_offset": 0, "blocks": [
                         {"start": block2_start, "end": "07:25", "songs": [
                             {"artist": "B", "title": "Nachlaeufer",
                              "duration_s": 200.0}]}]},
                 ]},
            ],
        }

    def test_verkettung_overflow_schiebt_folgeblock(self):
        """M0.5.8: Ein ueberlaenger Block schiebt den Folgeblock an sein
        Ende statt ihn nominell frueher starten zu lassen - die M3U
        laeuft kontinuierlich, die Plan-Zeitleiste bleibt monoton."""
        plan = self._plan_chain(1800.0)   # Long Song 06:05-06:35
        flat = orchestrate._flatten(plan)
        # erster Block nominal
        self.assertEqual(flat[0][0], dt(DAY, 6, 5))
        self.assertEqual(flat[0][1], dt(DAY, 6, 35))
        # Folgeblock ketten am Ende statt nominal 07:05
        self.assertEqual(flat[1][0], dt(DAY, 6, 35))
        state = orchestrate.now_playing_from_plan(plan, dt(DAY, 6, 36))
        self.assertEqual(state["now"]["title"], "Nachlaeufer")

    def test_verkettung_underfill_ohne_luecke(self):
        """M0.5.8: Bei Underfill startet der Folgeblock am Kettenende,
        es entsteht KEINE tote Luecke bis zur nominellen Minute."""
        plan = self._plan_chain(200.0)    # Long Song 06:05-06:08:20
        flat = orchestrate._flatten(plan)
        self.assertEqual(flat[0][1], dt(DAY, 6, 8, 20))
        self.assertEqual(flat[1][0], dt(DAY, 6, 8, 20))
        state = orchestrate.now_playing_from_plan(plan, dt(DAY, 6, 9))
        self.assertEqual(state["now"]["title"], "Nachlaeufer")


class TestSharedHelpers(unittest.TestCase):
    def test_audiomuse_conf_from_real_config(self):
        config_dir = os.path.join(REPO_ROOT, "config")
        base_url, token, top_n = orchestrate.audiomuse_conf(config_dir)
        self.assertEqual(base_url, "http://10.0.0.50:8000")
        self.assertEqual(top_n, 50)
        os.environ["AUDIOMUSE_TOKEN"] = "t0ken"
        try:
            _b, token, _n = orchestrate.audiomuse_conf(config_dir)
            self.assertEqual(token, "t0ken")
        finally:
            del os.environ["AUDIOMUSE_TOKEN"]

    def test_all_seeds_from_real_config(self):
        conf = cfg.load_configs(os.path.join(REPO_ROOT, "config"))
        seeds = orchestrate.all_seeds(conf["formats"])
        self.assertTrue(seeds)
        self.assertEqual(seeds, sorted(set(seeds)))   # dedupliziert, sortiert
        self.assertIn("Fleetwood Mac - Dreams", seeds)

    def test_directorctl_shares_helpers(self):
        """directorctl (Handbetrieb) und orchestrate nutzen dieselbe Logik."""
        conf = cfg.load_configs(os.path.join(REPO_ROOT, "config"))
        self.assertEqual(directorctl._all_seeds(conf["formats"]),
                         orchestrate.all_seeds(conf["formats"]))


if __name__ == "__main__":
    unittest.main()