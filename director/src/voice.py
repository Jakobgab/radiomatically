"""Host-Break-Job (M0.5.2, SPEC 1.1): Slots, Kontext, Validierung, Render.

Der Sender spricht 3x pro Stunde (intro :03, backannounce :25, outro
:57, Late-Night nur outro), nicht vor jedem Song. Zwei Voice-Queues im
Playout: Die Break-Queue wartet das laufende Lied ab (track_sensitive=
true, nie eine Schere im Song); News (M0.5.3) bekommen spaeter eine
eigene, exakt unterbrechende Queue.

Aufbau des Jobs (Tier B, SPEC 4.2, sequentiell durch Variante A):

  Minuten-Tick -> due Slots (render_lead vor dem Slot / push im Slot)
  -> Kontext aus dem Tagesplan (Show, Uhrzeit gesprochen, Songs davor/
  danach) + Ledger-Digest -> Gemma schreibt (Reasoning: max_tokens 2048,
  nur content parsen) -> Validierung -> S2-Pro-Render mit Clone-Stimme
  -> ffmpeg -16 LUFS -> Marker + Ledger-Eintrag -> Telnet-Push.

Fehler = Ansage wird uebersprungen, Musik laeuft weiter (Jakobs
Redundanz-Verzicht, SPEC 0): Render-Exceptions bleiben unmarkiert und
duerfen im Lead-Fenster erneut versuchen; Validierungsfehler werden als
"failed" markiert und nicht wiederholt.

Dieses Modul ist Sandbox-testbar: die Netzwerk-Teile (LLM/TTS/ffmpeg/
Telnet) werden erst in render_break()/push_break importiert.
"""

import json
import logging
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src import orchestrate, persona

log = logging.getLogger("radiomatically.voice")
TZ = ZoneInfo("Europe/Vienna")

BREAK_TYPES = ("intro", "backannounce", "outro")
DEFAULT_BREAK_MINUTES = {"intro": 3, "backannounce": 25, "outro": 57}
DEFAULT_LEAD_MIN = 6
DEFAULT_GRACE_MIN = 3
DEFAULT_QUIET_HOURS = (23, 0, 1)
DEFAULT_MAX_CHARS = 320
DEFAULT_MAX_DEFER_MIN = 30   # Nachzieh-Fenster der Album-Deferrals (Min.)
MIN_CHARS = 40
CLIP_MIN_S = 2.0
CLIP_MAX_S = 45.0


# ---------------------------------------------------------------- Config

def voice_conf(station_cfg: dict | None) -> dict:
    """Voice-Einstellungen aus station.yaml mit Defaults (SPEC 4.7).

    M0.5.2d: default_breaks gilt fuer Shows OHNE eigene breaks-Liste in
    formats.yaml (Standard: alle drei - jede Tageszeit bekommt
    grundsaezlich Host-Ansagen, nur die Show selbst kann Ausnahmen
    definieren). quiet_hours ist nur noch der Fallback, wenn zum Slot
    keine Show aufgeloest werden kann (kein Plan/Truth). max_defer_min
    ist das Nachzieh-Fenster fuer Breaks, die wegen eines langen Tracks
    (Album-Disziplin) hinter ihrem Slot rendern/pushen.
    """
    cfg = (station_cfg or {}).get("voice") or {}
    breaks = cfg.get("breaks") or DEFAULT_BREAK_MINUTES
    default_breaks = cfg.get("default_breaks") or list(BREAK_TYPES)
    return {
        "breaks": {t: int(breaks.get(t, m))
                   for t, m in DEFAULT_BREAK_MINUTES.items()},
        "default_breaks": {t for t in BREAK_TYPES if t in default_breaks},
        "lead": int(cfg.get("render_lead_min", DEFAULT_LEAD_MIN)),
        "grace": int(cfg.get("push_grace_min", DEFAULT_GRACE_MIN)),
        "quiet": set(int(h) for h in (cfg.get("quiet_hours")
                                      or DEFAULT_QUIET_HOURS)),
        "max_chars": int(cfg.get("max_chars", DEFAULT_MAX_CHARS)),
        "max_defer_min": int(cfg.get("max_defer_min", DEFAULT_MAX_DEFER_MIN)),
    }


