"""Tests fuer src/similarity.py (AudioMuse-Client, Cache, ensure).

Kein Netzwerk: der Transport wird per Mock injiziert.
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import similarity  # noqa: E402


def _response(rows):
    return json.dumps(rows).encode("utf-8")


ROWS = [
    {"item_id": "1", "author": "Tom Petty", "title": "Free Fallin'",
     "album": "Full Moon Fever", "distance": 0.12},
    {"item_id": "2", "author": "Eagles", "title": "Take It Easy",
     "album": "", "distance": "kaputt"},          # distance unbrauchbar -> None
    {"item_id": "3", "author": "", "title": "Ohne Artist"},   # wird verworfen
]


class MockTransport:
    """Zaehlt Calls, liefert Zeilen oder wirft/fehlschlaegt kontrolliert."""

    def __init__(self, body=_response(ROWS), error=None, http_error=None):
        self.body = body
        self.error = error
        self.http_error = http_error
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        if self.error:
            raise self.error
        if self.http_error:
            raise self.http_error
        return self.body


class TestSimilarTracks(unittest.TestCase):

    def test_parses_rows_and_drops_unusable(self):
        t = MockTransport()
        rows = similarity.similar_tracks("http://am:8000/", "X", "Y", 50,
                                         token="secret", transport=t)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["author"], "Tom Petty")
        self.assertEqual(rows[0]["distance"], 0.12)
        self.assertIsNone(rows[1]["distance"])

    def test_url_and_auth_header(self):
        t = MockTransport()
        similarity.similar_tracks("http://am:8000", "A B", "T&Q", 25,
                                  token="tok", transport=t)
        url = t.calls[0]["url"]
        self.assertIn("/api/similar_tracks?", url)
        self.assertIn("artist=A+B", url)
        self.assertIn("title=T%26Q", url)
        self.assertIn("n=25", url)
        self.assertIn("eliminate_duplicates=true", url)
        self.assertEqual(t.calls[0]["headers"]["Authorization"], "Bearer tok")

    def test_no_token_no_auth_header(self):
        t = MockTransport()
        similarity.similar_tracks("http://am:8000", "A", "T", 5, transport=t)
        self.assertNotIn("Authorization", t.calls[0]["headers"])

    def test_error_dict_raises(self):
        t = MockTransport(body=json.dumps(
            {"error": "Target track not found."}).encode())
        with self.assertRaises(similarity.SimilarityError) as cm:
            similarity.similar_tracks("http://am:8000", "A", "T", 5,
                                      transport=t)
        self.assertIn("Target track not found", str(cm.exception))

    def test_http_error_raises(self):
        err = urllib.error.HTTPError(
            "u", 500, "Server Error", None, None)  # type: ignore[arg-type]
        t = MockTransport(http_error=err)
        with self.assertRaises(similarity.SimilarityError):
            similarity.similar_tracks("http://am:8000", "A", "T", 5,
                                      transport=t)

    def test_network_error_raises(self):
        t = MockTransport(error=urllib.error.URLError("refused"))
        with self.assertRaises(similarity.SimilarityError):
            similarity.similar_tracks("http://am:8000", "A", "T", 5,
                                      transport=t)

    def test_broken_json_raises(self):
        t = MockTransport(body=b"not json")
        with self.assertRaises(similarity.SimilarityError):
            similarity.similar_tracks("http://am:8000", "A", "T", 5,
                                      transport=t)


class TestCache(unittest.TestCase):

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = {"version": 1, "entries":
                     {"a - b": {"fetched_at": 1.0, "n": 50, "results": []}}}
            similarity.save_cache(tmp, cache)
            loaded = similarity.load_cache(tmp)
            self.assertEqual(loaded["version"], 1)
            self.assertIn("a - b", loaded["entries"])

    def test_missing_and_broken_cache_start_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(similarity.load_cache(tmp)["entries"], {})
            with open(os.path.join(tmp, "similarity.json"), "w") as f:
                f.write("{murks")
            self.assertEqual(similarity.load_cache(tmp)["entries"], {})

    def test_wrong_version_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "similarity.json"), "w") as f:
                json.dump({"version": 99, "entries": {"x": {}}}, f)
            self.assertEqual(similarity.load_cache(tmp)["entries"], {})

    def test_sim_map_skips_error_entries(self):
        cache = {"version": 1, "entries": {
            "ok": {"results": [{"author": "A", "title": "T",
                                "album": "", "distance": 0.1}]},
            "bad": {"results": [], "error": "HTTP 500"},
        }}
        sim = similarity.sim_map_from_cache(cache)
        self.assertEqual(list(sim), ["ok"])


class TestEnsure(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_fetches_missing_and_caches(self):
        t = MockTransport()
        sim, notes, fetched = similarity.ensure(
            ["Fleetwood Mac - Dreams"], "http://am:8000", "tok",
            self.state, transport=t)
        self.assertEqual(fetched, 1)
        self.assertEqual(len(sim["fleetwood mac - dreams"]), 2)
        # zweiter Lauf: nichts mehr zu holen
        t2 = MockTransport()
        sim2, notes2, fetched2 = similarity.ensure(
            ["Fleetwood Mac - Dreams"], "http://am:8000", "tok",
            self.state, transport=t2)
        self.assertEqual(fetched2, 0)
        self.assertEqual(t2.calls, [])
        self.assertEqual(sim2, sim)

    def test_dedupes_seeds_across_formats(self):
        t = MockTransport()
        sim, _notes, fetched = similarity.ensure(
            ["Tycho - A Walk", "Tycho - A Walk"], "http://am:8000", "",
            self.state, transport=t)
        self.assertEqual(fetched, 1)
        self.assertEqual(len(t.calls), 1)

    def test_error_entries_are_retried_only_after_window(self):
        t = MockTransport(error=urllib.error.URLError("down"))
        sim, notes, fetched = similarity.ensure(
            ["X - Y"], "http://am:8000", "", self.state, transport=t)
        self.assertEqual(sim, {})
        self.assertTrue(notes)
        # sofort wieder: innerhalb retry_after_h kein neuer Versuch
        t2 = MockTransport()
        sim2, _notes, fetched2 = similarity.ensure(
            ["X - Y"], "http://am:8000", "", self.state, transport=t2)
        self.assertEqual(fetched2, 0)
        self.assertEqual(t2.calls, [])
        # force ueberspringt die Wartefrist
        t3 = MockTransport()
        sim3, _notes, fetched3 = similarity.ensure(
            ["X - Y"], "http://am:8000", "", self.state, transport=t3,
            force=True)
        self.assertEqual(fetched3, 1)

    def test_force_refetches_usable_entries(self):
        t = MockTransport()
        similarity.ensure(["X - Y"], "http://am:8000", "", self.state,
                          transport=t)
        t2 = MockTransport()
        similarity.ensure(["X - Y"], "http://am:8000", "", self.state,
                          transport=t2, force=True)
        self.assertEqual(len(t2.calls), 1)

    def test_higher_top_n_refetches(self):
        t = MockTransport()
        similarity.ensure(["X - Y"], "http://am:8000", "", self.state,
                          top_n=20, transport=t)
        t2 = MockTransport()
        similarity.ensure(["X - Y"], "http://am:8000", "", self.state,
                          top_n=50, transport=t2)
        self.assertEqual(len(t2.calls), 1)   # n=20 genuegt nicht fuer 50

    def test_bad_seed_format_is_noted_not_fetched(self):
        t = MockTransport()
        sim, notes, fetched = similarity.ensure(
            ["NurEinName"], "http://am:8000", "", self.state, transport=t)
        self.assertEqual(t.calls, [])
        self.assertTrue(any("unbrauchbar" in n for n in notes))

    def test_circuit_breaker_skips_rest(self):
        """Nach 3 Netzwerk-Fehlern in Folge werden Rest-Seeds geskippt."""
        t = MockTransport(error=urllib.error.URLError("down"))
        sim, notes, fetched = similarity.ensure(
            ["A - B", "C - D", "E - F", "G - H", "I - J"],
            "http://am:8000", "", self.state, transport=t)
        self.assertEqual(fetched, 0)
        self.assertEqual(len(t.calls), similarity.NET_FAIL_LIMIT)
        self.assertTrue(any("Circuit-Breaker" in n for n in notes))

    def test_http_errors_do_not_trip_breaker(self):
        """404er (falsche Tags) zaehlen nicht als Netzwerk-Fehler."""
        body = json.dumps({"error": "Target track not found."}).encode()
        t = MockTransport(body=body)
        sim, notes, fetched = similarity.ensure(
            [f"A{i} - B{i}" for i in range(6)],
            "http://am:8000", "", self.state, transport=t)
        self.assertEqual(len(t.calls), 6)   # alle versucht

    def test_coverage(self):
        t = MockTransport()
        similarity.ensure(["A - B", "C - D"], "http://am:8000", "",
                          self.state, transport=t)
        sim = similarity.cached_sim(self.state)
        total, have, missing = similarity.coverage(["A - B", "C - D", "E - F"],
                                                   sim)
        self.assertEqual((total, have), (3, 2))
        self.assertEqual(missing, ["E - F"])


if __name__ == "__main__":
    unittest.main()