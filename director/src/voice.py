"""Host-Break-Job v2 (Slot-Logik v2, M0.5.4, SPEC 1.5).

Die komplette alte Minuten-Mechanik (Lead-6-Fenster, Push-Grace,
Album-Deferral, Stacking-Guard) ist ENTFERNT (abgesegnt 18.12.2026).
An ihre Stelle tritt die Playout-Uhr (src/clock.py): Weil die
Tages-Playlist deterministisch vorausberechenbar ist, wird fuer jeden
Slot der TATSAECHLICHE Zeitpunkt exakt berechnet - die Songgrenze, die
der Planzeit am naechsten liegt (Fenster +-1 Minute, spaeter gewinnt bei
Gleichstand, nie spaeter als +10 Minuten, sonst entfaellt der Slot).

Slots:

  intro          am Anfang jedes Stunden-Slots, IMMER exakt nach den
                 News (Anker = News-Ende; im Resume-Fall nach dem
                 fortgesetzten Song). Reihenfolge on air: Host-Zeile ->
                 statischer Programm-Intro-Clip -> Song (Jakobs
                 Entscheidung 18.12.2026). Der Clip ertont auch bei
                 Shows OHNE Host-Zeile (Autopilot), dann allein.
  backannounce   Planminute voice.slots.backannounce (:25)
  outro          Planminute voice.slots.outro (:57)

  Dazu einmal je Sende-Tag der Programmanfang 02:00 (Overnight-Start,
  ohne News): der Clip an der ersten Grenze des neuen Tags.

Die KI bekommt die exakt berechnete Playout-Uhr-Zeit (auf die Minute
gerundet) UND die Songs, die real davor/danach laufen (aus der Uhr,
nicht aus der Plan-Rechnung). Hosts sind zentral konfigurierbar
(station.yaml `hosts:`), Aufloesung: Show-Override je Aufgabe ->
Show-Default -> Stations-Default; jede Zeile wird im Ledger attribuiert
(zwei Prompt-Sichten: eigene Phrasen + thematisch ueber alle Hosts),
Running Gags zaehlt das Ledger (max. 1x pro Sendung, SPEC 1.5).

Pushes laufen IMMER VOR Renders im Tick (M0.5.2c5-Lektion); Renders
laufen ueber `dispatch` (main.py: Worker-Thread), damit teure
Gemma/S2-Rendertouren nie einen faelligen Push blocken. Der Dispatch
schreibt einen "rendering"-Marker mit Zeitstempel (Neustart-Rueckfall:
aelter als 15 min = erneut dispatchen).

Fehler = Ansage wird uebersprungen, Musik laeuft weiter (Jakobs
Redundanz-Verzicht, SPEC 0). Dieses Modul ist Sandbox-testbar:
Netzwerk-Teile werden lazy importiert bzw. injiziert.
"""

import json
import logging
import os
from datetime import date, datetime, timedelta

from src import orchestrate, persona

log = logging.getLogger("radiomatically.voice")

BREAK_TYPES = ("intro", "backannounce", "outro")
DEFAULT_SLOT_MINUTES = {"backannounce": 25, "outro": 57}
DEFAULT_LEAD_MIN = 6
DEFAULT_QUIET_HOURS = (23, 0, 1)
DEFAULT_MAX_CHARS = 320
DEFAULT_SLOT_WINDOW_S = 60.0
DEFAULT_MAX_LATE_S = 600.0
DEFAULT_PRE_PUSH_S = 60.0
MIN_CHARS = 40
CLIP_MIN_S = 2.0
CLIP_MAX_S = 45.0
DAY_START_HOUR = 2          # Programmanfang 02:00 (Overnight, ohne News)
DAY_START_PUSH_MIN = 30     # Push-Fenster nach 02:00
RENDER_STALE_S = 900        # "rendering"-Marker aelter = erneut versuchen


# ---------------------------------------------------------------- Config

def voice_conf(station_cfg: dict | None) -> dict:
    """Voice-Einstellungen aus station.yaml mit Defaults (SPEC 4.7/1.5).

    voice.slots: Planminuten der fixen Slots (intro sitzt am Stunden-
    Anfang nach den News und hat keine Planminute mehr).
    """
    cfg = (station_cfg or {}).get("voice") or {}
    slots = cfg.get("slots") or {}
    default_breaks = cfg.get("default_breaks") or list(BREAK_TYPES)
    lead_min = cfg.get("render_lead_min", DEFAULT_LEAD_MIN)
    max_late_min = cfg.get("max_late_min", DEFAULT_MAX_LATE_S / 60)
    return {
        "slots": {t: int(slots.get(t, m))
                  for t, m in DEFAULT_SLOT_MINUTES.items()},
        "default_breaks": {t for t in BREAK_TYPES if t in default_breaks},
        "lead": int(lead_min) * 60,
        "max_chars": int(cfg.get("max_chars", DEFAULT_MAX_CHARS)),
        "quiet": set(int(h) for h in (cfg.get("quiet_hours")
                                      or DEFAULT_QUIET_HOURS)),
        "window_s": float(cfg.get("slot_window_s", DEFAULT_SLOT_WINDOW_S)),
        "max_late_s": float(max_late_min) * 60,
        "pre_push_s": float(cfg.get("pre_push_s", DEFAULT_PRE_PUSH_S)),
        "program_intro_clip": str(cfg.get("program_intro_clip") or ""),
    }


# ---------------------------------------------------------------- Hosts

def hosts_conf(station_cfg: dict | None) -> dict:
    """Host-Definitionen aus station.yaml (v2, SPEC 1.5)."""
    h = (station_cfg or {}).get("hosts") or {}
    return {
        "definitions": h.get("definitions") or {},
        "default_host": str(h.get("default_host") or ""),
        "news_hosts": [str(x) for x in (h.get("news_hosts") or [])],
    }


