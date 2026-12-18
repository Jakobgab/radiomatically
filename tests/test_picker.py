import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import picker, similarity


def song(artist, title, genre="classic rock", dur=200.0, album="Album 1",
         year=1977, energy=0.6):
    return {"artist": artist, "title": title, "album": album, "genre": genre,
            "year": year, "duration_s": dur, "energy": energy,
            "path": f"/m/{artist}-{title}.mp3"}


FMT = {
    "name": "Test Drive",
    "seeds": ["Fleetwood Mac - Dreams", "Steely Dan - Aja"],
    "exceptions": [],
}


def sim_rows(*pairs):
    """pairs: (artist, title) -> AudioMuse-Zeile."""
    return [{"author": a, "title": t, "album": "X", "distance": 0.1}
            for a, t in pairs]


class TestCandidates(unittest.TestCase):

    def test_seeds_are_core_without_sim(self):
        lib = [song("Fleetwood Mac", "Dreams"),
               song("Steely Dan", "Aja"),
               song("Somebody", "Unrelated")]
        cands, log = picker.candidate_set(lib, FMT)
        keys = [c["song"]["_key"] for c in cands]
        self.assertEqual(sorted(keys),
                         ["fleetwood mac - dreams", "steely dan - aja"])
        core = [c for c in cands if c["core"]]
        self.assertEqual(len(core), 2)      # beide Seeds = Kern
        self.assertTrue(all(c["weight"] == 3.0 for c in core))
        self.assertTrue(any("KANDIDATEN" in l for l in log))

    def test_sim_candidate_weight_1(self):
        lib = [song("Fleetwood Mac", "Dreams"),
               song("Tom Petty", "Free Fallin'")]
        sim = {"fleetwood mac - dreams": sim_rows(("Tom Petty", "Free Fallin'"))}
        cands, log = picker.candidate_set(lib, FMT, sim)
        by_key = {c["song"]["_key"]: c for c in cands}
        self.assertEqual(by_key["tom petty - free fallin'"]["weight"], 1.0)
        self.assertFalse(by_key["tom petty - free fallin'"]["core"])
        self.assertTrue(any("SIMILARITY" in l for l in log))

    def test_sim_overlap_makes_core(self):
        """SPEC 3.2: Song in >=2 Seed-Listen = Format-Kern."""
        lib = [song("Fleetwood Mac", "Dreams"),
               song("Steely Dan", "Aja"),
               song("Tom Petty", "Free Fallin'")]
        sim = {
            "fleetwood mac - dreams": sim_rows(("Tom Petty", "Free Fallin'")),
            "steely dan - aja": sim_rows(("Tom Petty", "Free Fallin'")),
        }
        cands, _log = picker.candidate_set(lib, FMT, sim)
        by_key = {c["song"]["_key"]: c for c in cands}
        overlap = by_key["tom petty - free fallin'"]
        self.assertTrue(overlap["core"])
        self.assertEqual(overlap["weight"], 2.0)   # 1.0 je Seed-Liste

    def test_sim_rows_not_in_library_are_ignored(self):
        lib = [song("Fleetwood Mac", "Dreams")]
        sim = {"fleetwood mac - dreams":
               sim_rows(("Ghost Band", "Nirwana-Titel"))}
        cands, log = picker.candidate_set(lib, FMT, sim)
        self.assertEqual(len(cands), 1)
        self.assertTrue(any("SIMILARITY" in l for l in log))

    def test_no_era_filter_remaster_years_kept(self):
        # M0.3.1: Era-Filter entfernt. Year-Tags sind in der echten
        # Bibliothek oft Reissue-/Remaster-Jahre (Dreams=2011, Aja=2023);
        # ein Filter haette die Original-Songs rausgeworfen. Seeds und
        # Similarity-Treffer duerfen also KEINES Jahr-Filter unterliegen.
        lib = [song("X", "Old", year=1965), song("Y", "Fit", year=1980),
               song("Z", "Remaster", year=2024)]
        fmt = {"seeds": ["X - Old", "Z - Remaster"], "exceptions": []}
        cands, _log = picker.candidate_set(lib, fmt)
        self.assertEqual({c["song"]["artist"] for c in cands},
                         {"X", "Z"})

    def test_sim_candidates_ignore_year(self):
        lib = [song("Fleetwood Mac", "Dreams", year=1977),
               song("Tom Petty", "Free Fallin'", year=1989),
               song("Nirvana", "Smells Like Teen Spirit", year=1991)]
        sim = {"fleetwood mac - dreams": sim_rows(
            ("Tom Petty", "Free Fallin'"), ("Nirvana", "Smells Like Teen Spirit"))}
        cands, _log = picker.candidate_set(lib, FMT, sim)
        artists = {c["song"]["artist"] for c in cands}
        self.assertIn("Tom Petty", artists)
        self.assertIn("Nirvana", artists)   # Jahr 1991 wird nicht gefiltert

    def test_empty_set_logs(self):
        cands, log = picker.candidate_set(
            [song("N", "T", genre="techno")], FMT)
        self.assertEqual(cands, [])
        self.assertTrue(any("leer" in l for l in log))

    def test_no_fallback_even_if_flagged(self):
        """Jakobs Entscheidung: kein Behelfs-Musik, auch nicht per Flag."""
        lib = [{"path": "a", "artist": "X", "title": "Y", "genre": "rock",
                "duration_s": 200.0, "year": 1980, "album": ""}]
        cands, log = picker.candidate_set(
            lib, {"seeds": ["A - B"], "fallback_all": True})
        self.assertEqual(cands, [])
        self.assertFalse(any("NOTFALL" in l for l in log))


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

    def test_duration_matching_with_sim(self):
        lib = [song(f"Artist{i}", f"Song{i}", dur=200.0, album=f"Alb{i}")
               for i in range(20)]
        lib += [song("Fleetwood Mac", "Dreams", dur=210.0, album="Rumours")]
        sim = {"fleetwood mac - dreams": sim_rows(
            *((f"Artist{i}", f"Song{i}") for i in range(20)))}
        pick = picker.pick_block(lib, FMT, window_s=20 * 60, played=[],
                                 now_s=0.0, rng=random.Random(7), sim=sim)
        self.assertGreater(len(pick.songs), 0)
        self.assertIn(pick.mode, ("exact", "fade_early", "underfilled"))
        self.assertTrue(pick.log)
        # Kein Artist doppelt im Block
        artists = [s["artist"] for s in pick.songs]
        self.assertEqual(len(artists), len(set(artists)))
        if pick.mode == "exact":
            self.assertLessEqual(abs(pick.filled_s - 20 * 60), 30 + 8)

    def test_double_shot_allows_two(self):
        fmt = {**FMT, "exceptions": ["double_shot"],
               "seeds": ["Led Zeppelin - Song1"]}
        lib = [song("Led Zeppelin", "Song1", dur=240, album="L1"),
               song("Led Zeppelin", "Song2", dur=240, album="L2"),
               song("Led Zeppelin", "Song3", dur=240, album="L3"),
               song("Led Zeppelin", "Song4", dur=240, album="L4")]
        sim = {"led zeppelin - song1": sim_rows(
            ("Led Zeppelin", "Song2"), ("Led Zeppelin", "Song3"),
            ("Led Zeppelin", "Song4"))}
        pick = picker.pick_block(lib, fmt, window_s=17 * 60, played=[],
                                 now_s=0.0, rng=random.Random(3), sim=sim)
        artists = [s["artist"] for s in pick.songs]
        # double_shot: derselbe Artist darf zweimal im Block vorkommen
        self.assertEqual(artists.count("Led Zeppelin"), 2)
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


