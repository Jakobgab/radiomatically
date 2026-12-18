"""Tests fuer src/clock.py (M0.5.4: Playout-Uhr & Slot-Berechnung).

Deterministische Uhr: echte Songdauern, nominale Crossfade-Ueberlappung,
Insertionen verschieben alles Danach um Dauer-minus-Overlap. Rolling-
Hostlines: boundary_after (erste Grenze ab Zeitpunkt, kein Fenster/Cap),
News-Fenster x:00:00-x:00:59 asymmetrisch (Block-Semantik). Alles reine Logik ohne
Netzwerk; mutagen wird nicht gebraucht (statische Clip-Dauern injiziert
bzw. ungetestet gelassen - Datei-Messung ist Produktionsweg).
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import clock, orchestrate  # noqa: E402

TZ = ZoneInfo("Europe/Vienna")
BASE = datetime(2027, 1, 15, 14, 0, 0, tzinfo=TZ)


def song(artist, dur):
    return {"artist": artist, "title": f"T-{artist}", "duration_s": dur}


def flat_of(*durs):
    """Flache Sequenz [(t0, t1, song, win)] mit Plan-Uhr-Zeiten."""
    out = []
    t = BASE
    for i, d in enumerate(durs):
        out.append((t, t + timedelta(seconds=d), song(f"S{i}", d),
                    {"key": f"w{i}", "format": f"f{i}"}))
        t += timedelta(seconds=d)
    return out


def dt(h, m, s=0):
    return datetime(BASE.year, BASE.month, BASE.day, h, m, s, tzinfo=TZ)


class TestPlayClockBasics(unittest.TestCase):
    def test_start_end_mit_overlap(self):
        # 3 Songs: 180, 200, 220 s; Grenze = Ende - 8 s Overlap
        c = clock.PlayClock(flat_of(180, 200, 220), 0, BASE, overlap_s=8)
        self.assertEqual(c.start(0), BASE)
        self.assertEqual(c.end(0), BASE + timedelta(seconds=172))
        self.assertEqual(c.start(1), BASE + timedelta(seconds=172))
        self.assertEqual(c.end(1), BASE + timedelta(seconds=364))
        self.assertEqual(c.start(2), BASE + timedelta(seconds=364))

    def test_boundaries_in_fenster(self):
        c = clock.PlayClock(flat_of(180, 200, 220), 0, BASE, overlap_s=8)
        bs = c.boundaries_in(BASE, BASE + timedelta(seconds=1000))
        self.assertEqual([i for i, _ in bs], [0, 1, 2])
        self.assertEqual(bs[0][1], BASE + timedelta(seconds=172))
        # unteres Fenster schneidet die erste Grenze weg
        bs = c.boundaries_in(BASE + timedelta(seconds=200),
                             BASE + timedelta(seconds=1000))
        self.assertEqual([i for i, _ in bs], [1, 2])

    def test_playing_remaining(self):
        c = clock.PlayClock(flat_of(180, 200, 220), 0, BASE, overlap_s=8)
        # 100 s nach Anchor: mitten in Song 0
        idx, off = c.playing_at(BASE + timedelta(seconds=100))
        self.assertEqual((idx, round(off)), (0, 100))
        rest_idx, rest = c.remaining_at(BASE + timedelta(seconds=100))
        self.assertEqual(rest_idx, 0)
        self.assertAlmostEqual(rest, 72.0, places=6)   # 180-8-100
        # exakt an der Grenze: Song 1 laeuft (Grenze = Start des Naechsten)
        idx, off = c.playing_at(BASE + timedelta(seconds=172))
        self.assertEqual(idx, 1)
        # vor dem Anker: keine Aussage
        self.assertIsNone(c.playing_at(BASE - timedelta(seconds=5)))

    def test_insertionen_verschieben(self):
        # M0.5.9: Insertionen spielen TROCKEN (keine Ueberblendung,
        # .liq to_breaks/to_music) - der Clip belegt seine VOLEN Dauer,
        # die Songgrenze mit Insertion bekommt KEINE Crossfade-
        # Gutschrift. Vorher: dur-overlap UND Grenze -8 -> Prognosen
        # hinter einem Break liefen ~16 s zu frueh.
        ins = [{"key": "k", "after_idx": 0, "duration_s": 40.0,
                "kind": "news", "note": ""}]
        c = clock.PlayClock(flat_of(180, 200, 220), 0, BASE, overlap_s=8,
                            insertions=ins)
        # Grenze mit Clip = trockener Schnitt: Song laeuft voll
        self.assertEqual(c.end(0), BASE + timedelta(seconds=180))
        # Clip (40 s) belegt voll, Song 1 startet danach
        self.assertEqual(c.start(1), BASE + timedelta(seconds=220))
        # Song 0 selbst bleibt unberuehrt
        self.assertEqual(c.start(0), BASE)
        # Grenze 1 (ohne Insertion) ueberlappt wieder um 8 s
        self.assertEqual(c.end(1), BASE + timedelta(seconds=412))
        self.assertEqual(c.start(2), BASE + timedelta(seconds=412))
        # playing_at: Song 0 laeuft bis zur vollen Dauer (kein Fade)
        idx, off = c.playing_at(BASE + timedelta(seconds=179))
        self.assertEqual(idx, 0)
        self.assertIsNone(c.playing_at(BASE + timedelta(seconds=181)))


class TestInsertionenPersistenz(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.day = "2027-01-15"

    def test_add_load_idempotent(self):
        clock.save_insertions(self.tmp, self.day, [])
        ins = clock.add_insertion(self.tmp, self.day, "1500_news", 0,
                                  45.0, "news", "test")
        self.assertEqual(len(ins), 1)
        # gleicher Key: kein Doppel
        ins2 = clock.add_insertion(self.tmp, self.day, "1500_news", 0,
                                   45.0, "news", "test")
        self.assertEqual(len(ins2), 1)
        # zweiter Key, frueherer after_idx: sortiert
        clock.add_insertion(self.tmp, self.day, "1500_intro", 0, 12.0,
                            "intro", "x")
        clock.add_insertion(self.tmp, self.day, "1525_back", 2, 9.0,
                            "backannounce", "y")
        loaded = clock.load_insertions(self.tmp, self.day)
        self.assertEqual([i["key"] for i in loaded],
                         ["1500_news", "1500_intro", "1525_back"])

    def test_load_anderer_tag_leer(self):
        clock.save_insertions(self.tmp, self.day, [
            {"key": "k", "after_idx": 0, "duration_s": 10, "kind": "x",
             "note": ""}])
        self.assertEqual(clock.load_insertions(self.tmp, "2027-01-16"), [])


class TestBuildClock(unittest.TestCase):
    def test_mit_truth_anker(self):
        flat = flat_of(180, 200, 220)
        plan = {"date": "2027-01-15", "windows": [{
            "key": "w", "format": "f", "format_name": "F",
            "start_hour": 14, "end_hour": 18,
            "hours": [{"hour": 14, "day_offset": 0, "blocks": [
                {"start": "14:00", "songs": [song("A", 180.0),
                                              song("B", 200.0),
                                              song("C", 220.0)]}]}]}]}
        truth = {"position": 1,
                "pos_at": (BASE + timedelta(seconds=200)).isoformat()}
        c = clock.build_clock(self.tmpdir(), plan, truth,
                              {"audio": {"crossfade_s": 8}})
        self.assertEqual(c.anchor_pos, 1)
        self.assertEqual(c.anchor_at, BASE + timedelta(seconds=200))

    def test_ohne_truth_plan_fallback(self):
        flat = flat_of(180, 200)
        plan = {"date": "2027-01-15", "windows": [{
            "key": "w", "format": "f", "format_name": "F",
            "start_hour": 14, "end_hour": 18,
            "hours": [{"hour": 14, "day_offset": 0, "blocks": [
                {"start": "14:00", "songs": [song("A", 180.0),
                                              song("B", 200.0)]}]}]}]}
        c = clock.build_clock(self.tmpdir(), plan, None, None)
        self.assertIsNotNone(c)
        self.assertEqual(c.anchor_pos, 0)

    def test_leerer_plan_none(self):
        self.assertIsNone(clock.build_clock(
            self.tmpdir(), {"date": "2027-01-15", "windows": []},
            None, None))

    def tmpdir(self):
        import tempfile
        return tempfile.mkdtemp()


class TestBoundaryAfter(unittest.TestCase):
    """boundary_after: erste Songgrenze ab einem Zeitpunkt (Rolling v2.1).

    Kein Fenster, kein Cap: Ziel IST die naechste Luecke nach der
    Ausspielzeit der letzten Sprech-Einheit plus min_gap_s.
    """

    def setUp(self):
        # Grenzen bei +172, +364, +564 s ab 14:00 (Overlap 8 s)
        self.c = clock.PlayClock(flat_of(180, 200, 220), 0, BASE,
                                 overlap_s=8)

    def test_erste_grenze_danach(self):
        # 14:03 = +180 s: Grenze 0 (+172) liegt davor, erste danach +364
        slot = clock.boundary_after(self.c, dt(14, 3))
        self.assertEqual(slot["idx"], 1)
        self.assertEqual(slot["at"], BASE + timedelta(seconds=364))

    def test_grenze_noch_im_ersten_song(self):
        # 14:01 = +60 s: erste Grenze danach ist noch +172 (Song 0 endet)
        slot = clock.boundary_after(self.c, dt(14, 1))
        self.assertEqual(slot["idx"], 0)
        self.assertEqual(slot["at"], BASE + timedelta(seconds=172))

    def test_exakt_auf_der_grenze_inklusive(self):
        # Grenze bei +172 s, not_before exakt darauf -> zaehlt (>=)
        slot = clock.boundary_after(self.c, BASE + timedelta(seconds=172))
        self.assertEqual(slot["idx"], 0)
        self.assertEqual(slot["at"], BASE + timedelta(seconds=172))

    def test_kurz_vor_grenze(self):
        slot = clock.boundary_after(self.c, BASE + timedelta(seconds=171))
        self.assertEqual(slot["idx"], 0)
        self.assertEqual(slot["at"], BASE + timedelta(seconds=172))

    def test_keine_grenze_im_horizont(self):
        # Horizont 1 h, keine Grenze mehr danach (nur 3 Songs)
        slot = clock.boundary_after(self.c, dt(20, 0), horizon_s=3600)
        self.assertIn("dropped", slot)

    def test_horizont_grenzt_candidate(self):
        # Grenze +564 s liegt knapp ausserhalb eines 500-s-Horizonts
        slot = clock.boundary_after(
            self.c, BASE + timedelta(seconds=400), horizon_s=100)
        self.assertIn("dropped", slot)


class TestNewsSlot(unittest.TestCase):
    def test_fall_a_grenze_in_grace_minute(self):
        # Grenze bei 14:00:30 (Song endet 30 s nach Stundenstart)
        c = clock.PlayClock(flat_of(38, 200, 220), 0, BASE, overlap_s=8)
        ns = clock.news_slot(c, dt(14, 0))
        self.assertEqual(ns["mode"], "boundary")
        self.assertEqual(ns["at"], BASE + timedelta(seconds=30))
        self.assertEqual(ns["idx"], 0)

    def test_fall_b_interrupt_mit_rest(self):
        # Grenze weit ausserhalb der x:00-Minute -> Interrupt
        c = clock.PlayClock(flat_of(180, 200, 220), 0, BASE, overlap_s=8)
        ns = clock.news_slot(c, dt(14, 0))
        self.assertEqual(ns["mode"], "interrupt")
        self.assertEqual(ns["at"], dt(14, 0))
        self.assertEqual(ns["idx"], 0)
        self.assertAlmostEqual(ns["rest_s"], 172.0, places=6)

    def test_nie_vor_der_stunde(self):
        # Grenze kurz vor 14:00 zaehlt NICHT (asymmetrisch)
        c = clock.PlayClock(flat_of(172, 200, 220), 0,
                            BASE - timedelta(seconds=180), overlap_s=8)
        ns = clock.news_slot(c, dt(14, 0))
        # naechste Grenze: -180+172-8 = -16 s vor Anchor-Start...
        # Grenze 1 liegt bei -180+172 = -8 s relativ 14:00? Konstruktion:
        # Anchor 13:57, Song 172 s, Overlap 8 -> Ende 14:00:04 - nicht
        # mehr drin. Also Interrupt.
        self.assertEqual(ns["mode"], "interrupt")

    def test_grace_exakt_am_rand(self):
        # Grenze exakt bei x:00:59 -> noch Fall A
        c = clock.PlayClock(flat_of(67, 200, 220), 0, BASE, overlap_s=8)
        ns = clock.news_slot(c, dt(14, 0))
        self.assertEqual(ns["mode"], "boundary")
        self.assertEqual(ns["at"], BASE + timedelta(seconds=59))


if __name__ == "__main__":
    unittest.main()