def host_def(station_cfg: dict | None, host_id: str) -> dict:
    """Definition eines Hosts (leer, wenn unbekannt: Env-Default-Stimme)."""
    defs = hosts_conf(station_cfg)["definitions"]
    return defs.get(host_id) or {}


def resolve_host(station_cfg: dict | None, formats_cfg: dict | None,
                 fmt_key: str, task: str) -> str:
    """Aufloesung Aufgabe -> Host: Show-Override je Aufgabe ->
    Show-Default-Host -> Stations-Default-Host (SPEC 1.5)."""
    fmt = ((formats_cfg or {}).get("formats") or {}).get(fmt_key) or {}
    override = (fmt.get("hosts") or {}).get(task)
    if override:
        return str(override)
    show_default = fmt.get("host")
    if show_default:
        return str(show_default)
    return hosts_conf(station_cfg)["default_host"]


def news_host_ids(station_cfg: dict | None) -> tuple[str, str]:
    """(News-Host 1, News-Host 2) - identisch erlaubt; Fallback: Host."""
    h = hosts_conf(station_cfg)
    pair = (h["news_hosts"] + [h["default_host"], h["default_host"]])[:2]
    return pair[0], pair[1]


def speaker_ref_for(station_cfg: dict | None, host_id: str) -> str | None:
    """Clone-Referenz des Hosts; None/leer = Engine-Default (Env)."""
    return (host_def(station_cfg, host_id).get("speaker_ref") or None)


def running_gags(station_cfg: dict | None, host_id: str) -> list[str]:
    return [str(g) for g in (host_def(station_cfg, host_id)
                             .get("running_gags") or [])]


# ---------------------------------------------------------------- Show

def show_after(flat: list, idx: int) -> dict:
    """Fenster des ersten Songs NACH einer Grenze (der Slot gehoert ihm)."""
    if 0 <= idx + 1 < len(flat):
        return flat[idx + 1][3] or {}
    if flat:
        return flat[-1][3] or {}
    return {}


def allowed_break_types(formats_cfg: dict | None, flat: list,
                        idx_next: int, conf: dict,
                        hour: int) -> set:
    """Break-Typen, die die Show am Slot erlaubt (Show-Politik M0.5.2d).

    Kaskade: format.breaks (formats.yaml) -> station default_breaks ->
    ohne aufloesbare Show: Quiet-Hours-Fallback.
    """
    win = show_after(flat, idx_next)
    fkey = win.get("format") or ""
    fmt = ((formats_cfg or {}).get("formats") or {}).get(fkey) or {}
    breaks = fmt.get("breaks")
    if breaks is not None:
        out = {t for t in BREAK_TYPES if t in breaks}
        if len(out) != len(breaks):
            log.warning("Show %s: unbekannte Break-Typen in breaks (%s), "
                         "erlaubt bleiben %s", fkey, breaks, sorted(out))
        return out
    if not fkey:
        return {"outro"} if hour in conf["quiet"] \
            else set(conf["default_breaks"])
    return set(conf["default_breaks"])


# ---------------------------------------------------------------- Zeit

def round_minute(dt: datetime) -> datetime:
    """Auf die Minute runden (gesprochene Zeit, SPEC 1.5)."""
    dt = orchestrate._vienna(dt)
    base = dt.replace(second=0, microsecond=0)
    return base + timedelta(minutes=1) if dt.second >= 30 else base


def spoken_time(dt: datetime) -> str:
    """Uhrzeit als Spreche-Anhalt: '3:05 in the afternoon'."""
    dt = orchestrate._vienna(dt)
    h, m = dt.hour, dt.minute
    if 5 <= h < 12:
        part = "in the morning"
    elif 12 <= h < 17:
        part = "in the afternoon"
    elif 17 <= h < 22:
        part = "in the evening"
    else:
        part = "at night"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {part}"


def _song_line(s: dict) -> str:
    return f"{s.get('artist', '?')} - {s.get('title', '?')}"


# ---------------------------------------------------------------- Kontext

def context_for_break(flat: list, target: datetime, idx: int, btype: str,
                      host_id: str = "",
                      ledger_digest: str = "",
                      gags: list | None = None,
                      program_start: bool = False) -> dict:
    """Prompt-Kontext fuer einen Slot an der Grenze nach Song idx.

    past/upcoming sind die Songs, die REAL davor/danach laufen (aus der
    Playout-Uhr, nicht aus der Plan-Rechnung). next_show nur am echten
    Fensterwechsel (M0.5.2c6-Lektion). program_start trifft nur auf
    intro zu: True = Willkommensgruß, False = kurze Fortsetzungszeile
    (KEINE neue Vorstellung, wenn das Programm nur weiterlaeuft).
    """
    target = orchestrate._vienna(target)
    win = show_after(flat, idx)
    cur_win = (flat[idx][3] or {}) if 0 <= idx < len(flat) else win

    def songs(rng):
        return [_song_line(flat[i][2]) for i in rng if 0 <= i < len(flat)]

    if btype == "backannounce":
        past = songs(range(idx - 1, idx + 1))
        upcoming = songs(range(idx + 1, idx + 3))
    elif btype == "outro":
        past = songs([idx])
        upcoming = songs(range(idx + 1, idx + 3))
    else:                                   # intro: ohne past
        past = []
        upcoming = songs(range(idx + 1, idx + 3))

    next_show = ""
    if btype == "outro" and win.get("key") != cur_win.get("key"):
        next_show = win.get("format_name", "")
    return {
        "type": btype,
        "time": spoken_time(round_minute(target)),
        "show": win.get("format_name", ""),
        "daypart": win.get("key", ""),
        "vibe": win.get("mood", ""),
        "past": past,
        "upcoming": upcoming,
        "next_show": next_show,
        "program_start": bool(program_start),
        "host": host_id,
        "gags": list(gags or []),
        "ledger_digest": ledger_digest,
    }


