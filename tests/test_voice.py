"""Tests fuer src/voice.py (Slot-Logik v2, M0.5.4: SPEC 1.5).

Host-Aufloesung (Kaskade), Gag-Rhythmus, Kontext aus Playout-Uhr-Indices,
Zeilen-Validierung, Intro-Ziel/-Push-Fenster aus dem News-Marker, die
Marker-Statemachine (planned -> rendering -> rendered -> pushed) und der
10-Sekunden-Tick mit weggestelltem Rendering/Push: Netzwerk (LLM/TTS/
ffmpeg/Telnet) bleibt draussen - voice.py importiert es lazy, der Tick
laeuft auf render_break/push_break/program_clip_for gemonkeypatched.
"""

import json
import os
import sys
import tempfile
import unittest
import wave
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src import clock, orchestrate, persona, queue, schedule, voice  # noqa: E402
from src.ledger import Ledger  # noqa: E402

TZ = ZoneInfo("Europe/Vienna")
DAY = date(2027, 1, 15)


def dt(h, m, s=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, s, tzinfo=TZ)


def song(artist, title, dur):
    return {"artist": artist, "title": title, "duration_s": dur}


# Songfolge: Grenzen (Ende - 8 s Overlap) bei 14:03:00, 14:25:00,
# 14:57:00, 15:37:24, 15:38:16, 16:38:08
SONGS = [song("Fleetwood Mac", "Dreams", 188.0),
         song("AC/DC", "Highway to Hell", 1328.0),
         song("Tame Impala", "The Less I Know The Better", 1928.0),
         song("Eagles", "Take It Easy", 2432.0),
         song("Steely Dan", "Deacon Blues", 60.0),
         song("Pink Floyd", "Echoes", 3600.0)]


def fake_plan(fmt="drive", breaks=None, songs=None):
    fmt_def = {"name": "The Afternoon Drive"}
    if breaks is not None:
        fmt_def["breaks"] = breaks
    return {
        "date": DAY.isoformat(),
        "windows": [{
            "key": "afternoon", "format": fmt,
            "format_name": "The Afternoon Drive",
            "mood": "high energy afternoon rock",
            "start_hour": 14, "end_hour": 18,
            "hours": [{"hour": 14, "day_offset": 0, "blocks": [
                {"start": "14:00", "songs": songs or SONGS}]}],
        }],
        "formats": {"formats": {fmt: fmt_def}},
    }


STATION = {
    "station_name": "The B-Side",
    "audio": {"crossfade_s": 8},
    "hosts": {
        "default_host": "marlow",
        "news_hosts": ["marlow", "june"],
        "definitions": {
            "marlow": {"speaker_ref": "spk_marlow",
                       "running_gags": ["the coffee machine on floor two"]},
            "june": {"speaker_ref": "",
                     "running_gags": ["the espresso counter"]},
        },
    },
}


