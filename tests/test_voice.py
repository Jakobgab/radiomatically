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
    def test_defaults_v21(self):
        conf = voice.voice_conf(None)
        self.assertEqual(conf["min_gap_s"], 600.0)
        self.assertEqual(conf["outro_gap_s"], 420.0)
        self.assertEqual(conf["pre_push_s"], 60.0)
        self.assertEqual(conf["program_intro_clip"], "")
        self.assertEqual(conf["default_breaks"],
                         {"intro", "backannounce", "outro"})
        self.assertNotIn("slots", conf)      # v2.1: keine Planminuten
        self.assertNotIn("window_s", conf)  # kein Suchfenster
        self.assertNotIn("max_late_s", conf)  # kein Cap

    def test_station_override(self):
        conf = voice.voice_conf({
            "voice": {"min_gap_s": 480, "outro_gap_s": 300,
                      "program_intro_clip": "clip.mp3"}})
        self.assertEqual(conf["min_gap_s"], 480.0)
        self.assertEqual(conf["outro_gap_s"], 300.0)
        self.assertEqual(conf["program_intro_clip"], "clip.mp3")


class TestHosts(unittest.TestCase):
    FMT = {"formats": {
        "drive": {"name": "D", "host": "hostless"},
        "pool": {"name": "P", "host": ["a", "b"]},
        "autopilot": {"name": "A", "breaks": []},
    }}

    def test_pro_format_genau_ein_host(self):
        # Show-Default (String) gewinnt; KEINE Aufgabe-Overrides mehr
        self.assertEqual(voice.resolve_host(STATION, self.FMT, "drive", ""),
                         "hostless")
        # ohne Show-Default: Stations-Default
        self.assertEqual(voice.resolve_host(STATION, self.FMT,
                                            "autopilot", ""),
                         "marlow")
        # unbekanntes Format: Stations-Default
        self.assertEqual(voice.resolve_host(STATION, self.FMT, "?", ""),
                         "marlow")

    def test_host_liste_deterministisch_pro_sendung(self):
        # Liste -> EINER aus dem Pool, deterministisch fuer Tag+Format
        # (alle Zeilen der Show sprechen denselben Host, auch ueber
        # Render/Adopt-Retrys hinweg)
        d = DAY.isoformat()
        h1 = voice.resolve_host(STATION, self.FMT, "pool", d)
        self.assertIn(h1, ["a", "b"])
        self.assertEqual(voice.resolve_host(STATION, self.FMT, "pool", d),
                         h1)
        h2 = voice.resolve_host(STATION, self.FMT, "pool",
                                "2099-09-09")
        self.assertIn(h2, ["a", "b"])
        # leere Liste -> Stations-Default
        fmt2 = {"formats": {"x": {"host": []}}}
        self.assertEqual(voice.resolve_host(STATION, fmt2, "x", ""),
                         "marlow")

    def test_news_host_ids(self):
        h1, h2 = voice.news_host_ids(STATION)
        self.assertEqual((h1, h2), ("marlow", "june"))
        # identisch erlaubt, Fallback auf Default-Host
        self.assertEqual(voice.news_host_ids({"hosts": {
            "default_host": "solo", "news_hosts": ["solo"]}}),
            ("solo", "solo"))
        self.assertEqual(voice.news_host_ids({}), ("", ""))

    def test_speaker_ref_namenskonvention(self):
        # expliziter speaker_ref in station.yaml gewinnt
        self.assertEqual(voice.speaker_ref_for(STATION, "marlow", "/state"),
                         "spk_marlow")
        tmp = tempfile.TemporaryDirectory()
        try:
            os.makedirs(os.path.join(tmp.name, "voice"))
            p = os.path.join(tmp.name, "voice", "june.wav")
            with open(p, "w", encoding="utf-8") as f:
                f.write("x")
            # leer + Datei vorhanden -> Namenskonvention <state>/voice/
            # <host>.wav (Host "june" -> june.wav)
            self.assertEqual(voice.speaker_ref_for(STATION, "june",
                                                   tmp.name), p)
            # Datei fehlt -> None = Env-Default
            self.assertIsNone(voice.speaker_ref_for(
                STATION, "unbekannt", tmp.name))
        finally:
            tmp.cleanup()
        # ohne state_dir bleibt None (Env-Default)
        self.assertIsNone(voice.speaker_ref_for(STATION, "june"))
        self.assertIsNone(voice.speaker_ref_for(STATION, "unbekannt", "/x"))

    def test_gag_entries_und_running_gags(self):
        station = {"hosts": {"definitions": {"matto": {"running_gags": [
            "plain gag",
            {"phrase": "fourteen??", "hint": "Zahl-14-Reaktion"},
        ]}}}}
        self.assertEqual(voice.running_gags(station, "matto"),
                         ["plain gag", "fourteen??"])
        ents = voice.gag_entries(station, "matto")
        self.assertEqual(ents[0], {"phrase": "plain gag", "hint": ""})
        self.assertEqual(ents[1]["phrase"], "fourteen??")
        self.assertEqual(ents[1]["hint"], "Zahl-14-Reaktion")
        self.assertEqual(voice.running_gags(station, "?"), [])


