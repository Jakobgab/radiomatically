"""Tests fuer src/truth.py (M0.5.2c: Wahrheits-Fix, reine Logik).

ICY-Poll gegen die flache Tages-Sequenz: Erst-Sync (eindeutig/Paar),
Vorwaerts-Tracking, Voice-Clips als Nicht-Treffer, Neustart-Erkennung
mit M3U-Schnitt (+ Hold + veraltete Truth), Tagwechsel, Now-Playing
und Break-Kontext aus der Wahrheit, manueller Sprung.
Netzwerk bleibt draussen: poll() bekommt das ICY-Dict injiziert.
"""

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import orchestrate, schedule, truth, voice  # noqa: E402

TZ = ZoneInfo("Europe/Vienna")
DAY = date(2027, 1, 15)


def dt(h, m, s=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, s, tzinfo=TZ)


def song(i, dur=100.0):
    return {"artist": f"Artist {i:02d}", "title": f"Song {i:02d}",
            "path": f"/music/s{i:02d}.mp3", "duration_s": dur}


def icy(i):
    return {"title": f"Artist {i:02d} - Song {i:02d}", "listeners": 2}


def hours_from(songs, start_hour, end_hour):
    """Songs gleichmaessig auf Bloecke :05/:27 der Stunden verteilen."""
    hours, rest = [], list(songs)
    for h in range(start_hour, end_hour):
        a, rest = rest[:3], rest[3:]
        b, rest = rest[:2], rest[2:]
        hours.append({"hour": h, "day_offset": 0, "blocks": [
            {"start": f"{h:02d}:05", "songs": a},
            {"start": f"{h:02d}:27", "songs": b},
        ]})
    return hours


def fake_plan():
    """Zwei Fenster: morning (30 Songs), afternoon (10 Songs)."""
    morning = [song(i) for i in range(30)]
    afternoon = [song(30 + i) for i in range(10)]
    return {
        "version": 2, "date": DAY.isoformat(),
        "windows": [
            {"key": "morning", "format": "drive",
             "format_name": "The Early Shift", "mood": "wake up",
             "start_hour": 6, "end_hour": 12,
             "hours": hours_from(morning, 6, 12)},
            {"key": "afternoon", "format": "prog",
             "format_name": "The Album Hour", "mood": "epic",
             "start_hour": 12, "end_hour": 14,
             "hours": hours_from(afternoon, 12, 14)},
        ],
    }


def dup_plan():
    """8 Songs; Eagles/Pink Floyd kommen ZWEIMAL vor (2/3 und 5/6) ->
    beide Titel einzeln zweideutig, nur das Paar ist eindeutig."""
    entries = [("Dire Straits", "Brothers In Arms", 200.0),
               ("Fleetwood Mac", "Dreams", 180.0),
               ("Eagles", "Take It Easy", 170.0),
               ("Pink Floyd", "Time", 400.0),
               ("AC/DC", "Highway to Hell", 220.0),
               ("Eagles", "Take It Easy", 170.0),
               ("Pink Floyd", "Time", 400.0),
               ("Steely Dan", "Deacon Blues", 300.0)]
    songs = [{"artist": a, "title": t, "path": f"/m/{i}.mp3",
              "duration_s": d} for i, (a, t, d) in enumerate(entries)]
    return {"version": 2, "date": DAY.isoformat(), "windows": [
        {"key": "morning", "format": "drive", "format_name": "The Early Shift",
         "mood": "m", "start_hour": 6, "end_hour": 7,
         "hours": [{"hour": 6, "day_offset": 0, "blocks": [
             {"start": "06:05", "songs": songs}]}]}]}


