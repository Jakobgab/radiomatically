"""Tests fuer src/news.py (M0.5.3: News exakt zur vollen Stunde, Logik).

Netzwerk bleibt draussen: RSS-Parsing gegen Fake-XML, urlopen und die
Render/Push-Pipeline (Gemma/TTS/ffmpeg/Telnet) werden gemockt, der
Tick laeuft mit echten Markern + echtem Ledger gegen ein Temp-State.
"""

import json
import os
import sys
import tempfile
import types
import unittest
import wave
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

# Sandbox hat evtl. kein requests (Director-Image hat es): Stub reicht,
# hostlines.chat wird in den Tests ohnehin gemonmockt.
try:
    import requests  # noqa: F401
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")

from src import hostlines  # noqa: E402
from src import ledger as ledgermod  # noqa: E402
from src import news, persona, schedule, voice  # noqa: E402

# NEWS_FEEDS hat KEINEN Code-Default mehr (Jakobs Regel: .env ist die
# einzige Quelle). Die Tests setzen die Feeds deshalb explizit - genau
# wie es in Produktion die .env tut.
TEST_FEEDS = [
    "https://rss.orf.at/oesterreich.xml",
    "https://www.tagesschau.de/ausland/europa/index~rss2.xml",
    "https://www.tagesschau.de/ausland/index~rss2.xml",
]
news.S.NEWS_FEEDS = TEST_FEEDS

TZ = ZoneInfo("Europe/Vienna")
DAY = date(2027, 1, 15)


def dt(h, m, s=0):
    return datetime(DAY.year, DAY.month, DAY.day, h, m, s, tzinfo=TZ)


BULLETIN = ("It's three o'clock, the news. Austria's government meets "
            "today in Vienna to discuss the new budget for the coming "
            "year. In Europe, talks about the energy market continue in "
            "Brussels. And the world weather service reports a cold front "
            "moving in. More music right here on the station.")

RSS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Testfeed</title>
<item><title>Budget: Regierung einigt sich auf Neuheit &amp;#214;kostrom</title></item>
<item><title>Zeitungsstreit in Wien geht weiter</title></item>
<item><title>Wetterfront zieht auf &amp;#246;stlich zu</title></item>
</channel></rss>"""

ATOM_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Brussels talks continue</title></entry>
<entry><title>Cold front incoming</title></entry>
</feed>"""


