"""Tests fuer src/voice.py (M0.5.2: Host-Break-Job, reine Logik).

Slots/Lead/Grace, Quiet-Hours, Kontext aus Plan v2, Zeilen-Validierung,
Marker-Idempotenz und der Minuten-Tick mit weggestelltem Rendering/Push.
Netzwerk (LLM/TTS/ffmpeg/Telnet) bleibt draussen: voice.py importiert
es lazy, der Tick wird auf render_break/push_break gemonkeypatched.
"""

import json
import os
import sys
import tempfile
import unittest
import wave
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import persona, schedule, voice  # noqa: E402
from src.ledger import Ledger  # noqa: E402

TZ = ZoneInfo("Europe/Vienna")
DAY = date(2027, 1, 15)


def dt(h, m, s=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, s, tzinfo=TZ)


def song(artist, title, dur):
    return {"artist": artist, "title": title, "duration_s": dur}


def fake_plan():
    """Plan v2 mit einem Fenster 14-18 Uhr, Bloecke volle Stunde, 2 Songs."""
    hours = []
    for h in range(14, 18):
        hours.append({"hour": h, "day_offset": 0, "blocks": [
            {"start": f"{h:02d}:00", "songs": [
                song("Fleetwood Mac", "Dreams", 180.0),
                song("AC/DC", "Highway to Hell", 200.0),
                song("Tame Impala", "The Less I Know The Better", 220.0),
            ]},
            {"start": f"{h:02d}:30", "songs": [
                song("Eagles", "Take It Easy", 170.0),
                song("Steely Dan", "Deacon Blues", 250.0),
            ]},
        ]})
    return {
        "date": DAY.isoformat(),
        "windows": [{
            "key": "afternoon", "format": "drive", "format_name":
            "The Afternoon Drive", "mood": "high energy afternoon rock",
            "start_hour": 14, "end_hour": 18, "hours": hours,
        }],
    }


def ctx(overrides=None, **kw):
    base = {
        "type": "intro", "time": "4:25 in the afternoon",
        "show": "The Afternoon Drive", "daypart": "afternoon",
        "vibe": "high energy afternoon rock", "past": [],
        "upcoming": ["AC/DC - Highway to Hell", "Tame Impala - The Less I Know The Better"],
        "next_show": "The Evening Drive", "ledger_digest": "",
    }
    base.update(kw)
    if overrides:
        base.update(overrides)
    return base


class TestSlotsAndTimes(unittest.TestCase):
    def test_spoken_time_dayparts(self):
        self.assertIn("morning", voice.spoken_time(dt(9, 5)))
        self.assertIn("afternoon", voice.spoken_time(dt(16, 3)))
        self.assertIn("evening", voice.spoken_time(dt(20, 0)))
        self.assertIn("night", voice.spoken_time(dt(23, 57)))
        # Mitternacht bleibt 12, nicht 0
        self.assertTrue(voice.spoken_time(dt(0, 30)).startswith("12:30"))

    def test_next_slot(self):
        now = dt(14, 58)
        slot = voice._next_slot(now, 3)
        self.assertEqual((slot.hour, slot.minute), (15, 3))

    def test_voice_conf_defaults_and_override(self):
        conf = voice.voice_conf(None)
        self.assertEqual(conf["breaks"], {"intro": 3, "backannounce": 25,
                                          "outro": 57})
        self.assertEqual(conf["lead"], 6)
        conf = voice.voice_conf({"voice": {
            "breaks": {"intro": 4}, "render_lead_min": 9,
            "quiet_hours": [22, 23], "max_chars": 200}})
        self.assertEqual(conf["breaks"]["intro"], 4)
        self.assertEqual(conf["breaks"]["outro"], 57)
        self.assertEqual(conf["lead"], 9)
        self.assertEqual(conf["quiet"], {22, 23})
        self.assertEqual(conf["max_chars"], 200)


