"""News-Job (M0.5.3, SPEC 4.4/1.1): Nachrichten exakt zur vollen Stunde.

Die news-Queue im Playout ist track_sensitive=false (radiomatically.
liq): Sie unterbricht das laufende Lied exakt zum Push - anders als die
Break-Queue wartet sie nicht. Deshalb ist der Push-Slot die volle Stunde
(station.yaml hour_anchors.news_at, Default "00:00"), gerendert wird im
Lead-Fenster davor (news_render_lead_min, Default :50).

Pipeline (Tier C, SPEC 4.2, sequentiell durch Variante A):

  Minuten-Tick -> RSS-Feeds (NEWS_FEEDS: ORF/Tagesschau/Standard, deutsche
  Schlagzeilen) -> Gemma dedupliziert + uebersetzt in ein englisches
  Drei-Block-Bulletin (persona.NEWS_SYSTEM_PROMPT, 42-50 s Sprache)
  -> Validierung -> S2-Pro-Render mit Host-Stimme -> ffmpeg -16 LUFS
  -> Marker + Ledger-Eintrag (kind="news", damit Host-Breaks News-Zeilen
  nicht nachplappern) -> Telnet news.push.

Fehler = diese Stunde hat keine News, Musik laeuft weiter (Jakobs
Redundanz-Verzicht, SPEC 0): Feed-/Render-Exceptions bleiben unmarkiert
und duerfen im Lead-Fenster erneut versuchen; Validierungsfehler werden
als "failed" markiert und nicht wiederholt.

Dieses Modul ist Sandbox-testbar: Netzwerk-Teile (RSS/LLM/TTS/ffmpeg/
Telnet) werden lazy importiert bzw. als fetcher-Parameter injiziert.
"""

import html
import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from config import S
from src import orchestrate, persona, voice

log = logging.getLogger("radiomatically.news")

NEWS_TYPE = "news"
DEFAULT_RENDER_LEAD_MIN = 10
DEFAULT_GRACE_MIN = 3
DEFAULT_FIRST_HOUR = 6     # News 06:00-23:00; nachts Autopilot ohne News
DEFAULT_LAST_HOUR = 23
NEWS_MIN_CHARS = 150       # Zeit-Check + 3-4 Kurzmeldungen
NEWS_MAX_CHARS = 900       # ~42-50 s Sprache (SPEC 4.4)
NEWS_CLIP_MIN_S = 15.0
NEWS_CLIP_MAX_S = 75.0
NEWS_BOUNDARY_EPS_S = 45   # Restlaufzeit darunter: exakter Push (SPEC 1.1)
FEED_TIMEOUT_S = 15
FEED_UA = ("radiomatically/0.5 (+homelab radio; "
           "github.com/Jakobgab/radiomatically)")
FEED_USER_AGENT = FEED_UA


# ---------------------------------------------------------------- Config

def news_conf(station_cfg: dict | None) -> dict:
    """News-Einstellungen aus station.yaml mit Defaults (SPEC 4.7).

    Push-Slot kommt aus hour_anchors.news_at ("HH:MM" -> Minute des
    Slots, Stunde = jede); Render-Lead aus news_render_lead_min.
    """
    cfg = station_cfg or {}
    anchors = cfg.get("hour_anchors") or {}
    news = cfg.get("news") or {}
    try:
        push_minute = int(str(anchors.get("news_at", "00:00"))
                           .split(":")[1])
    except (ValueError, IndexError):
        push_minute = 0
    first = int(news.get("first_hour", DEFAULT_FIRST_HOUR))
    last = int(news.get("last_hour", DEFAULT_LAST_HOUR))
    return {
        "push_minute": push_minute,
        "lead": int(anchors.get("news_render_lead_min",
                                DEFAULT_RENDER_LEAD_MIN)),
        "grace": int(news.get("push_grace_min", DEFAULT_GRACE_MIN)),
        "hours": set(range(min(first, last), max(first, last) + 1)),
        "max_chars": int(news.get("max_chars", NEWS_MAX_CHARS)),
        "num_items": int(news.get("num_items") or S.NEWS_NUM_ITEMS),
        # M0.5.2d: Album-Schonung - nur Shows mit news_defer: true
        # (formats.yaml). Restlaufzeit des Tracks entscheidet am Push.
        "album_defer_max_s": int(news.get("album_defer_max_s", 300)),
    }


