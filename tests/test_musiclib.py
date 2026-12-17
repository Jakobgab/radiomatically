"""Tests fuer src/musiclib.py (Cache, Normalisierung, Stats)."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import musiclib  # noqa: E402


def _song(path="x.mp3", artist="A", title="T", **kw):
    s = {"path": path, "artist": artist, "title": title, "album": "",
         "genre": "", "year": 0, "duration_s": 0.0, "disc": 0, "track": 0}
    s.update(kw)
    return s


class TestParseYear(unittest.TestCase):
    def test_iso_date(self):
        self.assertEqual(musiclib.parse_year("1987-06-15"), 1987)

    def test_bare_year(self):
        self.assertEqual(musiclib.parse_year("1987"), 1987)

    def test_int(self):
        self.assertEqual(musiclib.parse_year(1987), 1987)

    def test_garbage(self):
        self.assertEqual(musiclib.parse_year(""), 0)
        self.assertEqual(musiclib.parse_year(None), 0)
        self.assertEqual(musiclib.parse_year("unknown"), 0)
        self.assertEqual(musiclib.parse_year("999999"), 0)


class TestFinalize(unittest.TestCase):
    def test_drops_untagged(self):
        out = musiclib.finalize([_song(), _song(artist="", title="X")])
        self.assertEqual(len(out), 1)

    def test_dedupes_by_path(self):
        out = musiclib.finalize([_song(), _song()])
        self.assertEqual(len(out), 1)

    def test_cleans_whitespace(self):
        out = musiclib.finalize([_song(artist="  Fleetwood   Mac ")])
        self.assertEqual(out[0]["artist"], "Fleetwood Mac")

    def test_duration_coercion(self):
        out = musiclib.finalize([_song(duration_s=None), _song(path="y", duration_s="abc")])
        self.assertEqual(out[0]["duration_s"], 0.0)
        self.assertEqual(out[1]["duration_s"], 0.0)

    def test_sorted_stably(self):
        out = musiclib.finalize([_song(artist="zzz"), _song(path="b", artist="aaa")])
        self.assertEqual(out[0]["artist"], "aaa")


class TestCache(unittest.TestCase):
    def test_roundtrip_and_scan_from_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "library.json")
            songs = [_song(path="/m/a.mp3", artist="A"), _song(path="/m/b.mp3", artist="B")]
            musiclib.save_cache(cache, "/m", songs)
            loaded = musiclib.load_cache(cache)
            self.assertEqual(loaded["version"], musiclib.CACHE_VERSION)
            self.assertEqual(loaded["music_dir"], "/m")
            self.assertEqual(len(loaded["songs"]), 2)
            # scan ohne force und ohne mutagen: muss aus dem Cache kommen
            out = musiclib.scan("/m", cache)
            self.assertEqual(len(out), 2)

    def test_scan_rejects_wrong_dir_without_mutagen(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "library.json")
            musiclib.save_cache(cache, "/m", [_song()])
            # gleiche Version, anderer music_dir -> Cache passt nicht,
            # mutagen fehlt -> klarer Fehler statt stiller Falschauswahl
            with self.assertRaises(RuntimeError):
                musiclib.scan("/other", cache)

    def test_load_cache_rejects_wrong_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "library.json")
            with open(cache, "w") as f:
                import json
                json.dump({"version": 1, "songs": []}, f)
            self.assertIsNone(musiclib.load_cache(cache))


class TestStats(unittest.TestCase):
    def test_stats(self):
        songs = [
            _song(artist="A", album="X", genre="rock", duration_s=120),
            _song(path="b", artist="B", album="Y", genre="rock", duration_s=180),
            _song(path="c", artist="A", genre="", duration_s=240),
        ]
        st = musiclib.stats(songs)
        self.assertEqual(st["songs"], 3)
        self.assertEqual(st["artists"], 2)
        self.assertEqual(st["albums"], 2)
        self.assertEqual(st["total_h"], 0.15)   # 540 s
        self.assertEqual(st["avg_s"], 180)
        self.assertEqual(st["no_genre"], 1)
        self.assertEqual(st["top_genres"][0], ("rock", 2))


if __name__ == "__main__":
    unittest.main()
