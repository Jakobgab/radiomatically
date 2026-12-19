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
        # M0.5.13: Stunden sind reine Container mit EINEM Block M
        # (HH:00-HH:59, buchhalterisch); Songs verteilt der Fenster-Bau
        # nach Content-Zeit. Nur die TAGES-letzte Stunde kann zusaetzlich
        # den Auffuell-Schwanz (C) tragen.
        last_hod = max(24 * h["day_offset"] + h["hour"]
                       for w in plan["windows"] for h in w["hours"])
        n_songs = 0
        for w in plan["windows"]:
            for h in w["hours"]:
                hod = 24 * h["day_offset"] + h["hour"]
                keys = [b["key"] for b in h["blocks"]]
                if hod == last_hod:
                    self.assertIn(keys, (["M"], ["M", "C"]))
                else:
                    self.assertEqual(keys, ["M"])
                m = h["blocks"][0]
                self.assertEqual((m["start"], m["end"]),
                                 (f"{h['hour']:02d}:00", f"{h['hour']:02d}:59"))
                self.assertEqual(m["target_s"], 3600)
                n_songs += len(m["songs"])
            # Fenster-Bau: jedes Fenster erreicht sein Ziel (Leiter +
            # Re-Rolls duerfen keine Restluecke uebrig lassen)
            self.assertIn(w["build_mode"], ("exact", "fade_early"),
                          f"Fenster {w['key']} unterfilled")
            self.assertGreaterEqual(
                w["build_filled_s"], w["build_target_s"] - 60,
                f"Fenster {w['key']} erreicht sein Ziel nicht")
        self.assertEqual(n_songs, len(plays))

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
        plan, plays = _build(self.state_dir)
        # M0.5.13: zeitbasierte 60-min-Sperre gegen die ECHTEN Airtime-ts
        # der plays (kumulierte Content-Zeit, kein Block-Raster mehr).
        # Ausgenommen: Fenster, die nur per Fallback/Re-Roll voll wurden
        # (duenne Pools lockern bewusst) und der C-Schwanz (Loch-Leiter).
        c_keys = {(s["artist"], s["title"])
                  for w in plan["windows"] for h in w["hours"]
                  for b in h["blocks"] if b["key"] == "C"
                  for s in b["songs"]}
        relaxed_fmts = {w["format"] for w in plan["windows"]
                         if any("FALLBACK" in l or "RE-ROLL" in l
                                for l in (w.get("log") or []))}
        by_artist = {}
        for p in plays:
            if p["fmt"] in relaxed_fmts:
                continue
            if (p["artist"], p["title"]) in c_keys:
                continue
            by_artist.setdefault(p["artist"], []).append(p["ts"])
        for artist, tss in by_artist.items():
            if len(tss) < 2:
                continue
            tss.sort()
            for t1, t2 in zip(tss, tss[1:]):
                self.assertGreaterEqual(
                    t2 - t1, 50 * 60,
                    f"Artist {artist} zweimal innerhalb 50 min ({t2 - t1} s)")

    def test_cooldown_blocks_recent_seed(self):
        # Fleetwood Mac - Dreams lief um 06:00: darf im ganzen Morgenfenster
        # (alles innerhalb der 8-h-Coollist) nicht mehr auftauchen
        ts = daybuild._airtime(DAY, 6, 0).timestamp()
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