# ---------------------------------------------------------------- Slots

def _next_slot(now: datetime, minute: int) -> datetime:
    """Naechstes Vorkommen von :minute ab jetzt (bei Treffer: jetzt)."""
    now = orchestrate._vienna(now)
    delta = (minute - now.minute) % 60
    return (now + timedelta(minutes=delta)).replace(second=0, microsecond=0)


def due_news_render(now: datetime, conf: dict,
                    has_marker) -> list[datetime]:
    """Der News-Slot, dessen Bulletin JETZT gerendert werden muss.

    Lead-Fenster wie bei den Host-Breaks: future = Minuten bis zum
    Push-Slot, faellig bei 0 < future <= lead. Ausserhalb der
    konfigurierten Stunden (Default 6-23) keine News.
    """
    minute = conf["push_minute"]
    slot = _next_slot(now, minute)
    future = (minute - now.minute) % 60
    if not (0 < future <= conf["lead"]):
        return []
    if slot.hour not in conf["hours"]:
        return []
    if has_marker(slot):
        return []
    return [slot]


def due_news_push(now: datetime, conf: dict,
                  get_marker) -> list[tuple[datetime, dict]]:
    """Gerenderte Bulletins, die JETZT in die news-Queue gehoeren
    (Slot-Treffer plus Grace-Fenster fuer versetzte Ticks)."""
    minute = conf["push_minute"]
    past = (now.minute - minute) % 60
    if past > conf["grace"]:
        return []
    slot = (now - timedelta(minutes=past)).replace(second=0, microsecond=0)
    if slot.hour not in conf["hours"]:
        return []
    marker = get_marker(slot)
    if marker and marker.get("status") == "rendered" and not marker.get(
            "pushed"):
        return [(slot, marker)]
    return []


# ---------------------------------------------------------------- Feeds

# Drei-Block-Format (SPEC 4.4, Jakobs Quellen 18.12.): Jeder Feed gehoert
# zu einem Block des Bulletins. Substring-Treffer, erster gewinnt; alles
# Unbekannte landet im World-Block (faelschliche Einordnung waere schlimmer
# als der Sammelblock).
BLOCK_ORDER = ("AUSTRIA", "EUROPE", "WORLD")


def block_for_url(url: str) -> str:
    u = (url or "").lower()
    if "orf.at" in u:
        return "AUSTRIA"
    if "europa" in u:
        return "EUROPE"
    return "WORLD"


def _feed_titles(xml_bytes: bytes) -> list[str]:
    """Titel aus RSS 2.0 (<item><title>) oder Atom (<entry><title>).

    html.unescape als Verteidigung (M0.5.2c4-Lektion): Feeds koennen
    Titel doppelt escapen; nach dem XML-Parse bleibt sonst &#39640;...
    stehen und die Zeile kommt kaputt in den Prompt.
    """
    root = ET.fromstring(xml_bytes)
    titles = []
    for item in root.iter():
        tag = item.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        for child in item:
            if child.tag.split("}")[-1] == "title" and (child.text or "").strip():
                titles.append(" ".join(html.unescape(child.text).split()))
    return titles