class _Resp:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_tts(text, wav_out):
    os.makedirs(os.path.dirname(wav_out), exist_ok=True)
    with wave.open(wav_out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0" * 2 * 8000 * 30)      # 30 s: im News-Fenster


class TestNewsConf(unittest.TestCase):
    def test_defaults(self):
        c = news.news_conf({})
        self.assertEqual(c["push_minute"], 0)
        self.assertEqual(c["lead"], 10)
        self.assertEqual(c["grace"], 3)
        self.assertEqual(c["hours"], set(range(6, 24)))
        self.assertEqual(c["max_chars"], 900)
        self.assertGreaterEqual(c["num_items"], 1)

    def test_news_at_und_fenster(self):
        c = news.news_conf({
            "hour_anchors": {"news_at": "00:30",
                             "news_render_lead_min": 7},
            "news": {"first_hour": 7, "last_hour": 9,
                     "push_grace_min": 2, "max_chars": 500,
                     "num_items": 5},
        })
        self.assertEqual(c["push_minute"], 30)
        self.assertEqual(c["lead"], 7)
        self.assertEqual(c["grace"], 2)
        self.assertEqual(c["hours"], {7, 8, 9})
        self.assertEqual(c["max_chars"], 500)
        self.assertEqual(c["num_items"], 5)


class TestDueSlots(unittest.TestCase):
    def setUp(self):
        self.conf = news.news_conf({})

    def test_render_im_lead_fenster(self):
        self.assertEqual(news.due_news_render(dt(14, 50), self.conf,
                                               lambda s: False),
                         [dt(15, 0)])
        self.assertEqual(news.due_news_render(dt(14, 59), self.conf,
                                               lambda s: False),
                         [dt(15, 0)])

    def test_render_ausserhalb(self):
        # vor dem Lead-Fenster, im Slot selbst und mit Marker
        self.assertEqual(news.due_news_render(dt(14, 49), self.conf,
                                              lambda s: False), [])
        self.assertEqual(news.due_news_render(dt(14, 40), self.conf,
                                              lambda s: False), [])
        self.assertEqual(news.due_news_render(dt(15, 0), self.conf,
                                              lambda s: False), [])
        self.assertEqual(news.due_news_render(dt(14, 50), self.conf,
                                              lambda s: True), [])

    def test_render_nachts_gesperrt(self):
        self.assertEqual(news.due_news_render(dt(2, 50), self.conf,
                                              lambda s: False), [])
        # 23:50 -> Slot 0:00 (naechster Tag): nachts gesperrt
        self.assertEqual(news.due_news_render(dt(23, 50), self.conf,
                                              lambda s: False), [])

    def test_push_im_slot_und_grace(self):
        m = {"status": "rendered", "pushed": False}
        get = lambda s: dict(m)
        self.assertEqual(len(news.due_news_push(dt(15, 0), self.conf, get)), 1)
        self.assertEqual(len(news.due_news_push(dt(15, 3), self.conf, get)), 1)
        self.assertEqual(news.due_news_push(dt(15, 4), self.conf, get), [])

    def test_push_nur_ungepushte_und_erfolgreiche(self):
        for marker in ({"status": "rendered", "pushed": True},
                       {"status": "failed", "pushed": False}):
            get = lambda s: dict(marker)
            self.assertEqual(news.due_news_push(dt(15, 0), self.conf, get), [])

    def test_push_nachts_gesperrt(self):
        m = {"status": "rendered", "pushed": False}
        get = lambda s: dict(m)
        self.assertEqual(news.due_news_push(dt(3, 0), self.conf, get), [])


class TestFeeds(unittest.TestCase):
    def test_rss_und_doppeltes_escapen(self):
        titles = news._feed_titles(RSS_XML)
        # &amp;#214; im XML -> nach Parse &#214; -> html.unescape = Oe
        self.assertIn("Budget: Regierung einigt sich auf Neuheit \u00d6kostrom",
                      titles)
        self.assertEqual(len(titles), 3)

    def test_atom(self):
        titles = news._feed_titles(ATOM_XML)
        self.assertEqual(titles, ["Brussels talks continue",
                                  "Cold front incoming"])

    def test_fetch_dead_feed_wird_uebersprungen(self):
        def boom(req, timeout):
            raise OSError("kein Netz")
        with mock.patch.object(news, "urlopen", boom):
            self.assertEqual(news.fetch_headlines(
                ["https://rss.orf.at/oesterreich.xml"], 8), [])

    def test_fetch_kappt_pro_feed(self):
        def fake_urlopen(req, timeout):
            return _Resp(RSS_XML)
        with mock.patch.object(news, "urlopen", fake_urlopen):
            feeds = news.fetch_headlines(["https://rss.orf.at/x.xml"], 2)
        self.assertEqual(feeds, [("AUSTRIA", "rss.orf.at",
                                  ["Budget: Regierung einigt sich auf "
                                   "Neuheit \u00d6kostrom",
                                   "Zeitungsstreit in Wien geht weiter"])])

    def test_context_format(self):
        ctx = news.context_for_news(dt(15, 0), [
            ("AUSTRIA", "rss.orf.at", ["A", "B"]),
            ("WORLD", "www.tagesschau.de", ["C"]),
        ])
        self.assertEqual(ctx["hour"], 3)
        # Bloecke gegliedert, in BLOCK_ORDER-Reihenfolge
        self.assertIn("[AUSTRIA - rss.orf.at]", ctx["items"])
        self.assertIn("[WORLD - www.tagesschau.de]", ctx["items"])
        self.assertIn("- A", ctx["items"])
        self.assertLess(ctx["items"].index("[AUSTRIA"),
                        ctx["items"].index("[WORLD"))

    def test_block_zuordnung(self):
        self.assertEqual(news.block_for_url(
            "https://rss.orf.at/oesterreich.xml"), "AUSTRIA")
        self.assertEqual(news.block_for_url(
            "https://www.tagesschau.de/ausland/europa/index~rss2.xml"),
            "EUROPE")
        self.assertEqual(news.block_for_url(
            "https://www.tagesschau.de/ausland/index~rss2.xml"), "WORLD")
        self.assertEqual(news.block_for_url("https://x.example/feed"),
                         "WORLD")

    def test_dedupe_ueber_feeds(self):
        """Tagesschau-Feeds ueberlappen sich: identische Titel nur 1x,
        der zuerst liefernde Feed behaelt sie."""
        xml_orf = (b"<rss version='2.0'><channel>"
                   b"<item><title>Titel Eins</title></item></channel></rss>")
        xml_dup = (b"<rss version='2.0'><channel>"
                   b"<item><title>titel eins</title></item>"
                   b"<item><title>Titel Zwei</title></item>"
                   b"</channel></rss>")

        def fake_urlopen(req, timeout):
            return _Resp(xml_orf if "orf" in req.full_url else xml_dup)

        with mock.patch.object(news, "urlopen", fake_urlopen):
            feeds = news.fetch_headlines(
                ["https://rss.orf.at/x.xml",
                 "https://www.tagesschau.de/ausland/index~rss2.xml"], 8)
        self.assertEqual(feeds, [
            ("AUSTRIA", "rss.orf.at", ["Titel Eins"]),
            ("WORLD", "www.tagesschau.de", ["Titel Zwei"]),
        ])

    def test_news_prompt_drei_bloecke(self):
        """Der System-Prompt pinnt das Drei-Block-Format (SPEC 4.4)."""
        for block in ("AUSTRIA", "EUROPE", "WORLD"):
            self.assertIn(block, persona.news_system_prompt(""))


class TestValidateNews(unittest.TestCase):
    def test_ok(self):
        ok, why = news.validate_news(BULLETIN, [])
        self.assertTrue(ok, why)

    def test_zu_kurz_und_zu_lang(self):
        self.assertFalse(news.validate_news("zu kurz", [])[0])
        self.assertFalse(news.validate_news("x" * 901, [])[0])

    def test_markdown_und_url(self):
        for bad in ("**breaking** news " + "word " * 30,
                    "read more at https://example.com " + "word " * 20):
            self.assertFalse(news.validate_news(bad, [])[0])

    def test_wiederholung(self):
        self.assertFalse(news.validate_news(BULLETIN, [BULLETIN])[0])
        repeat = BULLETIN.replace("three", "four")
        self.assertFalse(news.validate_news(repeat, [BULLETIN])[0])

    def test_mitten_im_satz_verworfen(self):
        """M0.5.3h: Ein Bulletin, das mitten im Satz aufhoert, ist
        abgeschnitten (Gemma-Budget, 18.12. 23:00 on air) und geht
        NIE mehr on air - auch wenn die Laenge zufaellig passt."""
        cut = ("It's eleven o'clock, the news. In Austria, the government "
               "meets in Vienna to discuss the new budget for next year "
               "and the debate about the energy market continues in "
               "Brussels. Meanwhile, in")
        self.assertGreaterEqual(len(cut), news.NEWS_MIN_CHARS)
        ok, why = news.validate_news(cut, [])
        self.assertFalse(ok)
        self.assertIn("Truncation", why)

    def test_satzzeichen_enden_ok(self):
        base = ("It's three o'clock, the news. Austria's government "
                "meets today in Vienna to discuss the new budget for "
                "the coming year. In Europe, talks about the energy "
                "market continue in Brussels. And the world weather "
                "service reports a cold front moving in")
        for end in (".", "!", "?", '."', '”.'):
            ok, why = news.validate_news(base + end, [])
            self.assertTrue(ok, why)


class TestNewsTick(unittest.TestCase):
    """Tick mit echter Marker/Ledger-Logik, Pipeline gemockt."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.onair = os.path.join(self.tmp.name, "onair")
        os.makedirs(self.state)
        os.makedirs(self.onair)
        self.ledger = ledgermod.Ledger(
            os.path.join(self.state, "ledger.json"))
        self.feeds = [("AUSTRIA", "rss.orf.at",
                       ["Schlagzeile A", "Schlagzeile B"]),
                      ("WORLD", "www.tagesschau.de",
                       ["Europa-Schlagzeile"])]
        self.pushed = []
        self.chain_out = []

    def tearDown(self):
        self.tmp.cleanup()

    def _patches(self, bulletin=BULLETIN):
        mk_chain = mock.patch("src.audio.voice_chain",
                              side_effect=lambda i, o: self.chain_out.append(o))
        mk_push = mock.patch("src.queue.push_clip",
                            side_effect=lambda clip, queue_id="news":
                            self.pushed.append((clip, queue_id)))
        mk_tts = mock.patch("src.tts.synthesize", side_effect=_fake_tts)
        mk_gen = mock.patch.object(news, "generate_news",
                                   side_effect=lambda ctx: bulletin)
        return mk_chain, mk_push, mk_tts, mk_gen

    def _fetch(self, urls, num_items):
        return self.feeds

    def _tick(self, now, bulletin=BULLETIN, fetch=None,
              formats_cfg=None):
        with mock.patch.object(news, "fetch_headlines",
                               side_effect=fetch or self._fetch):
            c, p, t, g = self._patches(bulletin)
            with c, p, t, g:
                news.news_tick(now, {}, self.state, self.onair,
                               self.ledger, formats_cfg=formats_cfg)

    def test_render_dann_push(self):
        # :50 -> Bulletin fuer den 15:00-Slot wird gerendert
        self._tick(dt(14, 50))
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertIsNotNone(m)
        self.assertEqual(m["status"], "rendered")
        self.assertFalse(m["pushed"])
        self.assertEqual(m["clip"],
                         "/onair/voice/2027-01-15/1500_news.mp3")
        self.assertEqual(self.pushed, [])          # noch nicht gepusht
        # Ledger hat die News-Zeile (Breaks sehen sie via recent_lines)
        self.assertIn(BULLETIN, self.ledger.recent_lines(20))
        # :00 -> Push in die news-Queue
        self._tick(dt(15, 0))
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertTrue(m["pushed"])
        self.assertEqual(self.pushed,
                         [("/onair/voice/2027-01-15/1500_news.mp3", "news")])
        # kein Doppelpush im Grace-Fenster
        self._tick(dt(15, 2))
        self.assertEqual(len(self.pushed), 1)

    def test_feed_toth_kein_marker_retry(self):
        def dead(urls, n):
            raise OSError("kein Netz")
        self._tick(dt(14, 50), fetch=dead)
        self.assertIsNone(voice.read_marker(self.state, "news", dt(15, 0)))
        # naechster Tick mit lebenden Feeds rendert dann doch
        self._tick(dt(14, 51))
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertEqual(m["status"], "rendered")

    def test_leere_feeds_kein_marker(self):
        self._tick(dt(14, 50), fetch=lambda u, n: [])
        self.assertIsNone(voice.read_marker(self.state, "news", dt(15, 0)))

    def test_invalides_bulletin_failed_marker(self):
        self._tick(dt(14, 50), bulletin="zu kurz")
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertEqual(m["status"], "failed")
        # failed wird nicht wiederholt
        self._tick(dt(14, 51))
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertEqual(m["status"], "failed")
        # und nichts wird gepusht
        self._tick(dt(15, 0))
        self.assertEqual(self.pushed, [])

    def test_abgeschnittenes_bulletin_failed_marker(self):
        """M0.5.3h: Verteidigung fuer den Fall, dass chat() die Truncation
        nicht sieht (finish_reason fehlt): validate_news wirft den
        mitten im Satz endenden Text raus - failed statt Halb-Bulletin
        on air (18.12. 23:00)."""
        cut = ("It's eleven o'clock, the news. In Austria, the "
               "government meets in Vienna to discuss the new budget "
               "for next year and the debate about the energy market "
               "continues in Brussels. Meanwhile, in")
        self.assertGreaterEqual(len(cut), news.NEWS_MIN_CHARS)
        self._tick(dt(14, 50), bulletin=cut)
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertEqual(m["status"], "failed")
        self._tick(dt(15, 0))
        self.assertEqual(self.pushed, [])

    def test_push_fehler_retry(self):
        self._tick(dt(14, 50))
        with mock.patch.object(news, "fetch_headlines",
                               side_effect=self._fetch):
            c, p, t, g = self._patches()
            with c, t, g, mock.patch("src.queue.push_clip",
                                     side_effect=OSError("telnet weg")):
                news.news_tick(dt(15, 0), {}, self.state, self.onair,
                               self.ledger)
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertFalse(m["pushed"])           # Marker unangetastet
        # naechster Tick pusht erfolgreich nach
        self._tick(dt(15, 1))
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertTrue(m["pushed"])

    def test_album_defer_news_am_songrand(self):
        # M0.5.2d: Echoes laeuft um 15:00 noch 260 s -> News gehen in
        # die breaks-Queue (track_sensitive) und laufen am Song-Rand,
        # statt den Epik exakt zur vollen Stunde anzuschneiden
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(album_news_plan(), f)
        pos_at = dt(15, 0) - timedelta(seconds=500 - 260)
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"position": 0,
                       "pos_at": pos_at.isoformat()}, f)
        self._tick(dt(14, 50), formats_cfg=DEFEER_FMTS)
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertEqual(m["status"], "rendered")
        self._tick(dt(15, 0), formats_cfg=DEFEER_FMTS)
        self.assertEqual(self.pushed, [(m["clip"], "breaks")])
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertTrue(m["pushed"])
        self.assertEqual(m["deferred_queue"], "breaks")

    def test_album_skip_stunde_ohne_news(self):
        # M0.5.2d: Track laeuft um 15:00 noch 500 s (mehr als der
        # Song-Rand erlaubt) -> diese Stunde KEINE News, Marker skip
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(album_news_plan(), f)
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"position": 0,
                       "pos_at": dt(15, 0).isoformat()}, f)
        self._tick(dt(14, 50), formats_cfg=DEFEER_FMTS)
        self._tick(dt(15, 0), formats_cfg=DEFEER_FMTS)
        self.assertEqual(self.pushed, [])
        m = voice.read_marker(self.state, "news", dt(15, 0))
        self.assertEqual(m["status"], "skipped")

    def test_nachts_kein_news(self):
        self._tick(dt(2, 50))
        self._tick(dt(3, 0))
        self.assertIsNone(voice.read_marker(self.state, "news", dt(3, 0)))
        self.assertEqual(self.pushed, [])


class TestRenderProbe(unittest.TestCase):
    """Probe-Zyklus: volle Pipeline, aber ohne Marker/Ledger/Queue."""

    def test_probe_rendert_ohne_marker(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "state")
            os.makedirs(state)
            out = os.path.join(d, "probe.mp3")
            feeds = [("AUSTRIA", "rss.orf.at",
                     ["Schlagzeile A", "Schlagzeile B"])]
            with mock.patch("src.audio.voice_chain",
                            side_effect=lambda i, o: o), \
                 mock.patch("src.tts.synthesize",
                            side_effect=_fake_tts), \
                 mock.patch.object(news, "generate_news",
                                   side_effect=lambda ctx: BULLETIN):
                text, path = news.render_probe(
                    {}, out_path=out, now=dt(15, 0), state_dir=state,
                    fetcher=lambda u, n: feeds)
            self.assertEqual(text, BULLETIN)
            self.assertEqual(path, out)
            # Probe beruehrt den laufenden Betrieb nicht: kein Marker
            self.assertIsNone(voice.read_marker(state, "news", dt(15, 0)))

    def test_probe_ohne_feeds(self):
        with self.assertRaises(RuntimeError):
            news.render_probe({}, now=dt(15, 0),
                              fetcher=lambda u, n: [])

    def test_probe_ungefaellige_laenge_wird_nur_geloggt(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "state")
            os.makedirs(state)
            out = os.path.join(d, "probe.mp3")
            feeds = [("AUSTRIA", "rss.orf.at", ["A"])]
            with mock.patch("src.audio.voice_chain",
                            side_effect=lambda i, o: o), \
                 mock.patch("src.tts.synthesize",
                            side_effect=_fake_tts), \
                 mock.patch.object(news, "generate_news",
                                   side_effect=lambda ctx: "zu kurz"):
                text, path = news.render_probe(
                    {}, out_path=out, now=dt(15, 0), state_dir=state,
                    fetcher=lambda u, n: feeds)
            # Probe verwirft NICHT: auch "zu kurz" wird angehoerbar
            self.assertEqual(text, "zu kurz")
            self.assertEqual(path, out)


class TestGemmasLeereAntwort(unittest.TestCase):
    """M0.5.3b: Leere LLM-Antwort (reasoning-Budget ausgeschöpft) ist
    ein KLARER Fehler statt stummer TTS-400er-Kaskade (Probe 18.12.:
    content leer -> S2 /tts HTTP 400)."""

    class _Resp:
        def __init__(self, content, finish_reason=None):
            self._content = content
            self._finish = finish_reason

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": self._content},
                                 "finish_reason": self._finish}]}

    def test_chat_leer_raise(self):
        with mock.patch.object(hostlines.requests, "post",
                               return_value=self._Resp(""),
                               create=True):
            with self.assertRaises(hostlines.LLMError):
                hostlines.chat("system", "user", max_tokens=4096)

    def test_chat_ok(self):
        with mock.patch.object(hostlines.requests, "post",
                               return_value=self._Resp("  text  ",
                                                       "stop"),
                               create=True):
            self.assertEqual(hostlines.chat("s", "u"), "text")

    def test_chat_abgeschnitten_raise(self):
        """M0.5.3h: finish_reason=length = Antwort bei max_tokens MITTEN
        im Satz abgeschnitten (On-Air-Fund 18.12. 23:00: Bulletin endete
        bei "Meanwhile, in ..."). KEIN sendbarer Text, klarer Fehler."""
        with mock.patch.object(
                hostlines.requests, "post",
                return_value=self._Resp("Meanwhile, in", "length"),
                create=True):
            with self.assertRaises(hostlines.LLMError) as cm:
                hostlines.chat("system", "user", max_tokens=4096)
        self.assertIn("abgeschnitten", str(cm.exception))

    def test_chat_timeout_aus_config(self):
        """LLM-Timeout ist konfigurierbar (LLAMA_TIMEOUT_S, Default 240
        statt hartkodiert 120: Kaltswap + Reasoning passen rein)."""
        captured = {}

        def fake_post(url, json=None, timeout=None):
            captured["timeout"] = timeout
            return self._Resp("text")

        with mock.patch.object(hostlines.requests, "post",
                               side_effect=fake_post, create=True):
            hostlines.chat("s", "u")
        self.assertEqual(captured["timeout"], hostlines.S.LLAMA_TIMEOUT_S)
        self.assertGreaterEqual(captured["timeout"], 240)

    def test_generate_news_budget_8192(self):
        captured = {}

        def fake_chat(system, user, max_tokens=300):
            captured["max_tokens"] = max_tokens
            return BULLETIN

        with mock.patch.object(hostlines, "chat", side_effect=fake_chat):
            text = news.generate_news({"hour": 3, "items": "- a"})
        self.assertEqual(text, BULLETIN)
        # 8192 statt 4096 (M0.5.3h): Gemma-Reasoning schluettelte bei
        # 4096 mitten im Bulletin-Text das Budget auf (18.12. 23:00).
        self.assertEqual(captured["max_tokens"], 8192)

    def test_leere_antwort_im_tick_unmarkiert(self):
        # Live-Pfad: LLMError aus generate_news -> Render-Exception ->
        # KEIN Marker, der naechste Tick probiert erneut (wie Feed-tot).
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "state")
            onair = os.path.join(d, "onair")
            os.makedirs(state)
            os.makedirs(onair)
            ledger = ledgermod.Ledger(os.path.join(state, "ledger.json"))
            feeds = [("AUSTRIA", "rss.orf.at", ["Schlagzeile A"])]
            with mock.patch.object(news, "fetch_headlines",
                                  side_effect=lambda u, n: feeds), \
                 mock.patch.object(hostlines, "chat",
                                   side_effect=hostlines.LLMError(
                                       "leere LLM-Antwort")):
                news.news_tick(dt(14, 50), {}, state, onair, ledger)
            self.assertIsNone(voice.read_marker(state, "news", dt(15, 0)))


class TestOhneFeedsKonfiguriert(unittest.TestCase):
    """Jakobs Regel (18.12.): NEWS_FEEDS in .env ist die EINZIGE Quelle,
    kein Code-Default - ohne Eintrag gibt es keine News."""

    def test_tick_ohne_feeds_kein_marker_kein_fetch(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "state")
            onair = os.path.join(d, "onair")
            os.makedirs(state)
            os.makedirs(onair)
            ledger = ledgermod.Ledger(os.path.join(state, "ledger.json"))
            calls = []

            def spy_fetch(urls, n):
                calls.append(urls)
                return [("AUSTRIA", "rss.orf.at", ["A"])]

            with mock.patch.object(news.S, "NEWS_FEEDS", []):
                news.news_tick(dt(14, 50), {}, state, onair, ledger,
                               fetcher=spy_fetch)
            # Fetch wird gar nicht erst versucht, kein Marker, kein Push
            self.assertEqual(calls, [])
            self.assertIsNone(voice.read_marker(state, "news", dt(15, 0)))

    def test_probe_ohne_feeds_klare_meldung(self):
        with mock.patch.object(news.S, "NEWS_FEEDS", []):
            with self.assertRaises(RuntimeError) as cm:
                news.render_probe({}, now=dt(15, 0))
        self.assertIn("nicht konfiguriert", str(cm.exception))


class TestSendernameSPEC0(unittest.TestCase):
    """SPEC 0: Radiomatically ist NUR der Projektname - on air darf er
    NIE fallen. Der Sendername kommt aus station.yaml; solange er dort
    STATION_NAME_TBD/leer ist, wird gar kein Name gesprochen."""

    def test_speakable_station_name(self):
        self.assertEqual(persona.speakable_station_name(
            {"station_name": "STATION_NAME_TBD"}), "")
        self.assertEqual(persona.speakable_station_name({}), "")
        self.assertEqual(persona.speakable_station_name(
            {"station_name": "  Radio Aurora  "}), "Radio Aurora")

    def test_prompts_ohne_projektnamen(self):
        for prompt in (persona.host_system_prompt(""),
                       persona.news_system_prompt("")):
            self.assertNotIn(persona.PROJECT_NAME, prompt)
        self.assertIn("never mention any station name",
                      persona.host_system_prompt(""))
        self.assertIn("never mention any station name",
                      persona.news_system_prompt(""))
        self.assertIn("More music right after this",
                      persona.news_system_prompt(""))

    def test_prompts_mit_sendernamen(self):
        self.assertIn("Radio Aurora", persona.host_system_prompt(
            "Radio Aurora"))
        self.assertIn("Radio Aurora", persona.news_system_prompt(
            "Radio Aurora"))
        self.assertNotIn(persona.PROJECT_NAME,
                         persona.news_system_prompt("Radio Aurora"))

    def test_validate_verwirft_projektnamen(self):
        bad = BULLETIN + " Right here on Radiomatically."
        ok, why = news.validate_news(bad, [])
        self.assertFalse(ok)
        self.assertIn("SPEC 0", why)

    def test_tick_injiziert_station_name(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "state")
            onair = os.path.join(d, "onair")
            os.makedirs(state)
            os.makedirs(onair)
            ledger = ledgermod.Ledger(os.path.join(state, "ledger.json"))
            seen = {}

            def fake_gen(ctx):
                seen["station_name"] = ctx.get("station_name")
                return BULLETIN

            feeds = [("AUSTRIA", "rss.orf.at", ["A"])]
            with mock.patch.object(news, "fetch_headlines",
                                  side_effect=lambda u, n: feeds), \
                 mock.patch.object(news, "generate_news",
                                   side_effect=fake_gen), \
                 mock.patch("src.tts.synthesize", side_effect=_fake_tts), \
                 mock.patch("src.audio.voice_chain",
                            side_effect=lambda i, o: o):
                news.news_tick(dt(14, 50),
                               {"station_name": "Radio Aurora"},
                               state, onair, ledger)
            self.assertEqual(seen["station_name"], "Radio Aurora")
            # TBD -> leer: kein Name im Kontext
            with mock.patch.object(news, "fetch_headlines",
                                  side_effect=lambda u, n: feeds), \
                 mock.patch.object(news, "generate_news",
                                   side_effect=fake_gen), \
                 mock.patch("src.tts.synthesize", side_effect=_fake_tts), \
                 mock.patch("src.audio.voice_chain",
                            side_effect=lambda i, o: o):
                news.news_tick(dt(15, 50),
                               {"station_name": "STATION_NAME_TBD"},
                               state, onair, ledger)
            self.assertEqual(seen["station_name"], "")


if __name__ == "__main__":
    unittest.main()

def album_news_plan():
    """M0.5.2d: Fenster 15-16 Uhr, Format album_hour, Stunde startet
    mit 'Echoes' (500 s) - der Album-Fall fuer die News-Schonung."""
    return {
        "date": DAY.isoformat(),
        "windows": [{
            "key": "afternoon", "format": "album_hour",
            "format_name": "The Album Hour", "mood": "epic",
            "start_hour": 15, "end_hour": 16,
            "hours": [{"hour": 15, "day_offset": 0, "blocks": [
                {"start": "15:00", "songs": [
                    {"artist": "Pink Floyd", "title": "Echoes",
                     "duration_s": 500.0},
                    {"artist": "AC/DC", "title": "Highway to Hell",
                     "duration_s": 200.0},
                    {"artist": "Steely Dan", "title": "Deacon Blues",
                     "duration_s": 300.0},
                ]}]}],
        }],
    }


DEFEER_FMTS = {"formats": {"album_hour": {"news_defer": True}}}


class TestAlbumNewsProtection(unittest.TestCase):
    """news_track_protection (M0.5.2d): exakt / Song-Rand / Skip.

    Nur Shows mit news_defer: true und nur mit bekannter Restlaufzeit:
    <= 45 s Rest = exakt (SPEC 1.1), <= 300 s = Song-Rand (breaks-
    Queue), laenger = Stunde ohne News statt Epik anschnitzen."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.state)
        self.conf = news.news_conf({})   # album_defer_max_s: 300

    def tearDown(self):
        self.tmp.cleanup()

    def _write_album_state(self, remaining):
        """Plan + Truth: Echoes (500 s) laeuft um 15:00 noch `remaining` s."""
        os.makedirs(schedule.plans_dir(self.state), exist_ok=True)
        with open(schedule.plan_path(self.state, DAY), "w",
                  encoding="utf-8") as f:
            json.dump(album_news_plan(), f)
        pos_at = dt(15, 0) - timedelta(seconds=500 - remaining)
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"position": 0,
                       "pos_at": pos_at.isoformat()}, f)

    def test_grenzen_exact_defer_skip(self):
        now = dt(15, 0)
        # Rest 45 s (Epsilon): exakt - News treffen die volle Stunde
        self._write_album_state(45)
        self.assertEqual(
            news.news_track_protection(now, DEFEER_FMTS, self.state,
                                       self.conf),
            ("exact", 0.0))
        # Rest 260 s: Song-Rand (am Track-Ende, nicht mitten drin)
        self._write_album_state(260)
        self.assertEqual(
            news.news_track_protection(now, DEFEER_FMTS, self.state,
                                       self.conf),
            ("defer", 260.0))
        # Rest 300 s: obere Grenze des Song-Rands
        self._write_album_state(300)
        self.assertEqual(
            news.news_track_protection(now, DEFEER_FMTS, self.state,
                                       self.conf)[0],
            "defer")
        # Rest 500 s: lieber Stunde ohne News als Epik schneiden
        self._write_album_state(500)
        self.assertEqual(
            news.news_track_protection(now, DEFEER_FMTS, self.state,
                                       self.conf),
            ("skip", 500.0))

    def test_ohne_flag_ohne_truth_ohne_plan_immer_exact(self):
        self._write_album_state(500)
        now = dt(15, 0)
        # Show OHNE news_defer-Flag: SPEC 1.1, exakt schneiden
        noflag = {"formats": {"album_hour": {}}}
        self.assertEqual(
            news.news_track_protection(now, noflag, self.state,
                                       self.conf),
            ("exact", 0.0))
        # keine formats_cfg
        self.assertEqual(
            news.news_track_protection(now, None, self.state, self.conf),
            ("exact", 0.0))
        # keine Truth (Position unbekannt)
        with open(os.path.join(self.state, "truth.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"position": None}, f)
        self.assertEqual(
            news.news_track_protection(now, DEFEER_FMTS, self.state,
                                       self.conf),
            ("exact", 0.0))
        # kein Plan
        state2 = os.path.join(self.tmp.name, "state2")
        os.makedirs(state2)
        self.assertEqual(
            news.news_track_protection(now, DEFEER_FMTS, state2,
                                       self.conf),
            ("exact", 0.0))

