"""News-Job v2 (Slot-Logik v2, M0.5.4, SPEC 1.5/4.4).

Nachrichten laufen IMMER zwischen x:00:00 und x:00:59:

  Fall A (Grace-Treffer): Eine Songgrenze liegt in der x:00-Minute ->
  die News starten exakt dort. Nichts wird geschnitten; die Clips gehen
  in die breaks-Queue (track_sensitive) und laufen am Songrand.

  Fall B (Punkt-Interrupt): Keine Grenze in der Minute -> exakt um
  x:00:00 mit kurzem Fade (~2 s, .liq-Transition to_news) in die news-
  Queue (track_sensitive=false). Der unterbrochene Song wird GEMERKT
  (Position am Fade-Ende) und nach dem Bulletin fortgesetzt (kurzes
  Fade-In) - AUSSER: (a) Rest <= 30 s -> Rest verworfen (music.skip
  waehrend der News, der naechste Song kommt direkt), (b) Programm-
  wechsel zur Stunde -> keine Fortsetzung, die neue Show startet
  (Skip wie (a), SPEC 1.5).

Das Bulletin ist kein ein Clip mehr: Die Blöcke (Austria/Europe/
World) werden als GETRENNTE Clips gerendert, die Stimme alterniert
logisch - IMMER News-Host 1 zuerst, dann 2, 1, 2 ... egal welche und
wie viele Bloecke existieren; jede Stunde beginnt neu mit Host 1
(Jakobs Entscheidung 18.12.2026). Das News-Intro (frueher Chime, eine
statische Datei von Jakob) laeuft vor dem ersten Block.

Alle Dauern (Intro + Bloecke) gehen exakt in die Playout-Uhr
(src/clock.py, Insertion am Push) - das Stunden-Intro dahinter wird
damit vorausberechenbar.

News_defer/Album-Schonung ist ENTFERNT (abgesegnt): News werden
erzwungen, Interrupt + Resume machen den Eingriff ertraeglich.
Fehler = diese Stunde hat keine News, Musik laeuft weiter (SPEC 0).
"""

import html
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from config import S
from src import orchestrate, persona, voice

log = logging.getLogger("radiomatically.news")

NEWS_TYPE = "news"
WINJUMP_TYPE = "winjump"   # M0.5.10: Standalone-Fenstererzwingung
ENFORCE_WINDOW_MAX_S = 600  # so lange nach x:00 wird ohne News erzwungen
DEFAULT_RENDER_LEAD_MIN = 10
RECENT_NEWS_WINDOW_H = 6.0   # Story-Dedupe-Fenster: so lange zaehlt eine
                             # gesendete Meldung als "alt" fuer den Prompt
                             # (M0.5.7); 36 h wuerden den Abend aushungern
DEFAULT_FIRST_HOUR = 6     # News 06:00-23:00; nachts Autopilot ohne News
DEFAULT_LAST_HOUR = 23
NEWS_MIN_CHARS = 150       # Zeit-Check + 3-4 Kurzmeldungen (gesamt)
NEWS_MAX_CHARS = 900       # ~42-50 s Sprache (SPEC 4.4)
BLOCK_MIN_CHARS = 40       # je Block (Zeit-Check faellt in Block 1)
BLOCK_MAX_CHARS = 500
NEWS_CLIP_MIN_S = 15.0     # Gesamt-Fenster (Intro + Bloecke)
NEWS_CLIP_MAX_S = 75.0
BLOCK_CLIP_MIN_S = 3.0     # je Block-Clip
BLOCK_CLIP_MAX_S = 45.0
DEFAULT_MIN_REST_RESUME_S = 30   # 30-Sekunden-Regel (SPEC 1.5)
DEFAULT_PRE_PUSH_S = 60.0
SKIP_SETTLE_S = 2.0        # nach Interrupt-Push: Queue uebernehmen lassen
RENDER_STALE_S = 900
FEED_TIMEOUT_S = 15
FEED_UA = ("radiomatically/0.5 (+homelab radio; "
           "github.com/Jakobgab/radiomatically)")
FEED_USER_AGENT = FEED_UA
BLOCK_SEP = "%%%"          # Trennzeile zwischen den Bulletin-Teilen


# ---------------------------------------------------------------- Config

def news_conf(station_cfg: dict | None) -> dict:
    """News-Einstellungen aus station.yaml mit Defaults (SPEC 4.7/1.5)."""
    cfg = station_cfg or {}
    anchors = cfg.get("hour_anchors") or {}
    news = cfg.get("news") or {}
    first = int(news.get("first_hour", DEFAULT_FIRST_HOUR))
    last = int(news.get("last_hour", DEFAULT_LAST_HOUR))
    return {
        "lead": int(anchors.get("news_render_lead_min",
                                 DEFAULT_RENDER_LEAD_MIN)) * 60,
        "hours": set(range(min(first, last), max(first, last) + 1)),
        "max_chars": int(news.get("max_chars", NEWS_MAX_CHARS)),
        "num_items": int(news.get("num_items") or S.NEWS_NUM_ITEMS),
        "intro_clip": str(news.get("intro_clip") or ""),
        "min_rest_resume_s": float(news.get("min_rest_resume_s",
                                            DEFAULT_MIN_REST_RESUME_S)),
        "pre_push_s": float(news.get("pre_push_s", DEFAULT_PRE_PUSH_S)),
    }


# ---------------------------------------------------------------- Slots