def fetch_headlines(urls: list[str], num_items: int,
                    timeout_s: float = FEED_TIMEOUT_S) -> list[tuple]:
    """Schlagzeilen je Feed: [(block, label, [titel, ...]), ...].

    Ein toter Feed wirft nicht: er wird geloggt und uebersprungen, die
    anderen Feeds liefern trotzdem Material (Redundanz-Verzicht gilt
    NIE gegen die ganze Stunde: 0 Feeds = 0 News). Label = Domain,
    Block = block_for_url (Drei-Block-Format).

    Cross-Feed-Dedupe: Die Tagesschau-Feeds ueberlappen sich (Europa-
    Meldungen laufen auch im Auslands-Feed) - identische Titel (case-
    fold) verschwinden, der Feed, der sie ZUERST geliefert hat, behaelt
    sie. Reihenfolge der Feeds = Reihenfolge in NEWS_FEEDS.
    """
    out = []
    seen = set()
    for url in urls:
        label = url.split("//")[-1].split("/")[0]
        block = block_for_url(url)
        try:
            req = Request(url, headers={"User-Agent": FEED_USER_AGENT})
            with urlopen(req, timeout=timeout_s) as r:
                titles = _feed_titles(r.read())
        except Exception as exc:  # noqa: BLE001 - ein Feed darf sterben
            log.warning("News-Feed %s unerreichbar (%s)", url, exc)
            continue
        fresh = []
        for t in titles[:num_items]:
            key = t.casefold()
            if key in seen:
                continue
            seen.add(key)
            fresh.append(t)
        if fresh:
            out.append((block, label, fresh))
    return out


def _format_items(feed_titles: list[tuple]) -> str:
    """Items nach Bloecken gegliedert, in BLOCK_ORDER-Reihenfolge."""
    parts = []
    for block in BLOCK_ORDER:
        lines = []
        for b, label, titles in feed_titles:
            if b != block:
                continue
            if lines:
                lines.append("")
            lines.append(f"[{block} - {label}]")
            lines.extend(f"- {t}" for t in titles)
        if lines:
            parts.append("\n".join(lines))
    return "\n\n".join(parts)


# ---------------------------------------------------------------- Prompt

def context_for_news(slot: datetime, feed_titles: list[tuple]) -> dict:
    """Prompt-Kontext: gesprochene Stunde + geordnete Schlagzeilen."""
    slot = orchestrate._vienna(slot)
    return {"hour": slot.hour % 12 or 12, "items": _format_items(feed_titles)}


def generate_news(ctx: dict) -> str:
    """Bulletin-Text via Gemma (Reasoning: max_tokens hoch, nur content).

    8192 statt der Break-2048: Der News-Task (mehrere Meldungen
    uebersetzen + ordnen) denkt LAenger, als 4096 hergeben - On-Air-
    Fund 18.12. 23:00: Das Reasoning schluettelte am Weltblock das
    Budget auf, der Bulletin-Text endete mitten im Satz ("Meanwhile,
    in ..."), TTS sprach den halben Text, Musik lief einfach weiter.
    chat() wirft seit M0.5.3h bei finish_reason=length, deshalb ist
    ein zu kleines Budget hier laut statt stumm.
    """
    from src import hostlines
    text = hostlines.chat(
        persona.news_system_prompt(ctx.get("station_name", "")),
        persona.news_user_prompt(ctx), max_tokens=8192)
    log.info("News-Bulletin (%d Uhr): %s", ctx.get("hour"), text[:80])
    return text


# ---------------------------------------------------------------- Validate

# Ein sendbares Bulletin endet auf Satzzeichen (. ! ?), ggf. gefolgt von
# schliessenden Anfuehrungszeichen/Klammern.
_TERMINAL_END = re.compile(r"[.!?][\"'\u201d\u2019)]*\s*$")


def _ends_terminal(text: str) -> bool:
    return bool(_TERMINAL_END.search(text or ""))