class TestGags(unittest.TestCase):
    def test_usable_und_detect(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            led = Ledger(os.path.join(tmp.name, "ledger.json"))
            gags = voice.usable_gags(led, STATION, "marlow", "afternoon",
                                     DAY.isoformat())
            self.assertEqual([g["phrase"] for g in gags],
                             ["the coffee machine on floor two"])
            # gebucht: nicht mehr frei in derselben Sendung
            led.record_gag_use("the coffee machine on floor two",
                               "afternoon", DAY.isoformat())
            gags = voice.usable_gags(led, STATION, "marlow", "afternoon",
                                     DAY.isoformat())
            self.assertEqual(gags, [])
            # anderes Fenster: wieder frei (max. 1x pro Sendung)
            gags = voice.usable_gags(led, STATION, "marlow", "evening",
                                     DAY.isoformat())
            self.assertEqual([g["phrase"] for g in gags],
                             ["the coffee machine on floor two"])
            # Substring-Erkennung bucht den Einsatz
            voice.detect_gags(led, STATION, "june",
                              "Later: the espresso counter is closed.",
                              "evening", DAY.isoformat())
            self.assertTrue(led.gag_used_in_show(
                "the espresso counter", "evening", DAY.isoformat()))
        finally:
            tmp.cleanup()

    def test_hint_im_prompt(self):
        # Gag-Eintraege mit hint: Prompt zeigt phrase + Einsatz-Anweisung
        block = persona._gags_block(
            [{"phrase": "fourteen??", "hint": "react to the number 14"}])
        self.assertIn("fourteen?? - react to the number 14", block)
        # Strings bleiben phrase-only (Abwaertskompatibilitaet)
        block2 = persona._gags_block(["old style gag"])
        self.assertIn("- old style gag", block2)
        self.assertNotIn("hint", block2)


class TestProgramClip(unittest.TestCase):
    """v3 (Jakob 18.12.2026): Intro-Clips werden per Namenskonvention
    intro_<fmt_key>.mp3 erkannt, KEIN intro_clip-Key in formats.yaml
    mehr; Stations-Fallback greift nur noch, wenn die Konventions-Datei
    fehlt."""

    def test_namenskonvention_und_fallback(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            onair = tmp.name
            img = os.path.join(onair, "imaging")
            os.makedirs(img)
            station = {"voice": {"program_intro_clip": "programm-intro.mp3"}}
            fmt = {"formats": {"album_marathon": {"name": "AM"}}}
            dur = lambda p: 5.0  # noqa: E731
            # nichts da: kein Clip
            self.assertEqual(
                voice.program_clip_for(station, fmt, "album_marathon",
                                       onair, duration_fn=dur),
                (None, 0.0))
            # Konventions-Datei -> genau diese
            with open(os.path.join(img, "intro_album_marathon.mp3"),
                      "w", encoding="utf-8") as f:
                f.write("x")
            clip, d = voice.program_clip_for(station, fmt, "album_marathon",
                                             onair, duration_fn=dur)
            self.assertEqual(clip, "/onair/imaging/intro_album_marathon.mp3")
            self.assertEqual(d, 5.0)
            # anderes Format ohne eigene Datei: noch kein Fallback da
            self.assertEqual(
                voice.program_clip_for(station, fmt, "other_show",
                                       onair, duration_fn=dur),
                (None, 0.0))
            # Fallback-Datei -> greift nur fuer Shows ohne eigene
            with open(os.path.join(img, "programm-intro.mp3"), "w",
                      encoding="utf-8") as f:
                f.write("x")
            clip, d = voice.program_clip_for(station, fmt, "other_show",
                                             onair, duration_fn=dur)
            self.assertEqual(clip, "/onair/imaging/programm-intro.mp3")
            # eigenes Intro gewinnt weiter ueber Fallback
            clip, d = voice.program_clip_for(station, fmt, "album_marathon",
                                             onair, duration_fn=dur)
            self.assertEqual(clip, "/onair/imaging/intro_album_marathon.mp3")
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
        # ohne Show: nachts NICHTS (v2.1: das alte Outro-Fallback
        # entfiel, ein Outro ohne News existiert nicht), sonst Default
        self.assertEqual(voice.allowed_break_types(None, [], 0, conf, 23),
                         set())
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


# ------------------------------------------------------ Feste Floskeln (M0.5.9)

class TestFixedPhrases(unittest.TestCase):
    """M0.5.9, On-Air-Fund 18.12.2026: Persona-Festeinrichtung (News-
    Sign-off, Zeitcheck, Running-Gag-Phrasen) darf die Wiederholungs-
    pruefung NICHT ausloesen - sonst stirbt jedes Folge-Bulletin am
    Sign-off und Host-Lines mit Gags aus einem frueheren Fenster
    werden verworfen. Story-Inhalt bleibt scharf."""

    def ctx(self, **kw):
        base = {"type": "backannounce",
                "past": ["AC/DC - Highway to Hell"],
                "upcoming": ["Tame Impala - The Less I Know The Better"],
                "next_show": ""}
        base.update(kw)
        return base

    def test_strip_fixed_phrases(self):
        t = voice.strip_fixed_phrases(
            "It's 5 o'clock, the news: Hello. More music right here "
            "on The B-Side.")
        self.assertEqual(t, "Hello.")
        t2 = voice.strip_fixed_phrases(
            "Slow news hour tonight. More music right after this.")
        self.assertEqual(t2, "Slow news hour tonight.")
        t3 = voice.strip_fixed_phrases(
            "Best song ever, if you ignore all better songs around.",
            ["if you ignore all better"])
        self.assertNotIn("ignore", t3)

    def test_all_gag_phrases_alle_hosts(self):
        ph = voice.all_gag_phrases(STATION)
        self.assertIn("the coffee machine on floor two", ph)
        self.assertIn("the espresso counter", ph)
        self.assertEqual(voice.all_gag_phrases(None), [])

    def test_gag_wiederholung_erlaubt(self):
        # Derselbe Gag in alter und neuer Zeile: mit den Phrasen im
        # Kontext kein "5-Wort-Wiederholung"-Verwurf mehr.
        gag = "if you ignore all better"
        ctx = self.ctx(gag_phrases=[gag])
        recent = ["That was Dreams by Fleetwood Mac, the best one, "
                  "if you ignore all better ones around here."]
        line = ("That was Highway to Hell from AC/DC, a classic, "
                "if you ignore all better classics out there.")
        ok, why = voice.validate_line(line, ctx, recent)
        self.assertTrue(ok, why)

    def test_ohne_gag_phrases_bleibt_scharf(self):
        # Ohne Kontext-Phrasen verhaelt sich die Pruefung wie bisher.
        gag = "if you ignore all better"
        ctx = self.ctx()
        recent = ["That was Dreams by Fleetwood Mac, the best one, "
                  "if you ignore all better ones around here."]
        line = ("That was Highway to Hell from AC/DC, a classic, "
                "if you ignore all better classics out there.")
        ok, _ = voice.validate_line(line, ctx, recent)
        self.assertFalse(ok)

    def test_story_wiederholung_mit_gag_still_scharf(self):
        # Gag weggestrippt, aber die STORY dahinter wiederholt sich
        # trotzdem -> Verwurf.
        gag = "if you ignore all better"
        ctx = self.ctx(gag_phrases=[gag])
        recent = ["That was Highway to Hell from AC/DC, a classic, "
                  "if you ignore all better classics out there."]
        line = ("That was Highway to Hell from AC/DC, a classic, "
                "the true classic, if you ignore all better ones.")
        ok, why = voice.validate_line(line, ctx, recent)
        self.assertFalse(ok)
        self.assertIn("Wiederholung", why)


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
        # News entfallen -> erste Songgrenze ab der vollen Stunde
        # (Rolling-Logik: kein Suchfenster, kein Cap mehr).
        t = voice._intro_target({"status": "failed", "target":
                                 dt(15, 0).isoformat()}, self.clock)
        self.assertEqual(t["case"], "news_failed")
        # Grenzen: 14:57:00, dann 15:37:24 -> erstere ist vorbei
        self.assertEqual(t["at"], dt(15, 37, 24))
        self.assertEqual(t["idx"], 3)
        # Variante: naechste Grenze kurz nach der Stunde
        songs2 = list(SONGS)
        songs2[3] = song("Eagles", "Take It Easy", 400.0)
        flat2 = orchestrate._flatten(fake_plan(songs=songs2))
        c2 = clock.PlayClock(flat2, 0, dt(14, 0), overlap_s=8)
        t = voice._intro_target({"status": "skipped", "target":
                                 dt(15, 0).isoformat()}, c2)
        self.assertEqual(t["case"], "news_failed")
        # Grenze: 14:57:00 + 400 - 8 = 15:03:32
        self.assertEqual(t["at"], dt(15, 3, 32))

    def test_fenstersprung_intro_gehoert_zur_neuen_show(self):
        # M0.5.10: program_change + jump_to -> Intro am Sprungziel,
        # NICHT am (weit entfernten) alten idx (sonst waere die Show
        # des SKIPPPTEN Lieds die falsche).
        m = {"status": "rendered", "target": dt(15, 0).isoformat(),
             "mode": "interrupt", "idx": 1, "rest_s": 500.0,
             "resume": False, "program_change": True, "jump_to": 4,
             "total_dur": 45.0, "outro_dur": 10.0}
        t = voice._intro_target(m, self.clock)
        self.assertEqual(t["case"], "after_news")
        self.assertEqual(t["idx"], 3)          # jump_to - 1
        self.assertEqual(t["at"], dt(15, 0, 55))
        # Ohne Sprung waere idx = 1 (Song 2): Regressionsschutz
        m2 = dict(m, program_change=False, jump_to=None, resume=True)
        t2 = voice._intro_target(m2, self.clock)
        self.assertEqual(t2["case"], "after_resume")
        self.assertEqual(t2["idx"], 1)


class TestWindowJumpContext(unittest.TestCase):
    """M0.5.10: Outro-Kontext am Fenster-Sprung zeigt die NEUE Show."""

    def setUp(self):
        # zwei Fenster: Songs 0-3 afternoon, Songs 4-5 late night
        plan = fake_plan(songs=SONGS[:4])
        plan["windows"].append({
            "key": "late_night", "format": "late",
            "format_name": "Late Night", "mood": "mellow",
            "start_hour": 15, "end_hour": 18,
            "hours": [{"hour": 15, "day_offset": 0, "blocks": [
                {"start": "15:40", "songs": SONGS[4:]}]}]})
        self.flat = orchestrate._flatten(plan)

    def test_outro_next_idx_override(self):
        # Ohne Override: Grenze 1 liegt mitten im Altfenster -> kein
        # next_show, upcoming = getilgte Altfenster-Songs.
        ctx = voice.context_for_break(self.flat, dt(15, 0), 1, "outro")
        self.assertEqual(ctx["next_show"], "")
        self.assertEqual(ctx["show"], "The Afternoon Drive")
        # Mit Override (Sprungziel 4): NEUE Show + deren Openers
        ctx2 = voice.context_for_break(self.flat, dt(15, 0), 1, "outro",
                                       next_idx=3)
        self.assertEqual(ctx2["next_show"], "Late Night")
        self.assertEqual(ctx2["show"], "Late Night")
        self.assertEqual(ctx2["upcoming"],
                         ["Steely Dan - Deacon Blues",
                          "Pink Floyd - Echoes"])
        # past bleibt der gerade endende (alte) Song
        self.assertEqual(ctx2["past"], ["AC/DC - Highway to Hell"])


class TestSongRules(unittest.TestCase):
    """M0.5.10: Pflicht-Regeln (Benni/Billy Idol) - ohne Limit, ohne
    Ledger-Buchung, dafuer im Prompt als MANDATORY und in der
    Validierung von den Floskel-Patterns geschuetzt."""

    BENNI = {
        "hosts": {
            "default_host": "benni",
            "definitions": {
                "benni": {
                    "speaker_ref": "",
                    "song_rules": [{
                        "artist": "Billy Idol",
                        "rule": "ALWAYS aggressively declare how FUCKING "
                                "much you love him and that he is simply "
                                "the fucking greatest."}],
                }},
        }}

    def test_rules_geladen(self):
        rules = voice.song_rules_for(self.BENNI, "benni")
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["artist"], "Billy Idol")
        self.assertEqual(voice.song_rules_for(self.BENNI, "marlow"), [])
        self.assertEqual(voice.song_rules_for(None, "benni"), [])

    def test_apply_nur_bei_artist_treffer(self):
        ctx = {"past": ["AC/DC - Highway to Hell"],
               "upcoming": ["Billy Idol - Rebel Yell"]}
        voice.apply_song_rules(self.BENNI, "benni", ctx)
        self.assertEqual(len(ctx["mandatory"]), 1)
        self.assertIn("FUCKING", ctx["mandatory"][0])
        # Ohne Billy Idol in past/upcoming: keine Pflicht
        ctx2 = {"past": ["AC/DC - Highway to Hell"],
                "upcoming": ["Toto - Rosanna"]}
        voice.apply_song_rules(self.BENNI, "benni", ctx2)
        self.assertNotIn("mandatory", ctx2)

    def test_mandatory_im_prompt(self):
        ctx = {"type": "backannounce", "time": "4:05 in the afternoon",
               "show": "The Afternoon Drive", "daypart": "afternoon",
               "vibe": "rock", "past": ["Billy Idol - Rebel Yell"],
               "upcoming": ["Def Leppard - Photograph"],
               "next_show": "", "program_start": False,
               "news_block": {}, "host": "benni", "gags": [],
               "gag_phrases": [], "ledger_digest": "",
               "mandatory": ["Declare your love for Billy Idol."]}
        prompt = persona.break_user_prompt(ctx)
        self.assertIn("MANDATORY", prompt)
        self.assertIn("Declare your love for Billy Idol.", prompt)
        # Ohne mandatory kein Block
        ctx2 = dict(ctx, mandatory=[])
        self.assertNotIn("MANDATORY", persona.break_user_prompt(ctx2))

    def test_liebesbekundung_strip(self):
        # Die Pflicht-Floskeln duerfen die 5-Gramm-Pruefung nicht
        # toeten (unbegrenzter Einsatz, siehe FIXED_PHRASE_PATTERNS).
        t = voice.strip_fixed_phrases(
            "That was Rebel Yell. I cannot tell you how fucking much I "
            "love this man, he is the fucking greatest, period. Rock on.")
        self.assertNotIn("fucking", t)
        self.assertIn("Rock on.", t)

    def test_resolve_host_benni_pro_format(self):
        fmts = {"formats": {"drive": {"host": "benni"},
                            "other": {}}}
        self.assertEqual(voice.resolve_host(self.BENNI, fmts, "drive",
                                            "2027-01-15"), "benni")
        self.assertEqual(voice.resolve_host(self.BENNI, fmts, "other",
                                           "2027-01-15"), "benni")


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

# 24 Songs a 180 s: Grenzen bei 172-Socond-Abstand, 14:02:52, 14:05:44,
# ... News-Stunde 15: Grenze 15:00:12 liegt in der Grace-Minute (Fall A).
def songs_roll(n=24, dur=180.0):
    return [{"artist": f"Artist {i:02d}", "title": f"Song {i:02d}",
             "duration_s": dur} for i in range(n)]


class TestVoiceTickRolling(unittest.TestCase):
    """v2.1 Rolling-Kette: min. 10 min ab echter Ausspielzeit, erste
    Luecke, 7-Min-Abstand zum Outro+News-Block, Adoption, Push-Fenster."""

    def setUp(self):
        self.env = TickEnv(plan=fake_plan(songs=songs_roll()))
        self.addCleanup(self.env.close)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_kette_plan_adopt_render_push(self, mrend, mpush, mqpush,
                                          mclip):
        # 1) Erste Zeile: keine Sprech-Einheit im Tag -> t_min = now;
        #    erste Grenze 14:02:52 (idx 0). Lead 6 min reicht -> sofort
        #    rendering (inline dispatch) -> rendered.
        self.env.tick(dt(14, 1))
        m = self.env.marker("backannounce", dt(14, 2, 52))
        self.assertEqual(m["status"], "rendered")
        self.assertEqual(m["target"], dt(14, 2, 52).isoformat())
        self.assertEqual(m["idx"], 0)
        self.assertEqual(m["host"], "marlow")
        self.assertEqual(m["fmt"], "drive")   # M0.5.11: Show am Rand
        self.assertFalse(mpush.called)
        # 2) Push-Fenster ab Ziel - 60 s
        self.env.tick(dt(14, 2))
        m = self.env.marker("backannounce", dt(14, 2, 52))
        self.assertEqual(m["status"], "pushed")
        mpush.assert_called_once()
        mqpush.assert_called_once()           # M0.5.11: Clip dahinter
        args, kw = mqpush.call_args
        self.assertEqual(args[0], "/onair/imaging/clip.mp3")
        self.assertEqual(kw["queue_id"], "breaks")   # FIFO: dieselbe Queue
        ins = clock.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual(len(ins), 2)
        self.assertEqual(ins[0]["key"], "2027-01-15T14:02_backannounce")
        self.assertEqual(ins[0]["after_idx"], 0)
        self.assertEqual(ins[0]["duration_s"], 12.0)
        self.assertEqual(ins[1]["key"], "2027-01-15T14:02_intro_clip")
        self.assertEqual(ins[1]["after_idx"], 0)
        self.assertEqual(ins[1]["duration_s"], 6.0)
        # 3) Kette: echte Ausspielzeit 14:03:00-14:03:12 (M0.5.9: Clip
        #    am TROCKENEN Songrand, volle 12 s) + 10 min = 14:13:12;
        #    Insertionen verschieben spaetere Grenzen um ihre volle
        #    Dauer (M0.5.11: 12 s Zeile + 6 s Programm-Clip = 18 s)
        #    -> erste Luecke danach 14:14:46 (idx 4). Der Push-Tick baut
        #    die Uhr NEU (sonst plaene die Kette an derselben Grenze
        #    sofort eine zweite Zeile) und plant sie direkt mit.
        m = self.env.marker("backannounce", dt(14, 14, 40))
        self.assertEqual(m["status"], "planned")
        self.assertEqual(m["target"], dt(14, 14, 46).isoformat())
        self.assertEqual(m["idx"], 4)
        self.assertEqual(mrend.call_count, 1)
        self.env.tick(dt(14, 3, 30))
        m = self.env.marker("backannounce", dt(14, 14, 40))
        self.assertEqual(m["status"], "planned")
        # 4) Adoption: aktiver planned-Marker wird gerendert, sobald
        #    der Lead erreicht ist (kein zweiter Planner-Lauf noetig).
        self.env.tick(dt(14, 9))
        m = self.env.marker("backannounce", dt(14, 14, 40))
        self.assertEqual(m["status"], "rendered")
        self.assertEqual(mrend.call_count, 2)
        # 5) Push der zweiten Zeile (Fenster ab 14:14:46 - 60 s)
        self.env.tick(dt(14, 13, 50))
        m = self.env.marker("backannounce", dt(14, 14, 40))
        self.assertEqual(m["status"], "pushed")
        self.assertEqual(mpush.call_count, 2)
        self.assertEqual(mqpush.call_count, 2)
        ins = clock.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual([i["key"] for i in ins],
                         ["2027-01-15T14:02_backannounce",
                          "2027-01-15T14:02_intro_clip",
                          "2027-01-15T14:14_backannounce",
                          "2027-01-15T14:14_intro_clip"])
        # 6) Idempotenz: kein dritter Render/Push; die Kette plant die
        #    naechste Zeile erst nach 10 min ab 14:15:04 vor (ZWEI
        #    Clip-Insertionen +12 s gegenueber M0.5.10).
        self.env.tick(dt(14, 13, 55))
        self.assertEqual(mrend.call_count, 2)
        self.assertEqual(mpush.call_count, 2)
        self.assertEqual(mqpush.call_count, 2)
        m3 = self.env.marker("backannounce", dt(14, 26, 28))
        self.assertEqual(m3["status"], "planned")
        self.assertEqual(m3["target"], dt(14, 26, 40).isoformat())

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_suppression_vor_outro_block(self, mrend, mpush, mclip):
        # 7-Minuten-Regel: erste Luecke ab 14:52 ist 14:54:28, nur
        # 5:44 vor dem Outro+News-Block (15:00:12) -> entfaellt komplett
        # (kein Marker, kein Render).
        self.env.tick(dt(14, 52))
        d = os.path.join(self.env.state, "voice", DAY.isoformat())
        self.assertFalse(os.path.isdir(d) and any(
            n.endswith("_backannounce.json") for n in os.listdir(d)))
        self.assertFalse(mrend.called or mpush.called)
        # Kontrast: ab 14:50 ist die erste Luecke 14:51:36, 8:36 vor
        # dem Block -> Zeile laeuft (Lead reicht -> gleich gerendert)
        self.env.tick(dt(14, 50))
        m = self.env.marker("backannounce", dt(14, 51, 36))
        self.assertEqual(m["status"], "rendered")

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_push_fenster_verpasst(self, mrend, mpush, mclip):
        # Gerenderte Zeile, deren Ziel weit zurueckliegt: verfallen.
        voice.write_marker(self.env.state, "backannounce", dt(14, 20), {
            "status": "rendered", "type": "backannounce",
            "slot": dt(14, 20).isoformat(), "target": dt(14, 20).isoformat(),
            "idx": 2, "pushed": False})
        self.env.tick(dt(14, 25))
        m = self.env.marker("backannounce", dt(14, 20))
        self.assertEqual(m["status"], "skipped")
        self.assertEqual(m["reason"], "Ziel-Fenster verpasst")
        self.assertFalse(mpush.called)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_planned_stale_render_nachgeholt(self, mrend, mpush, mclip):
        # Geplante Zeile, deren Ziel + Lead + 2 min vorbei ist (z. B.
        # Director-Ausfall): Marker verfaellt, die Kette rechnet neu.
        voice.write_marker(self.env.state, "backannounce", dt(14, 20), {
            "status": "planned", "type": "backannounce",
            "slot": dt(14, 20).isoformat(), "target": dt(14, 20).isoformat(),
            "idx": 2, "pushed": False})
        self.env.tick(dt(14, 29))
        m = self.env.marker("backannounce", dt(14, 20))
        self.assertEqual(m["status"], "skipped")
        self.assertIn("zeitgerecht", m["reason"])

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_haengendes_rendering_wird_planned(self, mrend, mpush, mclip):
        # "rendering" aelter als 15 min (Absturz im Render): zurueck
        # auf planned, der naechste Tick rendert erneut.
        voice.write_marker(self.env.state, "backannounce", dt(14, 20), {
            "status": "rendering", "type": "backannounce",
            "slot": dt(14, 20).isoformat(), "target": dt(14, 20).isoformat(),
            "idx": 2, "pushed": False,
            "dispatched_at": dt(14, 0).isoformat()})
        self.env.tick(dt(14, 16))          # 16 min > 15 min Stale-Grenze
        m = self.env.marker("backannounce", dt(14, 20))
        self.assertEqual(m["status"], "planned")
        self.assertEqual(mrend.call_count, 0)
        self.env.tick(dt(14, 17))
        m = self.env.marker("backannounce", dt(14, 20))
        self.assertEqual(m["status"], "rendered")
        self.assertEqual(mrend.call_count, 1)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_show_ohne_backannounce(self, mrend, mpush, mclip):
        # Show-Politik am Zielrand schliesst die Zeile aus.
        self.env.formats = {"formats": {"drive": {"name": "The Afternoon",
                                                  "breaks": ["intro"]}}}
        self.env.tick(dt(14, 1))
        d = os.path.join(self.env.state, "voice", DAY.isoformat())
        self.assertFalse(os.path.isdir(d) and any(
            n.endswith("_backannounce.json") for n in os.listdir(d)))
        self.assertFalse(mrend.called)


class TestBackannounceProgramClip(unittest.TestCase):
    """M0.5.11 (Jakob 19.12.2026): der statische Programm-Intro-Clip
    ertoent nach JEDER Backannounce-Zeile (FIFO: Zeile -> Clip -> Song).
    Gate: voice.program_clip_after_backannounce; Best effort: faellt der
    Clip-Push aus, bleibt er weg (KEIN Retry, die Zeile doppelt nicht)."""

    def setUp(self):
        self.env = TickEnv(plan=fake_plan(songs=songs_roll()))
        self.addCleanup(self.env.close)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_reihenfolge_zeile_clip(self, mrend, mpush, mqpush, mclip):
        # FIFO in derselben breaks-Queue: erst die Host-Zeile, DANN der
        # Clip (Reihenfolge der Aufrufe), Uhr-Insertion gebucht.
        order = []
        mpush.side_effect = lambda m: order.append("host")
        mqpush.side_effect = lambda *a, **k: order.append("clip")
        self.env.tick(dt(14, 1))
        self.env.tick(dt(14, 2))
        m = self.env.marker("backannounce", dt(14, 2, 52))
        self.assertEqual(m["status"], "pushed")
        self.assertEqual(order, ["host", "clip"])
        ins = clock.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual([i["key"] for i in ins],
                         ["2027-01-15T14:02_backannounce",
                          "2027-01-15T14:02_intro_clip"])
        self.assertEqual(ins[1]["after_idx"], 0)
        self.assertEqual(ins[1]["duration_s"], 6.0)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_gate_aus(self, mrend, mpush, mqpush, mclip):
        # voice.program_clip_after_backannounce: false -> Zeile ohne Clip
        env = TickEnv(plan=fake_plan(songs=songs_roll()),
                      station=dict(STATION, **{"voice": {
                          "program_clip_after_backannounce": False}}))
        self.addCleanup(env.close)
        env.tick(dt(14, 1))
        env.tick(dt(14, 2))
        m = env.marker("backannounce", dt(14, 2, 52))
        self.assertEqual(m["status"], "pushed")
        self.assertFalse(mqpush.called)
        ins = clock.load_insertions(env.state, DAY.isoformat())
        self.assertEqual([i["key"] for i in ins],
                         ["2027-01-15T14:02_backannounce"])

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip")
    @mock.patch("src.voice.push_break")
    def test_marker_ohne_fmt_ohne_clip(self, mpush, mqpush, mclip):
        # Alter Marker (vor M0.5.11 geplant) ohne fmt: Zeile pusht,
        # der Clip bleibt weg (kein Aufruf von program_clip_for).
        # Direkter Unit-Test auf _push_marker (ohne Tick: der Planner
        # wuerde in derselben Minute eine neue Zeile ueber den Marker
        # schreiben).
        m = {"status": "rendered", "type": "backannounce",
             "slot": dt(14, 20).isoformat(),
             "target": dt(14, 20).isoformat(),
             "idx": 2, "duration_s": 12.0, "pushed": False}
        ok = voice._push_marker("backannounce", dt(14, 20), m,
                                self.env.state, DAY.isoformat(),
                                self.env.onair, self.env.station,
                                self.env.formats)
        self.assertTrue(ok)
        self.assertEqual(m["status"], "pushed")
        mpush.assert_called_once()
        self.assertFalse(mqpush.called)
        self.assertFalse(mclip.called)
        ins = clock.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual([i["key"] for i in ins],
                         ["2027-01-15T14:20_backannounce"])

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.queue.push_clip", side_effect=OSError("telnet weg"))
    @mock.patch("src.voice.push_break")
    def test_clip_push_fehlschlag_best_effort(self, mpush, mqpush, mclip):
        # Faellt der Clip-Push aus, bleibt der Clip weg: KEIN Retry
        # (wuerde die schon gepushte Zeile doppeln), _push_marker
        # meldet trotzdem Erfolg, nur die Zeilen-Insertion in der Uhr.
        m = {"status": "rendered", "type": "backannounce",
             "slot": dt(14, 20).isoformat(),
             "target": dt(14, 20).isoformat(),
             "idx": 2, "fmt": "drive", "duration_s": 12.0,
             "pushed": False}
        ok = voice._push_marker("backannounce", dt(14, 20), m,
                                self.env.state, DAY.isoformat(),
                                self.env.onair, self.env.station,
                                self.env.formats)
        self.assertTrue(ok)
        self.assertEqual(m["status"], "pushed")
        self.assertEqual(mqpush.call_count, 1)
        ins = clock.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual([i["key"] for i in ins],
                         ["2027-01-15T14:20_backannounce"])


class TestVoiceTickOutro(unittest.TestCase):
    """Outro haengt unteilbar vor den News (v2.1): der Planner läuft,
    sobald der News-Marker gerendert ist; gepusht wird vom News-Push."""

    def setUp(self):
        self.env = TickEnv(plan=fake_plan(songs=songs_roll()))
        self.addCleanup(self.env.close)

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_outro_am_songrand_geplant(self, mrend, mpush, mclip):
        # News 15:00 Fall A (Grenze 15:00:12 in der Grace-Minute):
        # Outro-Ziel = Block-Start, Host = endende Show, KI weiss, dass
        # der Song endet (kein resume).
        self.env.write_news(status="rendered", slot=dt(15, 0),
                            target=dt(15, 0, 12), mode="boundary",
                            idx=20, total_dur=45.0)
        self.env.tick(dt(14, 59))
        m = self.env.marker("outro", dt(15, 0))
        self.assertEqual(m["status"], "rendered")
        self.assertEqual(m["target"], dt(15, 0, 12).isoformat())
        self.assertEqual(m["idx"], 20)
        self.assertEqual(m["host"], "marlow")

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_outro_interrupt_resume_kontext(self, mrend, mpush, mclip):
        # Fall B mit Resume: die KI weiss, dass der unterbrochene Song
        # nach den News weiterläuft (song_continues).
        self.env.write_news(status="rendered", slot=dt(15, 0),
                            target=dt(15, 0), mode="interrupt", idx=20,
                            rest_s=90.0, resume=True, total_dur=45.0)
        self.env.tick(dt(14, 59))
        m = self.env.marker("outro", dt(15, 0))
        self.assertEqual(m["status"], "rendered")
        ctx_host = m["host"]
        self.assertEqual(ctx_host, "marlow")
        args, _ = mrend.call_args
        ctx = args[3]
        self.assertEqual(ctx["news_block"]["mode"], "interrupt")
        self.assertTrue(ctx["news_block"]["resume"])
        self.assertTrue(ctx["news_block"]["song_continues"])
        self.assertEqual(ctx["news_block"]["interrupted_song"],
                         "Artist 20 - Song 20")

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_outro_show_politik_schliesst_aus(self, mrend, mpush, mclip):
        self.env.formats = {"formats": {"drive": {"name": "The Afternoon",
                                                  "breaks": ["intro"]}}}
        self.env.write_news(status="rendered", slot=dt(15, 0),
                            target=dt(15, 0, 12), mode="boundary",
                            idx=20, total_dur=45.0)
        self.env.tick(dt(14, 59))
        m = self.env.marker("outro", dt(15, 0))
        self.assertEqual(m["status"], "skipped")
        self.assertIn("Show-Politik", m["reason"])

    @mock.patch("src.voice.program_clip_for",
                return_value=("/onair/imaging/clip.mp3", 6.0))
    @mock.patch("src.voice.push_break")
    @mock.patch("src.voice.render_break", side_effect=fake_render)
    def test_outro_nur_mit_entschiedenen_news(self, mrend, mpush, mclip):
        # News-Marker noch im Render: kein Outro-Ziel, nichts geplant.
        self.env.write_news(status="rendering", slot=dt(15, 0),
                            target=dt(15, 0), mode="boundary", idx=20)
        self.env.tick(dt(14, 59))
        self.assertIsNone(self.env.marker("outro", dt(15, 0)))
        self.assertFalse(mrend.called)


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