def _planned_hour(day, hour_abs: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour_abs % 24, 0,
                    tzinfo=orchestrate.TZ) + timedelta(days=hour_abs // 24)


def due_news_hours(now: datetime, conf: dict, state_dir: str) -> list:
    """Stunden, deren Bulletin JETZT gerendert werden muss (Lead-Fenster
    vor der vollen Stunde)."""
    now = orchestrate._vienna(now)
    out = []
    for h_abs in (now.hour, now.hour + 1):
        slot = _planned_hour(orchestrate.sende_day(now), h_abs)
        if slot.hour not in conf["hours"]:
            continue
        if not (slot - timedelta(seconds=conf["lead"] + 120) <= now
                <= slot + timedelta(seconds=60)):
            continue
        marker = voice.read_marker(state_dir, NEWS_TYPE, slot)
        if marker and marker.get("status") in ("rendered", "pushed",
                                               "skipped", "failed"):
            continue
        if voice._rendering_fresh(marker, now):
            continue
        out.append(slot)
    return out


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
    anderen Feeds liefern trotzdem Material. Label = Domain,
    Block = block_for_url (Drei-Block-Format). Cross-Feed-Dedupe
    (casefold, zuerst liefernder Feed behaelt).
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


def context_for_news(slot: datetime, feed_titles: list[tuple],
                     recent_news: list[str] | None = None) -> dict:
    """Prompt-Kontext: gesprochene Stunde + geordnete Schlagzeilen +
    bereits gesendete Storys.

    recent_news (M0.5.7, On-Air-Fund 18.12.2026): Die News-Bloecke der
    letzten Stunden aus dem Ledger. Grund: Feeds liefern ueber Stunden
    dieselben Storys; ohne dieses Wissen erzaehlt Gemma die Top-Story
    der letzten Stunde nach, story-eigene Wortfolgen ("off the coast
    of Lampedusa") kollidieren mit der 5-Gramm-Validierung, und das
    Bulletin wird verworfen (18 UND 19 Uhr hintereinander). Der Prompt
    verbietet die Nacherzaehlung jetzt Generator-seitig; die
    Validierung bleibt als Backstop scharf.
    """
    slot = orchestrate._vienna(slot)
    return {"hour": slot.hour % 12 or 12,
            "items": _format_items(feed_titles),
            "already_reported": [str(t) for t in (recent_news or [])]}


def generate_bulletin(ctx: dict) -> str:
    """Bulletin-Rohtext via Gemma (Reasoning: max_tokens hoch, nur content).

    8192 statt der Break-2048: Der News-Task (mehrere Meldungen
    uebersetzen + ordnen) denkt LAenger, als 4096 hergeben - On-Air-
    Fund 18.12. 23:00: Das Reasoning schluettelte am Weltblock das
    Budget auf, der Bulletin-Text endete mitten im Satz. chat() wirft
    bei finish_reason=length, ein zu kleines Budget ist laut statt
    stumm.
    """
    from src import hostlines
    text = hostlines.chat(
        persona.news_system_prompt(ctx.get("station_name", "")),
        persona.news_user_prompt(ctx), max_tokens=8192)
    log.info("News-Bulletin (%d Uhr): %s", ctx.get("hour"), text[:80])
    return text


# --------------------------------------------------------------- Blocks

def split_blocks(text: str) -> list[str]:
    """Bulletin in seine Teile zerlegen (Trenner: Zeile '%%%')."""
    parts = []
    for raw in re.split(r"(?m)^\s*%%%\s*$", text or ""):
        part = raw.strip().strip('"').strip()
        if part:
            parts.append(part)
    return parts


def _ends_terminal(text: str) -> bool:
    return bool(re.search(r"[.!?][\"'\u201d\u2019)]*\s*$", text or ""))


def validate_block(text: str, recent_lines: list[str],
                   max_chars: int = BLOCK_MAX_CHARS,
                   min_chars: int = BLOCK_MIN_CHARS) -> tuple[bool, str]:
    """Validierung eines Bulletin-Blocks (v2: je Clip)."""
    if len(text) < min_chars:
        return False, f"zu kurz ({len(text)} < {min_chars})"
    if len(text) > max_chars:
        return False, f"zu lang ({len(text)} > {max_chars})"
    if any(tok in text for tok in ("*", "#", "[", "]", "http://",
                                   "https://", "www.", BLOCK_SEP)):
        return False, "Markdown/URL-Reste"
    if persona.PROJECT_NAME.lower() in text.lower():
        return False, "Projektname on air (SPEC 0)"
    if not _ends_terminal(text):
        return False, "endet mitten im Satz (Truncation)"
    # M0.5.9: Exakt-/N-Gramm-Vergleich ohne die bewusst gleichbleiben-
    # den Floskeln (Sign-off, Zeitcheck-Opener) - der letzte Block
    # JEDES Bulletins endet auf dieselbe Sign-off-Zeile und kollidierte
    # sonst garantiert mit der letzten News im Validierungs-Set
    # (On-Air-Fund 18.12.2026: nach der ersten erfolgreichen News des
    # Tages scheiterte jedes Folge-Bulletin am letzten Block). Story-
    # Inhalt bleibt scharf geprueft.
    fixed = voice.strip_fixed_phrases(text)
    fixed_recent = [voice.strip_fixed_phrases(r) for r in recent_lines]
    if fixed and fixed.lower() in [r.lower() for r in fixed_recent]:
        return False, "exakte Wiederholung"
    if fixed_recent and voice._has_repeat_ngram(fixed, fixed_recent):
        return False, "5-Wort-Wiederholung"
    return True, "ok"


def validate_news(blocks: list[str], recent_lines: list[str],
                  max_chars: int = NEWS_MAX_CHARS) -> tuple[bool, str]:
    """Bulletin-Gesamt-Validierung (Laenge, Satzende je Block)."""
    if not blocks:
        return False, "leer"
    total = sum(len(b) for b in blocks)
    if total < NEWS_MIN_CHARS:
        return False, f"zu kurz gesamt ({total} < {NEWS_MIN_CHARS})"
    if total > max_chars:
        return False, f"zu lang gesamt ({total} > {max_chars})"
    for i, b in enumerate(blocks):
        ok, why = validate_block(b, recent_lines)
        if not ok:
            return False, f"Block {i + 1}: {why}"
    return True, "ok"


def assign_hosts(blocks: list[str], host_pair: tuple) -> list[str]:
    """Logische Alternierung: IMMER Host 1 zuerst, dann 2, 1, 2 ...
    egal welche Bloecke existieren (SPEC 1.5)."""
    return [host_pair[i % 2] for i in range(len(blocks))]


# ---------------------------------------------------------------- Render

def render_news_blocks(blocks: list[str], hosts: list[str], slot: datetime,
                       state_dir: str, onair_dir: str,
                       station_cfg: dict | None) -> list[dict]:
    """Bloecke einzeln rendern: TTS mit je Host-Referenz -> ffmpeg-16-LUFS.

    Rueckgabe [{text, clip, duration_s, host}]; wirft bei TTS/ffmpeg-
    Fehler (Aufrufer: unmarkiert = Retry).
    """
    from src import audio, tts
    day = slot.date().isoformat()
    out = []
    for i, (text, host) in enumerate(zip(blocks, hosts)):
        rel = os.path.join("voice", day,
                           f"{slot.strftime('%H%M')}_{NEWS_TYPE}_b{i + 1}")
        wav_out = os.path.join(state_dir, "voice", "raw", rel + ".wav")
        mp3_out = os.path.join(onair_dir, rel + ".mp3")
        tts.synthesize(text, wav_out,
                       speaker_ref=voice.speaker_ref_for(station_cfg,
                                                         host, state_dir))
        dur = voice.wav_duration_s(wav_out)
        if dur is None or not (BLOCK_CLIP_MIN_S <= dur <= BLOCK_CLIP_MAX_S):
            raise RuntimeError(
                f"News-Block {i + 1} unplausibel ({dur}s)")
        audio.voice_chain(wav_out, mp3_out)
        out.append({"text": text, "host": host,
                    "clip": os.path.join("/onair", rel + ".mp3"),
                    "duration_s": round(dur, 1)})
    return out


def news_intro_clip(station_cfg: dict | None, onair_dir: str,
                    duration_fn=None) -> tuple[str | None, float]:
    """Statisches News-Intro (frueher Chime; Jakobs Produktion, SPEC 1.5).
    None = nicht konfiguriert/Datei fehlt -> Bulletin ohne Intro."""
    from src import clock as clockmod
    name = news_conf(station_cfg)["intro_clip"]
    if not name:
        return None, 0.0
    rel = os.path.join("imaging", name)
    path = os.path.join(onair_dir, rel)
    if not os.path.exists(path):
        log.warning("News-Intro-Clip fehlt: %s (Bulletin ohne Intro)",
                    path)
        return None, 0.0
    dur = (duration_fn or clockmod.clip_duration_s)(path)
    if not dur or dur <= 0:
        return None, 0.0
    return os.path.join("/onair", rel), dur


def _news_slot_for(state_dir: str, station_cfg: dict, slot: datetime,
                   onair_dir: str, intro_dur: float,
                   blocks_dur: float) -> dict:
    """News-Slot + Resume-/Skip-Entscheidung aus der Playout-Uhr (SPEC 1.5).

    Rueckgabe: {mode, at, idx, rest_s, resume, program_change, jump_to,
    jump_songs, early_s}. Wird beim RENDER berechnet (die Uhr ist
    deterministisch; zwischen :50 und :00 verschiebt die Wahrheit
    Grenzen nur um Sekunden - der Push waehlt die Queue danach, die
    track_sensitive-Queue nimmt die echte Grenze).

    M0.5.10 FENSTER-ZWANG (Jakob 18.12.2026: "die Programmfenster sind
    heilig"): Ein Programmwechsel wird NUR noch am echten Fensterstart
    (Wanduhr-Stunde mit plan-maessigem start_hour) erkannt und
    ERZWUNGEN. Wenn die Kette noch im Altfenster haengt, springt der
    Push an den ersten Song des Zielfensters (jump_to): M3U-Schnitt,
    uebersprungene Songs = jump_songs. Die Kette im Zielfenster (oder
    dahinter) ist ein FRUEH-Verstoss (early_s > 0): runtime nicht
    reparierbar, nur Messung - die Build-Seite (F-Fuellung, daybuild)
    ist die Antwort darauf. Mid-Window-Wechsel der Kette (alte
    Klammer-Logik) loesen KEINEN Programmstart mehr aus.
    """
    from src import clock as clockmod
    from src import schedule, truth as truthmod
    day = orchestrate.sende_day(slot)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        return {"mode": "interrupt", "at": slot, "idx": None,
                "rest_s": 0.0, "resume": False, "program_change": False,
                "jump_to": None, "jump_songs": 0, "early_s": 0.0}
    flat = orchestrate._flatten(plan)
    truth_state = truthmod.load_truth(state_dir)
    clock = clockmod.build_clock(state_dir, plan, truth_state, station_cfg)
    if clock is None:
        return {"mode": "interrupt", "at": slot, "idx": None,
                "rest_s": 0.0, "resume": False, "program_change": False,
                "jump_to": None, "jump_songs": 0, "early_s": 0.0}
    # Zielfenster = Fenster, das plan-maessig zu dieser Stunde startet
    target_win = next((w for w in plan.get("windows", [])
                       if int(w.get("start_hour") or -1) == slot.hour), None)
    jump_to, jump_songs, early_s = None, 0, 0.0
    program_change = False
    if target_win is not None:
        jump_to = next((i for i, (_t0, _t1, _s, w) in enumerate(flat)
                        if (w or {}).get("key") == target_win.get("key")),
                       None)
    ns = clockmod.news_slot(clock, slot)
    if ns["mode"] == "boundary":
        idx = ns["idx"]
        if target_win is not None:
            nxt = (flat[idx + 1][3] or {}) \
                if idx is not None and 0 <= idx + 1 < len(flat) else {}
            if jump_to is None:
                log.warning("News %s: Fenster %s startet, ist aber leer - "
                             "Fenster-Zwang nicht moeglich", slot,
                             target_win.get("key"))
            elif nxt.get("key") == target_win.get("key"):
                # Kette steht schon am Fensterstart (oder dahinter)
                if idx + 1 != jump_to:
                    early_s = max(
                        0.0, (slot - clock.start(jump_to)).total_seconds())
                    log.warning("News %s: FRUEH-Verstoss, Fenster %s "
                                "startete %.0f s vor der Wanduhr - nicht "
                                "reparierbar, nur Messung", slot,
                                target_win.get("key"), early_s)
                else:
                    program_change = True       # Klammer: Cut unnoetig
            else:
                program_change = True
                jump_songs = jump_to - idx - 1 if idx is not None else 0
        return {"mode": "boundary", "at": ns["at"], "idx": ns["idx"],
                "rest_s": 0.0, "resume": False,
                "program_change": program_change,
                "jump_to": jump_to if program_change else None,
                "jump_songs": jump_songs, "early_s": round(early_s, 1)}
    idx = ns.get("idx")
    rest = float(ns.get("rest_s") or 0.0)
    if target_win is not None:
        cur = (flat[idx][3] or {}) \
            if idx is not None and 0 <= idx < len(flat) else {}
        nxt = (flat[idx + 1][3] or {}) \
            if idx is not None and 0 <= idx + 1 < len(flat) else {}
        if jump_to is None:
            log.warning("News %s: Fenster %s startet, ist aber leer - "
                        "Fenster-Zwang nicht moeglich", slot,
                        target_win.get("key"))
        elif cur.get("key") == target_win.get("key"):
            # Der laufende Song gehoert schon zum Zielfenster: Der Start
            # war frueher als die Wanduhr -> messen, nicht reparieren.
            early_s = max(0.0,
                          (slot - clock.start(jump_to)).total_seconds())
            log.warning("News %s: FRUEH-Verstoss, Fenster %s laeuft "
                        "bereits (seit %.0f s) - nicht reparierbar, nur "
                        "Messung", slot, target_win.get("key"), early_s)
        elif nxt.get("key") == target_win.get("key") and idx + 1 == jump_to:
            program_change = True               # Klammer: Cut unnoetig
        elif nxt.get("key") == target_win.get("key"):
            early_s = max(0.0,
                          (slot - clock.start(jump_to)).total_seconds())
            log.warning("News %s: FRUEH-Verstoss, Fenster %s laeuft "
                        "bereits (seit %.0f s) - nicht reparierbar, nur "
                        "Messung", slot, target_win.get("key"), early_s)
        else:
            # Kette haengt im Altfenster: NEUES PROGRAMM ERZWINGEN
            program_change = True
            jump_songs = jump_to - idx - 1 if idx is not None else 0
    resume = (not program_change
              and rest > news_conf(station_cfg)["min_rest_resume_s"])
    return {"mode": "interrupt", "at": slot, "idx": idx, "rest_s": rest,
            "resume": resume, "program_change": program_change,
            "jump_to": jump_to if program_change else None,
            "jump_songs": jump_songs, "early_s": round(early_s, 1)}


def render_news_job(slot: datetime, station_cfg: dict, state_dir: str,
                    onair_dir: str, ledger, now: datetime,
                    fetcher=None) -> dict:
    """Ein komplettes Bulletin-Set schreiben, rendern, Slot berechnen.

    Wirft bei Feed-/LLM-/TTS-Fehlern (Aufrufer laesst den Marker am
    "rendering" haengen? Nein: Status zurueck auf geplant fuer den
    Retry). Validierungsfehler -> failed-Marker (kein Retry, SPEC 0).
    """
    from src import clock as clockmod
    conf = news_conf(station_cfg)
    fetch = fetcher or fetch_headlines
    if not S.NEWS_FEEDS:
        # Jakobs Regel (18.12.): NEWS_FEEDS in .env ist die EINZIGE
        # Quelle, ohne Eintrag keine News - aber die Stunde bekommt einen
        # Skip-Marker, damit das Stunden-Intro (das an den News haengt)
        # trotzdem planbar ist (Anker = volle Stunde).
        voice.write_marker(state_dir, NEWS_TYPE, slot,
                           {"status": "skipped", "type": NEWS_TYPE,
                            "slot": slot.isoformat(),
                            "target": slot.isoformat(),
                            "reason": "NEWS_FEEDS nicht konfiguriert",
                            "pushed": False})
        log.warning("News %s uebersprungen: NEWS_FEEDS nicht "
                    "konfiguriert (.env)", slot)
        return {}
    feed_titles = fetch(S.NEWS_FEEDS, conf["num_items"])
    if not feed_titles:
        raise RuntimeError("keine Schlagzeilen aus den Feeds")
    recent_news = (ledger.recent_lines(12, window_h=RECENT_NEWS_WINDOW_H,
                                       kind=NEWS_TYPE)
                   if hasattr(ledger, "recent_lines") else [])
    ctx = context_for_news(slot, feed_titles, recent_news=recent_news)
    ctx["station_name"] = persona.speakable_station_name(station_cfg)
    host1, host2 = voice.news_host_ids(station_cfg)
    raw = generate_bulletin(ctx)
    blocks = split_blocks(raw)
    recent = (ledger.recent_lines(12)
              if hasattr(ledger, "recent_lines") else [])
    ok, why = validate_news(blocks, recent, max_chars=conf["max_chars"])
    if not ok:
        log.warning("News-Bulletin %s verworfen: %s (%r)", slot, why,
                    raw[:80])
        voice.write_marker(state_dir, NEWS_TYPE, slot,
                           {"status": "failed", "type": NEWS_TYPE,
                            "slot": slot.isoformat(),
                            "target": slot.isoformat(),
                            "reason": why, "pushed": False})
        return {}
    hosts = assign_hosts(blocks, (host1, host2))
    rendered = render_news_blocks(blocks, hosts, slot, state_dir,
                                  onair_dir, station_cfg)
    for r in rendered:
        ledger.add_line(r["text"], kind=NEWS_TYPE, host=r["host"])
    intro_clip, intro_dur = news_intro_clip(station_cfg, onair_dir)
    total = intro_dur + sum(r["duration_s"] for r in rendered)
    if not (NEWS_CLIP_MIN_S <= total <= NEWS_CLIP_MAX_S):
        log.warning("News-Gesamtlaenge %s unplausibel (%.1f s) -> "
                    "verworfen", slot, total)
        voice.write_marker(state_dir, NEWS_TYPE, slot,
                           {"status": "failed", "type": NEWS_TYPE,
                            "slot": slot.isoformat(),
                            "target": slot.isoformat(),
                            "reason": f"Gesamtlaenge {total:.0f}s unplausibel",
                            "pushed": False})
        return {}
    ns = _news_slot_for(state_dir, station_cfg, slot, onair_dir,
                        intro_dur, total)
    marker = {"status": "rendered", "type": NEWS_TYPE,
              "slot": slot.isoformat(), "target": ns["at"].isoformat(),
              "mode": ns["mode"], "idx": ns["idx"],
              "rest_s": round(ns["rest_s"], 1), "resume": ns["resume"],
              "program_change": ns["program_change"],
              "jump_to": ns.get("jump_to"),
              "jump_songs": int(ns.get("jump_songs") or 0),
              "early_s": ns.get("early_s", 0.0),
              "blocks": rendered, "intro_clip": intro_clip,
              "intro_dur": round(intro_dur, 1),
              "total_dur": round(total, 1), "pushed": False}
    voice.write_marker(state_dir, NEWS_TYPE, slot, marker)
    log.info("News %s gerendert: %d Bloecke (Hosts %s), %.1f s, Modus %s",
             slot, len(rendered), hosts, total, ns["mode"])
    if ns["program_change"]:
        log.info("Fenster-Zwang %s: neue Show ab flat[%s], %d Songs "
                 "uebersprungen", slot, ns.get("jump_to"),
                 int(ns.get("jump_songs") or 0))
    elif ns.get("early_s"):
        log.warning("News %s: FRUEH-Verstoss (%.0f s) gemessen", slot,
                    float(ns.get("early_s") or 0))
    return marker


# ---------------------------------------------------------------- Push

def _push_news_set(marker: dict, queue_id: str,
                   outro_clip: str | None = None) -> None:
    """Outro-Zeile + Intro + Block-Clips in der Reihenfolge in die
    Queue (FIFO): Der Outro+News-Block ist EIN unteilbarer Block, die
    Outro-Zeile spricht direkt vor dem Bulletin (v2.1)."""
    from src import queue
    if outro_clip:
        queue.push_clip(outro_clip, queue_id=queue_id)
    if marker.get("intro_clip"):
        queue.push_clip(marker["intro_clip"], queue_id=queue_id)
    for b in marker.get("blocks") or []:
        queue.push_clip(b["clip"], queue_id=queue_id)


def _news_push_due(marker: dict, now: datetime, conf: dict) -> tuple:
    """(due, late): Push-Fenster je Modus (SPEC 1.5).

    boundary: Queue-Eintrag vor dem Rand (pre_push_s), nach dem Rand
    kein Push mehr (der Clip laeuft sonst am FALSCHEN, naechsten Rand).
    interrupt: exakt zur vollen Stunde, bis x:00:59 (Grace-Minute).
    """
    target = orchestrate._vienna(datetime.fromisoformat(marker["target"]))
    if marker.get("mode") == "boundary":
        return (target - timedelta(seconds=conf["pre_push_s"]) <= now
                <= target + timedelta(seconds=15),
                now > target + timedelta(seconds=15))
    return (target <= now <= target + timedelta(seconds=59),
            now > target + timedelta(seconds=59))


def _skip_rest_now() -> None:
    """Rest des unterbrochenen Songs verwerfen: music.skip waehrend der
    News - die (eingefrorene) Playlist-Quelle springt auf den naechsten
    Track, nach dem Bulletin startet er direkt (keine 2-Rest-Sekunden)."""
    from src import queue
    time.sleep(SKIP_SETTLE_S)
    queue.skip_source("music")


# ----------------------------------------------------- Fenster-Zwang (M0.5.10)

def _window_jump(slot: datetime, marker: dict, now: datetime,
                 state_dir: str, onair_dir: str, skip: bool) -> dict:
    """Fensterstart ERZWINGEN (M0.5.10): M3U auf das Sprungziel
    (jump_to) schneiden, Wahrheit an der projektiven Startzeit des
    Zielfensters verankern. skip=True (Interrupt): zusaetzlich den
    laufenden Song abschneiden, damit das neue Programm direkt nach
    dem Bulletin startet; skip=False (Boundary): der alte Song endet
    am Songrand, das neue Programm folgt dem Block.

    Rueckgabe: Marker-Felder ({'window_jump': True, 'jumped_to': T,
    'jumped_from': idx}) fuer den News-Marker."""
    from src import schedule, truth as truthmod
    day = orchestrate.sende_day(slot)
    plan = schedule.load_plan(state_dir, day)
    flat = orchestrate._flatten(plan) if plan else []
    jump_to = int(marker.get("jump_to"))
    idx = marker.get("idx")
    block_dur = (float(marker.get("total_dur") or 0)
                 + float(marker.get("outro_dur") or 0))
    # Projektive Startzeit des neuen Fensters: Block-Start + Block-Dauer
    # (ohne Song-Rest - resume gibt es am Fensterstart nie).
    start_at = orchestrate._vienna(
        datetime.fromisoformat(marker["target"])) \
        + timedelta(seconds=block_dur)
    n_lines = truthmod.cut_playlist_to(flat, jump_to, onair_dir)
    truthmod.jump_anchor(now, state_dir, jump_to, start_at,
                         jumped_from=idx)
    log.info("FENSTER-ZWANG %s: M3U auf %d Zeilen geschnitten, Anker auf "
             "flat[%s] (Start ~%s), %d Songs des Altfensters verworfen",
             slot, n_lines, jump_to, start_at.strftime("%H:%M:%S"),
             int(marker.get("jump_songs") or 0))
    fields = {"window_jump": True, "jumped_to": jump_to,
              "jumped_from": idx}
    if skip:
        try:
            _skip_rest_now()
            fields["skipped_rest"] = True
        except Exception as exc:  # noqa: BLE001 - Musik laeuft weiter
            log.warning("music.skip beim Fenster-Sprung fehlgeschlagen "
                        "(%s) - alter Song spielt nach dem Bulletin aus",
                        exc)
    return fields


def _enforce_window_start(now: datetime, station_cfg: dict,
                          state_dir: str, onair_dir: str) -> None:
    """Standalone-Fenstererzwingung (M0.5.10): Startet um eine
    Fensterstart-Stunde das neue Programm AUCH DANN, wenn die News
    ausgefallen sind (failed/skipped) oder nie gerendert wurden.
    Der Sprung (M3U-Cut + music.skip) laeuft um x:00 - ohne Bulletin.
    Idempotent ueber den winjump-Marker; laeuft NUR in News-Stunden
    (02:00 macht der Swap-Job, main.py)."""
    from src import clock as clockmod
    from src import schedule, truth as truthmod
    conf = news_conf(station_cfg)
    if now.hour not in conf["hours"]:
        return
    slot = _planned_hour(orchestrate.sende_day(now), now.hour)
    if not (slot <= now <= slot + timedelta(seconds=ENFORCE_WINDOW_MAX_S)):
        return
    marker = voice.read_marker(state_dir, NEWS_TYPE, slot)
    if marker and marker.get("status") in ("rendered", "pushed",
                                          "rendering", "planned") \
            and now <= slot + timedelta(seconds=60):
        return          # News (oder ihr Sprung) kommen noch / kamen;
                        # nach x:01 sind planned/rendering tot -> erzwingen
    if voice.read_marker(state_dir, WINJUMP_TYPE, slot):
        return          # schon erzwungen (oder als unmoeglich vermerkt)
    plan = schedule.load_plan(state_dir, orchestrate.sende_day(slot))
    if not plan:
        return
    flat = orchestrate._flatten(plan)
    target_win = next((w for w in plan.get("windows", [])
                       if int(w.get("start_hour") or -1) == slot.hour), None)
    if target_win is None:
        return          # keine Fensterstart-Stunde
    jump_to = next((i for i, (_t0, _t1, _s, w) in enumerate(flat)
                    if (w or {}).get("key") == target_win.get("key")), None)
    if jump_to is None:
        voice.write_marker(state_dir, WINJUMP_TYPE, slot,
                           {"status": "empty", "type": WINJUMP_TYPE,
                            "slot": slot.isoformat(), "pushed": True,
                            "reason": "Zielfenster leer"})
        log.warning("Fenster-Zwang %s: Fenster %s ist LEER - Programm "
                    "startet nicht (Formate justieren)", slot,
                    target_win.get("key"))
        return
    truth_state = truthmod.load_truth(state_dir)
    clock = clockmod.build_clock(state_dir, plan, truth_state, station_cfg)
    playing = clock.playing_at(now) if clock else None
    idx = playing[0] if playing else None
    if idx is None or not (0 <= idx < len(flat)):
        voice.write_marker(state_dir, WINJUMP_TYPE, slot,
                           {"status": "unknown", "type": WINJUMP_TYPE,
                            "slot": slot.isoformat(), "pushed": True,
                            "reason": "Playout-Uhr weiss nicht, was "
                                      "laeuft"})
        log.warning("Fenster-Zwang %s: Playout-Uhr weiss nicht, was "
                    "laeuft - kein Sprung", slot)
        return
    cur_win = flat[idx][3] or {}
    if cur_win.get("key") == target_win.get("key") or idx >= jump_to:
        voice.write_marker(state_dir, WINJUMP_TYPE, slot,
                           {"status": "early", "type": WINJUMP_TYPE,
                            "slot": slot.isoformat(), "pushed": True,
                            "reason": "Kette bereits im Zielfenster "
                                      "(Frueh-Verstoss)"})
        log.warning("Fenster-Zwang %s: Kette laeuft bereits in %s - "
                    "Frueh-Verstoss, nichts zu erzwingen", slot,
                    target_win.get("key"))
        return
    from src import queue
    n_lines = truthmod.cut_playlist_to(flat, jump_to, onair_dir)
    truthmod.jump_anchor(now, state_dir, jump_to,
                         now + timedelta(seconds=SKIP_SETTLE_S),
                         jumped_from=idx)
    try:
        time.sleep(SKIP_SETTLE_S)
        queue.skip_source("music")
        skipped = True
    except Exception as exc:  # noqa: BLE001
        log.warning("Fenster-Zwang %s: music.skip fehlgeschlagen (%s) - "
                    "alter Song spielt aus", slot, exc)
        skipped = False
    voice.write_marker(state_dir, WINJUMP_TYPE, slot,
                       {"status": "jumped", "type": WINJUMP_TYPE,
                        "slot": slot.isoformat(), "pushed": True,
                        "jumped_to": jump_to, "jumped_from": idx,
                        "jump_songs": jump_to - idx - 1,
                        "skipped": skipped,
                        "reason": (None if marker is None
                                   else marker.get("reason"))})
    log.info("FENSTER-ZWANG %s (ohne News): M3U auf %d Zeilen geschnitten,"
             " Anker auf flat[%s], %d Songs uebersprungen, Skip=%s",
             slot, n_lines, jump_to, jump_to - idx - 1, skipped)


# ---------------------------------------------------------------- Tick

def news_tick(now: datetime, station_cfg: dict, state_dir: str,
              onair_dir: str, ledger, fetcher=None,
              formats_cfg: dict | None = None,
              dispatch=None) -> None:
    """10-Sekunden-Job fuer main.py: faellige Pushes und Renders.

    PUSHES ZUERST (M0.5.2c5-Lektion). Renders ueber `dispatch` (main.py:
    Worker-Thread) - der :50-Render (RSS + Gemma + 2-3x S2 + ffmpeg,
    inkl. Kaltswap bis ~5 min) darf nie einen faelligen Push blocken.
    """
    from src import clock as clockmod
    now = orchestrate._vienna(now)
    conf = news_conf(station_cfg)
    dispatch = dispatch or (lambda key, fn: fn())
    day = orchestrate.sende_day(now)
    day_iso = None

    # 1) Pushes: gerenderte Bulletins im Ziel-Fenster
    for h_abs in (now.hour, now.hour + 1):
        slot = _planned_hour(day, h_abs)
        marker = voice.read_marker(state_dir, NEWS_TYPE, slot)
        if not (marker and marker.get("status") == "rendered"
                and not marker.get("pushed")):
            continue
        due, late = _news_push_due(marker, now, conf)
        if not due or late:
            if late:
                marker["status"] = "skipped"
                marker["reason"] = "Ziel-Fenster verpasst (x:00-x:01)"
                voice.write_marker(state_dir, NEWS_TYPE, slot, marker)
                log.info("News %s verfallen: Ziel-Fenster verpasst",
                         slot)
            continue
        queue_id = "breaks" if marker.get("mode") == "boundary" else "news"
        # v2.1: gerenderte Outro-Zeile der ENDENDEN Show laeuft als
        # erster Clip des Blocks (unteilbar); fehlt sie, kommt der
        # Block ohne (News pusht nie auf das Outro wartend).
        outro_marker = voice.read_marker(state_dir, "outro", slot)
        outro_clip, outro_dur = None, 0.0
        if (outro_marker and outro_marker.get("status") == "rendered"
                and outro_marker.get("clip")):
            outro_clip = outro_marker["clip"]
            outro_dur = float(outro_marker.get("duration_s") or 0)
        else:
            outro_marker = None
        try:
            _push_news_set(marker, queue_id, outro_clip=outro_clip)
        except Exception as exc:  # noqa: BLE001 - retry naechster Tick
            log.warning("News-Push %s fehlgeschlagen (%s), retry",
                        slot, exc)
            continue
        day_iso = marker.get("day") or orchestrate.sende_day(slot).isoformat()
        # Bei Interrupt MIT Resume laeuft nach dem Block noch der Rest
        # des unterbrochenen Songs, bevor die naechste Grenze kommt: die
        # Uhr-Insertion muss ihn mitzaehlen, sonst liegen alle Folge-
        # Grenzen um rest_s zu frueh (Rolling-Kette, Intro-Ziel).
        block_dur = (float(marker.get("total_dur") or 0) + outro_dur
                     + (float(marker.get("rest_s") or 0)
                        if marker.get("resume") else 0.0))
        try:
            clockmod.add_insertion(
                state_dir, day_iso, f"{slot.strftime('%H%M')}_{NEWS_TYPE}",
                int(marker.get("idx") or 0),
                block_dur, NEWS_TYPE,
                f"outro+news {marker.get('mode')}")
        except Exception as exc:  # noqa: BLE001 - Uhr darf Push nie fressen
            log.warning("Uhr-Insertion News %s fehlgeschlagen (%s)",
                        slot, exc)
        marker["outro_dur"] = round(outro_dur, 1)
        if outro_marker is not None:
            outro_marker["status"] = "pushed"
            outro_marker["pushed"] = True
            outro_marker["pushed_at"] = now.isoformat()
            voice.write_marker(state_dir, "outro", slot, outro_marker)
        if queue_id == "news" and not marker.get("resume"):
            # 30-Sekunden-Regel oder Fenster-Zwang: Rest/Song verwerfen,
            # der naechste Track (neue Show bzw. naechstes Element) startet
            # direkt nach dem Bulletin.
            # M0.5.10 Fenster-Zwang: Bei program_change mit Sprungdistanz
            # > 0 zunaechst M3U schneiden + Anker setzen, DANN erst
            # skippen (der Skip muss auf das geschnittene Zielfenster
            # zeigen). Idempotenz: Standalone-Erzwingung (winjump-Marker)
            # hat evtl. schon geschnitten.
            if (marker.get("program_change")
                    and int(marker.get("jump_songs") or 0) > 0
                    and not voice.read_marker(state_dir, WINJUMP_TYPE,
                                              slot)):
                try:
                    marker.update(_window_jump(slot, marker, now,
                                               state_dir, onair_dir,
                                               skip=True))
                except Exception as exc:  # noqa: BLE001 - News trotzdem
                    log.warning("Fenster-Sprung %s fehlgeschlagen (%s) - "
                                "Kette laeuft weiter", slot, exc)
            else:
                try:
                    _skip_rest_now()
                    marker["skipped_rest"] = True
                except Exception as exc:  # noqa: BLE001
                    log.warning("music.skip nach News-Interrupt fehlge- "
                                "schlagen (%s) - Rest spielt nach dem "
                                "Bulletin aus", exc)
        elif (marker.get("program_change")
                and int(marker.get("jump_songs") or 0) > 0
                and not voice.read_marker(state_dir, WINJUMP_TYPE, slot)):
            # Boundary am Fensterstart: Cut VOR dem Rand (kein Skip,
            # der alte Song endet dort natuerlich), Wahrheit an die
            # projektive Startzeit des neuen Fensters.
            try:
                marker.update(_window_jump(slot, marker, now,
                                           state_dir, onair_dir,
                                           skip=False))
            except Exception as exc:  # noqa: BLE001 - News trotzdem
                log.warning("Fenster-Sprung %s fehlgeschlagen (%s) - "
                            "Kette laeuft weiter", slot, exc)
        marker["status"] = "pushed"
        marker["pushed"] = True
        marker["pushed_at"] = now.isoformat()
        voice.write_marker(state_dir, NEWS_TYPE, slot, marker)
        log.info("News %s on air via %s-Queue (%.1f s, Modus %s, Resume=%s)",
                 slot, queue_id, float(marker.get("total_dur") or 0),
                 marker.get("mode"), bool(marker.get("resume")))

    # 1b) Fenster-Zwang (M0.5.10): Ist um eine Fensterstart-Stunde KEIN
    #     Bulletin unterwegs (failed/skipped/nie gerendert), startet das
    #     neue Programm trotzdem - Cut + Skip ohne News.
    try:
        _enforce_window_start(now, station_cfg, state_dir, onair_dir)
    except Exception as exc:  # noqa: BLE001 - Erzwingung darf nie fressen
        log.warning("Fenster-Zwang %s fehlgeschlagen (%s)", now, exc)

    # 2) Renders im Lead-Fenster (RSS -> Gemma -> S2 je Block -> ffmpeg)
    for slot in due_news_hours(now, conf, state_dir):
        marker = voice.read_marker(state_dir, NEWS_TYPE, slot)
        m = marker or {}
        m.update({"status": "rendering", "type": NEWS_TYPE,
                  "slot": slot.isoformat(), "pushed": False,
                  "dispatched_at": now.isoformat()})
        voice.write_marker(state_dir, NEWS_TYPE, slot, m)

        def job(slot=slot):
            try:
                render_news_job(slot, station_cfg, state_dir, onair_dir,
                                ledger, orchestrate._vienna(
                                    datetime.now()), fetcher)
            except Exception as exc:  # noqa: BLE001 - Retry naechster Tick
                log.warning("News-Render %s fehlgeschlagen (%s), retry",
                            slot, exc)
                m0 = voice.read_marker(state_dir, NEWS_TYPE, slot)
                if m0 and m0.get("status") == "rendering":
                    m0["status"] = "planned"
                    voice.write_marker(state_dir, NEWS_TYPE, slot, m0)

        dispatch(f"{day.isoformat()}:{slot.strftime('%H%M')}:{NEWS_TYPE}",
                 job)


# ---------------------------------------------------------------- Probe

def render_probe(station_cfg: dict | None = None,
                 out_path: str | None = None,
                 now: datetime | None = None,
                 state_dir: str | None = None,
                 fetcher=None) -> tuple[str, str]:
    """Ein voller News-Zyklus on demand (Probe, NIE on air).

    Feeds -> Gemma -> S2-Pro je Block (beide News-Hosts abwechselnd) ->
    ffmpeg -16 LUFS. KEIN Queue-Push, KEIN Marker, KEIN Ledger-Eintrag:
    Der laufende Betrieb bleibt unberuehrt (nur der llama.cpp-Modell-
    Swap wird geteilt). Validierung wird nur geloggt, nicht durchgesetzt.

    Rueckgabe: (bulletin_text_mit_Trennern, mp3_pfad).
    """
    from src import audio, tts
    from src import clock as clockmod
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
    raw = generate_bulletin(ctx)
    blocks = split_blocks(raw)
    ok, why = validate_news(blocks, [])
    if not ok:
        log.warning("Probe-Bulletin waere on air verworfen: %s", why)
    host1, host2 = voice.news_host_ids(station_cfg)
    hosts = assign_hosts(blocks, (host1, host2))
    state = state_dir or S.STATE_DIR
    if out_path is None:
        out_path = os.path.join(
            S.STATE_DIR, "probes",
            f"news_{now.strftime('%Y%m%d_%H%M%S')}.mp3")
    day = now.date().isoformat()
    merged = []
    for i, (text, host) in enumerate(zip(blocks, hosts)):
        rel = os.path.join("probes",
                           f"news_{now.strftime('%Y%m%d_%H%M%S')}_b{i + 1}")
        wav_out = os.path.join(state, "voice", "raw", rel + ".wav")
        tts.synthesize(text, wav_out,
                       speaker_ref=voice.speaker_ref_for(station_cfg,
                                                         host, state))
        merged.append((wav_out, text, host))
        log.info("Probe-Block %d/%d (Host %s): %s", i + 1, len(blocks),
                 host, text[:60])
    # Preview-Output = erster Block als MP3 (anhoerbar), Text zeigt alles
    audio.voice_chain(merged[0][0], out_path)
    dur = voice.wav_duration_s(merged[0][0])
    log.info("News-Probe: %d Bloecke, Block 1 = %.1f s -> %s",
             len(blocks), dur or 0.0, out_path)
    return "\n%%%\n".join(b[1] for b in merged), out_path