# ------------------------------------------------- Show-Politik (M0.5.2d)

def _slot_window(plan: dict, truth_state: dict | None, at: datetime,
                 now: datetime) -> dict:
    """Fenster, in dem ein Clip zur Zeit `at` WIRKLICH laeuft.

    Truth-Pfad: reale Playout-Position, mit advance_estimate auf `at`
    hochgerechnet (der Clip laeuft am Song-Rand, nicht auf die Minute).
    Ohne Truth: Plan-Uhr-Fenster (orchestrate._show_for, auch in
    Blockluecken). Rueckgabe {'key': ..., 'format': ...}.
    """
    if not plan:
        return {"key": "", "format": ""}
    flat = orchestrate._flatten(plan)
    pos = (truth_state or {}).get("position")
    if pos is not None and 0 <= pos < len(flat):
        from src import truth as truthmod
        seconds = max((orchestrate._vienna(at)
                       - orchestrate._vienna(now)).total_seconds(), 0.0)
        w = truthmod.advance_estimate(flat, pos, seconds)
        if 0 <= w < len(flat):
            win = flat[w][3] or {}
            return {"key": win.get("key", ""),
                    "format": win.get("format", "")}
    show = orchestrate._show_for(plan, at)
    return {"key": show.get("window", ""), "format": show.get("format", "")}


def allowed_break_types(formats_cfg: dict | None, plan: dict,
                        truth_state: dict | None, slot: datetime,
                        now: datetime, conf: dict) -> set:
    """Break-Typen, die die Show am Slot erlaubt (M0.5.2d).

    Kaskade (Jakobs Regel: grundsaezlich ALLE Typen, ausgenommen nur,
    was die Show explizit anders sagt):
      1. format.breaks in formats.yaml (breaks: [] = komplett
         unmoderiert, breaks: [outro] = nur Stunden-Wrapup)
      2. sonst station default_breaks (Standard: alle drei)
      3. ohne aufloesbare Show: alte Quiet-Hours-Uhrregel als Fallback
    """
    win = _slot_window(plan, truth_state, slot, now)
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
        # Keine Show aufgeloest (Luecke/alt): Uhr-Fallback
        if slot.hour in conf["quiet"]:
            return {"outro"}
        return set(conf["default_breaks"])
    return set(conf["default_breaks"])


# ---------------------------------------------------------------- Slots

def _next_slot(now: datetime, minute: int) -> datetime:
    """Naechstes Vorkommen von :minute ab jetzt (bei Treffer: jetzt)."""
    now = orchestrate._vienna(now)
    delta = (minute - now.minute) % 60
    return (now + timedelta(minutes=delta)).replace(second=0, microsecond=0)