def usable_gags(ledger, station_cfg: dict | None, host_id: str,
                show_key: str, day_iso: str) -> list[str]:
    """Running Gags, die in dieser Sendung noch frei sind (max. 1x pro
    Sendung, Jakobs Entscheidung 18.12.2026)."""
    out = []
    for gag in running_gags(station_cfg, host_id):
        if not ledger.gag_used_in_show(gag, show_key, day_iso):
            out.append(gag)
    return out


def detect_gags(ledger, station_cfg: dict | None, host_id: str,
                text: str, show_key: str, day_iso: str) -> None:
    """Eingesetzte Gags buchen (Substring-Erkennung; paraphrasierte
    Einsaetze bleiben unentdeckt = Gag bleibt frei, sichere Richtung)."""
    low = (text or "").lower()
    for gag in running_gags(station_cfg, host_id):
        if gag.lower() in low:
            ledger.record_gag_use(gag, show_key, day_iso)


# ---------------------------------------------------------------- Validate

def _words(line: str) -> list[str]:
    return [w for w in "".join(ch.lower() if ch.isalnum() else " "
                               for ch in line).split() if w]


def _has_repeat_ngram(line: str, recent: list[str], n: int = 5) -> bool:
    """True, wenn eine 5-Wort-Folge der Line in einer neuenen Line vorkam."""
    lw = _words(line)
    grams = {" ".join(lw[i:i + n]) for i in range(max(len(lw) - n + 1, 0))}
    for other in recent:
        ow = _words(other)
        for i in range(max(len(ow) - n + 1, 0)):
            if " ".join(ow[i:i + n]) in grams:
                return True
    return False


def validate_line(line: str, ctx: dict, recent_lines: list[str],
                  max_chars: int = DEFAULT_MAX_CHARS) -> tuple[bool, str]:
    """Skript-Validierung (SPEC 4.2): ungueltige Zeilen werden verworfen."""
    text = (line or "").strip().strip('"').strip()
    if not text:
        return False, "leer"
    if len(text) < MIN_CHARS:
        return False, f"zu kurz ({len(text)} < {MIN_CHARS})"
    if len(text) > max_chars:
        return False, f"zu lang ({len(text)} > {max_chars})"
    if any(tok in text for tok in ("*", "#", "[", "]", "http://",
                                   "https://", "www.")):
        return False, "Markdown/URL-Reste"
    low = text.lower()
    if persona.PROJECT_NAME.lower() in low:
        # SPEC 0: Der Projektname ist NIE der Sendername - gehoert nicht
        # on air, egal wie der Host heisst.
        return False, "Projektname on air (SPEC 0)"

    def mentions(s: str) -> bool:
        # Treffer = Titel oder Artist (casefold, anfaengliche Artikel egal)
        cand = [part.strip().lower() for part in s.split(" - ")]
        return any(c and c in low for c in cand)

    if ctx["type"] == "backannounce" and not any(mentions(p)
                                                  for p in ctx["past"]):
        return False, "kein Bezug auf gespielte Songs"
    if ctx["type"] == "intro" and not (
            mentions(f"x - {ctx['show']}") or
            any(mentions(u) for u in ctx["upcoming"])):
        return False, "kein Bezug auf Show/kommende Songs"
    if ctx["type"] == "outro" and not (
            (ctx["next_show"] and ctx["next_show"].lower() in low) or
            any(mentions(u) for u in ctx["upcoming"])):
        return False, "kein Bezug auf naechste Show"
    if text.lower() in [r.lower() for r in recent_lines]:
        return False, "exakte Wiederholung"
    if recent_lines and _has_repeat_ngram(text, recent_lines):
        return False, "5-Wort-Wiederholung"
    return True, "ok"


# ---------------------------------------------------------------- Marker

def _marker_path(state_dir: str, btype: str, slot: datetime) -> str:
    day = slot.date().isoformat()
    return os.path.join(state_dir, "voice", day,
                        f"{slot.strftime('%H%M')}_{btype}.json")


def read_marker(state_dir: str, btype: str, slot: datetime) -> dict | None:
    p = _marker_path(state_dir, btype, slot)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return None