def validate_news(text: str, recent_lines: list[str],
                  max_chars: int = NEWS_MAX_CHARS) -> tuple[bool, str]:
    """Bulletin-Validierung: Laenge, kein Markdown/URL, keine Wiederholung."""
    text = (text or "").strip().strip('"').strip()
    if not text:
        return False, "leer"
    if len(text) < NEWS_MIN_CHARS:
        return False, f"zu kurz ({len(text)} < {NEWS_MIN_CHARS})"
    if len(text) > max_chars:
        return False, f"zu lang ({len(text)} > {max_chars})"
    if any(tok in text for tok in ("*", "#", "[", "]", "http://",
                                   "https://", "www.")):
        return False, "Markdown/URL-Reste"
    if persona.PROJECT_NAME.lower() in text.lower():
        # SPEC 0: Der Projektname ist NIE der Sendername - ein Bulletin,
        # das ihn nennt, ist FALSCH, egal wie der Sender heissen wird.
        return False, "Projektname on air (SPEC 0)"
    if not _ends_terminal(text):
        # M0.5.3h: Ein Bulletin, das mitten im Satz aufhoert, ist
        # abgeschnitten (Gemma-Budget) - genau das lief 18.12. 23:00
        # on air ("Meanwhile, in ..." -> Musik). Letzte Verteidigung,
        # falls finish_reason fehlt oder ein anderer Pfad liefert.
        return False, "endet mitten im Satz (Truncation)"
    if text.lower() in [r.lower() for r in recent_lines]:
        return False, "exakte Wiederholung"
    if recent_lines and voice._has_repeat_ngram(text, recent_lines):
        return False, "5-Wort-Wiederholung"
    return True, "ok"


# ---------------------------------------------------------------- Render

def render_news(slot: datetime, ctx: dict, recent_lines: list[str],
                 ledger, state_dir: str, onair_dir: str,
                 max_chars: int = NEWS_MAX_CHARS) -> dict | None:
    """Ein Bulletin schreiben, rendern, sendefertig ablegen.

    None = verworfen (Aufrufer schreibt failed-Marker). Dauer-Fenster
    bewusst weiter als bei Breaks (15-75 s, Ziel 42-50 s laut Prompt).
    """
    from src import audio, tts

    text = generate_news(ctx)
    ok, why = validate_news(text, recent_lines, max_chars)
    if not ok:
        log.warning("News-Bulletin %s verworfen: %s (%r)", slot, why,
                    text[:80])
        return None

    day = slot.date().isoformat()
    rel = os.path.join("voice", day, f"{slot.strftime('%H%M')}_{NEWS_TYPE}")
    wav_out = os.path.join(state_dir, "voice", "raw", rel + ".wav")
    mp3_out = os.path.join(onair_dir, rel + ".mp3")

    tts.synthesize(text, wav_out)
    dur = voice.wav_duration_s(wav_out)
    if dur is None or not (NEWS_CLIP_MIN_S <= dur <= NEWS_CLIP_MAX_S):
        log.warning("News-Clip %s unplausibel (%ss) -> verworfen",
                    slot, dur)
        return None
    audio.voice_chain(wav_out, mp3_out)
    ledger.add_line(text, kind=NEWS_TYPE)
    return {"status": "rendered", "type": NEWS_TYPE,
            "slot": slot.isoformat(), "text": text,
            "clip": os.path.join("/onair", rel + ".mp3"),
            "duration_s": round(dur, 1), "pushed": False}


def push_news(marker: dict, queue_id: str = "news") -> None:
    """Clip in eine Voice-Queue (news = unterbricht exakt; M0.5.2d:
    queue_id="breaks" fuer die Album-Schonung - track_sensitive, die
    News laufen dann am Song-Rand statt mitten in den Epik)."""
    from src import queue
    queue.push_clip(marker["clip"], queue_id=queue_id)


def news_track_protection(now: datetime, formats_cfg: dict | None,
                          state_dir: str, conf: dict) -> tuple[str, float]:
    """Album-Schonung fuer den News-Push (M0.5.2d).

    Nur Shows mit news_defer: true in formats.yaml (Album-/Progshows)
    und nur mit bekannter Restlaufzeit des laufenden Tracks:
      "exact"  Restlaufzeit <= 45 s oder keine Truth: exakter Push
               (SPEC 1.1 - News treffen die volle Stunde)
      "defer"  Rest <= album_defer_max_s: Push in die BREAKS-Queue
               (track_sensitive) - die News laufen am Song-Rand,
               maximal album_defer_max_s spaeter, OHNE den Epik
               anzuschneiden
      "skip"   Rest laenger: diese Stunde ohne News (SPEC 0: Fehler =
               Musik laeuft weiter - lieber keine News als 15 Minuten
               mitten in "Echoes" schneiden)
    Standard-Verhalten ohne Flag/Truth/Plan bleibt exakt.
    """
    if not formats_cfg:
        return "exact", 0.0
    from src import orchestrate, schedule, voice as voicemod
    from src import truth as truthmod
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        return "exact", 0.0
    truth_state = truthmod.load_truth(state_dir)
    flat = orchestrate._flatten(plan)
    remaining = truthmod.remaining_s(flat, truth_state, now)
    if remaining is None:
        return "exact", 0.0
    win = voicemod._slot_window(plan, truth_state, now, now)
    fmt = ((formats_cfg.get("formats") or {}).get(win.get("format"))
           or {})
    if not fmt.get("news_defer"):
        return "exact", 0.0
    if remaining <= NEWS_BOUNDARY_EPS_S:
        return "exact", 0.0
    if remaining <= conf["album_defer_max_s"]:
        return "defer", remaining
    return "skip", remaining


