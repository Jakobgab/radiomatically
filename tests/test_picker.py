import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import picker


def song(artist, title, genre="classic rock", dur=200.0, album="Album 1",
         year=1977, energy=0.6):
    return {"artist": artist, "title": title, "album": album, "genre": genre,
            "year": year, "duration_s": dur, "energy": energy,
            "path": f"/m/{artist}-{title}.mp3"}


FMT = {
    "name": "Test Drive",
    "seeds": ["Fleetwood Mac - Dreams", "Steely Dan - Aja"],
    "music": {"genre_keywords": ["classic rock", "jazz rock"], "era": [1970, 1990]},
    "exceptions": [],
}


class TestCandidates(unittest.TestCase):

    def test_seeds_are_core(self):
        lib = [song("Fleetwood Mac", "Dreams"), song("Eagles", "Take It Easy"),
               song("Somebody", "Unrelated", genre="techno")]
        cands, log = picker.candidate_set(lib, FMT)
        keys = [c["song"]["_key"] for c in cands]
        self.assertIn("fleetwood mac - dreams", keys)
        self.assertIn("eagles - take it easy", keys)   # Genre-Treffer
        self.assertNotIn("somebody - unrelated", keys)
        core = [c for c in cands if c["core"]]
        self.assertEqual(len(core), 1)  # nur der Seed
        # Seed-Treffer (3.0) + Genre-Treffer (1.0) = Format-Kern 4.0
        self.assertEqual(core[0]["weight"], 4.0)

    def test_era_filter(self):
        lib = [song("X", "Old", year=1965, genre="classic rock"),
               song("Y", "Fit", year=1980, genre="classic rock")]
        cands, _ = picker.candidate_set(lib, FMT)
        keys = [c["song"]["artist"] for c in cands]
        self.assertEqual(keys, ["Y"])

    def test_empty_set_logs(self):
        cands, log = picker.candidate_set(
            [song("N", "T", genre="techno")], FMT)
        self.assertEqual(cands, [])
        self.assertTrue(any("leer" in l for l in log))


class TestScreen(unittest.TestCase):

    def test_song_cooldown(self):
        now = 100000.0
        cands = [{"song": song("A", "S"), "weight": 1.0, "core": False}]
        # vor 7 h gespielt -> gesperrt (Coollist 8 h)
        played = [{"artist": "A", "title": "S", "ts": now - 7 * 3600}]
        ok, log = picker.screen(cands, played, now)
        self.assertEqual(ok, [])
        # vor 9 h -> erlaubt
        played = [{"artist": "A", "title": "S", "ts": now - 9 * 3600}]
        ok, _ = picker.screen(cands, played, now)
        self.assertEqual(len(ok), 1)

    def test_artist_separation(self):
        now = 100000.0
        cands = [{"song": song("A", "S1"), "weight": 1.0, "core": False}]
        played = [{"artist": "A", "title": "Anders", "ts": now - 30 * 60}]
        ok, log = picker.screen(cands, played, now)
        self.assertEqual(ok, [])
        played = [{"artist": "A", "title": "Anders", "ts": now - 2 * 3600}]
        ok, _ = picker.screen(cands, played, now)
        self.assertEqual(len(ok), 1)


class TestBlock(unittest.TestCase):

    def test_duration_matching(self):
        lib = [song(f"Artist{i}", f"Song{i}", dur=200.0, album=f"Alb{i}")
               for i in range(20)]
        lib += [song("Fleetwood Mac", "Dreams", dur=210.0, album="Rumours")]
        played = []
        pick = picker.pick_block(lib, FMT, window_s=20 * 60, played=played,
                                now_s=0.0, rng=random.Random(7))
        self.assertGreater(len(pick.songs), 0)
        # Ziel: 20 min, Toleranz 30 s; entweder exact oder klar geloggt
        self.assertIn(pick.mode, ("exact", "fade_early", "underfilled"))
        self.assertTrue(pick.log)
        # Kein Artist doppelt im Block
        artists = [s["artist"] for s in pick.songs]
        self.assertEqual(len(artists), len(set(artists)))
        if pick.mode == "exact":
            self.assertLessEqual(abs(pick.filled_s - 20 * 60), 30 + 8)

    def test_double_shot_allows_two(self):
        fmt = {**FMT, "exceptions": ["double_shot"]}
        lib = [song("Led Zeppelin", "Song1", dur=240, album="L1"),
               song("Led Zeppelin", "Song2", dur=240, album="L2"),
               song("Led Zeppelin", "Song3", dur=240, album="L3"),
               song("Led Zeppelin", "Song4", dur=240, album="L4")]
        lib[0]["genre"] = "hard rock"
        lib[1]["genre"] = "hard rock"
        lib[2]["genre"] = "hard rock"
        lib[3]["genre"] = "hard rock"
        fmt2 = {**fmt, "music": {"genre_keywords": ["hard rock"], "era": [1970, 1990]}}
        pick = picker.pick_block(lib, fmt2, window_s=17 * 60, played=[],
                                 now_s=0.0, rng=random.Random(3))
        artists = [s["artist"] for s in pick.songs]
        # double_shot: derselbe Artist darf zweimal im Block vorkommen
        self.assertEqual(artists.count("Led Zeppelin"), 2)
        # und genau deshalb gibt es zwei Songs statt einem
        self.assertEqual(len(artists), 2)

    def test_seed_survives_when_not_on_cooldown(self):
        lib = [song("Fleetwood Mac", "Dreams", album="R"),
               song("A", "B", album="C")]
        pick = picker.pick_block(lib, FMT, window_s=5 * 60, played=[],
                                 now_s=0.0, rng=random.Random(1))
        keys = [s["_key"] for s in pick.songs]
        self.assertIn("fleetwood mac - dreams", keys)
        # Und der Log erklaert es
        self.assertTrue(any("Kern" in l for l in pick.log))

    def test_blocked_seed_is_logged(self):
        lib = [song("Fleetwood Mac", "Dreams", album="R"),
               song("A", "B", album="C"), song("D", "E", album="F")]
        now = 100000.0
        played = [{"artist": "Fleetwood Mac", "title": "Dreams",
                   "ts": now - 10 * 60}]
        pick = picker.pick_block(lib, FMT, window_s=5 * 60, played=played,
                                 now_s=now, rng=random.Random(1))
        keys = [s["_key"] for s in pick.songs]
        self.assertNotIn("fleetwood mac - dreams", keys)
        self.assertTrue(any("SCREEN OUT" in l for l in pick.log))




class TestFallbackAll(unittest.TestCase):
    def test_no_fallback_by_default(self):
        lib = [{"path": "a", "artist": "X", "title": "Y", "genre": "rock",
                 "duration_s": 200.0, "year": 1980, "album": ""}]
        cands, log = picker.candidate_set(lib, {"seeds": ["A - B"]})
        self.assertEqual(cands, [])

    def test_fallback_all_takes_whole_library(self):
        lib = [{"path": "a", "artist": "X", "title": "Y", "genre": "rock",
                "duration_s": 200.0, "year": 1980, "album": ""},
               {"path": "b", "artist": "Z", "title": "W", "genre": "pop",
                "duration_s": 180.0, "year": 1990, "album": ""}]
        cands, log = picker.candidate_set(lib, {"seeds": ["A - B"],
                                                "fallback_all": True})
        self.assertEqual(len(cands), 2)
        self.assertTrue(all(c["weight"] == 1.0 and not c["core"] for c in cands))
        self.assertTrue(any("NOTFALL" in l for l in log))

if __name__ == "__main__":
    unittest.main()