def due_render(now: datetime, conf: dict, has_marker,
               allowed=None,
               remaining_fn=None) -> list[tuple[str, datetime]]:
    """Slots, deren Clip JETZT gerendert werden muss.

    has_marker(btype, slot_dt) -> True = schon gerendert/gescheitert.
    allowed(btype, slot_dt) -> False = Show-Politik schliesst den Typ
    aus (M0.5.2d); ohne Callback bleibt die alte Uhr-Logik.
    remaining_fn() -> Restlaufzeit des REAL laufenden Tracks (s) oder
    None.

    ALBUM-DISZIPLIN (M0.5.2d): Ein Break-Clip laeuft ohnehin erst am
    Song-Rand (breaks-Queue, track_sensitive). Laeuft ein langer
    Track, wird der Render ZURUECKGESTELLT, bis sein Ende in den Lead
    rueckt - der Kontext (Teaser, gesprochene Zeit) bleibt dann frisch
    zum echten Air-Moment statt minutenalt. Der Slot bleibt faellig:
    Das Nachzieh-Fenster (max_defer_min) holt ihn nach, sobald der
    Song-Rand nah ist. Nachweis der Legitimitaet im Nachzieh-Fenster:
    Der Track muss durchs GESAMTE Lead-Fenster gelaufen sein
    (Restlaufzeit am Slot > Lead), sonst hatte das Lead-Fenster seine
    Chance und der Slot bleibt verworfen (alte Semantik).
    """
    out = []
    for btype, minute in conf["breaks"].items():
        rem = remaining_fn() if remaining_fn else None
        # 1) Lead-Fenster vor dem Slot (Normalfall)
        future = (minute - now.minute) % 60
        if 0 < future <= conf["lead"]:
            slot = _next_slot(now, minute)
            if (not has_marker(btype, slot)
                    and not (slot.hour in conf["quiet"]
                             and btype != "outro")
                    and (allowed is None or allowed(btype, slot))
                    and not (rem is not None
                             and rem > conf["lead"] * 60)):
                out.append((btype, slot))
        # 2) Nachzieh-Fenster: Slot vorbei, aber wegen Album-Deferral
        #    nie gerendert
        past = (now.minute - minute) % 60
        if 0 <= past <= conf["max_defer_min"]:
            slot = (now - timedelta(minutes=past)).replace(
                second=0, microsecond=0)
            if has_marker(btype, slot):
                continue
            if rem is None:
                continue                     # kein Truth: alte Semantik
            if rem + past * 60 <= conf["lead"] * 60:
                continue   # war KEIN Deferral: Lead-Fenster hatte Chance
            if rem > conf["lead"] * 60:
                continue   # Song-Rand noch zu weit weg
            if slot.hour in conf["quiet"] and btype != "outro":
                continue
            if allowed is not None and not allowed(btype, slot):
                continue
            out.append((btype, slot))
    return out


def due_push(now: datetime, conf: dict,
             get_marker) -> list[tuple[str, datetime, dict]]:
    """Gerenderte Clips, die JETZT in die Break-Queue gehoeren (Slot-Treffer
    plus Grace-Fenster fuer versetzte Ticks). Album-Deferrals (M0.5.2d,
    Marker-Flag deferred) duerfen bis max_defer_min nachschieben - der
    Clip laeuft ja erst am Song-Rand, der hinter dem Slot liegt."""
    out = []
    for btype, minute in conf["breaks"].items():
        past = (now.minute - minute) % 60
        if past > conf["max_defer_min"]:
            continue
        slot = (now - timedelta(minutes=past)).replace(second=0, microsecond=0)
        marker = get_marker(btype, slot)
        if not (marker and marker.get("status") == "rendered"
                and not marker.get("pushed")):
            continue
        if past > conf["grace"] and not marker.get("deferred"):
            continue
        out.append((btype, slot, marker))
    return out


# ---------------------------------------------------------------- Kontext

def spoken_time(dt: datetime) -> str:
    """Uhrzeit als Spreche-Anhalt: '3:03 in the afternoon'."""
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