class TestFillTail(unittest.TestCase):
    """M0.5.9g: Auffuell-Schwanz (Block C) bis 24-h-Deckung.

    Der Sende-Tag ist 24 h; die Stundenziele decken ihn nur ungefaehr
    (Picker-Ueberschuss). Fehlt Musik, haengt daybuild der letzten
    Stunde Block C an, bis die effektive Deckung (Musiksumme minus
    Crossfade) 24 h + fill_margin_min erreicht.
    """

    DAY = date(2027, 3, 5)

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _lib(n=800):
        return [{"path": f"/music/a{i}.mp3", "artist": f"Artist {i}",
                 "title": f"Titel {i}", "album": f"Album {i}",
                 "genre": "Rock", "duration_s": 240.0}
                for i in range(n)]

    @staticmethod
    def _conf(margin=15):
        return {
            "planner": {"seed_prefix": "t"},
            "mood_grid": [{"key": "tag", "start_hour": 2, "end_hour": 26,
                           "mood": "x", "energy": "medium",
                           "density": "medium", "formats": ["alles"]}],
            "formats": {"alles": {"name": "Alles",
                                  "seeds": ["Artist 1 - Titel 1"]}},
            "station": {"rules": {}, "audio": {},
                        "day": {"fill_margin_min": margin,
                                # F-Fuellung isoliert ausschalten: Diese
                                # Testklasse prueft NUR den Tages-Schwanz C
                                "window_margin_min": -180}},
        }

    def _sim(self, lib):
        return {"artist 1 - titel 1": [
            {"author": s["artist"], "title": s["title"],
             "album": s.get("album", ""), "distance": 0.1}
            for s in lib]}

    def _build(self, margin=15, lib=None):
        lib = lib or self._lib()
        conf = self._conf(margin)
        # cfg-Form: build_day(formats_cfg, station_cfg, ...)
        return daybuild.build_day(
            self.DAY, conf, conf["station"], lib, [], self.state_dir,
            sim=self._sim(lib))

    @staticmethod
    def _cov(plan):
        songs = [s for w in plan["windows"] for h in w.get("hours", [])
                 for b in h.get("blocks", []) for s in b.get("songs", [])]
        return daybuild._coverage_s(songs, 8.0)

    def test_coverage_helper(self):
        songs = [{"duration_s": 100.0}, {"duration_s": 200.0}]
        self.assertEqual(daybuild._coverage_s(songs, 8.0), 292.0)
        self.assertEqual(daybuild._coverage_s([], 8.0), 0.0)

    def test_tail_fills_to_target(self):
        plan, plays = self._build()
        # Diskrete Songlaengen: der Schwanz landet innerhalb EINES Songs
        # am Ziel (Restluecke < Songlaenge passt in keinen Track), aber
        # sicher UEBER dem 24-h-Sende-Tag.
        target = 24 * 3600 + 15 * 60
        cov = self._cov(plan)
        self.assertGreaterEqual(cov, 24 * 3600,
                                "Tagesdeckung muss mindestens 24 h sein")
        self.assertGreaterEqual(cov, target - 300,
                                "Schwanz muss bis auf Song-Restfuellung "
                                "an das Ziel heranreichen")
        # Block C sitzt auf der LETZTEN Stunde (flat-Reihenfolge)
        last = max((24 * h["day_offset"] + h["hour"], w, h)
                   for w in plan["windows"] for h in w["hours"])
        _hod, win, hour = last
        keys = [b["key"] for b in hour["blocks"]]
        self.assertEqual(keys, ["M", "C"])
        self.assertTrue(hour["blocks"][1]["songs"])
        self.assertEqual(hour["blocks"][1]["start"], f"{hour['hour']:02d}:57")
        # C-Songs stehen auch in plays (Ledger) und M3U
        n_c = len(hour["blocks"][1]["songs"])
        self.assertEqual(len(plays),
                         sum(len(b["songs"]) for w in plan["windows"]
                             for h in w["hours"] for b in h["blocks"]))
        lines = daybuild.m3u_lines(plan)
        self.assertEqual(lines[-1],
                         hour["blocks"][1]["songs"][-1]["path"])
        self.assertGreater(n_c, 0)

    def test_tail_off_when_covered(self):
        # Sehr knapper Puffer: Base-Build deckt mit der uniformen
        # synthetischen Bibliothek ~21.7 h -> Ziel 24 h - 180 min liegt
        # darunter, der Schwanz bleibt aus
        plan, _ = self._build(margin=-180)
        for w in plan["windows"]:
            for h in w["hours"]:
                self.assertEqual([b["key"] for b in h["blocks"]], ["M"])

    def test_tail_deterministic(self):
        p1, plays1 = self._build()
        p2, plays2 = self._build()
        self.assertEqual(plays1, plays2)
        self.assertEqual(daybuild.m3u_lines(p1), daybuild.m3u_lines(p2))

    def test_tail_empty_format_stays_out(self):
        # Letztes Fenster ohne Kandidaten: kein Behelf, kein C-Block
        conf = self._conf()
        conf["formats"]["alles"] = {"name": "Leer",
                                    "seeds": ["Niemand - Nichts"]}
        plan, plays = daybuild.build_day(
            self.DAY, conf, conf["station"], self._lib(50), [],
            self.state_dir)
        self.assertEqual(plays, [])
        for w in plan["windows"]:
            self.assertTrue(any(l.startswith("LEER") for l in (w["log"] or [])))
            for h in w["hours"]:
                self.assertEqual([b["key"] for b in h["blocks"]], ["M"])



