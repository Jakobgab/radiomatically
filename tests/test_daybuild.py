"""Tests fuer src/daybuild.py (Stundenuhr, Determinismus, M3U, Rotation).

Nutzt directorctl.fake_library(): die kuratierten Seed-Titel entsprechen
genau config/formats.yaml. Die Similarity wird per Fake-Map simuliert
(jeder Seed bekommt Nachbar-Songs aus der Fake-Bibliothek), alles laeuft
ohne Infrastruktur.
"""

import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

import directorctl  # noqa: E402
from src import cfg, daybuild, picker, schedule  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = date(2027, 1, 15)   # Freitag, keine Wochenend-Anker
LIB = directorctl.fake_library()


def _sim_map(conf, lib=LIB):
    """Fake-AudioMuse: jeder Seed bekommt 25 Nachbar-Songs aus der Bibliothek."""
    import random
    rng = random.Random(99)
    sim = {}
    for fmt in (conf["formats"].get("formats") or {}).values():
        for seed in fmt.get("seeds", []):
            sim[picker._norm(seed)] = [
                {"author": s["artist"], "title": s["title"],
                 "album": s.get("album", ""), "distance": rng.random()}
                for s in rng.sample(lib, min(25, len(lib)))
            ]
    return sim


CONF = cfg.load_configs(os.path.join(REPO_ROOT, "config"))
SIM = _sim_map(CONF)


def _build(state_dir, played=None, day=DAY, sim=SIM, conf=CONF):
    return daybuild.build_day(day, conf["formats"], conf["station"], LIB,
                              played or [], state_dir, sim=sim)