def context_for_break(plan: dict, slot: datetime, btype: str,
                      ledger_digest: str = "",
                      truth_state: dict | None = None,
                      now: datetime | None = None) -> dict:
    """Prompt-Kontext fuer einen Break-Slot.

    M0.5.2c: Wenn die reale Playout-Position bekannt ist (state/truth.
    json, src/truth.py), haengen past/upcoming/show an der WAHRHEIT -
    der Clip laeuft dort, wo das Playout wirklich ist, nicht wo die
    Plan-Uhr ihn haben will. Der Clip wird im Lead-Fenster gerendert,
    spielt aber erst am naechsten Song-Rand: die Fenster sind deshalb
    mit advance_estimate (Song-Laengen) hochgerechnet und bewusst 2
    Songs breit (Restunsicherheit +-1 ist bei track_sensitive Breaks
    inherente, die Zuverlaessigkeit gegenueber der Plan-Uhr ist dennoch
    eine andere Groessenordnung - nach Neustarts lag die Plan-Uhr um
    Stunden daneben).

    Ohne Truth (Position unbekannt): Fallback auf die Plan-Uhr
    (bisheriges Verhalten).
    """
    slot = orchestrate._vienna(slot)
    flat = orchestrate._flatten(plan)
    pos = (truth_state or {}).get("position")

    if pos is not None and 0 <= pos < len(flat):
        from src import truth as truthmod
        seconds = ((slot - orchestrate._vienna(
            now or slot)).total_seconds() if now else 0.0)
        w = truthmod.advance_estimate(flat, pos, max(seconds, 0.0))

        def window(i):
            return (flat[i][3] or {}) if 0 <= i < len(flat) else {}

        show_win = window(w)
        nxt_songs = [flat[i][2] for i in
                     range(w + 1, min(len(flat), w + 3))]
        if btype == "backannounce":
            past = [flat[i][2] for i in
                    range(max(0, w - 1), min(len(flat), w + 1))]
        elif btype == "outro":
            past = [flat[min(w, len(flat) - 1)][2]]
        else:                                   # intro
            past = []
        # M0.5.2c6: Ein :57-Outro ist NUR am echten Fenster-Rand ein
        # Show-Wechsel. Fenster = Dayparts (Evening 20:00-23:00 ist EINE
        # Show "The Indie Hour"): mitten im Fenster ist der naechste
        # Daypart Stunden weg, und der alte Kontext klebte dessen Namen
        # ("The Night Shift", 23:00) an die Songs der naechsten Stunde
        # -> "... handing the keys over to The Night Shift, starting
        # off with Car Seat Headrest" bei laufendem Indie Hour.
        # Handover nur, wenn die naechsten Songs WIRKLICH im anderen
        # Fenster starten; sonst next_show leer (Prompt formuliert dann
        # einen Stunden-Wrapup OHNE Wechsel).
        next_show_win = {}
        if (w + 1 < len(flat)
                and (flat[w + 1][3] or {}).get("key") != show_win.get("key")):
            next_show_win = flat[w + 1][3] or {}
        return {
            "type": btype,
            "time": spoken_time(slot),
            "show": show_win.get("format_name", ""),
            "daypart": show_win.get("key", ""),
            "vibe": show_win.get("mood", ""),
            "past": [_song_line(s) for s in past],
            "upcoming": [_song_line(s) for s in nxt_songs],
            "next_show": next_show_win.get("format_name", ""),
            "ledger_digest": ledger_digest,
        }

    past = [s for (t0, _t1, s, _w) in flat if t0 < slot]
    upcoming = [(t0, s) for (t0, _t1, s, _w) in flat if t0 >= slot]

    if btype == "backannounce":
        past_s = [_song_line(s) for s in past[-2:]]
        next_s = [_song_line(s) for _t, s in upcoming[:2]]
    elif btype == "outro":
        past_s = [_song_line(s) for s in past[-1:]]
        next_s = [_song_line(s) for _t, s in upcoming[:2]]
    else:                                   # intro
        past_s = []
        next_s = [_song_line(s) for _t, s in upcoming[:2]]

    show = orchestrate._show_for(plan, slot)
    next_show = orchestrate._show_for(plan, slot + timedelta(hours=1))
    if next_show.get("show") == show.get("show"):
        next_show = {}          # gleiche Show laeuft weiter: kein Wechsel
    return {
        "type": btype,
        "time": spoken_time(slot),
        "show": show.get("show", ""),
        "daypart": show.get("window", ""),
        "vibe": show.get("mood", ""),
        "past": past_s,
        "upcoming": next_s,
        "next_show": next_show.get("show", ""),
        "ledger_digest": ledger_digest,
    }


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