class TestMatching(unittest.TestCase):
    def test_parse_icy(self):
        self.assertEqual(truth.parse_icy("ABBA - Mamma Mia"),
                         ("ABBA", "Mamma Mia"))
        a, t = truth.parse_icy("Kein Trenner")
        self.assertIsNone(a)
        self.assertEqual(t, "Kein Trenner")

    def test_norm_apostrophe(self):
        self.assertTrue(truth.song_matches(
            {"artist": "Fleetwood Mac", "title": "Don\u2019t Stop"},
            "Fleetwood Mac", "Don't Stop"))

    def test_kein_match_ohne_artist(self):
        self.assertFalse(truth.song_matches({"artist": "X", "title": "Y"},
                                             None, "Y"))


class TestPoll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.onair = os.path.join(self.tmp.name, "onair")
        os.makedirs(self.onair, exist_ok=True)
        self.plan = fake_plan()
        # 06:54 liegt IN der verketteten Zeitlinie (M0.5.8): Plan-Position 29
        self.now = dt(6, 54)
        self.skips = []

    def tearDown(self):
        self.tmp.cleanup()

    def _poll(self, icy_dict, now=None, plan=None):
        return truth.poll(now or self.now, plan or self.plan, icy_dict,
                          self.state, self.onair, settle_s=0.0,
                          skip_fn=self._skip)

    def _skip(self):
        self.skips.append("music.skip")

    def _advance_to(self, pos, now=None):
        """Position 0..pos durchpollen (Erst-Sync + Vorwaerts)."""
        t, ev = self._poll(icy(0), now=now)
        for i in range(1, pos + 1):
            t, ev = self._poll(icy(i), now=now)
        return t

    def test_erst_sync_eindeutig(self):
        t, ev = self._poll(icy(0))
        self.assertEqual(t["position"], 0)
        self.assertTrue(any("sync" in e for e in ev))
        # persistiert
        self.assertEqual(truth.load_truth(self.state)["position"], 0)

    def test_vorwaerts_und_positionshaelt(self):
        self._advance_to(3)
        t, ev = self._poll(icy(4))
        self.assertEqual(t["position"], 4)
        # gleicher Titel: keine Veraenderung, kein Event
        t, ev = self._poll(icy(4))
        self.assertEqual(t["position"], 4)

    def test_voice_clip_ist_kein_treffer(self):
        self._advance_to(4)
        t, ev = self._poll({"title": "2027-01-15/1803_intro", "listeners": 0})
        self.assertEqual(t["position"], 4)
        self.assertTrue(any("kein Treffer" in e for e in ev))
        # Musik laeuft weiter: naechster Titel matcht vorwaerts
        t, ev = self._poll(icy(5))
        self.assertEqual(t["position"], 5)

    def test_kein_icy_ohne_wirkung(self):
        self._advance_to(2)
        t, ev = self._poll({"title": None, "error": "kein Mount"})
        self.assertEqual(t["position"], 2)

    def test_html_escapter_icy_titel_matcht(self):
        # Icecast status-json.xsl escapt den Titel HTML-maessig (on air
        # 17.12. sah: 高中正義 kam als "&#39640;..." und matchte NICHT,
        # Position hielt falsch): poll() unescapt, der Match greift.
        self._advance_to(4)
        t, ev = self._poll({"title": "&#65;rtist 05 - Song 05",
                            "listeners": 1})
        self.assertEqual(t["position"], 5)
        self.assertEqual(t["title"], "Artist 05 - Song 05")  # clean gespeichert

    def test_neustart_snappt_an_die_plan_uhr(self):
        self._advance_to(9)
        # Liquidsoap-Neustart: Titel von Position 0. Plan-Uhr sagt um
        # 06:54 (verkettete Zeitlinie M0.5.8): Position 29. Sprung
        # dorthin + Skip.
        t, ev = self._poll(icy(0))
        self.assertTrue(any("NEUSTART" in e for e in ev))
        self.assertTrue(any("Plan-Uhr-Position 29" in e for e in ev))
        self.assertEqual(self.skips, ["music.skip"])
        self.assertEqual(t["position"], 28)   # Sprung-Ziel - 1
        self.assertIn("hold_until", t)
        with open(os.path.join(self.onair, "playlist.m3u"),
                  encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(lines[1], "/music/s29.mp3")   # ab Plan-Position 29
        self.assertEqual(len(lines), 1 + 11)          # Songs 29..39
        # Hold: weiterer Ruecksprung wird ignoriert (kein 2. Schnitt)
        t, ev = self._poll(icy(1))
        self.assertEqual(t["position"], 28)
        self.assertTrue(any("Hold" in e for e in ev))
        # Fortsetzung: der Plan-Song laeuft und matcht vorwaerts
        t, ev = self._poll(icy(29))
        self.assertEqual(t["position"], 29)

    def test_plan_position_wird_gespeichert(self):
        self._advance_to(9)
        t, ev = self._poll(icy(10))
        # Verkettete Plan-Uhr (M0.5.8) um 06:54 = Position 29, Ist 10
        self.assertEqual(t["plan_position"], 29)

    def test_ruecksprung_tagesende_ohne_schnitt(self):
        self._advance_to(38)
        m3u = os.path.join(self.onair, "playlist.m3u")
        with open(m3u, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n/altes-lied.mp3\n")
        # Loop am Tagesende: Treffer weit zurueck, aber hinter Plan-Uhr-
        # Position 39 (13:55) bleibt nur 1 Song -> Guard, kein Schnitt
        t, ev = self._poll(icy(0), now=dt(13, 55))
        self.assertEqual(t["position"], 0)   # folgt der Realitaet
        self.assertTrue(any("ohne Schnitt" in e for e in ev))
        with open(m3u, encoding="utf-8") as f:
            self.assertIn("altes-lied", f.read())   # NICHT geschnitten

    def test_ruecksprung_voraus_ohne_schnitt(self):
        self._advance_to(9)
        m3u = os.path.join(self.onair, "playlist.m3u")
        with open(m3u, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n/altes-lied.mp3\n")
        # Replay-Treffer liegt VOR der Plan-Uhr-Position (06:06 ->
        # Plan 0): kein rueckwaerts-Sprung noetig, Realitaet folgen
        t, ev = self._poll(icy(0), now=dt(6, 6))
        self.assertEqual(t["position"], 0)
        self.assertTrue(any("ohne Schnitt" in e for e in ev))
        with open(m3u, encoding="utf-8") as f:
            self.assertIn("altes-lied", f.read())

    def test_tagwechsel_resettet(self):
        self._advance_to(5)
        t = truth.load_truth(self.state)
        t["day"] = "2027-01-14"
        truth.save_truth(self.state, t)
        t, ev = self._poll(icy(0))
        self.assertTrue(any("Sende-Tag" in e for e in ev))
        self.assertEqual(t["position"], 0)   # neu gesynced

    def test_paar_sync_bei_duplikat(self):
        plan = dup_plan()
        self._poll({"title": "Eagles - Take It Easy"}, plan=plan)
        t = truth.load_truth(self.state)
        self.assertIsNone(t["position"])   # einzeln zweideutig
        # jetzt Paar-Alignment (Eagles bei 2, Pink Floyd bei 3)
        t, ev = self._poll({"title": "Pink Floyd - Time"}, plan=plan)
        self.assertEqual(t["position"], 3)
        # und im Vorwaerts-Fenster laeuft das Duplikat bei 5 weiter
        t, ev = self._poll({"title": "Eagles - Take It Easy"}, plan=plan)
        self.assertEqual(t["position"], 5)


class TestNowPlaying(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.plan = fake_plan()

    def tearDown(self):
        self.tmp.cleanup()

    def test_aus_truth(self):
        state = truth.now_playing_from_truth(
            self.plan, {"position": 3}, dt(7, 10))
        self.assertEqual(state["source"], "truth")
        self.assertEqual(state["now"]["artist"], "Artist 03")
        self.assertEqual([s["title"] for s in state["next"]],
                         ["Song 04", "Song 05", "Song 06"])
        self.assertEqual(state["show"]["show"], "The Early Shift")

    def test_show_wechselt_mit_fenster(self):
        state = truth.now_playing_from_truth(
            self.plan, {"position": 32}, dt(12, 30))
        self.assertEqual(state["show"]["show"], "The Album Hour")

    def test_unsync_none(self):
        self.assertIsNone(truth.now_playing_from_truth(
            self.plan, {}, dt(7, 10)))


class TestKontext(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.plan = fake_plan()

    def tearDown(self):
        self.tmp.cleanup()

    def test_windows_und_next_show(self):
        flat = orchestrate._flatten(self.plan)
        cur, nxt = truth.truth_windows(flat, 5)
        self.assertEqual(cur.get("format_name"), "The Early Shift")
        self.assertEqual(nxt.get("format_name"), "The Album Hour")

    def test_advance_estimate(self):
        flat = orchestrate._flatten(self.plan)   # 100-s-Songs
        self.assertEqual(truth.advance_estimate(flat, 5, 210.0), 6)
        self.assertEqual(truth.advance_estimate(flat, 5, 10000.0),
                         len(flat) - 1)

    def test_context_intro_aus_uhr_indices(self):
        # v2 (M0.5.4): Der Tick sucht die Ziel-Grenze auf der Playout-
        # Uhr (advance_estimate wie der alte Truth-Kontext) und uebergibt
        # den Song-Index direkt - der Kontext kennt keine Uhr-Rechnung
        # mehr, nur noch "was laeuft real davor/danach".
        flat = orchestrate._flatten(self.plan)
        slot = dt(6, 57) + timedelta(minutes=6)
        # advance_estimate(5, 360 s): 50+100=150, +100=250, +100=350 -> 8
        idx = truth.advance_estimate(flat, 5, 360.0)
        self.assertEqual(idx, 8)
        ctx = voice.context_for_break(flat, slot, idx, "intro")
        self.assertEqual(ctx["upcoming"],
                         ["Artist 09 - Song 09", "Artist 10 - Song 10"])
        self.assertEqual(ctx["show"], "The Early Shift")
        # M0.5.2c6: 07:03 mitten im Morning-Fenster = kein Show-Wechsel
        self.assertEqual(ctx["next_show"], "")
        # Validierung nimmt einen upcoming-Song durch
        ok, why = voice.validate_line(
            "Big show energy on The Early Shift right now, and coming up "
            "next: Artist 09 with Song 09, stay with us!",
            ctx, [])
        self.assertTrue(ok, why)

    def test_context_backannounce_past(self):
        # v2.1 Rolling: backannounce zeigt die Songs SEIT der letzten
        # Sprech-Einheit (first_past_idx), ohne Angabe max. 4 aelteste
        # zuerst - die KI weiss exakt, was seit ihrer letzten Zeile lief.
        flat = orchestrate._flatten(self.plan)
        slot = dt(6, 20) + timedelta(minutes=5)
        idx = truth.advance_estimate(flat, 5, 300.0)
        ctx = voice.context_for_break(flat, slot, idx, "backannounce")
        self.assertEqual(len(ctx["past"]), 4)      # Default: max. 4
        self.assertTrue(all("- Song" in p for p in ctx["past"]))
        # zwei Songs seit der letzten Zeile -> genau diese zwei
        ctx2 = voice.context_for_break(flat, slot, idx, "backannounce",
                                       first_past_idx=idx - 1)
        self.assertEqual(len(ctx2["past"]), 2)
        self.assertEqual(ctx2["past"][0],
                         f"Artist {idx - 1:02d} - Song {idx - 1:02d}")
        self.assertEqual(ctx2["past"][-1], f"Artist {idx:02d} - Song {idx:02d}")
        # erste Zeile der Show -> auf 4 begrenzt, aelteste zuerst
        ctx3 = voice.context_for_break(flat, slot, idx, "backannounce",
                                       first_past_idx=0)
        self.assertEqual(len(ctx3["past"]), 4)
        self.assertEqual(ctx3["past"][-1], f"Artist {idx:02d} - Song {idx:02d}")

    def test_context_outro_am_echten_fensterrand(self):
        # M0.5.2c6: Position 29 = letzter Morning-Song, Song 30 startet
        # das Afternoon-Fenster -> echter Handover mit Opening-Songs
        flat = orchestrate._flatten(self.plan)
        ctx = voice.context_for_break(flat, dt(11, 57), 29, "outro")
        self.assertEqual(ctx["next_show"], "The Album Hour")
        self.assertEqual(ctx["upcoming"][0], "Artist 30 - Song 30")

    def test_context_outro_mitten_in_show_kein_wechsel(self):
        # M0.5.2c6: On-Air-Fall 17.12.: :57-Outro, aber die Show laeuft
        # noch Stunden weiter -> KEIN Handover (sonst klebt der Prompt
        # den Namen des naechsten Dayparts an die Songs der naechsten
        # Stunde: "handing the keys over to The Night Shift...")
        flat = orchestrate._flatten(self.plan)
        ctx = voice.context_for_break(flat, dt(7, 57), 15, "outro")
        self.assertEqual(ctx["show"], "The Early Shift")
        self.assertEqual(ctx["next_show"], "")
        self.assertTrue(ctx["upcoming"])

    def test_context_fallback_plan_uhr(self):
        # Ohne Truth: Playout-Uhr faellt auf die Plan-Uhr zurueck
        # (build_clock-Anker = letzter geplanter Start), der Slot sucht
        # die naechste Grenze - der Kontext bleibt indexbasiert. Zeiten
        # nach M0.5.8: verkettete Zeitlinie (100-s-Songs ohne Luecken,
        # je Grenze 8 s Overlap abgezogen).
        from src import clock as clockmod
        flat = orchestrate._flatten(self.plan)
        c = clockmod.build_clock(self.state, self.plan, None, None)
        slot = clockmod.boundary_after(c, dt(6, 22))
        self.assertEqual(slot["idx"], 11)
        self.assertEqual(slot["at"], dt(6, 23, 24))
        ctx = voice.context_for_break(flat, slot["at"], slot["idx"],
                                       "intro")
        self.assertEqual(ctx["show"], "The Early Shift")
        self.assertEqual(ctx["upcoming"],
                         ["Artist 12 - Song 12", "Artist 13 - Song 13"])


class TestJump(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.onair = os.path.join(self.tmp.name, "onair")
        os.makedirs(self.onair, exist_ok=True)
        self.plan = fake_plan()

    def tearDown(self):
        self.tmp.cleanup()

    def test_jump_schneidet_und_haelt(self):
        p, n, s, skipped = truth.jump_to_position(
            dt(12, 0), self.plan, self.state, self.onair, 15)
        self.assertEqual(p, 15)
        self.assertFalse(skipped)
        with open(os.path.join(self.onair, "playlist.m3u"),
                  encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(lines[1], "/music/s16.mp3")
        # Truth steht auf 15, Hold aktiv: Ruecksprung-Treffer wird ignoriert
        t, ev = truth.poll(dt(12, 0, 20), self.plan, icy(3),
                           self.state, self.onair)
        self.assertEqual(t["position"], 15)
        self.assertTrue(any("Hold" in e for e in ev))
        # und der Sprung zaehlt nicht als Neustart-Schnitt
        self.assertFalse(any("NEUSTART" in e for e in ev))

    def test_jump_mit_skip_schneidet_sofort(self):
        calls = []
        p, n, s, skipped = truth.jump_to_position(
            dt(12, 0), self.plan, self.state, self.onair, 15,
            skip=True, settle_s=0.0, skip_fn=lambda: calls.append("music.skip"))
        self.assertTrue(skipped)
        self.assertEqual(calls, ["music.skip"])
        # M3U-Schnitt ist VOR dem Skip passiert (Reihenfolge)
        with open(os.path.join(self.onair, "playlist.m3u"),
                  encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[1], "/music/s16.mp3")

    def test_jump_skip_fehler_heilt_truth_trotzdem(self):
        def boeser_skip():
            raise OSError("telnet nicht erreichbar")
        with self.assertRaises(truth.SkipFailed):
            truth.jump_to_position(dt(12, 0), self.plan, self.state,
                                   self.onair, 15, skip=True,
                                   settle_s=0.0, skip_fn=boeser_skip)
        # Truth ist trotzdem gesetzt (Sprung wirkt, Song spielt aus)
        t = truth.load_truth(self.state)
        self.assertEqual(t["position"], 15)
        self.assertIn("hold_until", t)

    def test_plan_clock_position(self):
        flat = orchestrate._flatten(self.plan)
        pos = truth.plan_clock_position(self.plan, dt(6, 12))
        self.assertLessEqual(flat[pos][0], dt(6, 12))
        self.assertGreater(flat[pos + 1][0], dt(6, 12))


if __name__ == "__main__":
    unittest.main()


class TestPosAtAndRemainingS(unittest.TestCase):
    """M0.5.2d: pos_at bei echtem Positionswechsel + remaining_s als
    Grundlage der Album-Disziplin (Break/News-Timing am Song-Rand)."""

    def test_pos_at_bei_positionswechsel(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = os.path.join(tmp.name, "state")
        os.makedirs(state)
        plan = fake_plan()

        def poll(icy_dict, now):
            return truth.poll(now, plan, icy_dict, state,
                              os.path.join(tmp.name, "onair"),
                              settle_s=0.0, skip_fn=lambda: None)

        # Erst-Sync: Position 0 startet (aus Sicht des Polls) jetzt
        t, _ = poll(icy(0), dt(12, 0))
        self.assertEqual(t["position"], 0)
        self.assertEqual(t["pos_at"], dt(12, 0).isoformat())
        # Wechsel auf Position 1: neue Startzeit
        t, _ = poll(icy(1), dt(12, 1))
        self.assertEqual(t["position"], 1)
        self.assertEqual(t["pos_at"], dt(12, 1).isoformat())
        # Gleicher Titel nochmal (Poll-Takt): KEIN Positionswechsel,
        # pos_at bleibt die echte Track-Startzeit
        t, _ = poll(icy(1), dt(12, 2))
        self.assertEqual(t["pos_at"], dt(12, 1).isoformat())
        # remaining_s daraus: Song ist 100 s, 30 s nach Start
        flat = orchestrate._flatten(plan)
        self.assertEqual(truth.remaining_s(flat, t, dt(12, 1, 30)),
                         70.0)

    def test_remaining_s_rest_und_clamp(self):
        flat = orchestrate._flatten(fake_plan())   # Songs 100 s
        t = {"position": 0, "pos_at": dt(12, 0).isoformat()}
        self.assertEqual(truth.remaining_s(flat, t, dt(12, 0, 30)),
                         70.0)
        # Poll-Lag (Startzeit aelter als die Dauer): clamp auf 0
        self.assertEqual(truth.remaining_s(flat, t, dt(12, 5)), 0.0)

    def test_remaining_s_none_faelle(self):
        flat = orchestrate._flatten(fake_plan())
        at = dt(12, 0)
        # keine Position
        self.assertIsNone(truth.remaining_s(
            flat, {"pos_at": at.isoformat()}, at))
        # Position ausserhalb des Plans
        self.assertIsNone(truth.remaining_s(
            flat, {"position": 99, "pos_at": at.isoformat()}, at))
        # kein pos_at (truth.json von vor M0.5.2d)
        self.assertIsNone(truth.remaining_s(flat, {"position": 0}, at))
        # kaputtes pos_at
        self.assertIsNone(truth.remaining_s(
            flat, {"position": 0, "pos_at": "kein-datum"}, at))
        # keine Trackdauer im Plan
        duer = [(at, at, {"duration_s": 0}, {})]
        self.assertIsNone(truth.remaining_s(
            duer, {"position": 0, "pos_at": at.isoformat()}, at))
        # None statt Truth
        self.assertIsNone(truth.remaining_s(flat, None, at))
