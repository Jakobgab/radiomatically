import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import cfg


class TestMiniYaml(unittest.TestCase):

    def test_scalar_types(self):
        doc = cfg.mini_load("""
name: "Radiomatically"
count: 42
pi: 3.5
flag: true
off: no
nothing: null
inline: [a, b, 3]
""")
        self.assertEqual(doc["name"], "Radiomatically")
        self.assertEqual(doc["count"], 42)
        self.assertEqual(doc["pi"], 3.5)
        self.assertIs(doc["flag"], True)
        self.assertIs(doc["off"], False)
        self.assertIs(doc["nothing"], None)
        self.assertEqual(doc["inline"], ["a", "b", 3])

    def test_nested_maps_and_lists(self):
        doc = cfg.mini_load("""
llm:
  base_url: "http://10.0.0.50:8080/v1"
  model: gemma
seeds:
  - "Fleetwood Mac - Dreams"
  - Eagles - Take It Easy
music:
  genre_keywords: [classic rock, rock]
  era:
    - 1970
    - 1985
""")
        self.assertEqual(doc["llm"]["base_url"], "http://10.0.0.50:8080/v1")
        self.assertEqual(doc["seeds"][0], "Fleetwood Mac - Dreams")
        self.assertEqual(doc["seeds"][1], "Eagles - Take It Easy")
        self.assertEqual(doc["music"]["genre_keywords"], ["classic rock", "rock"])
        self.assertEqual(doc["music"]["era"], [1970, 1985])

    def test_list_of_maps(self):
        doc = cfg.mini_load("""
mood_grid:
  - key: morning
    start_hour: 6
    end_hour: 9
    formats: [a, b]
  - key: midday
    start_hour: 9
    end_hour: 13
    formats:
      - deep_cuts
      - city_pop_brunch
""")
        wins = doc["mood_grid"]
        self.assertEqual(len(wins), 2)
        self.assertEqual(wins[0]["key"], "morning")
        self.assertEqual(wins[0]["formats"], ["a", "b"])
        self.assertEqual(wins[1]["formats"], ["deep_cuts", "city_pop_brunch"])

    def test_comments_and_hashes_in_quotes(self):
        doc = cfg.mini_load("""
# Kommentar
url: "http://x/#anchor"   # inline kommentar
plain: value # noch einer
""")
        self.assertEqual(doc["url"], "http://x/#anchor")
        self.assertEqual(doc["plain"], "value")

    def test_real_configs_parse(self):
        """Die echten Config-Dateien muessen sauber laden."""
        repo = os.path.join(os.path.dirname(__file__), "..")
        conf = cfg.load_configs(os.path.join(repo, "config"))
        fmt = conf["formats"]
        self.assertIn("mood_grid", fmt)
        self.assertIn("formats", fmt)
        self.assertEqual(len(fmt["mood_grid"]), 7)
        # Jedes Format des Grids existiert im Pool
        for win in fmt["mood_grid"]:
            for f in win["formats"]:
                self.assertIn(f, fmt["formats"], f"Format {f} fehlt im Pool")
            self.assertIn("seeds", fmt["formats"][win["formats"][0]])
        self.assertEqual(conf["station"]["language"], "en")

    def test_benni_und_fensterzwang_konfiguriert(self):
        """M0.5.10: Host 2 Benni + Fenster-Fuellung muessen sauber
        laden (auch ohne PyYAML, Mini-Parser)."""
        repo = os.path.join(os.path.dirname(__file__), "..")
        conf = cfg.load_configs(os.path.join(repo, "config"))
        st = conf["station"]
        hosts = st["hosts"]
        self.assertEqual(hosts["news_hosts"], ["matto", "benni"])
        b = hosts["definitions"]["benni"]
        self.assertIn("personality", b)
        self.assertEqual([g["phrase"] for g in b["running_gags"]],
                         ["sons of bitches", "assholes"])
        rules = b["song_rules"]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["artist"], "Billy Idol")
        self.assertIn("FUCKING", rules[0]["rule"])
        # Matto bleibt vollstaendig (Mini-Parser-Fix M0.5.10: gefaltete
        # personality-Bloecke duerfen keine Folge-Keys verschlucken)
        m = hosts["definitions"]["matto"]
        self.assertTrue(m.get("personality"))
        self.assertTrue(m.get("running_gags"))
        # Benni moderiert die drei High-Energy-Formate
        fmts = conf["formats"]["formats"]
        for f in ("afternoon_drive", "eighties_overdrive", "guitar_hour"):
            self.assertEqual(fmts[f].get("host"), "benni", f)
        # Fenster-Fuellung konfiguriert
        self.assertEqual(st["day"].get("window_margin_min"), 2)


if __name__ == "__main__":
    unittest.main()