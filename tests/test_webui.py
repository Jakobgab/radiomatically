"""Tests fuer src/webui.py (M0.4.7: ICY-Extraktion + Now-Playing-Seite)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import webui  # noqa: E402


class TestExtractSource(unittest.TestCase):
    def test_liste_mehrere_mounts_treffer_per_listenurl(self):
        stats = {"icestats": {"source": [
            {"listenurl": "http://x:8000/other.mp3", "title": "A - a"},
            {"listenurl": "http://x:8000/RADIOMATICALLY.mp3",
             "title": "B - b", "listeners": 3},
        ]}}
        src = webui.extract_source(stats)
        self.assertEqual(src["title"], "B - b")
        self.assertEqual(src["listeners"], 3)

    def test_ein_mount_als_dict(self):
        stats = {"icestats": {"source": {
            "listenurl": "http://x/radiomatically.mp3", "title": "C - c"}}}
        self.assertEqual(webui.extract_source(stats)["title"], "C - c")

    def test_kein_treffer_faelgt_auf_ersten_mount(self):
        stats = {"icestats": {"source": [
            {"listenurl": "http://x/other", "title": "D - d"}]}}
        self.assertEqual(webui.extract_source(stats)["title"], "D - d")

    def test_leere_stats(self):
        self.assertIsNone(webui.extract_source({"icestats": {}}))
        self.assertIsNone(webui.extract_source({}))

    def test_icy_title_ohne_artist(self):
        stats = {"icestats": {"source": {
            "listenurl": "http://x/radiomatically.mp3", "title": "NurEinTitel"}}}
        self.assertEqual(webui.extract_source(stats)["title"], "NurEinTitel")


class TestIcecastNowPlaying(unittest.TestCase):
    def test_nicht_erreichbar_liefert_fehlerdict(self):
        alt = webui._ICECAST_URL
        webui._ICECAST_URL = "http://127.0.0.1:1/status-json.xsl"
        try:
            res = webui.icecast_now_playing(timeout=0.5)
        finally:
            webui._ICECAST_URL = alt
        self.assertIsNone(res["title"])
        self.assertEqual(res["listeners"], 0)
        self.assertIsNotNone(res["error"])

    def test_html_escapter_titel_wird_entescapt(self):
        # Icecast status-json.xsl escapt Nicht-ASCII zu numerischen
        # Referenzen (on air 17.12.: "&#39640;..." statt 高中正義):
        # icecast_now_playing liefert die echten Zeichen.
        body = json.dumps({"icestats": {"source": {
            "listenurl": "http://x/radiomatically.mp3",
            "title": "&#39640;&#20013;&#27491;&#32681; - "
                     "&#12405;&#12358;&#12426;&#12435;",
            "listeners": 5}}}).encode("utf-8")

        class _Resp:
            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        alt = webui._ICECAST_URL
        alt_open = webui.urllib.request.urlopen
        webui._ICECAST_URL = "http://icecast/status-json.xsl"
        webui.urllib.request.urlopen = lambda url, timeout=None: _Resp()
        try:
            res = webui.icecast_now_playing()
        finally:
            webui._ICECAST_URL = alt
            webui.urllib.request.urlopen = alt_open
        self.assertEqual(res["title"], "高中正義 - ふうりん")
        self.assertEqual(res["listeners"], 5)
        self.assertIsNone(res["error"])


class TestPage(unittest.TestCase):
    def test_page_hat_live_mechanik(self):
        for marker in ("document.title", "/live", "/now-playing",
                      "setInterval"):
            self.assertIn(marker, webui.PAGE)

    def test_page_fiel_auf_plan_zurueck(self):
        # Fallback: wenn /live leer bleibt, greift plan.now
        self.assertIn("plan.now", webui.PAGE)

    def test_title_tag_vorhanden(self):
        self.assertIn("<title>Radiomatically</title>", webui.PAGE)


if __name__ == "__main__":
    unittest.main()