class TestGummiFiller(unittest.TestCase):
    """M0.5.8: Der Gummi nimmt den PASSENDEN Filler (Obergrenze
    gap + gummi_max_extra_s), nicht mehr den laengsten Kandidaten."""

    def _lib(self, with_filler):
        lib = [song("Fleetwood Mac", "Dreams", dur=460, album="Rumours"),
               song("Monster", "Echoes 23min", dur=1400, album="M")]
        if with_filler:
            lib.append(song("Filler", "Passt Fast", dur=190, album="F"))
        return lib

    def _sim(self, with_filler):
        rows = sim_rows(("Monster", "Echoes 23min"))
        if with_filler:
            rows += sim_rows(("Filler", "Passt Fast"))
        return {"fleetwood mac - dreams": rows}

    def test_gummi_waehlt_passenden_statt_laengsten_filler(self):
        """Restluecke 132 s: der 190-s-Filler wird genommen (Block endet
        66 s nach Ziel, innerhalb der 120-s-Obergrenze), das 23-Min-
        Monster NICHT - vorher war genau das der Echoes-Fund."""
        pick = picker.pick_block(self._lib(True), FMT, window_s=600,
                                 played=[], now_s=0.0,
                                 rng=random.Random(1), sim=self._sim(True))
        titles = [s["title"] for s in pick.songs]
        self.assertIn("Dreams", titles)
        self.assertIn("Passt Fast", titles)
        self.assertNotIn("Echoes 23min", titles)
        self.assertEqual(pick.mode, "fade_early")
        self.assertLessEqual(pick.filled_s - 600, 120)
        self.assertTrue(any("passgenauer Filler" in l for l in pick.log))

    def test_gummi_ohne_passenden_filler_underfilled(self):
        """Nur das Monster im Pool: kein Filler im Suchfenster
        102-252 s -> Block bleibt underfilled, Monster bleibt draussen."""
        pick = picker.pick_block(self._lib(False), FMT, window_s=600,
                                 played=[], now_s=0.0,
                                 rng=random.Random(1), sim=self._sim(False))
        titles = [s["title"] for s in pick.songs]
        self.assertEqual(titles, ["Dreams"])
        self.assertNotIn("Echoes 23min", titles)
        self.assertEqual(pick.mode, "underfilled")
        self.assertTrue(any("ohne passenden Filler" in l for l in pick.log))


class TestSeedParsing(unittest.TestCase):
    """similarity.parse_seed/similarity.seed_key sind picker-kompatibel."""

    def test_parse_first_dash(self):
        self.assertEqual(similarity.parse_seed("Fleetwood Mac - Dreams"),
                         ("Fleetwood Mac", "Dreams"))
        self.assertEqual(similarity.parse_seed("Pink Floyd - One - Two"),
                         ("Pink Floyd", "One - Two"))

    def test_seed_key_matches_picker(self):
        seed = "  Fleetwood Mac -  Dreams "
        self.assertEqual(similarity.seed_key(seed),
                         picker.song_key("Fleetwood Mac", "Dreams"))


if __name__ == "__main__":
    unittest.main()