class TickEnv:
    """Test-Umgebung: State-Dir mit Plan + Wahrheit + Ledger."""

    def __init__(self, plan=None, station=None, formats=None,
                 pos=0, pos_at=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.onair = os.path.join(self.tmp.name, "onair")
        os.makedirs(self.state, exist_ok=True)
        os.makedirs(self.onair, exist_ok=True)
        self.plan = plan or fake_plan()
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(self.plan, f)
        truth = {"position": pos,
                 "pos_at": (pos_at or dt(14, 0)).isoformat()}
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump(truth, f)
        self.station = station or STATION
        self.formats = formats or self.plan.get("formats") or \
            {"formats": {"drive": {"name": "The Afternoon Drive"}}}
        self.ledger = Ledger(os.path.join(self.state, "ledger.json"))

    def tick(self, now, dispatch=None):
        voice.voice_tick(now, self.station, self.state, self.onair,
                         self.ledger, formats_cfg=self.formats,
                         dispatch=dispatch)

    def marker(self, btype, planned):
        return voice.read_marker(self.state, btype, planned)

    def write_news(self, **kw):
        slot = kw.pop("slot", dt(15, 0))
        m = {"status": kw.pop("status", "rendered"), "type": "news",
             "slot": slot.isoformat(), "target": kw.pop("target",
                                                        slot).isoformat(),
             "pushed": kw.pop("pushed", False)}
        m.update(kw)
        voice.write_marker(self.state, "news", slot, m)
        return m

    def close(self):
        self.tmp.cleanup()


def fake_render(btype, planned, target, ctx, recent, ledger, state_dir,
                onair_dir, speaker_ref=None):
    """Statt Gemma+S2: gueltiger Marker, ctx-hostattributiert."""
    return {"status": "rendered", "type": btype,
            "slot": planned.isoformat(), "target": target.isoformat(),
            "text": f"{btype} line about {ctx.get('upcoming')}",
            "clip": "/onair/voice/x.mp3", "duration_s": 12.0,
            "host": ctx.get("host", ""), "pushed": False}


# ------------------------------------------------------------- Konfig/Hosts

class TestVoiceConf(unittest.TestCase):
    def test_defaults_v2(self):
        conf = voice.voice_conf(None)
        self.assertEqual(conf["slots"], {"backannounce": 25, "outro": 57})
        self.assertEqual(conf["window_s"], 60.0)
        self.assertEqual(conf["max_late_s"], 600.0)
        self.assertEqual(conf["pre_push_s"], 60.0)
        self.assertEqual(conf["program_intro_clip"], "")
        self.assertEqual(conf["default_breaks"],
                         {"intro", "backannounce", "outro"})

    def test_station_override(self):
        conf = voice.voice_conf({
            "voice": {"slots": {"backannounce": 30}, "max_late_min": 5,
                      "program_intro_clip": "clip.mp3"}})
        self.assertEqual(conf["slots"]["backannounce"], 30)
        self.assertEqual(conf["slots"]["outro"], 57)
        self.assertEqual(conf["max_late_s"], 300.0)
        self.assertEqual(conf["program_intro_clip"], "clip.mp3")


class TestHosts(unittest.TestCase):
    FMT = {"formats": {
        "drive": {"name": "D", "hosts": {"news": "june"},
                  "host": "hostless"},
        "autopilot": {"name": "A", "breaks": []},
    }}

    def test_kaskade_show_override_dann_show_default_dann_station(self):
        # Aufgabe-Override gewinnt
        self.assertEqual(voice.resolve_host(STATION, self.FMT, "drive",
                                            "news"), "june")
        # ohne Override: Show-Default
        self.assertEqual(voice.resolve_host(STATION, self.FMT, "drive",
                                            "intro"), "hostless")
        # ohne Show-Default: Stations-Default
        self.assertEqual(voice.resolve_host(STATION, self.FMT,
                                            "autopilot", "intro"),
                         "marlow")
        # unbekanntes Format: Stations-Default
        self.assertEqual(voice.resolve_host(STATION, self.FMT, "?", "outro"),
                         "marlow")

    def test_news_host_ids(self):
        h1, h2 = voice.news_host_ids(STATION)
        self.assertEqual((h1, h2), ("marlow", "june"))
        # identisch erlaubt, Fallback auf Default-Host
        self.assertEqual(voice.news_host_ids({"hosts": {
            "default_host": "solo", "news_hosts": ["solo"]}}),
            ("solo", "solo"))
        self.assertEqual(voice.news_host_ids({}), ("", ""))

    def test_speaker_ref_und_gags(self):
        self.assertEqual(voice.speaker_ref_for(STATION, "marlow"),
                         "spk_marlow")
        # leer = None = Engine-Default (Env)
        self.assertIsNone(voice.speaker_ref_for(STATION, "june"))
        self.assertIsNone(voice.speaker_ref_for(STATION, "unbekannt"))
        self.assertEqual(voice.running_gags(STATION, "june"),
                         ["the espresso counter"])
        self.assertEqual(voice.running_gags(STATION, "?"), [])


class TestGags(unittest.TestCase):
    def test_usable_und_detect(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            led = Ledger(os.path.join(tmp.name, "ledger.json"))
            gags = voice.usable_gags(led, STATION, "marlow", "afternoon",
                                     DAY.isoformat())
            self.assertIn("the coffee machine on floor two", gags)
            # gebucht: nicht mehr frei in derselben Sendung
            led.record_gag_use("the coffee machine on floor two",
                               "afternoon", DAY.isoformat())
            gags = voice.usable_gags(led, STATION, "marlow", "afternoon",
                                     DAY.isoformat())
            self.assertEqual(gags, [])
            # anderes Fenster: wieder frei (max. 1x pro Sendung)
            gags = voice.usable_gags(led, STATION, "marlow", "evening",
                                     DAY.isoformat())
            self.assertEqual(gags, ["the coffee machine on floor two"])
            # Substring-Erkennung bucht den Einsatz
            voice.detect_gags(led, STATION, "june",
                              "Later: the espresso counter is closed.",
                              "evening", DAY.isoformat())
            self.assertTrue(led.gag_used_in_show(
                "the espresso counter", "evening", DAY.isoformat()))
        finally:
            tmp.cleanup()


# ---------------------------------------------------------------- Kontext

class TestKontext(unittest.TestCase):
    def setUp(self):
        self.flat = orchestrate._flatten(fake_plan())

    def test_backannounce_past_upcoming(self):
        ctx = voice.context_for_break(self.flat, dt(14, 25), 1,
                                      "backannounce")
        # Grenze nach Song 1: past = Songs 0+1, upcoming = 2+3
        self.assertEqual(ctx["past"],
                         ["Fleetwood Mac - Dreams",
                          "AC/DC - Highway to Hell"])
        self.assertEqual(ctx["upcoming"][0],
                         "Tame Impala - The Less I Know The Better")
        self.assertFalse(ctx["program_start"])

    def test_intro_ohne_past_mit_program_start(self):
        ctx = voice.context_for_break(self.flat, dt(15, 38, 9), 3, "intro",
                                      program_start=True)
        self.assertEqual(ctx["past"], [])
        self.assertTrue(ctx["program_start"])
        # Grenze nach Song 3: upcoming = Songs 4 und 5
        self.assertEqual(ctx["upcoming"][0], "Steely Dan - Deacon Blues")

    def test_outro_next_show_nur_am_fensterrand(self):
        # Show-Wechsel hinter der Grenze: gleiche Show -> kein next_show
        ctx = voice.context_for_break(self.flat, dt(14, 57, 0), 2, "outro")
        self.assertEqual(ctx["next_show"], "")
        # Grenze am Fensterwechsel: DER NAECHSTE Song gehoert zur neuen
        # Show (show_after), der laufende noch zur alten
        flat2 = orchestrate._flatten(fake_plan())
        win2 = dict(flat2[5][3])
        win2["key"] = "late_night"
        win2["format"] = "late"
        win2["format_name"] = "Late Night"
        flat2[5] = (flat2[5][0], flat2[5][1], flat2[5][2], win2)
        ctx = voice.context_for_break(flat2, dt(15, 38, 16), 4, "outro")
        self.assertEqual(ctx["next_show"], "Late Night")

    def test_show_politik(self):
        conf = voice.voice_conf(STATION)
        fmt = {"formats": {"drive": {"breaks": ["outro"]},
                            "autopilot": {"breaks": []}}}
        self.assertEqual(voice.allowed_break_types(fmt, self.flat, 1,
                                                  conf, 14), {"outro"})
        self.assertEqual(voice.allowed_break_types(fmt, self.flat, 1,
                                                  conf, 14), {"outro"})
        self.assertEqual(voice.allowed_break_types(
            fmt, self.flat, 1, conf, 14), {"outro"})
        # Autopilot: komplett leer
        flat2 = orchestrate._flatten(fake_plan(fmt="autopilot"))
        self.assertEqual(voice.allowed_break_types(
            fmt, flat2, 0, conf, 14), set())
        # ohne Show: Quiet-Hours-Fallback, sonst Default
        self.assertEqual(voice.allowed_break_types(None, [], 0, conf, 23),
                         {"outro"})
        self.assertEqual(voice.allowed_break_types(None, [], 0, conf, 14),
                         {"intro", "backannounce", "outro"})


class TestZeiten(unittest.TestCase):
    def test_spoken_time_dayparts(self):
        self.assertIn("morning", voice.spoken_time(dt(9, 5)))
        self.assertIn("afternoon", voice.spoken_time(dt(16, 3)))
        self.assertIn("evening", voice.spoken_time(dt(20, 0)))
        self.assertIn("night", voice.spoken_time(dt(23, 57)))
        self.assertTrue(voice.spoken_time(dt(0, 30)).startswith("12:30"))

    def test_round_minute(self):
        self.assertEqual(voice.round_minute(dt(14, 25, 10)), dt(14, 25))
        self.assertEqual(voice.round_minute(dt(14, 25, 40)), dt(14, 26))


# ------------------------------------------------------------- Validierung

class TestValidateLine(unittest.TestCase):
    def ctx(self, **kw):
        base = {"type": "backannounce", "past": ["AC/DC - Highway to Hell"],
                "upcoming": ["Tame Impala - The Less I Know The Better"],
                "next_show": ""}
        base.update(kw)
        return base

    def test_gut(self):
        ok, why = voice.validate_line(
            "That was Highway to Hell from AC/DC, and the night rolls on.",
            self.ctx(), [])
        self.assertTrue(ok, why)

    def test_zu_kurz_und_lang(self):
        self.assertFalse(voice.validate_line("Short!", self.ctx(), [])[0])
        long_line = "word " * 100
        self.assertFalse(voice.validate_line(long_line, self.ctx(), [])[0])

    def test_markdown_und_projektname(self):
        ok, why = voice.validate_line(
            "**Radiomatically** plays AC/DC Highway to Hell tonight, enjoy.",
            self.ctx(), [])
        self.assertFalse(ok)
        ok, _ = voice.validate_line(
            "Playing http://x.at Highway to Hell from AC/DC right now here.",
            self.ctx(), [])
        self.assertFalse(ok)

    def test_backannounce_bezug(self):
        ok, why = voice.validate_line(
            "What a lovely evening here on your favourite radio station.",
            self.ctx(), [])
        self.assertFalse(ok)
        self.assertIn("Bezug", why)

    def test_wiederholung(self):
        recent = ["That was Highway to Hell from AC/DC, and the night "
                  "rolls on for you."]
        # exakt
        ok, why = voice.validate_line(
            "That was Highway to Hell from AC/DC, and the night rolls on.",
            self.ctx(), recent)
        self.assertFalse(ok)
        # 5-Wort-Overlap
        ok, _ = voice.validate_line(
            "Here comes Highway to Hell from AC/DC, and the night rolls "
            "on air.", self.ctx(), recent)
        self.assertFalse(ok)

    def test_intro_bezug_show(self):
        ctx = self.ctx(type="intro", past=[],
                       show="The Afternoon Drive")
        ok, why = voice.validate_line(
            "You are locked to The Afternoon Drive, good afternoon!",
            ctx, [])
        self.assertTrue(ok, why)
        ok, _ = voice.validate_line(
            "Hello and welcome to the radio, it is a fine day.",
            ctx, [])
        self.assertFalse(ok)


# ------------------------------------------------------ Marker-Statemachine

class TestMarkerIO(unittest.TestCase):
    def test_roundtrip_und_rendering_stale(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            state = tmp.name
            voice.write_marker(state, "intro", dt(14, 0),
                              {"status": "planned", "pushed": False})
            m = voice.read_marker(state, "intro", dt(14, 0))
            self.assertEqual(m["status"], "planned")
            self.assertIsNone(voice.read_marker(state, "intro", dt(15, 0)))
            # rendering frisch -> kein Neu-Dispatch; nach 900 s -> Retry
            m2 = {"status": "rendering",
                  "dispatched_at": dt(14, 0).isoformat()}
            self.assertTrue(voice._rendering_fresh(m2, dt(14, 5)))
            self.assertFalse(voice._rendering_fresh(m2, dt(14, 20)))
            self.assertFalse(voice._rendering_fresh({"status": "planned"},
                                                    dt(14, 0)))
        finally:
            tmp.cleanup()

    def test_wav_dauer(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            p = os.path.join(tmp.name, "x.wav")
            with wave.open(p, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(44100)
                w.writeframes(b"\0" * 44100 * 2 * 2)   # 2 s
            self.assertAlmostEqual(voice.wav_duration_s(p), 2.0)
            self.assertIsNone(voice.wav_duration_s(p + ".fehlt"))
        finally:
            tmp.cleanup()


# ------------------------------------------------- Intro-Ziel & Push-Fenster

class TestIntroTarget(unittest.TestCase):
    def setUp(self):
        self.flat = orchestrate._flatten(fake_plan())
        self.clock = clock.PlayClock(self.flat, 0, dt(14, 0), overlap_s=8)

    def test_boundary_after_news(self):
        t = voice._intro_target({"status": "rendered", "target":
                                 dt(15, 0, 30).isoformat(),
                                 "mode": "boundary", "idx": 2,
                                 "total_dur": 45.0}, self.clock)
        self.assertEqual(t["case"], "after_news")
        self.assertEqual(t["at"], dt(15, 1, 15))
        self.assertEqual(t["idx"], 2)

    def test_interrupt_resume_nach_song(self):
        t = voice._intro_target({"status": "rendered", "target":
                                 dt(15, 0).isoformat(),
                                 "mode": "interrupt", "idx": 3,
                                 "rest_s": 2244.0, "resume": True,
                                 "total_dur": 45.0}, self.clock)
        self.assertEqual(t["case"], "after_resume")
        # News-Ende 15:00:45 + Rest 2244 s = 15:38:09
        self.assertEqual(t["at"], dt(15, 38, 9))

    def test_interrupt_ohne_resume_direkt(self):
        t = voice._intro_target({"status": "rendered", "target":
                                 dt(15, 0).isoformat(),
                                 "mode": "interrupt", "idx": 3,
                                 "rest_s": 12.0, "resume": False,
                                 "total_dur": 45.0}, self.clock)
        self.assertEqual(t["case"], "after_news")
        self.assertEqual(t["at"], dt(15, 0, 45))

    def test_news_entfallen_slot_regeln(self):
        # News entfallen -> normale Slot-Regeln ab der vollen Stunde.
        # Hier: naechste Grenze (15:37:24) hinter der 10-Min-Cap -> dropped
        t = voice._intro_target({"status": "failed", "target":
                                 dt(15, 0).isoformat()}, self.clock)
        self.assertEqual(t["case"], "dropped")
        # Variante: Grenze 15:04:04 innerhalb des Caps -> news_failed
        songs2 = list(SONGS)
        songs2[3] = song("Eagles", "Take It Easy", 400.0)
        flat2 = orchestrate._flatten(fake_plan(songs=songs2))
        c2 = clock.PlayClock(flat2, 0, dt(14, 0), overlap_s=8)
        t = voice._intro_target({"status": "skipped", "target":
                                 dt(15, 0).isoformat()}, c2)
        self.assertEqual(t["case"], "news_failed")
        # Grenze: 14:57:00 + 400 - 8 = 15:03:32
        self.assertEqual(t["at"], dt(15, 3, 32))


class TestIntroPushDue(unittest.TestCase):
    def setUp(self):
        self.conf = voice.voice_conf(None)

    def m(self, **kw):
        base = {"target": dt(15, 1, 15).isoformat(), "case": "after_news"}
        base.update(kw)
        return base

    def news(self, **kw):
        base = {"status": "rendered", "pushed": True,
                "target": dt(15, 0, 30).isoformat(),
                "mode": "boundary", "total_dur": 45.0}
        base.update(kw)
        return base

    def test_wartet_auf_news_push(self):
        self.assertFalse(voice._intro_push_due(
            self.m(), None, dt(15, 0), self.conf))
        self.assertFalse(voice._intro_push_due(
            self.m(), self.news(pushed=False), dt(15, 0, 30), self.conf))

    def test_boundary_vor_news(self):
        # Ziel-Fenster: ab news_at - pre_push (FIFO hinter den News-Clips)
        self.assertFalse(voice._intro_push_due(
            self.m(), self.news(), dt(15, 0, 30) - timedelta(seconds=61),
            self.conf))
        self.assertTrue(voice._intro_push_due(
            self.m(), self.news(), dt(15, 0, 30) - timedelta(seconds=60),
            self.conf))

    def test_interrupt_waehrend_news(self):
        news = self.news(mode="interrupt", target=dt(15, 0).isoformat())
        self.assertFalse(voice._intro_push_due(
            self.m(case="after_news", target=dt(15, 0, 45).isoformat()),
            news, dt(15, 0, 14), self.conf))
        self.assertTrue(voice._intro_push_due(
            self.m(case="after_news", target=dt(15, 0, 45).isoformat()),
            news, dt(15, 0, 15), self.conf))

    def test_resume_erst_nach_news_ende(self):
        news = self.news(mode="interrupt", target=dt(15, 0).isoformat(),
                         resume=True, rest_s=2244.0)
        m = self.m(case="after_resume", target=dt(15, 38, 9).isoformat())
        # News sind durch (15:00:45), Ziel-Fenster noch nicht: nein
        self.assertFalse(voice._intro_push_due(m, news, dt(15, 10),
                                                self.conf))
        # ab Ziel - 60 s (auch wenn die News laenger laufen wuerden)
        self.assertTrue(voice._intro_push_due(
            m, news, dt(15, 38, 9) - timedelta(seconds=60), self.conf))

    def test_news_entfallen_normales_fenster(self):
        self.assertFalse(voice._intro_push_due(
            self.m(target=dt(15, 37, 24).isoformat()),
            {"status": "failed", "pushed": False}, dt(15, 36, 23),
            self.conf))
        self.assertTrue(voice._intro_push_due(
            self.m(target=dt(15, 37, 24).isoformat()),
            {"status": "failed", "pushed": False},
            dt(15, 37, 24) - timedelta(seconds=60), self.conf))


# --------------------------------------------------------------- Tick-Fluss

class TestVoiceTickFixedSlots(unittest.TestCase):
    """Backannounce :25 und Outro :57 auf der Playout-Uhr."""

    def setUp(self):
        self.env = TickEnv()
        self.addCleanup(self.env.close)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_plan_render_push(self, mrend, mpush, mclip):
        # 1) Planung: Grenze 14:25:00 exakt -> Ziel dort, Marker planned
        self.env.tick(dt(14, 20))
        m = self.env.marker("backannounce", dt(14, 25))
        self.assertEqual(m["status"], "rendered")   # Lead 6 min: sofort
        self.assertEqual(m["target"], dt(14, 25).isoformat())
        self.assertEqual(m["idx"], 1)
        self.assertEqual(m["host"], "marlow")
        self.assertFalse(mpush.called)
        # 2) Push-Fenster ab Ziel - 60 s
        self.env.tick(dt(14, 24))
        m = self.env.marker("backannounce", dt(14, 25))
        self.assertEqual(m["status"], "pushed")
        mpush.assert_called_once()
        args, _ = mpush.call_args
        self.assertIn("/onair/voice/", args[0]["clip"])
        # 3) Uhr-Insertion: Dauer minus Overlap verschiebt Danachliegendes
        ins = clock.load_insertions(self.env.state, DAY.isoformat())
        keys = [i["key"] for i in ins]
        self.assertIn("2027-01-15T14:25_backannounce", keys)
        back = [i for i in ins if i["key"] == "2027-01-15T14:25_backannounce"][0]
        self.assertEqual(back["after_idx"], 1)
        self.assertEqual(back["duration_s"], 12.0)
        # 4) Idempotenz: nochmal ticken aendert nichts
        self.env.tick(dt(14, 24, 30))
        self.assertEqual(mpush.call_count, 1)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_outro_am_echten_fensterrand(self, mrend, mpush, mclip):
        # Outro :57: Grenze 14:57:32 im Fenster
        self.env.tick(dt(14, 53))
        self.env.tick(dt(14, 57))
        m = self.env.marker("outro", dt(14, 57))
        self.assertEqual(m["status"], "pushed")
        self.assertEqual(m["target"], dt(14, 57, 0).isoformat())

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_slot_entfaellt_hinter_cap(self, mrend, mpush, mclip):
        # Grenze 15:37:24 vs. Planzeit 14:57? Nein - hier: 15:25-Backan-
        # nounce: erste Grenze danach 15:37:24 liegt hinter +10 min -> ent-
        # faellt komplett ( skipped-Marker, kein Render, kein Push)
        self.env.tick(dt(15, 20))
        self.env.tick(dt(15, 30))
        m = self.env.marker("backannounce", dt(15, 25))
        self.assertEqual(m["status"], "skipped")
        self.assertFalse(mrend.called or mpush.called)


class TestVoiceTickIntro(unittest.TestCase):
    """Stunden-Intro haengt an den News der Stunde (SPEC 1.5)."""

    def setUp(self):
        # Nur intro erlauben: fixed Slots stoeren sonst im Push-Assert
        self.env = TickEnv(station=dict(STATION),
                           formats={"formats": {"drive": {
                               "breaks": ["intro"]}}})
        self.addCleanup(self.env.close)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_intro_boundary_fifi(self, mrend, mpush, mqpush, mclip):
        # News 15:00:30 am Songrand, 45 s: News-Push simulieren, dann
        # muss das Intro HINTER die News-Clips in dieselbe Queue
        self.env.write_news(status="rendered", pushed=True, mode="boundary",
                            target=dt(15, 0, 30), idx=2, total_dur=45.0)
        self.env.tick(dt(15, 0, 30) - timedelta(seconds=55))
        m = self.env.marker("intro", dt(15, 0))
        self.assertEqual(m["status"], "rendered")
        self.assertEqual(m["case"], "after_news")
        self.assertEqual(m["target"], dt(15, 1, 15).isoformat())
        # Push: Host-Zeile in die breaks-Queue, Programm-Clip dahinter
        self.env.tick(dt(15, 0, 30) - timedelta(seconds=50))
        m = self.env.marker("intro", dt(15, 0))
        self.assertEqual(m["status"], "pushed")
        mpush.assert_called_once()               # Host-Zeile
        mqpush.assert_called_once()              # Programm-Clip dahinter
        kw = mqpush.call_args.kwargs
        self.assertEqual(kw["queue_id"], "breaks")   # FIFO: dieselbe Queue

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_intro_resume_nach_song(self, mrend, mpush, mqpush, mclip):
        # Fall B mit Resume: Ziel = News-Ende + Restlaufzeit (15:38:09),
        # Render erst im Ziel-Fenster, Push nach News-Ende
        self.env.write_news(status="rendered", pushed=False,
                            mode="interrupt", target=dt(15, 0), idx=3,
                            rest_s=2244.0, resume=True, total_dur=45.0)
        self.env.tick(dt(14, 59, 30))
        m = self.env.marker("intro", dt(15, 0))
        self.assertEqual(m["status"], "planned")
        self.assertEqual(m["case"], "after_resume")
        self.assertEqual(m["target"], dt(15, 38, 9).isoformat())
        # News pusht (simuliert), Intro rendert im Ziel-Fenster
        self.env.write_news(status="pushed", pushed=True,
                            mode="interrupt", target=dt(15, 0), idx=3,
                            rest_s=2244.0, resume=True, total_dur=45.0)
        self.env.tick(dt(15, 33))
        self.assertEqual(self.env.marker("intro", dt(15, 0))["status"],
                         "rendered")
        # Vor dem Push-Fenster: nichts
        self.env.tick(dt(15, 37))
        self.assertEqual(self.env.marker("intro", dt(15, 0))["status"],
                         "rendered")
        # Push-Fenster (Ziel - 60 s)
        self.env.tick(dt(15, 37, 20))
        m = self.env.marker("intro", dt(15, 0))
        self.assertEqual(m["status"], "pushed")
        mpush.assert_called_once()

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_intro_clip_only_autopilot(self, mrend, mpush, mqpush, mclip):
        # Show mit breaks: [] (Autopilot): KEIN Host-Render, der Clip
        # ertoent trotzdem (abgesegnt 18.12.) - allein
        self.env.formats = {"formats": {"drive": {"breaks": []}}}
        self.env.write_news(status="rendered", pushed=True, mode="boundary",
                            target=dt(15, 0, 30), idx=2, total_dur=45.0)
        self.env.tick(dt(15, 0, 30) - timedelta(seconds=55))
        m = self.env.marker("intro", dt(15, 0))
        self.assertEqual(m["status"], "rendered")
        self.assertTrue(m["clip_only"])
        self.assertFalse(mrend.called)
        self.env.tick(dt(15, 0, 30) - timedelta(seconds=50))
        m = self.env.marker("intro", dt(15, 0))
        self.assertEqual(m["status"], "pushed")
        self.assertFalse(mpush.called)          # keine Host-Zeile
        mqpush.assert_called_once()              # nur der Clip
        args, _ = mqpush.call_args
        self.assertEqual(args[0], "/onair/imaging/clip.mp3")

    def test_intro_wartet_auf_news(self):
        # Ohne News-Marker kein Intro (News rendern noch: Ziel unbekannt)
        self.env.formats = {"formats": {"drive": {"breaks": ["intro"]}}}
        self.env.tick(dt(14, 59))
        self.assertIsNone(self.env.marker("intro", dt(15, 0)))


class TestDayStart(unittest.TestCase):
    """Programmanfang 02:00 (Sende-Tag-Grenze, ohne News): Clip allein."""

    def setUp(self):
        self.env = TickEnv()
        self.addCleanup(self.env.close)
        self.env.formats = {"formats": {"drive": {"breaks": []}}}

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_clip_only_02_uhr(self, mrend, mpush, mqpush, mclip):
        conf = voice.voice_conf(STATION)
        # vor 02:00 (Lead): clip_only wird gerendert
        voice._day_start_tick(dt(1, 58), STATION, self.env.formats,
                              self.env.state, self.env.onair,
                              self.env.ledger, conf,
                              lambda key, fn: fn())
        m = self.env.marker("intro", dt(2, 0))
        self.assertEqual(m["status"], "rendered")
        self.assertTrue(m["clip_only"])
        self.assertFalse(mrend.called)
        # nach 02:00: Push
        voice._day_start_tick(dt(2, 0, 10), STATION, self.env.formats,
                              self.env.state, self.env.onair,
                              self.env.ledger, conf,
                              lambda key, fn: fn())
        m = self.env.marker("intro", dt(2, 0))
        self.assertEqual(m["status"], "pushed")
        mqpush.assert_called_once()
        self.assertFalse(mpush.called)


if __name__ == "__main__":
    unittest.main()