class TestWindowFill(unittest.TestCase):
    """M0.5.13 Fenster-Bau: Das Fenster selbst pickt sein Ziel
    (Wandlaenge + window_margin_min), ein Block F existiert nicht mehr.
    Der Fensterrand-Zwang on air bleibt Runtime-Sache (truth/slots)."""

    DAY = date(2027, 3, 6)

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _conf(win_margin=2, fill_margin=15):
        return {
            "planner": {"seed_prefix": "wf"},
            "mood_grid": [
                {"key": "tag", "start_hour": 2, "end_hour": 8, "mood": "x",
                 "energy": "medium", "density": "medium",
                 "formats": ["alles"]},
                {"key": "abend", "start_hour": 8, "end_hour": 14,
                 "mood": "y", "energy": "medium", "density": "medium",
                 "formats": ["anders"]}],
            "formats": {"alles": {"name": "Alles",
                                  "seeds": ["Artist 1 - Titel 1"]},
                        "anders": {"name": "Anders",
                                   "seeds": ["Artist 2 - Titel 2"]}},
            "station": {"rules": {}, "audio": {},
                        "day": {"fill_margin_min": fill_margin,
                                "window_margin_min": win_margin}},
        }

    @staticmethod
    def _lib(n=400):
        return [{"path": f"/music/a{i}.mp3", "artist": f"Artist {i}",
                 "title": f"Titel {i}", "album": f"Album {i}",
                 "genre": "Rock", "duration_s": 240.0}
                for i in range(n)]

    def _sim(self, lib):
        sim = {}
        for key in ("artist 1 - titel 1", "artist 2 - titel 2"):
            sim[key] = [{"author": s["artist"], "title": s["title"],
                         "album": s.get("album", ""), "distance": 0.1}
                        for s in lib]
        return sim

    def _build(self, conf=None):
        lib = self._lib()
        return daybuild.build_day(
            self.DAY, conf or self._conf(), (conf or self._conf())["station"],
            lib, [], self.state_dir, sim=self._sim(lib))

    @staticmethod
    def _win_cov(plan, key):
        songs = [s for w in plan["windows"] if w["key"] == key
                 for h in w.get("hours", [])
                 for b in h.get("blocks", []) for s in b.get("songs", [])]
        return daybuild._coverage_s(songs, 8.0)

    def test_fenster_deckung_ueber_wandlaenge(self):
        # Kern-Invariante des Fenster-Zwangs: KEIN Fenster bleibt unter
        # seiner Wandlaenge (Picker-Toleranz ~30 s wird vom 2-min-Puffer
        # geschluckt).
        plan, _ = self._build()
        for w in plan["windows"]:
            wall = (w["end_hour"] - w["start_hour"]) * 3600
            self.assertGreaterEqual(
                self._win_cov(plan, w["key"]), wall - 60,
                f"Fenster {w['key']} unter Wandlaenge")

    def test_fenster_fuellt_ziel_direkt(self):
        # M0.5.13: Der Fenster-Pick erreicht Wandlaenge + Margin selbst
        # (kein F-Block mehr); Modus exact oder fade_early (Ueberhang
        # schneidet der Laufzeit-Sprung am Fensterrand ab).
        plan, _ = self._build()
        for w in plan["windows"]:
            wall = (w["end_hour"] - w["start_hour"]) * 3600
            self.assertIn(w["build_mode"], ("exact", "fade_early"),
                          f"Fenster {w['key']} underfilled")
            self.assertGreaterEqual(
                w["build_filled_s"], wall - 60,
                f"Fenster {w['key']} unter Wandlaenge")

    def test_window_margin_abschaltbar(self):
        # window_margin_min = -180: Fenster bewusst 3 h kuerzer als die
        # Wand (isolierter Test des Margins, kein Ueberhang erzwungen)
        plan, _ = self._build(self._conf(win_margin=-180))
        for w in plan["windows"]:
            wall = (w["end_hour"] - w["start_hour"]) * 3600
            self.assertEqual(w["build_target_s"], wall - 3 * 3600)
            # Gummi-Filler darf bis +120 s ueberziehen (fade_early),
            # aber kein Volziel auf Wandlaenge bauen
            self.assertLessEqual(w["build_filled_s"], wall - 3 * 3600 + 125,
                                 "Margin -180 darf kein Volziel bauen")

    def test_fenster_deterministisch(self):
        p1, plays1 = self._build()
        p2, plays2 = self._build()
        self.assertEqual(plays1, plays2)
        self.assertEqual(daybuild.m3u_lines(p1), daybuild.m3u_lines(p2))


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
        for w in plan["windows"]:
            for hour in w["hours"]:
                for block in hour["blocks"]:
                    self.assertEqual(block["songs"], [],
                                     "Ohne Kandidaten darf kein Behelf kommen")
            # LEER sitzt seit M0.5.13 im FENSTER-Log (Bloecke sind
            # reine Container mit leerem log)
            self.assertTrue(any(l.startswith("LEER") for l in (w["log"] or [])),
                            f"Fenster {w['key']} ohne LEER-Log")
        # M3U bleibt leer, Summary meldet stumme Fenster
        self.assertEqual(daybuild.m3u_lines(plan), [])
        summary = daybuild.day_summary(plan)
        self.assertIn("1 stumm", summary)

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