class TestDueRender(unittest.TestCase):
    def setUp(self):
        self.conf = voice.voice_conf(None)
        self.no_marker = lambda t, s: None

    def test_lead_window_hits(self):
        # 14:58 -> outro :57 in 59 min (nicht im Lead), intro :03 in 5 min
        due = voice.due_render(dt(14, 58), self.conf, self.no_marker)
        types = [t for t, _s in due]
        self.assertIn("intro", types)
        self.assertNotIn("outro", types)
        slot = dict(due)["intro"]
        self.assertEqual((slot.hour, slot.minute), (15, 3))

    def test_far_slots_not_due(self):
        # 14:10: alle Slots weiter als 6 Minuten weg
        self.assertEqual(voice.due_render(dt(14, 10), self.conf,
                                          self.no_marker), [])

    def test_marker_suppresses(self):
        marker = lambda t, s: {"status": "rendered"}
        self.assertEqual(voice.due_render(dt(14, 58), self.conf, marker), [])

    def test_quiet_hours_only_outro(self):
        # 23:56 -> outro :57 faellig, intro :03 (naechste Stunde, 0 Uhr)
        # faellt in quiet hour 0 -> unterdrueckt
        due = voice.due_render(datetime(DAY.year, DAY.month, DAY.day, 23, 56,
                                        tzinfo=TZ), self.conf, self.no_marker)
        self.assertEqual([t for t, _ in due], ["outro"])


class TestDuePush(unittest.TestCase):
    def setUp(self):
        self.conf = voice.voice_conf(None)

    def test_push_in_slot_and_grace(self):
        marker = {"status": "rendered", "pushed": False}
        get = lambda t, s: dict(marker) if t == "intro" else None
        # Minute 3 (exakter Slot) und Minute 5 (Grace 3) sind faellig
        self.assertEqual(len(voice.due_push(dt(14, 3), self.conf, get)), 1)
        self.assertEqual(len(voice.due_push(dt(14, 5), self.conf, get)), 1)
        # Minute 7: Grace-Fenster vorbei
        self.assertEqual(voice.due_push(dt(14, 7), self.conf, get), [])

    def test_pushed_and_failed_skip(self):
        get = lambda t, s: {"status": "rendered", "pushed": True}
        self.assertEqual(voice.due_push(dt(14, 3), self.conf, get), [])
        get = lambda t, s: {"status": "failed"}
        self.assertEqual(voice.due_push(dt(14, 3), self.conf, get), [])


class TestContext(unittest.TestCase):
    def test_intro_context(self):
        c = voice.context_for_break(fake_plan(), dt(15, 3), "intro")
        self.assertEqual(c["type"], "intro")
        self.assertEqual(c["show"], "The Afternoon Drive")
        self.assertEqual(c["past"], [])   # Block startet 15:00, der erste
        # Song endet exakt um 15:03, AC/DC beginnt -> upcoming
        self.assertEqual(c["upcoming"][0], "AC/DC - Highway to Hell")
        # M0.5.2c6: kein Show-Wechsel -> next_show leer (nicht der
        # eigene Show-Name, der alte Prompt haette "handover zu uns
        # selbst" erzwungen)
        self.assertEqual(c["next_show"], "")

    def test_backannounce_context(self):
        # 15:25: gespielt wurden die Songs bis 15:25, 2 kommen als past
        c = voice.context_for_break(fake_plan(), dt(15, 25), "backannounce")
        self.assertEqual(len(c["past"]), 2)
        self.assertIn("AC/DC - Highway to Hell", c["past"])
        self.assertTrue(c["upcoming"])

    def test_outro_context_teases_next_show(self):
        # M0.5.2c6: Mitten im Fenster ist KEIN Show-Wechsel
        c = voice.context_for_break(fake_plan(), dt(15, 57), "outro")
        self.assertEqual(len(c["past"]), 1)
        self.assertEqual(c["next_show"], "")
        self.assertTrue(c["upcoming"])

    def test_outro_context_am_echten_fensterrand(self):
        # Naechster Song im ANDEREN Fenster -> echter Handover
        p = fake_plan()
        p["windows"][0]["end_hour"] = 16
        p["windows"][0]["hours"] = [h for h in p["windows"][0]["hours"]
                                   if h["hour"] < 16]
        evening = json.loads(json.dumps(p["windows"][0]))
        evening.update({"key": "evening", "format": "late", "format_name":
                         "The Evening Drive", "start_hour": 16,
                         "end_hour": 18})
        evening["hours"] = [h for h in evening["hours"] if h["hour"] >= 16]
        p["windows"].append(evening)
        c = voice.context_for_break(p, dt(15, 57), "outro")
        self.assertEqual(c["next_show"], "The Evening Drive")