# ---------------------------------------------------------------- Tick

def news_tick(now: datetime, station_cfg: dict, state_dir: str,
              onair_dir: str, ledger, fetcher=None,
              formats_cfg: dict | None = None) -> None:
    """Minuten-Job fuer main.py: faellige Pushes und Renders abarbeiten.

    PUSHES ZUERST (M0.5.2c5-Lektion): Der Push kostet Millisekunden und
    darf nie hinter einen teuren Render ruecken. Renders brauchen keine
    Plan-Datei - News laufen auch ohne gebauten Musiktag.

    M0.5.2d: ALBUM-SCHONUNG. Shows mit news_defer: true (formats.yaml)
    muessen die vollen Stunden nicht mitten in einen langen Track
    schneiden: news_track_protection() entscheidet am Push zwischen
    exakt (Standard, SPEC 1.1), Song-Rand (breaks-Queue) und Skip.
    """
    now = orchestrate._vienna(now)
    conf = news_conf(station_cfg)
    fetch = fetcher or fetch_headlines

    # 1) Push im Slot/Grace-Fenster (dringend: JETZT faellig)
    for slot, marker in due_news_push(
            now, conf, lambda s: voice.read_marker(state_dir, NEWS_TYPE, s)):
        mode, rem = news_track_protection(now, formats_cfg, state_dir, conf)
        if mode == "skip":
            # M0.5.2d: Der Epik laeuft noch zu lang - diese Stunde ohne
            # News, statt 15 Minuten mitten in den Track zu schneiden.
            log.info("News %s uebersprungen (Album-Schonung): Track "
                     "laeuft noch %.0f s", slot, rem)
            marker["status"] = "skipped"
            voice.write_marker(state_dir, NEWS_TYPE, slot, marker)
            continue
        queue_id = "breaks" if mode == "defer" else "news"
        try:
            push_news(marker, queue_id=queue_id)
        except Exception as exc:  # noqa: BLE001 - retry naechster Tick
            log.warning("News-Push %s fehlgeschlagen (%s), retry naechster "
                        "Tick", slot, exc)
            continue
        marker["pushed"] = True
        marker["pushed_at"] = orchestrate._vienna(
            datetime.now()).isoformat()
        if mode == "defer":
            marker["deferred_queue"] = queue_id
            voice.write_marker(state_dir, NEWS_TYPE, slot, marker)
            log.info("News %s auf den Album-Rand verschoben (Track laeuft "
                     "noch %.0f s, breaks-Queue, am Song-Rand on air)",
                     slot, rem)
        else:
            voice.write_marker(state_dir, NEWS_TYPE, slot, marker)
            log.info("News %s on air via Queue (%.1f s)", slot,
                     marker.get("duration_s", 0.0))

    # 2) Render im Lead-Fenster (RSS holen, Gemma schreiben, S2 sprechen)
    for slot in due_news_render(
            now, conf, lambda s: voice.read_marker(state_dir, NEWS_TYPE, s)):
        if not S.NEWS_FEEDS:
            # Jakobs Regel (18.12.): NEWS_FEEDS in .env ist die EINZIGE
            # Quelle, es gibt keinen Code-Default - ohne Eintrag gibt es
            # keine News. Ein Warn-Log je faelligem Slot reicht (kein
            # Minuten-Spam, kein Marker, nichts zu pushen).
            log.warning("News %s uebersprungen: NEWS_FEEDS nicht "
                        "konfiguriert (.env)", slot)
            return
        try:
            feed_titles = fetch(S.NEWS_FEEDS, conf["num_items"])
        except Exception as exc:  # noqa: BLE001 - unmarkiert: Retry
            log.warning("News-Feeds %s fehlgeschlagen (%s), retry naechster "
                        "Tick", slot, exc)
            continue
        if not feed_titles:
            log.warning("News %s: keine Schlagzeilen aus den Feeds, retry "
                        "naechster Tick", slot)
            continue
        recent = (ledger.recent_lines(12)
                  if hasattr(ledger, "recent_lines") else [])
        ctx = context_for_news(slot, feed_titles)
        ctx["station_name"] = persona.speakable_station_name(station_cfg)
        try:
            marker = render_news(slot, ctx, recent, ledger,
                                 state_dir, onair_dir,
                                 max_chars=conf["max_chars"])
        except Exception as exc:  # noqa: BLE001 - unmarkiert: Retry
            log.warning("News-Render %s fehlgeschlagen (%s), retry naechster "
                        "Tick", slot, exc)
            continue
        if marker is None:
            voice.write_marker(state_dir, NEWS_TYPE, slot,
                               {"status": "failed", "type": NEWS_TYPE,
                                "slot": slot.isoformat(), "pushed": False})
        else:
            voice.write_marker(state_dir, NEWS_TYPE, slot, marker)