def write_marker(state_dir: str, btype: str, slot: datetime,
                 marker: dict) -> None:
    p = _marker_path(state_dir, btype, slot)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(marker, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def _rendering_fresh(marker: dict | None, now: datetime) -> bool:
    """"rendering"-Marker junger als RENDER_STALE_S -> nicht neu losschicken
    (Neustart mitten im Render faellt nach Ablauf auf Retry zurueck)."""
    if not marker or marker.get("status") != "rendering":
        return False
    try:
        d = datetime.fromisoformat(marker.get("dispatched_at"))
        return (orchestrate._vienna(now) - d).total_seconds() < RENDER_STALE_S
    except (TypeError, ValueError):
        return False


def wav_duration_s(path: str) -> float | None:
    """WAV-Dauer per stdlib (S2 liefert 16 bit / 44.1 kHz)."""
    import wave
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:  # noqa: BLE001 - keine WAV = Finger weg
        return None


# ------------------------------------------------------- Programm-Intro-Clip

def program_clip_for(station_cfg: dict | None, formats_cfg: dict | None,
                     fmt_key: str, onair_dir: str,
                     duration_fn=None) -> tuple[str | None, float]:
    """Statischer Programm-Intro-Clip der Show (Jakobs Produktion).

    Kaskade: format.intro_clip (formats.yaml) -> station
    voice.program_intro_clip. Ablage: <onair>/imaging/<name>.
    None = kein Clip (nicht konfiguriert oder Datei fehlt) - der Slot
    laeuft dann ohne Clip weiter. Rueckgabe (Queue-Pfad, Dauer in s).
    """
    fmt = ((formats_cfg or {}).get("formats") or {}).get(fmt_key) or {}
    name = str(fmt.get("intro_clip")
               or voice_conf(station_cfg)["program_intro_clip"] or "")
    if not name:
        return None, 0.0
    rel = os.path.join("imaging", name)
    path = os.path.join(onair_dir, rel)
    if not os.path.exists(path):
        log.warning("Programm-Intro-Clip fehlt: %s (Slot laeuft ohne)",
                    path)
        return None, 0.0
    dur = (duration_fn or _clip_duration)(path)
    if not dur or dur <= 0:
        return None, 0.0
    return os.path.join("/onair", rel), dur


def _clip_duration(path: str) -> float | None:
    from src import clock as clockmod
    return clockmod.clip_duration_s(path)


# ---------------------------------------------------------------- Render

def render_break(btype: str, planned: datetime, target: datetime,
                 ctx: dict, recent_lines: list[str], ledger, state_dir: str,
                 onair_dir: str,
                 speaker_ref: str | None = None) -> dict | None:
    """Eine Host-Line schreiben, rendern, sendefertig ablegen.

    None = verworfen (Aufrufer schreibt failed-Marker). Die gesprochene
    Zeit im Kontext ist die berechnete Playout-Uhr-Zeit (gerundet).
    """
    from src import audio, hostlines, tts          # Netzwerk-Teile, lazy

    text = hostlines.generate_break(btype, ctx)
    ok, why = validate_line(text, ctx, recent_lines)
    if not ok:
        log.warning("Host-Line %s %s verworfen: %s (%r)", btype, planned,
                    why, text[:80])
        return None

    day = planned.date().isoformat()
    rel = os.path.join("voice", day,
                       f"{planned.strftime('%H%M')}_{btype}")
    wav_out = os.path.join(state_dir, "voice", "raw", rel + ".wav")
    mp3_out = os.path.join(onair_dir, rel + ".mp3")

    tts.synthesize(text, wav_out, speaker_ref=speaker_ref)
    dur = wav_duration_s(wav_out)
    if dur is None or not (CLIP_MIN_S <= dur <= CLIP_MAX_S):
        log.warning("Host-Clip %s %s unplausibel (%ss) -> verworfen",
                    btype, planned, dur)
        return None
    audio.voice_chain(wav_out, mp3_out)
    ledger.add_line(text, kind=btype, host=ctx.get("host", ""))
    return {"status": "rendered", "type": btype,
            "slot": planned.isoformat(), "target": target.isoformat(),
            "text": text, "clip": os.path.join("/onair", rel + ".mp3"),
            "duration_s": round(dur, 1), "pushed": False}


def push_break(marker: dict) -> None:
    """Clip in die Liquidsoap-Break-Queue (track_sensitive=true)."""
    from src import queue
    queue.push_clip(marker["clip"], queue_id="breaks")


# ---------------------------------------------------------------- Push

def _insert_clock(state_dir: str, day_iso: str, key: str, idx: int,
                  duration_s: float, kind: str, note: str = "") -> None:
    """Clip in die Playout-Uhr einplanen: alles Danach verschiebt sich
    (Dauer minus nominaler Crossfade). Uhr-Fehler fressen nie den Push."""
    from src import clock as clockmod
    try:
        clockmod.add_insertion(state_dir, day_iso, key, idx, duration_s,
                               kind, note)
    except Exception as exc:  # noqa: BLE001
        log.warning("Uhr-Insertion %s fehlgeschlagen (%s)", key, exc)


def _push_intro_clips(marker: dict, state_dir: str, day_iso: str,
                      station_cfg: dict, formats_cfg: dict | None,
                      onair_dir: str) -> bool:
    """Nach der Host-Zeile: der statische Programm-Intro-Clip in die-
    selbe breaks-Queue (FIFO: Host-Zeile -> Clip -> Song, abgesegnt).
    Show ohne Host-Zeile (clip_only): der Clip allein."""
    from src import queue
    idx = int(marker.get("idx", 0))
    if marker.get("clip_only"):
        try:
            queue.push_clip(marker["program_clip"], queue_id="breaks")
        except Exception as exc:  # noqa: BLE001
            log.warning("Programm-Intro-Clip-Push fehlgeschlagen (%s), "
                        "retry", exc)
            return False
        _insert_clock(state_dir, day_iso,
                      f"{marker.get('slot', '')[:16]}_intro_clip", idx,
                      float(marker.get("program_clip_dur") or 0),
                      "intro_clip", str(marker.get("program_clip")))
        log.info("Programm-Intro-Clip (allein, Show ohne Host-Zeile) -> "
                 "Queue (%.1f s)",
                 float(marker.get("program_clip_dur") or 0))
        return True
    clip, clip_dur = program_clip_for(station_cfg, formats_cfg,
                                      marker.get("fmt", ""), onair_dir)
    if not clip:
        return True          # kein Clip konfiguriert: Host-Zeile genuegt
    try:
        queue.push_clip(clip, queue_id="breaks")
    except Exception as exc:  # noqa: BLE001
        log.warning("Programm-Intro-Clip-Push fehlgeschlagen (%s), "
                    "retry", exc)
        return False
    _insert_clock(state_dir, day_iso,
                  f"{marker.get('slot', '')[:16]}_intro_clip", idx,
                  clip_dur, "intro_clip", os.path.basename(clip))
    log.info("Programm-Intro-Clip -> Queue nach der Host-Zeile (%.1f s)",
             clip_dur)
    return True


def _push_marker(btype: str, planned: datetime, marker: dict,
                 state_dir: str, day_iso: str, onair_dir: str,
                 station_cfg: dict, formats_cfg: dict | None) -> bool:
    """Gerenderten Slot pushen (Host-Clip, im Intro-Fall + Programm-Clip)
    und die Playout-Uhr nachfuehren. False = Retry naechster Tick."""
    if not marker.get("clip_only"):
        try:
            push_break(marker)
        except Exception as exc:  # noqa: BLE001 - retry naechster Tick
            log.warning("Push %s %s fehlgeschlagen (%s), retry naechster "
                        "Tick", btype, planned, exc)
            return False
        _insert_clock(state_dir, day_iso,
                      f"{marker.get('slot', '')[:16]}_{btype}",
                      int(marker.get("idx", 0)),
                      float(marker.get("duration_s") or 0), btype,
                      str(marker.get("text", ""))[:60])
    if btype == "intro" and not _push_intro_clips(marker, state_dir,
                                                  day_iso, station_cfg,
                                                  formats_cfg, onair_dir):
        return False
    marker["status"] = "pushed"
    marker["pushed"] = True
    marker["pushed_at"] = orchestrate._vienna(datetime.now()).isoformat()
    write_marker(state_dir, btype, planned, marker)
    log.info("Slot %s %s -> Queue (Ziel %s, %.1f s%s)", btype, planned,
             marker.get("target"), float(marker.get("duration_s") or 0),
             " + Programm-Clip" if btype == "intro" else "")
    return True


# ---------------------------------------------------------------- Intro-Ziel

def _intro_target(news_marker: dict, clock) -> dict:
    """Ziel des Stunden-Intro aus dem News-Marker der Stunde (SPEC 1.5).

    Rueckgabe: {'case': 'after_news'|'after_resume'|'news_failed',
                'at': datetime, 'idx': int} oder {'case': 'dropped'}.
    """
    from src import clock as clockmod
    status = news_marker.get("status")
    news_at = datetime.fromisoformat(news_marker["target"])
    if status in ("failed", "skipped"):
        # News entfallen: normale Slot-Regeln ab der vollen Stunde
        slot = clockmod.host_slot(clock, news_at, earliest=news_at)
        if "dropped" in slot:
            return {"case": "dropped", "reason": slot["dropped"]}
        return {"case": "news_failed", "at": slot["at"],
                "idx": slot["idx"]}
    total = float(news_marker.get("total_dur") or 0.0)
    news_end = news_at + timedelta(seconds=total)
    idx = int(news_marker.get("idx") or 0)
    if news_marker.get("mode") == "boundary":
        # Fall A: News am Songrand in der breaks-Queue, das Intro folgt
        # in derselben Queue direkt dahinter (FIFO) - Ziel: nach den
        # News. Die KI weiss: Programm laeuft weiter bzw. beginnt hier.
        return {"case": "after_news", "at": news_end, "idx": idx}
    # Fall B (Interrupt): Programmanfang -> Clips direkt nach den News;
    # sonst: zunaechst der unterbrochene Song zu Ende, DANN das Intro.
    if news_marker.get("resume"):
        rest = float(news_marker.get("rest_s") or 0.0)
        return {"case": "after_resume",
                "at": news_end + timedelta(seconds=rest), "idx": idx}
    return {"case": "after_news", "at": news_end, "idx": idx}


def _intro_push_due(marker: dict, news_marker: dict | None,
                    now: datetime, conf: dict) -> bool:
    """Intro-Clips sind erst nach dem News-Push faellig (FIFO-Sicherung);
    im Resume-Fall erst NACH News-Ende (der Song muss wieder laufen,
    sonst wuerde das Intro dem fortgesetzten Song vorweg genommen)."""
    target = datetime.fromisoformat(marker["target"])
    if (not news_marker or not news_marker.get("pushed")) or \
            news_marker.get("status") in ("failed", "skipped"):
        if news_marker and news_marker.get("status") in ("failed",
                                                         "skipped"):
            return now >= target - timedelta(seconds=conf["pre_push_s"])
        return False
    news_at = datetime.fromisoformat(news_marker["target"])
    total = float(news_marker.get("total_dur") or 0.0)
    news_end = news_at + timedelta(seconds=total)
    if marker.get("case") == "after_resume":
        return now >= max(news_end,
                         target - timedelta(seconds=conf["pre_push_s"]))
    if news_marker.get("mode") == "interrupt":
        # Waehrend der News in die Queue: nach dem Bulletin laufen sie
        # direkt (die breaks-Queue ist dann bereit, die Musik kommt
        # erst danach - die Reihenfolge stimmt von selbst).
        return now >= news_at + timedelta(seconds=15)
    return now >= news_at - timedelta(seconds=conf["pre_push_s"])


# ---------------------------------------------------------------- Tick

def _planned(flat_day: date, hour_abs: int, minute: int) -> datetime:
    """Planzeit hour_abs:minute (24, 25 = naechster Tag 00, 01 Uhr)."""
    return datetime(flat_day.year, flat_day.month, flat_day.day,
                    hour_abs % 24, minute,
                    tzinfo=orchestrate.TZ) + timedelta(days=hour_abs // 24)


def _news_marker_for(state_dir: str, hour_dt: datetime) -> dict | None:
    """News-Marker der Stunde (geplant auf die volle Stunde)."""
    return read_marker(state_dir, "news", hour_dt)


def voice_tick(now: datetime, station_cfg: dict, state_dir: str,
               onair_dir: str, ledger,
               formats_cfg: dict | None = None,
               dispatch=None) -> None:
    """10-Sekunden-Job fuer main.py: faellige Pushes und Renders.

    PUSHES ZUERST (M0.5.2c5-Lektion, gilt weiter). Renders laufen ueber
    `dispatch` (main.py: Worker-Thread) - ein teurer Gemma/S2-Lauf darf
    nie einen faelligen Push blocken. Ohne dispatch inline (Tests).

    Slots werden je Tick aus der aktuellen Uhr NEU berechnet (Anker =
    Wahrheit); das geplante Target wird im Marker nachgefuehrt, solange
    noch nicht gerendert - danach eingefroren (die gesprochene Zeit
    steht im Clip).
    """
    from src import clock as clockmod
    from src import schedule, truth as truthmod
    now = orchestrate._vienna(now)
    conf = voice_conf(station_cfg)
    dispatch = dispatch or (lambda key, fn: fn())

    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        log.warning("Voice-Tick: kein Plan fuer %s", day)
        return
    truth_state = truthmod.load_truth(state_dir)
    clock = clockmod.build_clock(state_dir, plan, truth_state, station_cfg)
    if clock is None:
        log.warning("Voice-Tick: Playout-Uhr nicht baubar (leerer Plan)")
        return
    flat = orchestrate._flatten(plan)
    day_iso = plan.get("date") or day.isoformat()
    hours = [now.hour, now.hour + 1]     # auch den naechsten Stunden-Slot

    # --- 1) Pushes: alles Gerenderte, dessen Ziel-Fenster offen ist
    for btype in BREAK_TYPES:
        for h_abs in hours:
            planned = _planned(day, h_abs, 0 if btype == "intro"
                               else conf["slots"][btype])
            marker = read_marker(state_dir, btype, planned)
            if not (marker and marker.get("status") == "rendered"
                    and not marker.get("pushed")):
                continue
            target = datetime.fromisoformat(marker["target"])
            if btype == "intro":
                due = _intro_push_due(marker,
                                      _news_marker_for(state_dir, planned),
                                      now, conf)
            else:
                due = now >= target - timedelta(seconds=conf["pre_push_s"])
            late = now > target + timedelta(seconds=conf["max_late_s"])
            if due and not late:
                if _push_marker(btype, planned, marker, state_dir, day_iso,
                                 onair_dir, station_cfg, formats_cfg):
                    continue
            elif late:
                marker["status"] = "skipped"
                marker["reason"] = "Ziel +10 min ueberschritten"
                write_marker(state_dir, btype, planned, marker)
                log.info("Break %s %s verfallen: Ziel %s lag zurueck",
                         btype, planned, target)

    # --- 2) Slots planen/nachfuehren + Renders dispatchen
    for btype in BREAK_TYPES:
        for h_abs in hours:
            hour_dt = _planned(day, h_abs, 0)
            if btype == "intro":
                planned = hour_dt
                news_marker = _news_marker_for(state_dir, planned)
                # Obergrenze bewusst +30 min: Im Resume-Fall liegt das
                # Intro-Ziel (News-Ende + Restlaufzeit) hinter der
                # Stunden-Grenze, der Render muss trotzdem dispatchbar
                # bleiben (SPEC 1.5: Intro IMMER nach dem Song).
                tbound = hour_dt + timedelta(seconds=1800)
                if news_marker and news_marker.get("mode") == "interrupt" \
                        and news_marker.get("resume"):
                    tbound = (datetime.fromisoformat(
                        news_marker["target"])
                        + timedelta(seconds=float(
                            news_marker.get("total_dur") or 0)
                            + float(news_marker.get("rest_s") or 0)
                            + 120))
                if not (hour_dt - timedelta(seconds=conf["lead"] + 120)
                        <= now <= tbound):
                    continue
                if news_marker is None:
                    continue          # News rendern noch: Ziel unbekannt
                _plan_intro(hour_dt, news_marker, clock, flat, conf,
                             station_cfg, formats_cfg, state_dir,
                             onair_dir, ledger, day_iso, now, dispatch)
                continue
            planned = _planned(day, h_abs, conf["slots"][btype])
            if not (planned - timedelta(seconds=conf["lead"] + 120)
                    <= now
                    <= planned + timedelta(seconds=conf["max_late_s"])):
                continue
            _plan_fixed_slot(btype, planned, clock, flat, conf,
                             station_cfg, formats_cfg, state_dir,
                             onair_dir, ledger, day_iso, now, dispatch)

    # --- 3) Programmanfang 02:00 (Overnight, ohne News)
    _day_start_tick(now, station_cfg, formats_cfg, state_dir, onair_dir,
                    ledger, conf, dispatch)


def _plan_fixed_slot(btype: str, planned: datetime, clock, flat: list,
                     conf: dict, station_cfg: dict, formats_cfg: dict | None,
                     state_dir: str, onair_dir: str, ledger, day_iso: str,
                     now: datetime, dispatch) -> None:
    """Backannounce/Outro: Ziel berechnen, Marker nachfuehren, rendern."""
    from src import clock as clockmod
    marker = read_marker(state_dir, btype, planned)
    if marker and marker.get("status") in ("rendered", "pushed", "skipped",
                                           "failed"):
        return
    if _rendering_fresh(marker, now):
        return
    slot = clockmod.host_slot(clock, planned,
                              window_s=conf["window_s"],
                              max_late_s=conf["max_late_s"])
    if "dropped" in slot:
        if not marker:
            write_marker(state_dir, btype, planned,
                         {"status": "skipped", "type": btype,
                          "slot": planned.isoformat(),
                          "reason": slot["dropped"], "pushed": False})
            log.info("Break %s %s entfaellt: %s", btype, planned,
                     slot["dropped"])
        return
    target, idx = slot["at"], slot["idx"]
    if not marker:
        write_marker(state_dir, btype, planned,
                     {"status": "planned", "type": btype,
                      "slot": planned.isoformat(),
                      "target": target.isoformat(), "idx": idx,
                      "pushed": False})
        marker = read_marker(state_dir, btype, planned)
    elif marker["status"] == "planned":
        old = datetime.fromisoformat(marker["target"])
        if abs((old - target).total_seconds()) > 5:
            marker["target"] = target.isoformat()
            marker["idx"] = idx
            write_marker(state_dir, btype, planned, marker)
    if now < target - timedelta(seconds=conf["lead"]):
        return                      # Render noch nicht faellig
    win = show_after(flat, idx)
    allowed = allowed_break_types(formats_cfg, flat, idx, conf,
                                  planned.hour)
    if btype not in allowed:
        if marker["status"] == "planned":
            marker["status"] = "skipped"
            marker["reason"] = "Show-Politik schliesst den Typ aus"
            write_marker(state_dir, btype, planned, marker)
            log.info("Break %s %s von der Show-Politik ausgeschlossen",
                     btype, planned)
        return
    host_id = resolve_host(station_cfg, formats_cfg,
                           win.get("format", ""), btype)
    show_key = win.get("key", "")
    gags = usable_gags(ledger, station_cfg, host_id, show_key, day_iso)
    ctx = context_for_break(flat, target, idx, btype,
                            host_id=host_id,
                            ledger_digest=ledger.digest(host=host_id),
                            gags=gags)
    ctx["station_name"] = persona.speakable_station_name(station_cfg)
    marker["status"] = "rendering"
    marker["dispatched_at"] = now.isoformat()
    write_marker(state_dir, btype, planned, marker)

    def job():
        recent = ledger.recent_lines(12)
        try:
            m = render_break(btype, planned, target, ctx, recent, ledger,
                             state_dir, onair_dir,
                             speaker_ref=speaker_ref_for(station_cfg,
                                                          host_id))
        except Exception as exc:  # noqa: BLE001 - Marker bleibt am
            # "rendering" haengen? Nein: Status zurueck auf planned, der
            # naechste Tick versucht erneut (alte Lead-Semantik).
            log.warning("Render %s %s fehlgeschlagen (%s), retry",
                        btype, planned, exc)
            m0 = read_marker(state_dir, btype, planned)
            if m0 and m0.get("status") == "rendering":
                m0["status"] = "planned"
                write_marker(state_dir, btype, planned, m0)
            return
        if m is None:
            write_marker(state_dir, btype, planned,
                         {"status": "failed", "type": btype,
                          "slot": planned.isoformat(),
                          "target": target.isoformat(),
                          "pushed": False})
            return
        # idx (Songgrenze) aus der Planung mitnehmen: _push_marker
        # insertiert die Uhr genau dort (render_break kennt ihn nicht).
        m["idx"] = idx
        detect_gags(ledger, station_cfg, host_id, m["text"], show_key,
                    day_iso)
        write_marker(state_dir, btype, planned, m)

    dispatch(f"{day_iso}:{planned.strftime('%H%M')}:{btype}", job)


def _plan_intro(hour_dt: datetime, news_marker: dict, clock, flat: list,
                conf: dict, station_cfg: dict, formats_cfg: dict | None,
                state_dir: str, onair_dir: str, ledger, day_iso: str,
                now: datetime, dispatch) -> None:
    """Intro-Slot der Stunde: Ziel aus dem News-Marker, Render dispatchen."""
    from src import clock as clockmod
    btype = "intro"
    planned = hour_dt
    marker = read_marker(state_dir, btype, planned)
    if marker and marker.get("status") in ("rendered", "pushed", "skipped",
                                           "failed"):
        return
    if _rendering_fresh(marker, now):
        return
    if not (news_marker.get("status") in ("failed", "skipped", "rendered",
                                          "pushed")):
        return                     # News noch nicht entschieden
    t = _intro_target(news_marker, clock)
    if t.get("case") == "dropped":
        if not marker:
            write_marker(state_dir, btype, planned,
                         {"status": "skipped", "type": btype,
                          "slot": planned.isoformat(),
                          "reason": t["reason"], "pushed": False})
            log.info("Intro %s entfaellt: %s", planned, t["reason"])
        return
    target, idx, case = t["at"], int(t["idx"] or 0), t["case"]
    if not marker:
        write_marker(state_dir, btype, planned,
                     {"status": "planned", "type": btype,
                      "slot": planned.isoformat(),
                      "target": target.isoformat(), "idx": idx,
                      "case": case, "pushed": False})
        marker = read_marker(state_dir, btype, planned)
    elif marker["status"] == "planned":
        marker["target"] = target.isoformat()
        marker["idx"] = idx
        marker["case"] = case
        write_marker(state_dir, btype, planned, marker)
    if now < target - timedelta(seconds=conf["lead"]):
        return
    win = show_after(flat, idx)
    cur_win = (flat[idx][3] or {}) if 0 <= idx < len(flat) else win
    allowed = allowed_break_types(formats_cfg, flat, idx, conf,
                                  planned.hour)
    show_key = win.get("key", "")
    fmt_key = win.get("format", "")
    host_line = "intro" in allowed
    clip, clip_dur = program_clip_for(station_cfg, formats_cfg, fmt_key,
                                      onair_dir)
    if not host_line and not clip:
        if marker["status"] == "planned":
            marker["status"] = "skipped"
            marker["reason"] = ("Show ohne Intro-Zeile und ohne Clip "
                                "(nichts zu spielen)")
            write_marker(state_dir, btype, planned, marker)
        return
    if not host_line:
        # Show ohne Host-Zeile: Der Clip ertont trotzdem (abgesegnt
        # 18.12.2026) - allein, direkt am Zielrand.
        marker.update({"status": "rendered", "clip_only": True,
                       "program_clip": clip,
                       "program_clip_dur": round(clip_dur, 1),
                       "fmt": fmt_key, "duration_s": 0.0})
        write_marker(state_dir, btype, planned, marker)
        return
    host_id = resolve_host(station_cfg, formats_cfg, fmt_key, btype)
    gags = usable_gags(ledger, station_cfg, host_id, show_key, day_iso)
    program_start = win.get("key") != cur_win.get("key")
    ctx = context_for_break(flat, target, idx, btype,
                            host_id=host_id,
                            ledger_digest=ledger.digest(host=host_id),
                            gags=gags, program_start=program_start)
    ctx["station_name"] = persona.speakable_station_name(station_cfg)
    marker["status"] = "rendering"
    marker["dispatched_at"] = now.isoformat()
    marker["fmt"] = fmt_key
    write_marker(state_dir, btype, planned, marker)

    def job():
        recent = ledger.recent_lines(12)
        try:
            m = render_break(btype, planned, target, ctx, recent, ledger,
                             state_dir, onair_dir,
                             speaker_ref=speaker_ref_for(station_cfg,
                                                          host_id))
        except Exception as exc:  # noqa: BLE001
            log.warning("Render intro %s fehlgeschlagen (%s), retry",
                        planned, exc)
            m0 = read_marker(state_dir, btype, planned)
            if m0 and m0.get("status") == "rendering":
                m0["status"] = "planned"
                write_marker(state_dir, btype, planned, m0)
            return
        if m is None:
            write_marker(state_dir, btype, planned,
                         {"status": "failed", "type": btype,
                          "slot": planned.isoformat(),
                          "target": target.isoformat(),
                          "pushed": False})
            return
        m["case"] = case
        m["fmt"] = fmt_key
        m["idx"] = idx
        detect_gags(ledger, station_cfg, host_id, m["text"], show_key,
                    day_iso)
        write_marker(state_dir, btype, planned, m)

    dispatch(f"{day_iso}:{planned.strftime('%H%M')}:{btype}", job)


def _day_start_tick(now: datetime, station_cfg: dict,
                    formats_cfg: dict | None, state_dir: str,
                    onair_dir: str, ledger, conf: dict,
                    dispatch) -> None:
    """Programmanfang 02:00 (Sende-Tag-Grenze): statischer Clip allein,
    auch bei Shows ohne Host-Zeile (Overnight Flow, abgesegnt). Der Clip
    wird NACH 02:00 in die breaks-Queue geschoben und spielt am Ende des
    laufenden (alten) Songs - genau der Rand, an dem der neue Tag beginnt.
    Keine Uhr noetig: die track_sensitive-Queue nimmt die erste Grenze
    mit. Der neue Tagesplan existiert (Tier A baut ihn in der Nacht davor);
    fehlt er, entfaellt der 02:00-Begrüßung problemlos."""
    from src import schedule
    now = orchestrate._vienna(now)
    day_start = now.replace(hour=DAY_START_HOUR, minute=0, second=0,
                            microsecond=0)
    if not (day_start - timedelta(seconds=conf["lead"] + 120)
            <= now
            <= day_start + timedelta(minutes=DAY_START_PUSH_MIN)):
        return
    planned = day_start
    btype = "intro"
    marker = read_marker(state_dir, btype, planned)
    if marker and marker.get("status") in ("pushed", "skipped"):
        return
    new_day = day_start.date()
    plan = schedule.load_plan(state_dir, new_day)
    if not plan or not orchestrate._flatten(plan):
        if not marker and now >= day_start:
            log.info("Kein Plan fuer %s: 02:00-Programm-Intro entfaellt",
                     new_day)
        return
    flat = orchestrate._flatten(plan)
    win = flat[0][3] or {}
    clip, clip_dur = program_clip_for(station_cfg, formats_cfg,
                                      win.get("format", ""), onair_dir)
    allowed = allowed_break_types(formats_cfg, flat, -1, conf,
                                  DAY_START_HOUR)
    host_line = "intro" in allowed
    if not marker:
        write_marker(state_dir, btype, planned,
                     {"status": "planned", "type": btype,
                      "slot": planned.isoformat(),
                      "target": day_start.isoformat(), "idx": -1,
                      "case": "day_start", "pushed": False})
        marker = read_marker(state_dir, btype, planned)
    if now < day_start:
        # Render-Fenster vor 02:00 (Lead), Push erst nach der Tag-Grenze
        if not host_line:
            # Show ohne Host-Zeile (Overnight): Der Clip ertont trotzdem
            # (abgesegnt) - allein; ohne Clip gibt es nichts zu spielen.
            if marker["status"] == "planned":
                if clip:
                    marker.update({"status": "rendered", "clip_only": True,
                                   "program_clip": clip,
                                   "program_clip_dur": round(clip_dur, 1),
                                   "fmt": win.get("format", ""),
                                   "duration_s": 0.0})
                else:
                    marker["status"] = "skipped"
                    marker["reason"] = ("kein Host und kein "
                                       "Programm-Intro-Clip")
                write_marker(state_dir, btype, planned, marker)
            return
        if _rendering_fresh(marker, now):
            return
        host_id = resolve_host(station_cfg, formats_cfg,
                               win.get("format", ""), btype)
        ctx = context_for_break(flat, day_start, -1, btype,
                                host_id=host_id,
                                ledger_digest=ledger.digest(host=host_id),
                                program_start=True)
        ctx["station_name"] = persona.speakable_station_name(station_cfg)
        ctx["time"] = spoken_time(round_minute(day_start))
        marker["status"] = "rendering"
        marker["dispatched_at"] = now.isoformat()
        marker["fmt"] = win.get("format", "")
        write_marker(state_dir, btype, planned, marker)

        def job():
            recent = ledger.recent_lines(12)
            try:
                m = render_break(btype, planned, day_start, ctx, recent,
                                 ledger, state_dir, onair_dir,
                                 speaker_ref=speaker_ref_for(station_cfg,
                                                              host_id))
            except Exception as exc:  # noqa: BLE001
                log.warning("Render 02:00-Intro fehlgeschlagen (%s), "
                            "retry", exc)
                m0 = read_marker(state_dir, btype, planned)
                if m0 and m0.get("status") == "rendering":
                    m0["status"] = "planned"
                    write_marker(state_dir, btype, planned, m0)
                return
            if m is None:
                write_marker(state_dir, btype, planned,
                             {"status": "failed", "type": btype,
                              "slot": planned.isoformat(),
                              "pushed": False})
                return
            m["case"] = "day_start"
            m["fmt"] = win.get("format", "")
            m["idx"] = -1
            write_marker(state_dir, btype, planned, m)

        dispatch(f"{new_day.isoformat()}:0200:intro", job)
        return
    # Push-Fenster (nach 02:00)
    if marker.get("status") != "rendered":
        if (marker.get("status") == "planned"
                and now > day_start
                + timedelta(minutes=DAY_START_PUSH_MIN)):
            marker["status"] = "skipped"
            marker["reason"] = "02:00-Push-Fenster abgelaufen"
            write_marker(state_dir, btype, planned, marker)
        return
    if _push_marker(btype, planned, marker, state_dir, new_day.isoformat(),
                    onair_dir, station_cfg, formats_cfg):
        log.info("Programmstart 02:00: neuer Sende-Tag %s beginnt am "
                 "naechsten Songrand (Host-Zeile=%s, Clip=%s)", new_day,
                 not marker.get("clip_only"), bool(marker.get("program_clip")))