class TestValidateLine(unittest.TestCase):
    def test_intro_ok(self):
        line = ("It's the top of the hour, and the afternoon drive rolls on "
                "with Highway to Hell from AC/DC.")
        ok, why = voice.validate_line(line, ctx(), [])
        self.assertTrue(ok, why)

    def test_too_short_and_too_long(self):
        ok, why = voice.validate_line("Too short.", ctx(), [])
        self.assertFalse(ok)
        ok, why = voice.validate_line("Great song. " * 50, ctx(), [])
        self.assertFalse(ok)

    def test_markdown_rejected(self):
        line = "The afternoon drive continues with **Highway to Hell** by AC/DC right now."
        ok, _why = voice.validate_line(line, ctx(), [])
        self.assertFalse(ok)

    def test_projektname_nie_on_air(self):
        """SPEC 0: Radiomatically ist der Projektname, NIE der
        Sendername - eine Zeile, die ihn nennt, wird verworfen."""
        line = ("It's the top of the hour, and the afternoon drive rolls "
                "on with Highway to Hell from AC/DC, here on "
                "Radiomatically.")
        ok, why = voice.validate_line(line, ctx(), [])
        self.assertFalse(ok)
        self.assertIn("SPEC 0", why)

    def test_intro_without_reference_rejected(self):
        line = ("Thanks for being here with me this afternoon, it is going "
                "to be a good one around the station.")
        ok, why = voice.validate_line(line, ctx(), [])
        self.assertFalse(ok)
        self.assertIn("kein Bezug", why)

    def test_backannounce_needs_past_song(self):
        c = ctx(type="backannounce",
                 past=["AC/DC - Highway to Hell"],
                 upcoming=["Tame Impala - The Less I Know The Better"])
        ok, _ = voice.validate_line(
            "That was Highway to Hell by AC/DC, still the loudest thing "
            "today. Now Tame Impala takes over.", c, [])
        self.assertTrue(ok)
        ok, why = voice.validate_line(
            "Coming up next, some Tame Impala to keep this hour moving "
            "along nicely for you.", c, [])
        self.assertFalse(ok)

    def test_outro_needs_next_show_or_song(self):
        c = ctx(type="outro", past=["Eagles - Take It Easy"],
                upcoming=["Steely Dan - Deacon Blues"],
                next_show="The Evening Drive")
        ok, _ = voice.validate_line(
            "It's nearly six, Deacon Blues from Steely Dan closes the "
            "hour, and the Evening Drive is up next.", c, [])
        self.assertTrue(ok)

    def test_outro_ohne_showwechsel_braucht_songbezug(self):
        # M0.5.2c6: next_show leer darf NICHT als Treffer gelten
        c = ctx(type="outro", next_show="",
                upcoming=["Steely Dan - Deacon Blues"])
        ok, why = voice.validate_line(
            "It's nearly nine, and Deacon Blues from Steely Dan closes "
            "the hour for us.", c, [])
        self.assertTrue(ok, why)
        ok, why = voice.validate_line(
            "It's nearly nine, wrapping up the hour nicely around here.",
            c, [])
        self.assertFalse(ok)