# ---------------------------------------------------------------- Probe

def render_probe(station_cfg: dict | None = None,
                 out_path: str | None = None,
                 now: datetime | None = None,
                 state_dir: str | None = None,
                 fetcher=None) -> tuple[str, str]:
    """Ein voller News-Zyklus on demand (Probe, NIE on air).

    Feeds -> Gemma -> S2-Pro -> ffmpeg. KEIN Queue-Push, KEIN Marker,
    KEIN Ledger-Eintrag: Der laufende Betrieb bleibt unberuehrt (nur der
    llama.cpp-Modell-Swap auf vm-intelligence wird geteilt - die Probe
    laedt Gemma/S2, genau wie ein echter Render). Validierung wird nur
    geloggt, nicht durchgesetzt: Eine Probe soll auch anhoerbar sein,
    wenn sie knapp zu kurz oder zu lang gerietet.

    Rueckgabe: (bulletin_text, mp3_pfad).
    """
    from src import audio, tts
    if not S.NEWS_FEEDS:
        raise RuntimeError("NEWS_FEEDS nicht konfiguriert (.env) - "
                           "News sind deaktiviert")
    now = orchestrate._vienna(now or datetime.now())
    conf = news_conf(station_cfg)
    fetch = fetcher or fetch_headlines
    feed_titles = fetch(S.NEWS_FEEDS, conf["num_items"])
    if not feed_titles:
        raise RuntimeError("keine Schlagzeilen aus den Feeds "
                           "(alle tot oder leer)")
    ctx = context_for_news(now, feed_titles)
    ctx["station_name"] = persona.speakable_station_name(station_cfg)
    text = generate_news(ctx)
    ok, why = validate_news(text, [])
    if not ok:
        log.warning("Probe-Bulletin waere on air verworfen: %s", why)
    if out_path is None:
        out_path = os.path.join(
            S.STATE_DIR, "probes",
            f"news_{now.strftime('%Y%m%d_%H%M%S')}.mp3")
    state = state_dir or S.STATE_DIR
    rel = os.path.join("probes", f"news_{now.strftime('%Y%m%d_%H%M%S')}")
    wav_out = os.path.join(state, "voice", "raw", rel + ".wav")
    tts.synthesize(text, wav_out)
    audio.voice_chain(wav_out, out_path)
    dur = voice.wav_duration_s(wav_out)
    log.info("News-Probe: %.1f s -> %s", dur or 0.0, out_path)
    return text, out_path