class TestDayBuild(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_day_structure(self):
        plan, plays = _build(self.state_dir)
        # 7 Fenster, zusammen 24 Stunden (02:00 bis 02:00 Folgetag)
        hours = [(w["key"], h["hour"], h["day_offset"])
                 for w in plan["windows"] for h in w["hours"]]
        self.assertEqual(len(hours), 24)
        # jedes Stunde genau 2 Bloecke nach Stundenuhr (SPEC 1.1)
        for w in plan["windows"]:
            for h in w["hours"]:
                self.assertEqual([b["key"] for b in h["blocks"]], ["A", "B"])
                a, b = h["blocks"]
                self.assertEqual((a["start"], a["end"]), (f"{h['hour']:02d}:05", f"{h['hour']:02d}:25"))
                self.assertEqual((b["start"], b["end"]), (f"{h['hour']:02d}:27", f"{h['hour']:02d}:57"))
                self.assertEqual(a["target_s"], 1200)
                self.assertEqual(b["target_s"], 1800)
                self.assertGreaterEqual(len(a["songs"]), 1)
                self.assertGreaterEqual(len(b["songs"]), 1)

    def test_latenight_wraps_midnight(self):
        plan, _ = _build(self.state_dir)
        late = next(w for w in plan["windows"] if w["key"] == "latenight")
        self.assertEqual([(h["hour"], h["day_offset"]) for h in late["hours"]],
                         [(23, 0), (0, 1), (1, 1)])

    def test_deterministic(self):
        p1, plays1 = _build(self.state_dir)
        p2, plays2 = _build(self.state_dir)
        self.assertEqual(plays1, plays2)

    def test_m3u_matches_plan(self):
        plan, plays = _build(self.state_dir)
        lines = daybuild.m3u_lines(plan)
        self.assertTrue(lines)
        self.assertTrue(all(l.startswith("/music/") for l in lines))
        self.assertEqual(len(lines), len(plays))
        # Reihenfolge: erst Fenster 02-06, Block A vor B
        self.assertEqual(lines[0], plan["windows"][0]["hours"][0]["blocks"][0]["songs"][0]["path"])

    def test_artist_separation_across_day(self):
        plan, _ = _build(self.state_dir)
        # 60-min-Sperre gilt in allen Bloecken ohne Fallback; Fallback-Bloecke
        # (duenne Kandidatenpools) lockern sie bewusst (daybuild-Docstring).
        by_artist = {}
        for win in plan["windows"]:
            for hour in win["hours"]:
                for block in hour["blocks"]:
                    if block["log"] and block["log"][0].startswith("FALLBACK"):
                        continue
                    for s in block["songs"]:
                        ts = daybuild._airtime(
                            DAY, hour["hour"] + 24 * hour["day_offset"],
                            5 if block["key"] == "A" else 27).timestamp()
                        by_artist.setdefault(s["artist"], []).append(ts)
        for artist, tss in by_artist.items():
            if len(tss) < 2:
                continue
            tss.sort()
            for t1, t2 in zip(tss, tss[1:]):
                self.assertGreaterEqual(
                    t2 - t1, 50 * 60,
                    f"Artist {artist} zweimal innerhalb 50 min ({t2 - t1} s)")

    def test_cooldown_blocks_recent_seed(self):
        # Fleetwood Mac - Dreams lief um 06:05: darf im ganzen Morgenfenster
        # (alles innerhalb der 8-h-Coollist) nicht mehr auftauchen
        ts = daybuild._airtime(DAY, 6, 5).timestamp()
        played = [{"artist": "Fleetwood Mac", "title": "Dreams", "ts": ts}]
        plan, plays = _build(self.state_dir, played=played)
        morning = next(w for w in plan["windows"] if w["key"] == "morning")
        for hour in morning["hours"]:
            for block in hour["blocks"]:
                for s in block["songs"]:
                    self.assertNotEqual(
                        (s["artist"], s["title"]), ("Fleetwood Mac", "Dreams"),
                        f"Dreams trotz Coollist in Block {hour['hour']:02d}{block['key']}")

    def test_rebuild_replaces_hours(self):
        _build(self.state_dir)
        plan, _ = _build(self.state_dir)   # zweiter Lauf: frische Bloecke
        for w in plan["windows"]:
            self.assertIn("hours", w)
            self.assertEqual(len(w["hours"]), w["end_hour"] - w["start_hour"])

    def test_write_m3u(self):
        import tempfile
        plan, _ = _build(self.state_dir)
        with tempfile.TemporaryDirectory() as out:
            p = os.path.join(out, "sub", "playlist.m3u")
            n = daybuild.write_m3u(plan, p)
            with open(p) as f:
                content = f.read()
            self.assertTrue(content.startswith("#EXTM3U"))
            self.assertEqual(n, len(daybuild.m3u_lines(plan)))

    def test_rebuild_with_ledger_is_stable(self):
        """Rebuild desselben Tags mit Ledger: kein Selbst-Lock, gleiche Picks."""
        from src.ledger import Ledger
        led = Ledger(os.path.join(self.state_dir, "ledger.json"))
        plan1, plays1 = _build(self.state_dir)
        raw1 = [dict(p) for p in plays1]          # Kopie ohne plan_date
        day_iso = DAY.isoformat()
        for p in plays1:
            p["plan_date"] = day_iso
        led.replace_day_plays(day_iso, plays1)

        played = led.recent_plays(exclude_plan=day_iso)
        plan2, plays2 = daybuild.build_day(
            DAY, CONF["formats"], CONF["station"], LIB,
            played, self.state_dir, sim=SIM)
        self.assertEqual(raw1, plays2, "Rebuild muss identisch bleiben")


class TestEmptyFormat(unittest.TestCase):
    """Format ohne Kandidaten bleibt STUMM (kein NOTFALL-Behelf, SPEC 3.2)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.tmp.cleanup()

    def _formats_cfg(self):
        return {
            "planner": {"seed_prefix": "t"},
            "mood_grid": [{"key": "test", "start_hour": 10, "end_hour": 11,
                           "mood": "x", "energy": "medium", "density": "medium",
                           "formats": ["leer"]}],
            "formats": {"leer": {"name": "Leeres Format",
                                 "seeds": ["Niemand - Nichts"]}},
        }

    def test_empty_format_stays_silent(self):
        plan, plays = daybuild.build_day(
            date(2027, 2, 1), self._formats_cfg(), {"rules": {}, "audio": {}},
            LIB, [], self.state_dir)
        self.assertEqual(plays, [])
        for hour in plan["windows"][0]["hours"]:
            for block in hour["blocks"]:
                self.assertEqual(block["songs"], [],
                                 "Ohne Kandidaten darf kein Behelf kommen")
                self.assertTrue(block["log"][0].startswith("LEER"))
        # M3U bleibt leer, Summary meldet stumme Bloecke
        self.assertEqual(daybuild.m3u_lines(plan), [])
        summary = daybuild.day_summary(plan)
        self.assertIn("2 stumm", summary)

    def test_silent_even_with_ledger_history(self):
        """Stille aendert sich auch bei Ledger-Historie nicht."""
        from src.ledger import Ledger
        led = Ledger(os.path.join(self.state_dir, "ledger.json"))
        led.replace_day_plays("2027-01-31", [
            {"artist": "Irgendwer", "title": "X", "ts": 1.0,
             "fmt": "leer", "plan_date": "2027-01-31"}])
        played = led.recent_plays(exclude_plan="2027-02-01")
        plan, plays = daybuild.build_day(
            date(2027, 2, 1), self._formats_cfg(), {"rules": {}, "audio": {}},
            LIB, played, self.state_dir)
        self.assertEqual(plays, [])


if __name__ == "__main__":
    unittest.main()