def last_pushed_break(state_dir: str, before: datetime) -> dict | None:
    """Juengster GEPUSHTER Break-Marker mit Slot < before (Stacking-
    Guard). Nur der Tag von `before`; Kaputte Marker werden ignoriert."""
    d = os.path.join(state_dir, "voice", before.date().isoformat())
    if not os.path.isdir(d):
        return None
    best = None
    for name in os.listdir(d):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name), encoding="utf-8") as f:
                m = json.load(f)
            slot = datetime.fromisoformat(m.get("slot"))
        except (ValueError, OSError, TypeError):
            continue
        if m.get("pushed") and slot < before and \
                (best is None or slot > best["_slot"]):
            m["_slot"] = slot
            best = m
    return best


def read_marker(state_dir: str, btype: str, slot: datetime) -> dict | None:
    p = _marker_path(state_dir, btype, slot)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_marker(state_dir: str, btype: str, slot: datetime,
                 marker: dict) -> None:
    p = _marker_path(state_dir, btype, slot)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(marker, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def wav_duration_s(path: str) -> float | None:
    """WAV-Dauer per stdlib (S2 liefert 16 bit / 44.1 kHz)."""
    import wave
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:  # noqa: BLE001 - keine WAV = Finger weg
        return None


# ---------------------------------------------------------------- Render

def render_break(btype: str, slot: datetime, ctx: dict, recent_lines: list[str],
                 ledger, state_dir: str, onair_dir: str) -> dict | None:
    """Eine Host-Line schreiben, rendern, sendefertig ablegen.

    None = verworfen (dann schreibt der Aufrufer ein failed-Marker oder
    versucht es im naechsten Tick erneut).
    """
    from src import audio, hostlines, tts          # Netzwerk-Teile, lazy

    text = hostlines.generate_break(btype, ctx)
    ok, why = validate_line(text, ctx, recent_lines)
    if not ok:
        log.warning("Host-Line %s %s verworfen: %s (%r)", btype, slot, why,
                    text[:80])
        return None

    day = slot.date().isoformat()
    rel = os.path.join("voice", day,
                       f"{slot.strftime('%H%M')}_{btype}")
    wav_out = os.path.join(state_dir, "voice", "raw", rel + ".wav")
    mp3_out = os.path.join(onair_dir, rel + ".mp3")

    tts.synthesize(text, wav_out)
    dur = wav_duration_s(wav_out)
    if dur is None or not (CLIP_MIN_S <= dur <= CLIP_MAX_S):
        log.warning("Host-Clip %s %s unplausibel (%ss) -> verworfen",
                    btype, slot, dur)
        return None
    audio.voice_chain(wav_out, mp3_out)
    ledger.add_line(text, kind=btype)
    return {"status": "rendered", "type": btype, "slot": slot.isoformat(),
            "text": text, "clip": os.path.join("/onair", rel + ".mp3"),
            "duration_s": round(dur, 1), "pushed": False}


def push_break(marker: dict) -> None:
    """Clip in die Liquidsoap-Break-Queue (track_sensitive=true)."""
    from src import queue
    queue.push_clip(marker["clip"], queue_id="breaks")


# ---------------------------------------------------------------- Tick

def _push_break_now(btype: str, slot: datetime, marker: dict,
                    state_dir: str, truth_state: dict | None,
                    now: datetime | None = None) -> bool:
    """Guard-beruecksichtigter Push eines Break-Clips (M0.5.2d).

    Fuehrt den M0.5.2c6-Stacking-Guard und die Push-Buchhaltung an
    EINEM Ort zusammen: Der normale Slot-Push und der sofortige Push
    nach einem Album-Deferral-Nachzug laufen identisch. Rueckgabe
    False = zurueckgehalten oder fehlgeschlagen (der Aufrufer entscheidet
    ueber Retry und Verfall).

    Guard-Obergrenze ist max(slot, now): Beim Album-Nachzug liegen die
    Slots NICHT in Push-Reihenfolge (outro 14:57 wird nach intro 15:03
    gepusht) - mit slot als Obergrenze wuerde der Guard den frischen
    Intro-Push uebersehen und beide Clips stapeln lassen.
    """
    pos_now = (truth_state or {}).get("position")
    last = last_pushed_break(state_dir,
                             max(slot, now) if now is not None else slot)
    if (pos_now is not None and last is not None
            and last.get("pos_at_push") == pos_now):
        log.info("Push %s %s zurueckgehalten: Break-Clip %s (%s) haengt "
                 "noch in der Queue (Position %d spielt noch)",
                 btype, slot, last.get("type"), last.get("slot"), pos_now)
        return False
    try:
        push_break(marker)
    except Exception as exc:  # noqa: BLE001
        log.warning("Push %s %s fehlgeschlagen (%s), retry naechster "
                    "Tick", btype, slot, exc)
        return False
    marker["pushed"] = True
    marker["pushed_at"] = orchestrate._vienna(datetime.now()).isoformat()
    marker["pos_at_push"] = pos_now
    write_marker(state_dir, btype, slot, marker)
    log.info("Host-Break %s %s on air via Queue (%.1f s)", btype, slot,
             marker.get("duration_s", 0.0))
    return True


def voice_tick(now: datetime, station_cfg: dict, state_dir: str,
               onair_dir: str, ledger,
               formats_cfg: dict | None = None) -> None:
    """Minuten-Job fuer main.py: faellige Pushes und Renders abarbeiten.

    M0.5.2c5: PUSHES ZUERST. On air (17.12. 20:57) blockierte das
    Lead-Render des NAECHSTEN Slots (21:03-Intro wurde exakt bei
    Lead-Oeffnung faellig) mit ~90 s LLM+TTS den Push des JETZT
    faelligen Slots (20:57-Outro) - der Clip ging 86 s nach seinem
    Slot in die Queue und lief damit erst gegen 21:00. Neue Reihenfolge:
    erst der faellige Push (Millisekunden), danach der Render fuer den
    kommenden Slot. Pushes brauchen keinen Plan, deshalb laufen sie
    auch dann, wenn der Render-Teil mangels Plan abbricht.

    M0.5.2c6: STACKING-GUARD. Ein zweiter Clip wird nicht gepusht,
    solange der letzte gepushte Clip noch nicht on air war (erkennbar
    daran, dass die Truth-Position seit seinem Push unveraendert ist =
    derselbe Song laeuft noch). Sonst spielen beide Clips beim Song-
    Ende hintereinander weg.

    M0.5.2d: SHOW-POLITIK + ALBUM-DISZIPLIN. Die erlaubten Break-Typen
    kommen aus der SHOW (formats.yaml, format.breaks), nicht mehr aus
    der Uhr: Jede Tageszeit bekommt grundsaetzlich alle Break-Typen,
    nur Shows koennen selbst ausnehmen (overnight_flow: [], Late-Night:
    [outro]). Lange Tracks verschieben Renders an den Song-Rand
    (frischer Kontext zum echten Air-Moment), verfallene Clips werden
    explizit markiert statt still fallengelassen.
    """
    from src import schedule
    from src import truth as truthmod
    now = orchestrate._vienna(now)
    conf = voice_conf(station_cfg)
    truth_state = truthmod.load_truth(state_dir)

    # 1) Pushes im Slot/Grace-Fenster (dringend: JETZT faellig).
    #    Stacking-Guard (M0.5.2c6) sitzt in _push_break_now: Laeuft noch
    #    derselbe Song wie beim Push des letzten Clips (Truth-Position
    #    unveraendert), haengt jener Clip noch in der Queue - der neue
    #    bleibt zurueck, bis das Push-Fenster ablaeuft. Dann verfaellt
    #    er seit M0.5.2d EXPLIZIT (Marker skipped + Log statt still):
    #    Der letzte Clip hat den Stoff ohnehin angesagt.
    for btype, slot, marker in due_push(
            now, conf, lambda t, s: read_marker(state_dir, t, s)):
        past = (now - slot).total_seconds() / 60.0
        window = (conf["max_defer_min"] if marker.get("deferred")
                  else conf["grace"])
        if _push_break_now(btype, slot, marker, state_dir, truth_state,
                           now=now):
            continue
        if past >= window:
            marker["status"] = "skipped"
            write_marker(state_dir, btype, slot, marker)
            log.info("Break %s %s verfallen: Push-Fenster (%d min) "
                     "abgelaufen, Clip kam nicht mehr on air",
                     btype, slot, window)
        continue

    # 2) Renders im Lead-Fenster (Plan des laufenden Sende-Tags)
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        log.warning("Voice-Tick: kein Plan fuer %s", day)
        return
    recent = ledger.recent_lines(12) if hasattr(ledger, "recent_lines") else []
    digest = ledger.digest()

    def allowed(btype: str, slot: datetime) -> bool:
        """Show-Politik (M0.5.2d): format.breaks in formats.yaml
        entscheidet, nicht die Uhr."""
        types = allowed_break_types(formats_cfg, plan, truth_state,
                                    slot, now, conf)
        if btype in types:
            return True
        fut = (slot.minute - now.minute) % 60
        if fut == conf["lead"]:        # erster faelliger Tick: einmal INFO
            log.info("Break %s %s von der Show-Politik ausgeschlossen "
                     "(Show: %s)", btype, slot,
                     _slot_window(plan, truth_state, slot, now).get("format")
                     or "?")
        else:
            log.debug("Break %s %s von der Show-Politik ausgeschlossen",
                       btype, slot)
        return False

    flat = orchestrate._flatten(plan)

    def remaining_fn() -> float | None:
        return truthmod.remaining_s(flat, truth_state, now)

    for btype, slot in due_render(now, conf,
                                  lambda t, s: read_marker(state_dir, t, s),
                                  allowed=allowed,
                                  remaining_fn=remaining_fn):
        late = now > slot
        rem = remaining_fn()
        if late:
            log.info("Album-Deferral: Break %s %s am Song-Rand nachgezogen",
                     btype, slot)
        # Kontext-Zeitpunkt: Beim nachgezogenen Clip der echte Air-Moment
        # (Song-Rand = now + Restlaufzeit), sonst der Slot selbst. So
        # sagt der Clip Uhrzeit/Teaser des Moments, in dem er WIRKLICH
        # laeuft, statt der Slot-Zeit von vor zehn Minuten.
        at = (now + timedelta(seconds=rem)) if (late and rem is not None) \
            else slot
        ctx = context_for_break(plan, at, btype, digest,
                                truth_state=truth_state, now=now)
        ctx["station_name"] = persona.speakable_station_name(station_cfg)
        try:
            marker = render_break(btype, slot, ctx, recent, ledger,
                                  state_dir, onair_dir)
        except Exception as exc:  # noqa: BLE001 - naechster Tick versucht neu
            log.warning("Render %s %s fehlgeschlagen (%s), retry naechster "
                        "Tick", btype, slot, exc)
            continue
        if marker is None:
            write_marker(state_dir, btype, slot,
                         {"status": "failed", "type": btype,
                          "slot": slot.isoformat(), "pushed": False})
            continue
        write_marker(state_dir, btype, slot, marker)
        recent.insert(0, marker["text"])
        if late:
            # Nachgezogener Clip: sofort in die Queue (mit Guard). Haelt
            # der Guard oder schlaegt der Push fehl, uebernimmt due_push
            # im Nachzieh-Fenster (Marker-Flag deferred).
            marker["deferred"] = True
            if not _push_break_now(btype, slot, marker, state_dir,
                                   truth_state, now=now):
                write_marker(state_dir, btype, slot, marker)