class TestOutroPrompts(unittest.TestCase):
    """M0.5.2c6: Outro-Prompt je nach echtem Show-Wechsel."""

    def test_outro_prompt_mitten_in_show(self):
        p = persona.break_user_prompt(ctx(type="outro", next_show=""))
        self.assertIn("CONTINUES", p)
        self.assertIn("NO show", p)
        self.assertNotIn("The next show:", p)
        self.assertNotIn("Opening the NEXT show", p)

    def test_outro_prompt_mit_handover(self):
        p = persona.break_user_prompt(
            ctx(type="outro", next_show="The Night Shift"))
        self.assertIn("hand over", p)
        self.assertIn("The Night Shift", p)
        self.assertIn("real show change", p)

    def test_exact_and_ngram_repetition(self):
        line = ("It's the top of the hour, and the afternoon drive rolls on "
                "with Highway to Hell from AC/DC.")
        ok, _ = voice.validate_line(line, ctx(), [line])
        self.assertFalse(ok)
        other = ("Something else entirely, but the afternoon drive rolls on "
                 "with Highway to Hell from AC/DC, again.")
        ok, _ = voice.validate_line(other, ctx(), [line])
        self.assertFalse(ok)


class TestMarkerAndWav(unittest.TestCase):
    def test_marker_roundtrip_and_idempotenz(self):
        with tempfile.TemporaryDirectory() as d:
            slot = dt(15, 3)
            self.assertIsNone(voice.read_marker(d, "intro", slot))
            voice.write_marker(d, "intro", slot,
                               {"status": "rendered", "pushed": False})
            m = voice.read_marker(d, "intro", slot)
            self.assertEqual(m["status"], "rendered")
            # anderer Typ/Slot hat keinen Marker
            self.assertIsNone(voice.read_marker(d, "outro", slot))
            self.assertIsNone(voice.read_marker(d, "intro", dt(16, 3)))

    def test_wav_duration(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.wav")
            with wave.open(p, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(44100)
                w.writeframes(b"\0" * 2 * 44100)      # 1 s
            self.assertAlmostEqual(voice.wav_duration_s(p), 1.0)
            self.assertIsNone(voice.wav_duration_s(p + "kein"))


class TestVoiceTick(unittest.TestCase):
    """Tick mit gemocktem render_break/push_break + echtem Plan/Ledger."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.onair = os.path.join(self.tmp.name, "onair")
        os.makedirs(self.state)
        os.makedirs(self.onair)
        plan = fake_plan()
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(plan, f)
        self.ledger = Ledger(os.path.join(self.state, "ledger.json"))
        self.rendered = []
        self.pushed = []

    def tearDown(self):
        self.tmp.cleanup()

    def _patch(self, ok=True):
        def fake_render(btype, slot, c, recent, ledger, state_dir, onair_dir):
            self.rendered.append((btype, slot))
            ledger.add_line(f"Line for {btype} with Dreams by Fleetwood Mac.",
                            kind=btype)
            if not ok:
                return None
            return {"status": "rendered", "type": btype,
                    "slot": slot.isoformat(),
                    "text": f"Line for {btype} with Dreams by Fleetwood Mac.",
                    "clip": f"/onair/voice/{slot.strftime('%H%M')}_{btype}.mp3",
                    "duration_s": 8.0, "pushed": False}

        def fake_push(marker):
            self.pushed.append(marker["type"])
        voice.render_break = fake_render
        voice.push_break = fake_push
        self.addCleanup(restore, voice)

    def test_tick_renders_and_pushes(self):
        self._patch()
        conf = {"voice": {}}                   # Defaults, keine quiet hours
        # 14:59 -> intro :03 im Lead-Fenster
        voice.voice_tick(dt(14, 59), conf, self.state, self.onair, self.ledger)
        self.assertEqual([t for t, _ in self.rendered], ["intro"])
        # 15:03 -> Push des gerenderten Clips
        voice.voice_tick(dt(15, 3), conf, self.state, self.onair, self.ledger)
        self.assertEqual(self.pushed, ["intro"])
        self.assertEqual(self.ledger.recent_lines(1)[0],
                         "Line for intro with Dreams by Fleetwood Mac.")
        # Marker: pushed=True, idempotent
        m = voice.read_marker(self.state, "intro", dt(15, 3))
        self.assertTrue(m["pushed"])
        # 15:04: nichts mehr faellig (Grace 3 gilt ab Slot :03, past=1 ok,
        # aber pushed verhindert Doppelpush)
        voice.voice_tick(dt(15, 4), conf, self.state, self.onair, self.ledger)
        self.assertEqual(self.pushed, ["intro"])

    def test_tick_injiziert_station_name(self):
        """SPEC 0: Der Sendername kommt aus station.yaml (ctx[
        station_name]); TBD/leer = leerer String = kein Name im Prompt."""
        seen = {}

        def fake_render(btype, slot, c, recent, ledger, state_dir,
                        onair_dir):
            seen[btype] = c.get("station_name")
            return None                      # failed-Marker reicht hier

        orig = voice.render_break
        voice.render_break = fake_render
        self.addCleanup(lambda: setattr(voice, "render_break", orig))
        voice.voice_tick(dt(14, 59),
                         {"voice": {}, "station_name": "Radio Aurora"},
                         self.state, self.onair, self.ledger)
        self.assertEqual(seen.get("intro"), "Radio Aurora")
        # 15:52 -> outro-Slot 15:57 im Lead-Fenster; TBD = kein Name
        voice.voice_tick(dt(15, 52),
                         {"voice": {}, "station_name": "STATION_NAME_TBD"},
                         self.state, self.onair, self.ledger)
        self.assertEqual(seen.get("outro"), "")

    def test_tick_stacking_guard(self):
        # M0.5.2c6: Kein zweiter Push, solange der letzte gepushte
        # Clip noch nicht on air war (Truth-Position seit seinem Push
        # unveraendert = derselbe Song laeuft noch). On air 17.12.
        # spielten so Outro + Intro direkt hintereinander weg, hinter
        # einem 13-Minuten-Song.
        self._patch()
        conf = {"voice": {}}

        def set_pos(p):
            with open(os.path.join(self.state, "truth.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"position": p}, f)

        set_pos(5)
        # 15:51: outro :57 rendern; 15:57: outro pushen + intro 16:03
        voice.voice_tick(dt(15, 51), conf, self.state, self.onair,
                         self.ledger)
        voice.voice_tick(dt(15, 57), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.pushed, ["outro"])
        # 16:03: intro faellig, aber derselbe Song laeuft noch ->
        # zurueckhalten (Retry naechster Tick)
        voice.voice_tick(dt(16, 3), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.pushed, ["outro"])
        # Song gewechselt (Position 6): jetzt kommt der Clip durch
        set_pos(6)
        voice.voice_tick(dt(16, 4), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.pushed, ["outro", "intro"])

    def test_tick_push_vor_render(self):
        # M0.5.2c5: On air (17.12. 20:57) blockierte das Lead-Render
        # des NAECHSTEN Slots (~90 s LLM+TTS) den Push des JETZT
        # faelligen Clips um 86 s. Im selben Tick: Push zuerst.
        order = []
        self._patch()
        conf = {"voice": {}}
        # 15:51: outro :57 im Lead-Fenster rendern
        voice.voice_tick(dt(15, 51), conf, self.state, self.onair, self.ledger)
        self.assertEqual([t for t, _ in self.rendered], ["outro"])
        # 15:57: outro-Push UND intro-Render (16:03, Lead 6) faellig
        real_push, real_render = voice.push_break, voice.render_break

        def push_first(marker):
            order.append("push")
            real_push(marker)

        def render_second(*args):
            order.append("render")
            return real_render(*args)

        voice.push_break = push_first
        voice.render_break = render_second
        try:
            voice.voice_tick(dt(15, 57), conf, self.state, self.onair,
                             self.ledger)
        finally:
            voice.push_break = real_push
            voice.render_break = real_render
        self.assertEqual(order, ["push", "render"])
        self.assertEqual(self.pushed, ["outro"])
        self.assertEqual([t for t, _ in self.rendered], ["outro", "intro"])

    def test_tick_failed_marker_no_retry(self):
        self._patch(ok=False)
        voice.voice_tick(dt(14, 59), {"voice": {}}, self.state, self.onair,
                        self.ledger)
        m = voice.read_marker(self.state, "intro", dt(15, 3))
        self.assertEqual(m["status"], "failed")
        # Noch im Lead-Fenster: kein zweiter Versuch
        self.assertEqual(len(self.rendered), 1)
        voice.voice_tick(dt(15, 0), {"voice": {}}, self.state, self.onair,
                        self.ledger)
        self.assertEqual(len(self.rendered), 1)

    def test_tick_show_policy(self):
        # M0.5.2d: drive-Show erlaubt nur outro -> intro 15:03 wird
        # im Lead-Fenster gar nicht erst gerendert, outro 15:57 normal
        self._patch()
        conf = {"voice": {}}
        fmts = {"formats": {"drive": {"breaks": ["outro"]}}}
        voice.voice_tick(dt(14, 59), conf, self.state, self.onair,
                         self.ledger, formats_cfg=fmts)
        self.assertEqual(self.rendered, [])
        voice.voice_tick(dt(15, 51), conf, self.state, self.onair,
                         self.ledger, formats_cfg=fmts)
        self.assertEqual([b for b, _ in self.rendered], ["outro"])
        voice.voice_tick(dt(15, 57), conf, self.state, self.onair,
                         self.ledger, formats_cfg=fmts)
        self.assertEqual(self.pushed, ["outro"])

    def test_tick_album_deferral_epic(self):
        # M0.5.2d Album-Disziplin im Tick: 'Echoes' (1380 s) laeuft um
        # 14:51 noch 1280 s - das Outro 14:57 wird NICHT auf minutenalten
        # Kontext gerendert, sondern am Song-Rand nachgezogen. Dasselbe
        # trifft das Intro 15:03. Nachziehen duerfen die Clips einzeln
        # in die Queue: Der zweite haelt am Stacking-Guard, bis der
        # Song wirklich endet.
        self._patch()
        conf = {"voice": {}}
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(epic_plan(), f)

        def set_truth(pos, pos_at):
            with open(os.path.join(self.state, "truth.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"position": pos,
                           "pos_at": pos_at.isoformat()}, f)

        # Echoes (Position 1, 1380 s) startet 14:49:20
        set_truth(1, dt(14, 49, 20))
        # 14:51: Lead-Fenster von outro 14:57, Rest 1280 s -> defer
        voice.voice_tick(dt(14, 51), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.rendered, [])
        # 15:09: Rest 200 s - beide Slots nachziehen (frischer
        # Kontext am Song-Rand), intro sofort in die Queue, outro
        # haelt am Stacking-Guard (derselbe Song laeuft noch)
        voice.voice_tick(dt(15, 9), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.rendered, [("intro", dt(15, 3)),
                                         ("outro", dt(14, 57))])
        self.assertEqual(self.pushed, ["intro"])
        m = voice.read_marker(self.state, "outro", dt(14, 57))
        self.assertFalse(m["pushed"])
        self.assertTrue(m["deferred"])
        # 15:10: Guard haelt weiter (Echoes laeuft noch)
        voice.voice_tick(dt(15, 10), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.pushed, ["intro"])
        # Song endet (Position 2): outro kommt hinter dem intro-Clip
        set_truth(2, dt(15, 10, 30))
        voice.voice_tick(dt(15, 11), conf, self.state, self.onair,
                         self.ledger)
        self.assertEqual(self.pushed, ["intro", "outro"])
        m = voice.read_marker(self.state, "outro", dt(14, 57))
        self.assertTrue(m["pushed"])

    def test_tick_no_plan_no_crash(self):
        self._patch()
        # 02:00-Grenze: 01:xx liegt auf dem Vortag-Plan -> keiner da
        voice.voice_tick(datetime(DAY.year, DAY.month, DAY.day, 1, 0,
                                  tzinfo=TZ), {"voice": {}}, self.state,
                         self.onair, self.ledger)
        self.assertEqual(self.rendered, [])



def epic_plan():
    """M0.5.2d: Fenster 14-16, Stunde 15 startet mit 'Echoes' (1380 s)
    - der Album-Fall fuer die Deferral-Disziplin."""
    hours = [
        {"hour": 14, "day_offset": 0, "blocks": [
            {"start": "14:00", "songs": [
                song("Fleetwood Mac", "Dreams", 180.0),
            ]}]},
        {"hour": 15, "day_offset": 0, "blocks": [
            {"start": "15:00", "songs": [
                song("Pink Floyd", "Echoes", 1380.0),
                song("AC/DC", "Highway to Hell", 200.0),
                song("Tame Impala", "The Less I Know The Better", 220.0),
            ]}]},
    ]
    return {
        "date": DAY.isoformat(),
        "windows": [{
            "key": "afternoon", "format": "prog",
            "format_name": "The Album Hour", "mood": "epic",
            "start_hour": 14, "end_hour": 16, "hours": hours,
        }],
    }


class TestShowPolicy(unittest.TestCase):
    """M0.5.2d: Die SHOW entscheidet ueber Break-Typen, nicht die Uhr."""

    def setUp(self):
        self.conf = voice.voice_conf(None)
        self.plan = fake_plan()          # Fenster 14-18, Format 'drive'

    def test_voice_conf_show_policy_felder(self):
        # Defaults: alle drei Typen, Nachzieh-Fenster 30 min
        conf = voice.voice_conf(None)
        self.assertEqual(conf["default_breaks"],
                         {"intro", "backannounce", "outro"})
        self.assertEqual(conf["max_defer_min"], 30)
        # Override aus station.yaml
        conf = voice.voice_conf({"voice": {
            "default_breaks": ["intro", "outro"], "max_defer_min": 45}})
        self.assertEqual(conf["default_breaks"], {"intro", "outro"})
        self.assertEqual(conf["max_defer_min"], 45)

    def test_show_override_gilt(self):
        fmts = {"formats": {"drive": {"breaks": ["outro"]}}}
        self.assertEqual(
            voice.allowed_break_types(fmts, self.plan, None,
                                      dt(15, 3), dt(15, 0), self.conf),
            {"outro"})

    def test_breaks_leer_autopilot(self):
        fmts = {"formats": {"drive": {"breaks": []}}}
        self.assertEqual(
            voice.allowed_break_types(fmts, self.plan, None,
                                      dt(15, 3), dt(15, 0), self.conf),
            set())

    def test_ohne_flag_default_alle(self):
        fmts = {"formats": {"drive": {}}}
        self.assertEqual(
            voice.allowed_break_types(fmts, self.plan, None,
                                      dt(15, 3), dt(15, 0), self.conf),
            {"intro", "backannounce", "outro"})

    def test_unbekannte_typen_gefiltert(self):
        fmts = {"formats": {"drive": {"breaks": ["outro", "sponsored"]}}}
        self.assertEqual(
            voice.allowed_break_types(fmts, self.plan, None,
                                      dt(15, 3), dt(15, 0), self.conf),
            {"outro"})

    def test_quiet_fallback_nur_ohne_show(self):
        # Kein Plan -> keine Show -> alte Uhr-Regel als Fallback
        # (quiet 23/0/1: nur outro), mit Plan davor gilt die Show
        self.assertEqual(
            voice.allowed_break_types(None, {}, None,
                                      dt(0, 3), dt(0, 0), self.conf),
            {"outro"})
        self.assertEqual(
            voice.allowed_break_types(None, {}, None,
                                      dt(3, 3), dt(3, 0), self.conf),
            {"intro", "backannounce", "outro"})
        # 00:03 MIT Plan: die Show entscheidet (Default: alle)
        self.assertEqual(
            voice.allowed_break_types(None, self.plan, None,
                                      dt(15, 3), dt(15, 0), self.conf),
            {"intro", "backannounce", "outro"})


class TestLongTrackDefer(unittest.TestCase):
    """M0.5.2d Album-Disziplin in due_render: langer Track verschiebt
    den Render an den Song-Rand, das Nachzieh-Fenster holt ihn nach -
    aber nur mit Legitimitaetsbeweis (Track lief durchs komplette
    Lead-Fenster, sonst hatte das Lead-Fenster seine Chance)."""

    def setUp(self):
        self.conf = voice.voice_conf(None)   # lead 6, max_defer 30

    def test_lead_fenster_deferriert_langen_track(self):
        # 15:00: intro 15:03 im Lead-Fenster, aber der laufende Track
        # hat noch 500 s Rest -> Render zurueckgestellt (Song-Rand ist
        # frischer Kontext als ein minutenalter Clip)
        self.assertEqual(
            voice.due_render(dt(15, 0), self.conf, lambda b, s: False,
                             remaining_fn=lambda: 500.0),
            [])
        # ohne Restlaufzeit (kein Truth): alte Semantik - Render faellig
        self.assertEqual(
            voice.due_render(dt(15, 0), self.conf, lambda b, s: False,
                             remaining_fn=lambda: None),
            [("intro", dt(15, 3))])

    def test_nachzug_mit_deferral_beweis(self):
        # 15:09: Rest 100 s - intro 15:03 (6 min her) und outro 14:57
        # (12 min her) sind beide legitim deferred und werden jetzt am
        # nahen Song-Rand nachgezogen
        self.assertEqual(
            voice.due_render(dt(15, 9), self.conf, lambda b, s: False,
                             remaining_fn=lambda: 100.0),
            [("intro", dt(15, 3)), ("outro", dt(14, 57))])

    def test_kein_nachzug_ohne_beweis(self):
        # 15:05, Rest 100 s: das Lead-Fenster von intro 15:03 hatte
        # seine Chance (Track haette frueher enden muessen) -> KEIN
        # Nachzug fuer intro. outro 14:57 dagegen ist legitim
        # (Track lief durchs komplette Lead-Fenster 14:51-14:57).
        due = voice.due_render(dt(15, 5), self.conf, lambda b, s: False,
                               remaining_fn=lambda: 100.0)
        self.assertNotIn(("intro", dt(15, 3)), due)
        self.assertIn(("outro", dt(14, 57)), due)

    def test_nachzug_fenster_begrenzt(self):
        # 15:40: intro-Slot liegt 37 min zurueck (max 30) - und der
        # laufende Track ist mit 500 s auch noch zu weit weg
        self.assertEqual(
            voice.due_render(dt(15, 40), self.conf, lambda b, s: False,
                             remaining_fn=lambda: 500.0),
            [])

    def test_nachzug_respektiert_quiet_und_politik(self):
        # 23:09: intro-Slot 23:03 in Quiet-Hour -> kein Nachzug;
        # outro bleibt exempt (Stunden-Wrapup darf immer)
        due = voice.due_render(dt(23, 9), self.conf, lambda b, s: False,
                               remaining_fn=lambda: 100.0)
        self.assertNotIn(("intro", dt(23, 3)), due)
        self.assertIn(("outro", dt(22, 57)), due)
        # Show-Politik schliesst den Typ auch im Nachzug aus
        self.assertEqual(
            voice.due_render(dt(15, 9), self.conf, lambda b, s: False,
                             allowed=lambda b, s: False,
                             remaining_fn=lambda: 100.0),
            [])


def restore(module):
    """Gesicherte Original-Funktionen zurueckschreiben."""
    for name in ("render_break", "push_break"):
        if name in module.__dict__.get("_ORIG", {}):
            setattr(module, name, module._ORIG[name])


# Originale sichern (Mock in setUp ueberschreibt sie pro Test)
voice._ORIG = {"render_break": voice.render_break,
               "push_break": voice.push_break}

if __name__ == "__main__":
    unittest.main()
