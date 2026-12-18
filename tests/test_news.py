"""Tests fuer src/news.py (Slot-Logik v2, M0.5.4, SPEC 1.5).

News IMMER x:00:00-x:00:59: Fall A (Songgrenze in der Minute, breaks-
Queue) vs. Fall B (Punkt-Interrupt, news-Queue, Resume/Skip nach der
30-Sekunden-Regel). Bulletin als GETRENNTE Block-Clips, Host-Stimmen
wechseln logisch (IMMER Host 1 zuerst, jede Stunde neu). Netzwerk
(RSS/Gemma/S2/ffmpeg/Telnet) bleibt draussen: Feeds via Fetcher-
Injektion, LLM/TTS per Monkeypatch, Queues per Mock.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

import config  # noqa: E402
from src import news, persona, queue, schedule, voice  # noqa: E402
from src.ledger import Ledger  # noqa: E402

TZ = ZoneInfo("Europe/Vienna")
DAY = date(2027, 1, 15)
S = config.S


def dt(h, m, s=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, s, tzinfo=TZ)


def song(artist, title, dur):
    return {"artist": artist, "title": title, "duration_s": dur}


# Grenzen (Plan - 8 s Overlap): 14:03:00, 14:25:00, 14:57:00, 15:37:24
SONGS = [song("Fleetwood Mac", "Dreams", 188.0),
         song("AC/DC", "Highway to Hell", 1328.0),
         song("Tame Impala", "The Less I Know The Better", 1928.0),
         song("Eagles", "Take It Easy", 2432.0)]


def fake_plan(songs=None):
    return {
        "date": DAY.isoformat(),
        "windows": [{
            "key": "afternoon", "format": "drive",
            "format_name": "The Afternoon Drive", "mood": "rock",
            "start_hour": 14, "end_hour": 18,
            "hours": [{"hour": 14, "day_offset": 0, "blocks": [
                {"start": "14:00", "songs": songs or SONGS}]}],
        }],
    }


def plan_mit_grenz_minute(songs=None):
    """Variante mit Songgrenze bei 15:00:30 (Fall A)."""
    songs = list(songs or SONGS)
    songs[2] = song("Tame Impala", "The Less I Know The Better",
                    1928.0 + 28)   # endet 15:00:30 statt 14:57:00
    # Song 2 startet 14:25:00, laeuft 1956-8=1948 s -> Ende 15:00:28?
    # Korrekt: 14:25:00 + 1956 - 8 = 15:00:28... siehe Erwartung im Test
    return fake_plan(songs)


STATION = {
    "station_name": "The B-Side",
    "audio": {"crossfade_s": 8},
    "news": {},
    "hosts": {
        "default_host": "marlow",
        "news_hosts": ["marlow", "june"],
        "definitions": {"marlow": {"speaker_ref": "spk1"},
                        "june": {"speaker_ref": "spk2"}},
    },
}


class NewsEnv:
    """State-Dir mit Plan + Wahrheit + Ledger fuer Slot-Tests."""

    def __init__(self, plan=None):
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
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"position": 0,
                       "pos_at": dt(14, 0).isoformat()}, f)
        self.ledger = Ledger(os.path.join(self.state, "ledger.json"))

    def marker(self, slot):
        return voice.read_marker(self.state, "news", slot)

    def write_marker(self, slot, marker):
        voice.write_marker(self.state, "news", slot, marker)

    def close(self):
        self.tmp.cleanup()


# ---------------------------------------------------------------- Config

class TestNewsConf(unittest.TestCase):
    def test_defaults(self):
        conf = news.news_conf(None)
        self.assertEqual(conf["lead"], 600)
        self.assertIn(6, conf["hours"])
        self.assertNotIn(5, conf["hours"])
        self.assertIn(23, conf["hours"])
        self.assertNotIn(0, conf["hours"])
        self.assertEqual(conf["min_rest_resume_s"], 30.0)
        self.assertEqual(conf["pre_push_s"], 60.0)
        self.assertEqual(conf["intro_clip"], "")

    def test_override(self):
        conf = news.news_conf({
            "hour_anchors": {"news_render_lead_min": 5},
            "news": {"first_hour": 7, "last_hour": 21,
                     "intro_clip": "chime.mp3",
                     "min_rest_resume_s": 45, "pre_push_s": 90}})
        self.assertEqual(conf["lead"], 300)
        self.assertEqual(conf["hours"], set(range(7, 22)))
        self.assertEqual(conf["intro_clip"], "chime.mp3")
        self.assertEqual(conf["min_rest_resume_s"], 45.0)
        self.assertEqual(conf["pre_push_s"], 90.0)


# ----------------------------------------------------------------- Feeds

class TestFeeds(unittest.TestCase):
    def test_block_for_url(self):
        self.assertEqual(news.block_for_url(
            "https://rss.orf.at/news.xml"), "AUSTRIA")
        self.assertEqual(news.block_for_url(
            "https://www.tagesschau.de/ausland/europa/index~rss2.xml"),
            "EUROPE")
        self.assertEqual(news.block_for_url(
            "https://www.tagesschau.de/ausland/index~rss2.xml"), "WORLD")

    def test_feed_titles_rss_atom(self):
        rss = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
               b'<item><title>Zeile eins &amp;amp; zwei</title>'
               b'</item></channel></rss>')
        # Doppel-Escapes (M0.5.2c4): html.unescape nach dem XML-Parse
        self.assertEqual(news._feed_titles(rss),
                         ["Zeile eins & zwei"])
        atom = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/'
                b'2005/Atom"><entry><title>Atom-Titel</title></entry>'
                b'</feed>')
        self.assertEqual(news._feed_titles(atom), ["Atom-Titel"])

    def test_fetch_headlines_dedupe_und_toleranz(self):
        rss = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
               b'<item><title>A</title></item>'
               b'<item><title>a</title></item>'
               b'<item><title>B</title></item>'
               b'</channel></rss>')
        with mock.patch("src.news.urlopen") as mu:
            ctx = mock.mock_open(read_data=rss)
            mu.return_value.__enter__.return_value.read = lambda: rss
            out = news.fetch_headlines(
                ["https://rss.orf.at/news.xml",
                 "https://tot.example/feed.xml"], 5)
        # toter Feed wird uebersprungen, Cross-Feed-Dedupe (casefold)
        self.assertEqual(out, [("AUSTRIA", "rss.orf.at", ["A", "B"])])

    def test_format_items_blockordnung(self):
        items = [("WORLD", "t.example", ["W1"]),
                 ("AUSTRIA", "rss.orf.at", ["A1", "A2"]),
                 ("EUROPE", "e.example", ["E1"])]
        txt = news._format_items(items)
        pos_a = txt.index("AUSTRIA")
        pos_e = txt.index("EUROPE")
        pos_w = txt.index("WORLD")
        self.assertLess(pos_a, pos_e)
        self.assertLess(pos_e, pos_w)


# ---------------------------------------------------------------- Blocks

class TestBlocks(unittest.TestCase):
    def test_split_blocks(self):
        raw = ("Zeit fuer News.\n%%%\nEuropa meldet.\n\n%%%\n  "
               "Welt-Block.\n\n(nochein Satz.)")
        self.assertEqual(news.split_blocks(raw),
                         ["Zeit fuer News.", "Europa meldet.",
                          "Welt-Block.\n\n(nochein Satz.)"])
        self.assertEqual(news.split_blocks(""), [])
        self.assertEqual(news.split_blocks("  \n%%%\n "),
                         [])

    def test_validate_block(self):
        ok, why = news.validate_block(
            "It is three o clock and here is the first headline today.",
            [])
        self.assertTrue(ok, why)
        self.assertFalse(news.validate_block("kurz", [])[0])
        self.assertFalse(news.validate_block("x" * 600, [])[0])
        # Markdown/URL/Projektname/Trenner
        self.assertFalse(news.validate_block(
            "**fett** " + "Wort " * 20 + "am Ende.", [])[0])
        self.assertFalse(news.validate_block(
            "Siehe https://x.at fuer mehr " + "Details " * 10 + "heute.",
            [])[0])
        self.assertFalse(news.validate_block(
            "Radiomatically plays the news now " + "fuer " * 10 + "dich.",
            [])[0])
        # Satzende fehlt (Truncation)
        self.assertFalse(news.validate_block(
            "Und so weiter geht die Meldung von heute " * 2 + "und",
            [])[0])
        # Wiederholung
        recent = ["It is three o clock and here is the first headline "
                  "today again."]
        self.assertFalse(news.validate_block(
            "It is three o clock and here is the first headline today.",
            recent)[0])

    def test_validate_news_gesamt(self):
        b = ["Erster Block mit Zeit und Meldung fuer heute." * 2,
             "Zweiter Block mit einer europaeischen Meldung heute." * 2,
             "Dritter Block mit der Welt und allem was heute kam." * 2]
        ok, why = news.validate_news(b, [])
        self.assertTrue(ok, why)
        self.assertFalse(news.validate_news([], [])[0])
        # zu kurz gesamt
        self.assertFalse(news.validate_news(["Nur ein winziger."], [])[0])
        # Block-Validierung schlaegt durch
        bad = list(b)
        bad[1] = bad[1] + " und jetzt kommt noch sehr viel mehr Text " * 30
        self.assertFalse(news.validate_news(bad, [])[0])

    def test_assign_hosts_alternierung(self):
        h = news.assign_hosts(["a", "b", "c", "d"], ("H1", "H2"))
        self.assertEqual(h, ["H1", "H2", "H1", "H2"])
        # IMMER Host 1 zuerst, egal wie viele Bloecke (Jakob 18.12.)
        self.assertEqual(news.assign_hosts(["a"], ("H1", "H2")), ["H1"])
        self.assertEqual(news.assign_hosts(["a", "b"], ("H1", "H1")),
                         ["H1", "H1"])   # identisches Paum erlaubt


class TestFixedPhrases(unittest.TestCase):
    """M0.5.9, On-Air-Fund 18.12.2026: Der System-Prompt zwingt den
    letzten Bulletin-Block auf die feste Sign-off-Zeile und den ersten
    auf den Zeitcheck-Opener - nach der ersten erfolgreichen News des
    Tages kollidierte JEDES Folge-Bulletin damit mit der alten News
    im Validierungs-Set und wurde verworfen (18/19/20 Uhr hinterein-
    ander, je am letzten Block). Die Floskeln werden vor dem N-Gramm-
    Vergleich entfernt; Story-Inhalt bleibt scharf."""

    def test_signoff_kollidiert_nicht_mehr(self):
        old_world = ("A landslide in Peru has left several people dead "
                     "today. More music right here on The B-Side.")
        new_world = ("Netanyahu faces a coalition crisis after the "
                     "weekly cabinet meeting. More music right here "
                     "on The B-Side.")
        ok, why = news.validate_block(new_world, [old_world])
        self.assertTrue(ok, why)

    def test_signoff_ohne_sendernamen_varianten(self):
        old_last = "Slow news day. More music right after this."
        new_last = ("Kurz gemeldet: Der Winter kommt. More music "
                    "right after this.")
        ok, why = news.validate_block(new_last, [old_last])
        self.assertTrue(ok, why)

    def test_zeitcheck_opener_kollidiert_nicht(self):
        old_first = ("It's 5 o'clock, the news: Police are searching "
                     "for suspects following a robbery at a betting "
                     "office in Graz.")
        new_first = ("It's 8 o'clock, the news: Graz has approved its "
                     "budget for 2027 and the authorities say taxes "
                     "stay flat.")
        ok, why = news.validate_block(new_first, [old_first])
        self.assertTrue(ok, why)

    def test_story_wiederholung_bleibt_scharf(self):
        # Dieselbe Story in anderem Gewand: story-eigene 5-Gramme
        # ("off the coast of Lampedusa") muessen weiter killen.
        old = ("At least 15 people have died in a boat accident off "
               "the coast of Lampedusa. More music right here on "
               "The B-Side.")
        retell = ("Meanwhile at least 15 people have died in a boat "
                  "accident off the coast of Lampedusa near Sicily "
                  "this morning. More music right here on The B-Side.")
        ok, why = news.validate_block(retell, [old])
        self.assertFalse(ok)
        self.assertIn("Wiederholung", why)


# ----------------------------------------------------------------- Slots

class TestDueHours(unittest.TestCase):
    def setUp(self):
        self.env = NewsEnv()
        self.addCleanup(self.env.close)
        self.conf = news.news_conf(STATION)

    def test_lead_fenster_und_marker(self):
        # 13:50 (Lead 10 min + 120 s Vorlauf): 14-Uhr-News faellig
        due = news.due_news_hours(dt(13, 50), self.conf, self.env.state)
        self.assertEqual([d.hour for d in due], [14])
        # 13:47: noch nicht (Lead-Fenster oeffnet 13:48)
        due = news.due_news_hours(dt(13, 47), self.conf, self.env.state)
        self.assertEqual(due, [])
        # gerendert -> nicht mehr faellig
        self.env.write_marker(dt(14, 0), {"status": "rendered",
                                          "pushed": False})
        due = news.due_news_hours(dt(13, 50), self.conf, self.env.state)
        self.assertEqual(due, [])
        # rendering frisch -> nicht neu losschicken
        self.env.write_marker(dt(14, 0), {
            "status": "rendering", "pushed": False,
            "dispatched_at": dt(13, 50).isoformat()})
        due = news.due_news_hours(dt(13, 50, 10), self.conf,
                                  self.env.state)
        self.assertEqual(due, [])
        # rendering stale, ABER hinter dem Slot-Fenster (+60 s):
        # kein Retry mehr - die Stunde hat keine News (SPEC 0),
        # Musik laeuft weiter
        due = news.due_news_hours(dt(14, 5), self.conf, self.env.state)
        self.assertEqual(due, [])
        # keine News-Stunde (nachts): nie faellig
        due = news.due_news_hours(dt(1, 50), self.conf, self.env.state)
        self.assertEqual(due, [])


class TestPushDue(unittest.TestCase):
    def setUp(self):
        self.conf = news.news_conf(STATION)

    def test_boundary_fenster(self):
        m = {"mode": "boundary", "target": dt(15, 0, 30).isoformat()}
        self.assertFalse(news._news_push_due(
            m, dt(15, 0, 30) - timedelta(seconds=61), self.conf)[0])
        self.assertTrue(news._news_push_due(
            m, dt(15, 0, 30) - timedelta(seconds=60), self.conf)[0])
        # nach dem Rand: kein Push mehr (wuerde am FALSCHEN Rand landen)
        due, late = news._news_push_due(
            m, dt(15, 0, 46), self.conf)
        self.assertFalse(due)
        self.assertTrue(late)

    def test_interrupt_fenster(self):
        m = {"mode": "interrupt", "target": dt(15, 0).isoformat()}
        self.assertFalse(news._news_push_due(
            m, dt(14, 59, 59), self.conf)[0])
        self.assertTrue(news._news_push_due(
            m, dt(15, 0), self.conf)[0])
        self.assertTrue(news._news_push_due(
            m, dt(15, 0, 59), self.conf)[0])
        due, late = news._news_push_due(m, dt(15, 1, 0), self.conf)
        self.assertFalse(due)
        self.assertTrue(late)


class TestNewsSlot(unittest.TestCase):
    def setUp(self):
        self.env = NewsEnv()
        self.addCleanup(self.env.close)

    def slot(self, hour=15):
        return news._news_slot_for(self.env.state, STATION, dt(hour, 0),
                                   self.env.onair, 0.0, 45.0)

    def test_fall_b_interrupt_mit_resume(self):
        # Grenze 15:37:24 weit weg -> Interrupt um 15:00, Rest > 30 s
        ns = self.slot()
        self.assertEqual(ns["mode"], "interrupt")
        self.assertEqual(ns["at"], dt(15, 0))
        self.assertEqual(ns["idx"], 3)
        # 15:00 - Start(3)=14:57:00 -> 180 s in den Song; Rest 2432-8-180
        self.assertAlmostEqual(ns["rest_s"], 2244.0, places=6)
        self.assertTrue(ns["resume"])
        self.assertFalse(ns["program_change"])

    def test_fall_b_rest_immer_gross(self):
        # Invariante: Ein Rest <= 30 s hiesse, der Song endet in der
        # x:00-Minute - dann gewinnt Fall A (Grenze). Bei Interrupt ist
        # der Rest also IMMER > Grace; die 30-Sekunden-Regel greift nur
        # als Sicherheitsnetz, wenn die echte Grenze von der Uhr abweicht.
        ns = self.slot()
        self.assertGreater(ns["rest_s"], 60.0)

    def test_fall_b_programmwechsel_kein_resume(self):
        # Fenster startet um 15:00 (start_hour): Kette noch im Altfenster,
        # naechster Song = erster des Zielfensters -> Klammer-Fall:
        # program_change ohne Schnitt (jump_songs = 0)
        plan = fake_plan()
        win2 = dict(plan["windows"][0])
        win2["key"] = "evening"
        win2["format"] = "evening"
        plan["windows"].append({
            "key": "evening", "format": "evening",
            "format_name": "The Evening Drive", "mood": "rock",
            "start_hour": 15, "end_hour": 18,
            "hours": [{"hour": 15, "day_offset": 0, "blocks": [
                {"start": "15:40", "songs": [song("Queen", "Bohemian "
                                                  "Rhapsody", 300.0)]}]}]})
        self.env.plan = plan
        with open(schedule.plan_path(self.env.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(self.env.plan, f)
        ns = self.slot()
        self.assertFalse(ns["resume"])
        self.assertTrue(ns["program_change"])
        self.assertEqual(ns["jump_to"], 4)      # Queen = erster Song
        self.assertEqual(ns["jump_songs"], 0)   # nichts zu schneiden
        self.assertEqual(ns["early_s"], 0.0)

    def test_fall_a_grenze_in_grace_minute(self):
        # Songgrenze in der x:00-Minute: Boundary, kein Interrupt
        songs = list(SONGS)
        # Song 2 endet 14:25:00 + 2136 s = 15:00:36 (Grace-Minute)
        songs[2] = song("Tame Impala", "The Less I Know The Better",
                        2144.0)
        self.env.plan = fake_plan(songs)
        with open(schedule.plan_path(self.env.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(self.env.plan, f)
        ns = self.slot()
        self.assertEqual(ns["mode"], "boundary")
        self.assertEqual(ns["idx"], 2)
        # 14:25:00 + 2144 - 8 = 15:00:36 (Grace-Minute)
        self.assertEqual(ns["at"], dt(15, 0, 36))
        self.assertFalse(ns["resume"])

    def test_ohne_plan_interrupt(self):
        os.remove(schedule.plan_path(self.env.state, DAY))
        ns = self.slot()
        self.assertEqual(ns["mode"], "interrupt")
        self.assertIsNone(ns["idx"])


# ----------------------------------------------------- Fenster-Zwang (M0.5.10)

def jump_plan(j_dur=300.0):
    """Fenster-Zwang-Fixture: afternoon 14-16, evening ab 16:00.

    Grenzen (Plan - 8 s Overlap): D endet 15:37:24, E-H je 192 s,
    I (400) endet 15:56:44. j_dur=300: J laeuft um 16:00 (idx 9),
    K (idx 10) folgt im Altfenster, T = 11 (erster Evening-Song)
    -> Interrupt-Sprung ueber 1 Song. j_dur=248: J endet 16:00:44 in
    der Grace-Minute -> Boundary mit Schnitt. Alle Songs haben Pfade,
    damit der M3U-Schnitt assertierbar ist."""
    def s(i, artist, dur):
        return {"artist": artist, "title": f"T{i}", "duration_s": dur,
                "path": f"/music/{i:02d}.mp3"}
    s14 = [s(0, "Fleetwood Mac", 188.0), s(1, "AC/DC", 1328.0),
           s(2, "Tame Impala", 1928.0), s(3, "Eagles", 2432.0)]
    s15 = [s(4, "Artist E", 200.0), s(5, "Artist F", 200.0),
           s(6, "Artist G", 200.0), s(7, "Artist H", 200.0),
           s(8, "Artist I", 400.0), s(9, "Artist J", j_dur),
           s(10, "Artist K", 300.0)]
    s16 = [s(11, "Artist L", 2000.0), s(12, "Artist M", 2000.0)]
    return {
        "date": DAY.isoformat(),
        "windows": [
            {"key": "afternoon", "format": "drive",
             "format_name": "The Afternoon Drive", "mood": "rock",
             "start_hour": 14, "end_hour": 16,
             "hours": [{"hour": h, "day_offset": 0, "blocks": [
                 {"start": f"{h:02d}:00",
                  "songs": s14 if h == 14 else s15}]}
                 for h in (14, 15)]},
            {"key": "evening", "format": "evening",
             "format_name": "Evening Core", "mood": "rock",
             "start_hour": 16, "end_hour": 18,
             "hours": [{"hour": 16, "day_offset": 0, "blocks": [
                 {"start": "16:00", "songs": s16}]}]},
        ],
    }


class TestWindowEnforce(unittest.TestCase):
    """_news_slot_for: Fensterstart-Stunden erzwingen den Sprung."""

    def setUp(self):
        self.env = NewsEnv(plan=jump_plan())
        self.addCleanup(self.env.close)

    def slot(self, hour=16):
        return news._news_slot_for(self.env.state, STATION, dt(hour, 0),
                                   self.env.onair, 0.0, 45.0)

    def test_interrupt_sprung_ueber_songs(self):
        ns = self.slot()
        self.assertEqual(ns["mode"], "interrupt")
        self.assertEqual(ns["at"], dt(16, 0))
        self.assertEqual(ns["idx"], 9)          # laufender Song J
        self.assertTrue(ns["program_change"])
        self.assertFalse(ns["resume"])         # Fensterstart: nie Resume
        self.assertEqual(ns["jump_to"], 11)    # erster Evening-Song
        self.assertEqual(ns["jump_songs"], 1)   # K wird verworfen
        self.assertEqual(ns["early_s"], 0.0)

    def test_boundary_am_fensterstart_mit_schnitt(self):
        env2 = NewsEnv(plan=jump_plan(j_dur=248.0))
        self.addCleanup(env2.close)
        ns = news._news_slot_for(env2.state, STATION, dt(16, 0),
                                 env2.onair, 0.0, 45.0)
        self.assertEqual(ns["mode"], "boundary")
        self.assertEqual(ns["at"], dt(16, 0, 44))
        self.assertEqual(ns["idx"], 9)
        self.assertTrue(ns["program_change"])
        self.assertEqual(ns["jump_to"], 11)
        self.assertEqual(ns["jump_songs"], 1)
        self.assertFalse(ns["resume"])

    def test_frueh_nicht_reparierbar_nur_messung(self):
        # Wahrheit 30 min frueh: Kette laeuft um 16:00 bereits im
        # Evening-Fenster -> KEIN Sprung, nur early_s-Messung
        with open(os.path.join(self.env.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"position": 0, "pos_at": dt(13, 30).isoformat()},
                      f)
        ns = self.slot()
        self.assertFalse(ns["program_change"])
        self.assertTrue(ns["resume"])          # normale 30-s-Regel
        self.assertGreater(ns["early_s"], 0.0)
        self.assertIsNone(ns["jump_to"])

    def test_mid_hour_kein_programmstart(self):
        # 15:00 ist KEINE Fensterstart-Stunde: Kette-Wechsel darf kein
        # Programm starten (alte Klammer-Logik ist abgeschaltet).
        ns = self.slot(hour=15)
        self.assertFalse(ns["program_change"])
        self.assertIsNone(ns["jump_to"])


class TestWindowJumpTick(unittest.TestCase):
    """news_tick: Sprung im Push-Pfad + Standalone-Erzwingung."""

    def setUp(self):
        self.env = NewsEnv(plan=jump_plan())
        self.addCleanup(self.env.close)

    def _m3u(self):
        with open(os.path.join(self.env.onair, "playlist.m3u"),
                  encoding="utf-8") as f:
            return f.read().splitlines()

    def _truth(self):
        with open(os.path.join(self.env.state, "truth.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    @mock.patch("time.sleep")
    @mock.patch("src.queue.skip_source")
    @mock.patch("src.queue.push_clip")
    def test_push_mit_sprung_schneidet_und_ankert(self, mqpush, mskip,
                                                  _msleep):
        slot = dt(16, 0)
        self.env.write_marker(slot, {
            "status": "rendered", "type": "news", "pushed": False,
            "slot": slot.isoformat(), "target": slot.isoformat(),
            "mode": "interrupt", "idx": 9, "rest_s": 96.0,
            "resume": False, "program_change": True,
            "jump_to": 11, "jump_songs": 1,
            "blocks": [{"text": "B1", "host": "marlow",
                        "clip": "/onair/b1.mp3", "duration_s": 20.0},
                       {"text": "B2", "host": "june",
                        "clip": "/onair/b2.mp3", "duration_s": 20.0}],
            "intro_clip": None, "total_dur": 40.0})
        news.news_tick(dt(16, 0, 5), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        m = self.env.marker(slot)
        self.assertEqual(m["status"], "pushed")
        self.assertTrue(m["window_jump"])
        self.assertEqual(m["jumped_to"], 11)
        self.assertEqual(m["jumped_from"], 9)
        self.assertTrue(m["skipped_rest"])
        mskip.assert_called_once_with("music")
        # M3U: nur noch die Evening-Songs ab Sprungziel
        self.assertEqual(self._m3u(),
                         ["#EXTM3U", "/music/11.mp3", "/music/12.mp3"])
        # Wahrheit: Anker auf flat[11], projizierter Start = Block-Ende
        t = self._truth()
        self.assertEqual(t["position"], 11)
        self.assertEqual(t["jumped_from"], 9)
        self.assertEqual(t["pos_at"], dt(16, 0, 40).isoformat())
        self.assertIn("hold_until", t)

    @mock.patch("time.sleep")
    @mock.patch("src.queue.skip_source")
    @mock.patch("src.queue.push_clip")
    def test_poll_nach_sprung_kein_ruecksprung(self, mqpush, mskip,
                                               _msleep):
        # Duplikat des Sprungziel-Songs frueh im Tag: Der erste ICY des
        # Sprungziels darf den Sprung nicht als Replay missdeuten
        # (Hold), die Position haelt (M0.5.10 Sprung-Anker).
        from src import truth as truthmod
        plan = jump_plan()
        plan["windows"][0]["hours"][0]["blocks"][0]["songs"][2] = {
            "artist": "Artist L", "title": "T11", "duration_s": 1928.0,
            "path": "/music/dup.mp3"}
        env = NewsEnv(plan=plan)
        self.addCleanup(env.close)
        truthmod.jump_anchor(dt(16, 0), env.state, 11, dt(16, 0, 40),
                             jumped_from=9)
        t, _events = truthmod.poll(dt(16, 0, 42), plan,
                                  {"title": "Artist L - T11"},
                                  env.state, env.onair)
        self.assertEqual(t["position"], 11)
        self.assertEqual(t["title"], "Artist L - T11")

    @mock.patch("time.sleep")
    @mock.patch("src.queue.skip_source")
    @mock.patch("src.queue.push_clip")
    def test_standalone_erzwingung_ohne_news(self, mqpush, mskip,
                                             _msleep):
        # News failed: Das Fenster startet TROTZDEM um 16:00.
        slot = dt(16, 0)
        self.env.write_marker(slot, {
            "status": "failed", "type": "news", "pushed": False,
            "slot": slot.isoformat(), "target": slot.isoformat(),
            "reason": "Test: Bulletin verworfen"})
        news.news_tick(dt(16, 0, 10), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        jm = voice.read_marker(self.env.state, "winjump", slot)
        self.assertIsNotNone(jm)
        self.assertEqual(jm["status"], "jumped")
        self.assertEqual(jm["jumped_to"], 11)
        self.assertEqual(jm["jump_songs"], 1)
        self.assertTrue(jm["skipped"])
        self.assertEqual(self._m3u(),
                         ["#EXTM3U", "/music/11.mp3", "/music/12.mp3"])
        t = self._truth()
        self.assertEqual(t["position"], 11)
        mskip.assert_called_once_with("music")
        # Idempotenz: zweiter Tick erzwingt NICHT nochmal
        news.news_tick(dt(16, 0, 20), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        self.assertEqual(mskip.call_count, 1)
        self.assertEqual(self._truth()["position"], 11)

    @mock.patch("time.sleep")
    @mock.patch("src.queue.skip_source")
    @mock.patch("src.queue.push_clip")
    def test_standalone_laesst_gerenderte_news_in_ruhe(self, mqpush,
                                                       mskip, _msleep):
        # News noch in Arbeit: Erzwingung wartet auf den Push-Pfad.
        slot = dt(16, 0)
        self.env.write_marker(slot, {
            "status": "rendered", "type": "news", "pushed": False,
            "slot": slot.isoformat(),
            "target": dt(16, 0, 30).isoformat(),
            "mode": "boundary", "idx": 9, "rest_s": 0.0, "resume": False,
            "program_change": False, "blocks": [],
            "intro_clip": None, "total_dur": 40.0})
        # Push-Fenster noch nicht offen (boundary 16:00:30 - pre_push)
        news.news_tick(dt(16, 0, 5), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        self.assertIsNone(
            voice.read_marker(self.env.state, "winjump", slot))
        self.assertFalse(mskip.called)


# ---------------------------------------------------------------- Render

BULLETIN = ("It is three o clock on The B-Side, time for the news from "
            "Austria first thing this hour and the headlines worth your "
            "time from Vienna today.\n"
            "%%%\n"
            "Across Europe, the headlines from the continent tonight "
            "with the stories that matter from Brussels and beyond "
            "today as well.\n"
            "%%%\n"
            "And around the world now, the international headlines of "
            "the hour plus the weather outlook for tomorrow morning "
            "in Vienna.")


class TestRenderJob(unittest.TestCase):
    def setUp(self):
        self.env = NewsEnv()
        self.addCleanup(self.env.close)

    @mock.patch("src.news.news_intro_clip",
                return_value=("/onair/imaging/news-intro.mp3", 4.0))
    @mock.patch("src.news.render_news_blocks")
    @mock.patch("src.news.generate_bulletin", return_value=BULLETIN)
    @mock.patch.object(S, "NEWS_FEEDS",
                       ["https://rss.orf.at/news.xml"])
    def test_render_schreibt_marker(self, mgen, mblocks, mintro):
        mblocks.return_value = [
            {"text": "Block 1", "host": "marlow",
             "clip": "/onair/voice/.../b1.mp3", "duration_s": 18.0},
            {"text": "Block 2", "host": "june",
             "clip": "/onair/voice/.../b2.mp3", "duration_s": 17.0},
            {"text": "Block 3", "host": "marlow",
             "clip": "/onair/voice/.../b3.mp3", "duration_s": 16.0}]
        marker = news.render_news_job(dt(15, 0), STATION, self.env.state,
                                      self.env.onair, self.env.ledger,
                                      dt(14, 50),
                                      fetcher=lambda urls, n: [
                                          ("AUSTRIA", "rss.orf.at",
                                           ["A1"])])
        self.assertEqual(marker["status"], "rendered")
        # Host-Alternierung: IMMER Host 1 zuerst
        self.assertEqual([b["host"] for b in marker["blocks"]],
                         ["marlow", "june", "marlow"])
        # Intro + Bloecke in der Gesamtdauer
        self.assertEqual(marker["total_dur"], 55.0)
        self.assertEqual(marker["intro_clip"],
                         "/onair/imaging/news-intro.mp3")
        # Fall B (keine Grenze in der 15:00-Minute): Interrupt + Resume
        self.assertEqual(marker["mode"], "interrupt")
        self.assertTrue(marker["resume"])
        self.assertFalse(marker["pushed"])
        # Ledger: je Block eine Zeile mit Host-Attribution, kind=news
        lines = self.env.ledger.data["recent_lines"]
        self.assertEqual(len(lines), 3)
        self.assertEqual({l["kind"] for l in lines}, {"news"})
        self.assertEqual([l["host"] for l in lines],
                         ["marlow", "june", "marlow"])

    @mock.patch("src.news.generate_bulletin", return_value=BULLETIN)
    @mock.patch.object(S, "NEWS_FEEDS",
                       ["https://rss.orf.at/news.xml"])
    def test_validierungsfehler_failed_marker(self, mgen):
        # Zu kurz gesamt -> failed-Marker (kein Retry, SPEC 0)
        mgen.return_value = "Nur ein Klapps."
        out = news.render_news_job(dt(15, 0), STATION, self.env.state,
                                   self.env.onair, self.env.ledger,
                                   dt(14, 50),
                                   fetcher=lambda urls, n: [
                                       ("AUSTRIA", "rss.orf.at", ["A1"])])
        self.assertEqual(out, {})
        m = self.env.marker(dt(15, 0))
        self.assertEqual(m["status"], "failed")
        self.assertEqual(m["target"], dt(15, 0).isoformat())

    @mock.patch("src.news.render_news_blocks")
    @mock.patch("src.news.generate_bulletin", return_value=BULLETIN)
    @mock.patch.object(S, "NEWS_FEEDS",
                       ["https://rss.orf.at/news.xml"])
    def test_prompt_kennt_schon_gesendete_storys(self, mgen, mblocks):
        # M0.5.7, On-Air-Fund 18.12.: Feeds liefern stundenlang dieselben
        # Storys; ohne Wissen ueber alte Bulletins erzaehlt Gemma sie nach
        # und scheitert an der 5-Gramm-Sperre. Der Prompt bekommt die
        # News-Zeilen der letzten Stunden (nur kind=news, keine Host-Zeilen).
        mblocks.return_value = [
            {"text": "Block 1", "host": "marlow",
             "clip": "/onair/voice/.../b1.mp3", "duration_s": 18.0}]
        self.env.ledger.add_line(
            "At least 15 people have died in a boat accident off the "
            "coast of Lampedusa.", kind="news", host="marlow")
        self.env.ledger.add_line(
            "Matto sagte etwas ganz anderes ueber Musik.",
            kind="backannounce", host="matto")
        news.render_news_job(dt(15, 0), STATION, self.env.state,
                             self.env.onair, self.env.ledger,
                             dt(14, 50),
                             fetcher=lambda urls, n: [
                                 ("AUSTRIA", "rss.orf.at", ["A1"])])
        ctx = mgen.call_args[0][0]
        self.assertTrue(any("coast of Lampedusa" in a
                           for a in ctx["already_reported"]))
        # Host-Zeilen duerfen NICHT in die Already-Liste (keine News)
        self.assertTrue(all("Matto" not in a
                            for a in ctx["already_reported"]))


    @mock.patch.object(S, "NEWS_FEEDS", [])
    def test_ohne_feeds_skipped_marker(self):
        # NEWS_FEEDS leer: Skip-Marker MIT target (das Stunden-Intro
        # haengt an den News und braucht den Anker)
        out = news.render_news_job(dt(15, 0), STATION, self.env.state,
                                   self.env.onair, self.env.ledger,
                                   dt(14, 50))
        self.assertEqual(out, {})
        m = self.env.marker(dt(15, 0))
        self.assertEqual(m["status"], "skipped")
        self.assertEqual(m["target"], dt(15, 0).isoformat())
        self.assertIn("NEWS_FEEDS", m["reason"])

    @mock.patch.object(S, "NEWS_FEEDS",
                       ["https://rss.orf.at/news.xml"])
    def test_feed_toter_wirft(self):
        # Keine Schlagzeilen -> Exception -> Aufrufer (Tick) retry
        with self.assertRaises(RuntimeError):
            news.render_news_job(dt(15, 0), STATION, self.env.state,
                                 self.env.onair, self.env.ledger,
                                 dt(14, 50),
                                 fetcher=lambda urls, n: [])


class TestNewsDedupePrompt(unittest.TestCase):
    """M0.5.7: Generator-seitiges Story-Dedupe im News-Prompt."""

    def test_context_mit_recent_news(self):
        ctx = news.context_for_news(
            dt(15, 0), [("AUSTRIA", "orf", ["A1"])],
            recent_news=["Alte Story vom Lampedusa-Unglueck."])
        self.assertEqual(ctx["already_reported"],
                         ["Alte Story vom Lampedusa-Unglueck."])
        self.assertEqual(ctx["hour"], 3)

    def test_context_ohne_recent_news(self):
        ctx = news.context_for_news(dt(15, 0),
                                    [("AUSTRIA", "orf", ["A1"])])
        self.assertEqual(ctx["already_reported"], [])

    def test_user_prompt_verbietet_nacherzaehlung(self):
        ctx = {"hour": 3, "items": "[AUSTRIA - orf]\n- A1",
               "already_reported": [
                   "At least 15 people have died off the coast of Lampedusa."]}
        prompt = persona.news_user_prompt(ctx)
        self.assertIn("off the coast of Lampedusa", prompt)
        self.assertIn("do NOT", prompt)
        self.assertIn("OLD NEWS", prompt)
        # ohne already_reported: kein Dedupe-Block (Abwaertskompatibilitaet)
        prompt2 = persona.news_user_prompt({"hour": 3, "items": "x"})
        self.assertNotIn("OLD NEWS", prompt2)


# ------------------------------------------------------------------- Tick

class TestNewsTick(unittest.TestCase):
    def setUp(self):
        self.env = NewsEnv()
        self.addCleanup(self.env.close)

    def rendered(self, slot, **kw):
        m = {"status": "rendered", "type": "news", "pushed": False,
             "slot": slot.isoformat(),
             "target": kw.pop("target", slot).isoformat(),
             "blocks": [{"text": "B1", "host": "marlow",
                         "clip": "/onair/b1.mp3", "duration_s": 20.0},
                        {"text": "B2", "host": "june",
                         "clip": "/onair/b2.mp3", "duration_s": 20.0}],
             "intro_clip": None, "total_dur": 40.0}
        m.update(kw)
        self.env.write_marker(slot, m)
        return m

    @mock.patch("src.queue.push_clip")
    def test_fall_a_push_in_breaks_queue(self, mqpush):
        slot = dt(15, 0)
        self.rendered(slot, mode="boundary", target=dt(15, 0, 30),
                      idx=2)
        news.news_tick(dt(15, 0, 30) - timedelta(seconds=10), STATION,
                       self.env.state, self.env.onair, self.env.ledger)
        m = self.env.marker(slot)
        self.assertEqual(m["status"], "pushed")
        self.assertTrue(m["pushed"])
        # Beide Block-Clips in die breaks-Queue (FIFO)
        self.assertEqual(mqpush.call_count, 2)
        for call in mqpush.call_args_list:
            self.assertEqual(call.kwargs["queue_id"], "breaks")
        # Uhr-Insertion am Songrand
        from src import clock as clockmod
        ins = clockmod.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual(len(ins), 1)
        self.assertEqual(ins[0]["after_idx"], 2)
        self.assertEqual(ins[0]["duration_s"], 40.0)

    @mock.patch("src.queue.skip_source")
    @mock.patch("src.queue.push_clip")
    def test_fall_b_resume_kein_skip(self, mqpush, mskip):
        slot = dt(15, 0)
        self.rendered(slot, mode="interrupt", idx=3, rest_s=2244.0,
                      resume=True)
        news.news_tick(dt(15, 0, 5), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        m = self.env.marker(slot)
        self.assertEqual(m["status"], "pushed")
        for call in mqpush.call_args_list:
            self.assertEqual(call.kwargs["queue_id"], "news")
        self.assertFalse(mskip.called)     # Song setzt fort
        # Uhr-Insertion zaehlt den Rest MIT: alle Folgegrenzen waeren
        # sonst um rest_s zu frueh (Rolling-Kette, Intro-Ziel, v2.1)
        from src import clock as clockmod
        ins = clockmod.load_insertions(self.env.state, DAY.isoformat())
        self.assertEqual(len(ins), 1)
        self.assertEqual(ins[0]["duration_s"], 40.0 + 2244.0)

    @mock.patch("time.sleep")
    @mock.patch("src.queue.skip_source")
    @mock.patch("src.queue.push_clip")
    def test_fall_b_30s_regel_skip(self, mqpush, mskip, _msleep):
        slot = dt(15, 0)
        self.rendered(slot, mode="interrupt", idx=3, rest_s=12.0,
                      resume=False)
        news.news_tick(dt(15, 0, 5), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        m = self.env.marker(slot)
        self.assertEqual(m["status"], "pushed")
        self.assertTrue(m.get("skipped_rest"))
        mskip.assert_called_once_with("music")

    @mock.patch("src.queue.push_clip")
    def test_zu_spaet_skipped(self, mqpush):
        slot = dt(15, 0)
        self.rendered(slot, mode="interrupt", idx=3, resume=False)
        news.news_tick(dt(15, 2), STATION, self.env.state,
                       self.env.onair, self.env.ledger)
        m = self.env.marker(slot)
        self.assertEqual(m["status"], "skipped")
        self.assertFalse(mqpush.called)

    @mock.patch("src.news.render_news_job")
    def test_dispatch_render_einmal(self, mjob):
        # Render im Lead-Fenster genau einmal dispatchen
        dispatched = []
        news.news_tick(dt(13, 50, 30), STATION, self.env.state,
                       self.env.onair, self.env.ledger,
                       dispatch=lambda key, fn: dispatched.append(key))
        self.assertEqual(len(dispatched), 1)
        self.assertIn("1400:news", dispatched[0])
        m = self.env.marker(dt(14, 0))
        self.assertEqual(m["status"], "rendering")
        # naechster Tick: rendering frisch -> kein Doppel-Dispatch
        news.news_tick(dt(13, 50, 40), STATION, self.env.state,
                       self.env.onair, self.env.ledger,
                       dispatch=lambda key, fn: dispatched.append(key))
        self.assertEqual(len(dispatched), 1)


if __name__ == "__main__":
    unittest.main()