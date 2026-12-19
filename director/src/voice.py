"""Host-Break-Job v2 (Slot-Logik v2, M0.5.4, SPEC 1.5).

Die komplette alte Minuten-Mechanik (feste Planminuten :25/:57,
Suchfenster, 10-Minuten-Cap, Lead-6-Fenster, Push-Grace, Album-
Deferral, Stacking-Guard) ist ENTFERNT (abgesegnt 18.12.2026).
An ihre Stelle tritt die Playout-Uhr (src/clock.py): Weil die
Tages-Playlist deterministisch vorausberechenbar ist, wird fuer jeden
Slot der TATSAECHLICHE Zeitpunkt exakt berechnet.

Slots (Slot-Logik v2.1 "Rolling", Jakobs Entscheidung 18.12.2026):

  intro          am Anfang jedes Stunden-Slots, IMMER exakt nach den
                 News (Anker = Block-Ende; im Resume-Fall nach dem
                 fortgesetzten Song). Reihenfolge on air: Host-Zeile ->
                 statischer Programm-Intro-Clip -> Song. Der Clip
                 ertont auch bei Shows OHNE Host-Zeile (Autopilot).
  backannounce   ROLLING: keine Planminute. Nach der realen Ausspiel-
                 zeit der letzten Sprech-Einheit muessen mindestens
                 voice.min_gap_s (Default 10 min) vergehen, DANN die
                 erste Songgrenze (Luecke) - dort laeuft die naechste
                 Host-Zeile. Nach ihrem echten Abspielen gilt dieselbe
                 Regel wieder. Unterdrueckung am Stunden-Ende: Wuerde
                 der Outro+News-Block weniger als voice.outro_gap_s
                 (Default 7 min) nach der Zeile kommen, entfaellt sie.
  outro          Teil des untrennbaren Outro+News-Blocks am Stunden-
                 Ende (x:00:00-x:00:59, 30-Sekunden-Regel): Outro-Zeile
                 direkt vor den News, danach Song-Fortsetzung (im
                 Resume-Fall) oder der naechste Song, DANN das Intro -
                 sonst direkt das Intro. Die KI weiss, ob der Song
                 weitergeht (Interrupt + Resume) oder endet (Rand).

  Dazu einmal je Sende-Tag der Programmanfang 02:00 (Overnight-Start,
  ohne News): der Clip an der ersten Grenze des neuen Tags.

Die KI bekommt die exakt berechnete Playout-Uhr-Zeit (auf die Minute
gerundet) UND die Songs, die real davor/danach laufen (aus der Uhr,
nicht aus der Plan-Rechnung). Hosts sind zentral konfigurierbar
(station.yaml `hosts:`), Aufloesung v3 (Jakob 18.12.2026): PRO FORMAT
genau EIN Host (`host:` in formats.yaml, Liste = deterministische
Zufallswahl pro Sendung) -> Stations-Default; jede Zeile wird im
Ledger attribuiert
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
import random
import re
from datetime import date, datetime, timedelta

from src import orchestrate, persona

log = logging.getLogger("radiomatically.voice")

BREAK_TYPES = ("intro", "backannounce", "outro")
DEFAULT_LEAD_MIN = 6
DEFAULT_QUIET_HOURS = (23, 0, 1)
DEFAULT_MAX_CHARS = 320
DEFAULT_MIN_GAP_S = 600.0      # Rolling: mind. 10 min zwischen Einheiten
DEFAULT_OUTRO_GAP_S = 420.0    # Rolling: 7 min Mindest-Abstand zum Block
NOMINAL_LINE_DUR_S = 8.0       # Kette-Prognose ohne gerenderte Dauer
DEFAULT_PRE_PUSH_S = 60.0
ROLLING_HORIZON_S = 180.0   # Insertions-Horizont der Kette: laengstens
                           # Block (90 s) + Intro-Zeile + Clip nach Push
MIN_CHARS = 40
CLIP_MIN_S = 2.0
CLIP_MAX_S = 45.0
DAY_START_HOUR = 2          # Programmanfang 02:00 (Overnight, ohne News)
DAY_START_PUSH_MIN = 30     # Push-Fenster nach 02:00
RENDER_STALE_S = 900        # "rendering"-Marker aelter = erneut versuchen


# ---------------------------------------------------------------- Config

def voice_conf(station_cfg: dict | None) -> dict:
    """Voice-Einstellungen aus station.yaml mit Defaults (SPEC 4.7/1.5).

    v2.1 "Rolling": es gibt keine Planminuten (voice.slots) und keine
    Suchfenster (slot_window_s/max_late_min) mehr. Die Zwischen-Meldun-
    gen rollen nach realer Ausspielzeit (min_gap_s), das Outro haengt
    unteilbar vor den News (outro_gap_s = Unterdrueckungs-Abstand).
    """
    cfg = (station_cfg or {}).get("voice") or {}
    default_breaks = cfg.get("default_breaks") or list(BREAK_TYPES)
    lead_min = cfg.get("render_lead_min", DEFAULT_LEAD_MIN)
    return {
        "default_breaks": {t for t in BREAK_TYPES if t in default_breaks},
        "lead": int(lead_min) * 60,
        "max_chars": int(cfg.get("max_chars", DEFAULT_MAX_CHARS)),
        "quiet": set(int(h) for h in (cfg.get("quiet_hours")
                                      or DEFAULT_QUIET_HOURS)),
        "min_gap_s": float(cfg.get("min_gap_s", DEFAULT_MIN_GAP_S)),
        "outro_gap_s": float(cfg.get("outro_gap_s",
                                      DEFAULT_OUTRO_GAP_S)),
        "pre_push_s": float(cfg.get("pre_push_s", DEFAULT_PRE_PUSH_S)),
        "program_intro_clip": str(cfg.get("program_intro_clip") or ""),
        # M0.5.11 (Jakob 19.12.2026): der statische Programm-Intro-Clip
        # ertoent nicht nur am Stunden-Anfang, sondern nach JEDER
        # Backannounce-Zeile (FIFO: Zeile -> Clip -> Song).
        "program_clip_after_backannounce": bool(
            cfg.get("program_clip_after_backannounce", True)),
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
                 fmt_key: str, day_iso: str = "") -> str:
    """Aufloesung Format -> Host (v3, Jakob 18.12.2026): PRO FORMAT
    genau EIN Host. `host: "<id>"` in formats.yaml setzt ihn direkt,
    `host: [a, b]` waehlt deterministisch pro Sendung (Seed Tag|Format)
    EINEN aus der Liste - alle Zeilen derselben Show sprechen damit
    garantiert denselben Host, auch ueber Render/Adopt-Retrys hinweg.
    Aufgabe-spezifische Overrides (`hosts:`-Map) gibt es NICHT mehr;
    die News behalten ihr eigenes Modell (news_hosts-Alternierung).
    Ohne Angabe: Stations-Default-Host."""
    fmt = ((formats_cfg or {}).get("formats") or {}).get(fmt_key) or {}
    host = fmt.get("host")
    if isinstance(host, (list, tuple)):
        pool = [str(x).strip() for x in host if str(x).strip()]
        if pool:
            return random.Random(f"{day_iso}|{fmt_key}").choice(pool)
    elif host:
        return str(host)
    return hosts_conf(station_cfg)["default_host"]


def news_host_ids(station_cfg: dict | None) -> tuple[str, str]:
    """(News-Host 1, News-Host 2) - identisch erlaubt; Fallback: Host."""
    h = hosts_conf(station_cfg)
    pair = (h["news_hosts"] + [h["default_host"], h["default_host"]])[:2]
    return pair[0], pair[1]


def speaker_ref_for(station_cfg: dict | None, host_id: str,
                    state_dir: str | None = None) -> str | None:
    """Clone-Referenz des Hosts (v3, Jakob 18.12.2026): Expliziter
    speaker_ref in station.yaml gewinnt; sonst Namenskonvention
    <state>/voice/<host_id>.wav (Host "matto" -> matto.wav - die
    Datei wird vom Programm anhand des Host-Namens gefunden, kein
    Config-Eintrag noetig). Fehlt beides: None = Engine-Default
    (Env LLAMACPP_TTS_SPEAKER_REF)."""
    ref = str(host_def(station_cfg, host_id).get("speaker_ref")
              or "").strip()
    if ref:
        return ref
    if state_dir and host_id:
        cand = os.path.join(state_dir, "voice", f"{host_id}.wav")
        if os.path.exists(cand):
            return cand
    return None


def gag_entries(station_cfg: dict | None, host_id: str) -> list[dict]:
    """Running-Gag-Eintraege als [{phrase, hint}] (v3): Eintrag kann
    ein String (nur Phrase) oder eine Map {phrase, hint} sein. Der
    Hint sagt der KI, WIE/WANN der Gag einzusetzen ist; gebucht und
    substring-erkannt wird NUR die phrase - sie ist der stabile
    Schluessel fuer Ledger (gag_used_in_show/record_gag_use) und
    detect_gags. Paraphrasierte Einsaetze bleiben unentdeckt und
    der Gag frei (sichere Richtung, bestehende Semantik)."""
    out = []
    for g in (host_def(station_cfg, host_id).get("running_gags") or []):
        if isinstance(g, dict):
            phrase = str(g.get("phrase") or "").strip()
            if phrase:
                out.append({"phrase": phrase,
                            "hint": str(g.get("hint") or "").strip()})
        elif str(g).strip():
            out.append({"phrase": str(g).strip(), "hint": ""})
    return out


def running_gags(station_cfg: dict | None, host_id: str) -> list[str]:
    return [e["phrase"] for e in gag_entries(station_cfg, host_id)]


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
        # v2.1: Ohne aufloesbare Show gibt es nachts (quiet hours)
        # NICHTS mehr - das alte Outro-Fallback entfiel mit dem
        # Outro+News-Block (Outro ohne News existiert nicht).
        return set() if hour in conf["quiet"] \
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
                      program_start: bool = False,
                      first_past_idx: int | None = None,
                      news_block: dict | None = None,
                      gag_phrases: list[str] | None = None,
                      next_idx: int | None = None) -> dict:
    """Prompt-Kontext fuer einen Slot an der Grenze nach Song idx.

    past/upcoming sind die Songs, die REAL davor/danach laufen (aus der
    Playout-Uhr, nicht aus der Plan-Rechnung). v2.1 Rolling:

      first_past_idx  Backannounce: Songs SEIT der letzten Sprech-
                      Einheit (nicht ein festes Fenster) - die KI weiss
                      exakt, was seit ihrer letzten Zeile lief.
      news_block      Outro: {'mode', 'resume', 'interrupted'} - die KI
                      weiss, ob der Song nach den News FORTGESETZT wird
                      (Interrupt + Resume) oder hier endet (Rand).
      next_idx        M0.5.10 Fenster-Zwang (Outro): Override fuer die
                      Grenze, hinter der die NEUE Show startet - beim
                      Sprung ueber getilgte Altfenster-Songs zeigt
                      idx+1 naemlich noch ins Altfenster. win/upcoming/
                      next_show richten sich nach diesem Override.

    next_show nur am echten Fensterwechsel (M0.5.2c6-Lektion).
    program_start trifft nur auf intro zu: True = Willkommensgruß,
    False = kurze Fortsetzungszeile (KEINE neue Vorstellung).
    """
    target = orchestrate._vienna(target)
    win = show_after(flat, next_idx if next_idx is not None else idx)
    cur_win = (flat[idx][3] or {}) if 0 <= idx < len(flat) else win

    def songs(rng):
        return [_song_line(flat[i][2]) for i in rng if 0 <= i < len(flat)]

    if btype == "backannounce":
        # Rolling: alles seit der letzten Sprech-Einheit (max. 4,
        # aelteste zuerst), begrenzt auf die laufende Show
        lo = idx - 3
        if first_past_idx is not None:
            lo = max(min(first_past_idx, idx), idx - 3)
        past = songs(range(lo, idx + 1))
        upcoming = songs(range(idx + 1, idx + 3))
    elif btype == "outro":
        past = songs([idx])
        up_from = next_idx if next_idx is not None else idx
        upcoming = songs(range(up_from + 1, up_from + 3))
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
        "news_block": news_block or {},
        "host": host_id,
        "gags": list(gags or []),
        # M0.5.9: ALLE Gag-Phrasen aller Hosts - nur fuer die Validierung
        # (strip_fixed_phrases), nicht fuer den Prompt (der kriegt nur
        # die noch freien Gags via "gags").
        "gag_phrases": list(gag_phrases or []),
        "ledger_digest": ledger_digest,
    }


def usable_gags(ledger, station_cfg: dict | None, host_id: str,
                show_key: str, day_iso: str) -> list[dict]:
    """Running Gags, die in dieser Sendung noch frei sind (max. 1x pro
    Sendung, Jakobs Entscheidung 18.12.2026) - als Eintraege inkl.
    Hint fuer den Prompt."""
    out = []
    for e in gag_entries(station_cfg, host_id):
        if not ledger.gag_used_in_show(e["phrase"], show_key, day_iso):
            out.append(e)
    return out


def detect_gags(ledger, station_cfg: dict | None, host_id: str,
                text: str, show_key: str, day_iso: str) -> None:
    """Eingesetzte Gags buchen (Substring-Erkennung; paraphrasierte
    Einsaetze bleiben unentdeckt = Gag bleibt frei, sichere Richtung)."""
    low = (text or "").lower()
    for gag in running_gags(station_cfg, host_id):
        if gag.lower() in low:
            ledger.record_gag_use(gag, show_key, day_iso)


# ------------------------------------------------- Pflicht-Regeln (M0.5.10)

def song_rules_for(station_cfg: dict | None, host_id: str) -> list[dict]:
    """Pflicht-Regeln eines Hosts (station.yaml
    hosts.definitions.<id>.song_rules) als [{artist, rule}].

    ANDERS ALS RUNNING GAGS: Eine song_rule ist PFLICHT, nicht Option.
    Sie gilt ohne Limit (jedes Vorkommen des Artists, auch mehrmals pro
    Sendung) und wird NICHT im Ledger gebucht - deshalb hat sie kein
    Wiederholungs-Budget und keinen detect-Schritt (Jakob 18.12.2026:
    Benni muss JEDES Mal bekennen, wie sehr er Billy Idol liebt)."""
    out = []
    for r in (host_def(station_cfg, host_id).get("song_rules") or []):
        if isinstance(r, dict):
            artist = str(r.get("artist") or "").strip()
            rule = str(r.get("rule") or "").strip()
            if artist and rule:
                out.append({"artist": artist, "rule": rule})
    return out


def apply_song_rules(station_cfg: dict | None, host_id: str,
                     ctx: dict) -> None:
    """Pflicht-Regeln des Hosts in den Kontext legen, wenn ein
    betroffener Artist in past/upcoming vorkommt: ctx['mandatory'] =
    [regeltext]. Der Prompt (persona.break_user_prompt) rendert daraus
    einen MANDATORY-Block - Pflicht ohne Limit, keine Ledger-Buchung,
    keine Wiederholungspruefung dieser Floskeln (strip_fixed_phrases)."""
    rules = song_rules_for(station_cfg, host_id)
    if not rules:
        return
    hay = " ".join(list(ctx.get("past") or [])
                   + list(ctx.get("upcoming") or [])).casefold()
    out = [r["rule"] for r in rules
           if r["artist"].casefold() in hay]
    if out:
        ctx["mandatory"] = out


# ---------------------------------------------------------------- Validate

# M0.5.9, On-Air-Fund 18.12.2026: Bewusst GLEICHBLEIBENDE Floskeln der
# Persona duerfen die 5-Gramm-Wiederholungspruefung NICHT ausloesen.
# Fund: (a) Der News-System-Prompt zwingt den letzten Bulletin-Block
# auf die feste Sign-off-Zeile "More music right here on <Sender>." -
# nach der ersten erfolgreichen News des Tages lag deren Sign-off in
# den letzten 12 Ledger-Zeilen und JEDES Folge-Bulletin starb am
# letzten Block ("Block N: 5-Wort-Wiederholung", 18/19/20 Uhr nachein-
# ander). (b) Host-Lines mit Running-Gag-Phrasen ("if you ignore all
# better") kollidierten mit aelteren Gag-Einsaetzen aus dem Vorfenster
# und wurden verworfen. Die Pruefung soll STORY-Wiederholung verhindern,
# nicht Persona-Stil - deshalb werden diese Floskeln vor dem Vergleich
# aus BEIDEN Seiten entfernt, der Rest bleibt scharf.
FIXED_PHRASE_PATTERNS = [
    # News-Sign-off (System-Prompt-Vorgabe, mit und ohne Sendername)
    re.compile(r"more\s+music\s+right\s+(?:here\s+on\s+[^.,;:!?]*"
               r"|after\s+this)\.?", re.IGNORECASE),
    # Zeitcheck-Opener des ersten News-Blocks ("It's 20 o'clock, ...")
    re.compile(r"it'?s\s+\d{1,2}\s+o'?clock\s*,\s*the\s+news\s*:",
               re.IGNORECASE),
    # M0.5.10 Pflicht-Regel-Floskeln (Benni/Billy Idol, unbegrenzt
    # einsetzbar): Die Liebesbekundung ist Persona-PFLICHT, keine Story-
    # Wiederholung - sie darf die 5-Gramm-Pruefung nicht toeten.
    re.compile(r"how\s+fucking\s+much\s+i\s+love\s+[^.!?]*",
               re.IGNORECASE),
    re.compile(r"(?:he'?s|he\s+is)\s+the\s+fucking\s+"
               r"(?:greatest|best)[^.!?]*", re.IGNORECASE),
]


def strip_fixed_phrases(text: str, extra: list[str] | None = None) -> str:
    """Entfernt gleichbleibende Floskeln (News-Sign-off, Zeitcheck,
    Running-Gag-Phrasen) aus dem Text - fuer die Wiederholungspruefung.

    extra = zusaetzliche exakte Phrasen (z. B. alle Gag-Phrasen aller
    Hosts). Rueckgabe: Text ohne diese Floskeln, Whitespace normale-
    isiert; nur fuer N-Gramm-/Exakt-Vergleiche gedacht, nicht on air.
    """
    out = text or ""
    for pat in FIXED_PHRASE_PATTERNS:
        out = pat.sub(" ", out)
    for ph in extra or []:
        ph = str(ph or "").strip()
        if ph:
            out = re.sub(re.escape(ph), " ", out, flags=re.IGNORECASE)
    return " ".join(out.split())


def all_gag_phrases(station_cfg: dict | None) -> list[str]:
    """Gag-Phrasen ALLER Host-Definitionen (nicht nur des Sprechers).

    Die Recent-Lines im Validierungs-Set stammen von jedem Host, Gags
    sind persona-Festeinrichtung - deshalb stripped die Validierung
    alle, egal wer die neue Zeile spricht.
    """
    out: list[str] = []
    defs = hosts_conf(station_cfg).get("definitions") or {}
    for hid in defs:
        out.extend(running_gags(station_cfg, hid))
    return out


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
    # M0.5.9: Exakt-/N-Gramm-Vergleich gegen die um feste Floskeln
    # (Sign-off, Zeitcheck, Gag-Phrasen) bereinigten Texte - Persona-
    # Stil darf nicht als Wiederholung zaehlen, Story-Inhalt bleibt
    # scharf. Gags: ctx["gag_phrases"] = alle Phrasen aller Hosts.
    gag_phrases = [str(g) for g in (ctx.get("gag_phrases") or [])]
    fixed = strip_fixed_phrases(text, gag_phrases)
    fixed_recent = [strip_fixed_phrases(r, gag_phrases) for r in recent_lines]
    if fixed and fixed.lower() in [r.lower() for r in fixed_recent]:
        return False, "exakte Wiederholung"
    if fixed_recent and _has_repeat_ngram(fixed, fixed_recent):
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
                     duration_fn=None, log_missing: bool = True
                     ) -> tuple[str | None, float]:
    """Statischer Programm-Intro-Clip der Show (v3, Jakob 18.12.2026):
    Shows haben KEINEN intro_clip-Key mehr - die Datei wird per Namens-
    konvention erkannt: <onair>/imaging/intro_<fmt_key>.mp3 (Format
    "album_marathon" -> intro_album_marathon.mp3). Fehlt sie, greift der
    Stations-Fallback voice.program_intro_clip; fehlt auch der oder
    existiert keine der Dateien: None = der Slot laeuft ohne Clip.
    Die News haben ihr eigenes, SEPARATES Intro (news.intro_clip,
    news.py - Namenskonvention greift hier nicht).
    Rueckgabe (Queue-Pfad, Dauer in s).
    """
    names = [f"intro_{fmt_key}.mp3"]
    fb = voice_conf(station_cfg)["program_intro_clip"]
    if fb and fb not in names:
        names.append(fb)
    for name in names:
        rel = os.path.join("imaging", name)
        path = os.path.join(onair_dir, rel)
        if not os.path.exists(path):
            continue
        dur = (duration_fn or _clip_duration)(path)
        if not dur or dur <= 0:
            continue
        return os.path.join("/onair", rel), dur
    if log_missing:
        log.warning("Programm-Intro-Clip fehlt: intro_%s.mp3 "
                    "(Slot laeuft ohne)", fmt_key)
    else:
        log.debug("Programm-Intro-Clip fehlt: intro_%s.mp3", fmt_key)
    return None, 0.0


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


def _push_backannounce_clip(marker: dict, state_dir: str, day_iso: str,
                            station_cfg: dict, formats_cfg: dict | None,
                            onair_dir: str) -> None:
    """M0.5.11 (Jakob 19.12.2026): der statische Programm-Intro-Clip
    ertoent nach JEDER Backannounce-Zeile in derselben breaks-Queue
    (FIFO: Zeile -> Clip -> Song). Best effort: Die Host-Zeile ist
    schon gepusht - ein fehlgeschlagener Clip-Push darf KEIN Retry
    ausloesen (das wuerde die Zeile doppeln); der Clip bleibt weg."""
    from src import queue
    fmt = str(marker.get("fmt") or "")
    if not fmt:
        # Alter Marker ohne fmt (vor M0.5.11 geplant): ohne Clip.
        return
    clip, clip_dur = program_clip_for(station_cfg, formats_cfg, fmt,
                                      onair_dir, log_missing=False)
    if not clip:
        return
    try:
        queue.push_clip(clip, queue_id="breaks")
    except Exception as exc:  # noqa: BLE001
        log.warning("Programm-Clip nach Backannounce %s fehlgeschlagen "
                    "(bleibt weg, kein Retry): %s", marker.get("slot"), exc)
        return
    _insert_clock(state_dir, day_iso,
                  f"{marker.get('slot', '')[:16]}_intro_clip",
                  int(marker.get("idx", 0)), clip_dur, "intro_clip",
                  os.path.basename(clip))
    log.info("Programm-Intro-Clip nach Backannounce -> Queue (%.1f s)",
             clip_dur)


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
    if btype == "backannounce" and voice_conf(station_cfg)[
            "program_clip_after_backannounce"]:
        _push_backannounce_clip(marker, state_dir, day_iso, station_cfg,
                                formats_cfg, onair_dir)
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

    v2.1: Der Anker ist das Ende des GESAMTEN Blocks (Outro-Zeile +
    News), der Marker traegt outro_dur. Bei Interrupt MIT Resume wird
    der unterbrochene Song erst zu Ende gespielt, DANN das Intro.
    """
    from src import clock as clockmod
    status = news_marker.get("status")
    news_at = datetime.fromisoformat(news_marker["target"])
    if status in ("failed", "skipped"):
        # Block entfaellt ganz (keine News, kein Outro): das Intro
        # sitzt an der ersten Songgrenze ab der vollen Stunde (kein
        # Suchfenster und kein Cap mehr, Rolling-Logik).
        slot = clockmod.boundary_after(clock, news_at)
        if "dropped" in slot:
            return {"case": "dropped", "reason": slot["dropped"]}
        return {"case": "news_failed", "at": slot["at"],
                "idx": slot["idx"]}
    total = float(news_marker.get("total_dur") or 0.0) \
        + float(news_marker.get("outro_dur") or 0.0)
    block_end = news_at + timedelta(seconds=total)
    idx = int(news_marker.get("idx") or 0)
    if news_marker.get("program_change") \
            and news_marker.get("jump_to") is not None:
        # M0.5.10 Fenster-Zwang: Das Intro gehoert zur NEUEN Show am
        # Sprungziel - nicht zum (ggf. weit entfernten) alten idx,
        # sonst wuerde show_after(flat, idx) ein SKIPPTES Lied des
        # Altfensters liefern und das Intro der falschen Show gelten.
        # Resume gibt es am Fensterstart nie -> immer after_news.
        return {"case": "after_news", "at": block_end,
                "idx": int(news_marker["jump_to"]) - 1}
    if news_marker.get("mode") == "boundary":
        # Fall A: Block am Songrand in der breaks-Queue, das Intro
        # folgt in derselben Queue direkt dahinter (FIFO).
        return {"case": "after_news", "at": block_end, "idx": idx}
    # Fall B (Interrupt): Programmanfang -> Clips direkt nach dem
    # Block; sonst: zunaechst der unterbrochene Song zu Ende, DANN
    # das Intro.
    if news_marker.get("resume"):
        rest = float(news_marker.get("rest_s") or 0.0)
        return {"case": "after_resume",
                "at": block_end + timedelta(seconds=rest), "idx": idx}
    return {"case": "after_news", "at": block_end, "idx": idx}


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
    total = float(news_marker.get("total_dur") or 0.0) \
        + float(news_marker.get("outro_dur") or 0.0)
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
    from src import news as newsmod
    nconf = newsmod.news_conf(station_cfg)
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

    # --- 1) Pushes: intro + rolling Backannounce. Das Outro pusht der
    #     News-Block-Push mit (news.py, FIFO im selben Queue-Eintrag).
    pushed_any = False
    for h_abs in hours:
        hour_dt = _planned(day, h_abs, 0)
        marker = read_marker(state_dir, "intro", hour_dt)
        if not (marker and marker.get("status") == "rendered"
                and not marker.get("pushed")):
            continue
        target = datetime.fromisoformat(marker["target"])
        due = _intro_push_due(marker,
                              _news_marker_for(state_dir, hour_dt),
                              now, conf)
        late = now > target + timedelta(seconds=conf["lead"] + 600)
        if due and not late:
            if _push_marker("intro", hour_dt, marker, state_dir, day_iso,
                            onair_dir, station_cfg, formats_cfg):
                pushed_any = True
                continue
        elif late:
            marker["status"] = "skipped"
            marker["reason"] = "Ziel-Fenster weit ueberschritten"
            write_marker(state_dir, "intro", hour_dt, marker)
            log.info("Intro %s verfallen: Ziel %s weit zurueck",
                     hour_dt, target)

    for m in _active_backannounce(state_dir, day_iso):
        planned_dt = datetime.fromisoformat(m.get("slot") or
                                            m.get("target"))
        target = datetime.fromisoformat(m["target"])
        if m.get("status") == "rendered":
            if now >= target - timedelta(seconds=conf["pre_push_s"]):
                if now <= target + timedelta(seconds=60):
                    if _push_marker("backannounce", planned_dt, m,
                                    state_dir, day_iso, onair_dir,
                                    station_cfg, formats_cfg):
                        pushed_any = True
                else:
                    m["status"] = "skipped"
                    m["reason"] = "Ziel-Fenster verpasst"
                    write_marker(state_dir, "backannounce", planned_dt, m)
                    log.info("Rolling-Hostline %s verfallen: Ziel %s "
                             "verpasst", planned_dt, target)
        elif m.get("status") == "planned" and \
                now > target + timedelta(seconds=conf["lead"] + 120):
            # Render war nie faellig geworden (z. B. Director-Ausfall):
            # Ziel ist alt, die Kette rechnet neu.
            m["status"] = "skipped"
            m["reason"] = "Render nicht mehr zeitgerecht"
            write_marker(state_dir, "backannounce", planned_dt, m)

    if pushed_any:
        # Gerade gepushte Clips stehen (noch) nicht in der Tick-Uhr:
        # neu bauen, sonst wuerde die Rolling-Kette an der gepushten
        # Grenze sofort eine zweite Zeile planen.
        clock = clockmod.build_clock(state_dir, plan, truth_state,
                                     station_cfg)

    # --- 2a) Intro planen (haengt an den News, wie bisher)
    for h_abs in hours:
        hour_dt = _planned(day, h_abs, 0)
        planned = hour_dt
        news_marker = _news_marker_for(state_dir, planned)
        tbound = hour_dt + timedelta(seconds=1800)
        if news_marker and news_marker.get("mode") == "interrupt" \
                and news_marker.get("resume"):
            tbound = (datetime.fromisoformat(
                news_marker["target"])
                + timedelta(seconds=float(
                    news_marker.get("total_dur") or 0)
                    + float(news_marker.get("outro_dur") or 0)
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
        break

    # --- 2b) Outro planen: Teil des Outro+News-Blocks der kommenden
    #     News-Stunde (Marker-Slot = News-Stunde). Sobald der News-
    #     Marker gerendert ist (~:50); gepusht wird vom News-Push.
    for h_abs in hours:
        hour_dt = _planned(day, h_abs, 0)
        if hour_dt.hour not in nconf["hours"]:
            continue
        news_marker = _news_marker_for(state_dir, hour_dt)
        if news_marker and news_marker.get("status") == "rendered":
            _plan_outro(hour_dt, news_marker, clock, flat, conf,
                        station_cfg, formats_cfg, state_dir,
                        onair_dir, ledger, day_iso, now, dispatch)

    # --- 2c) Rolling-Hostline (backannounce): min. min_gap_s nach der
    #     letzten Sprech-Einheit, erste Luecke, 7-Min-Outro-Abstand.
    _plan_rolling(clock, flat, conf, station_cfg, formats_cfg, state_dir,
                  onair_dir, ledger, day_iso, now, dispatch, nconf)

    # --- 3) Programmanfang 02:00 (Overnight, ohne News)
    _day_start_tick(now, station_cfg, formats_cfg, state_dir, onair_dir,
                    ledger, conf, dispatch)


def current_break_types(formats_cfg: dict | None, flat: list, idx: int,
                       conf: dict, hour: int) -> set:
    """Show-Politik des Fensters, das gerade LAEUFT (flat[idx]).

    Fuer das Outro verabschiedet sich die ENDEDE Show (Jakobs v2.1) -
    nicht die naechste; die normale allowed_break_types()-Kaskade
    (show_after) gilt fuer intro/backannounce.
    """
    win = (flat[idx][3] or {}) if 0 <= idx < len(flat) else {}
    fkey = win.get("format") or ""
    fmt = ((formats_cfg or {}).get("formats") or {}).get(fkey) or {}
    breaks = fmt.get("breaks")
    if breaks is not None:
        return {t for t in BREAK_TYPES if t in breaks}
    if not fkey:
        return set() if hour in conf["quiet"] \
            else set(conf["default_breaks"])
    return set(conf["default_breaks"])


# ------------------------------------------------- Rolling-Kette (v2.1)

def voice_units(clock) -> list[tuple]:
    """Alle Sprech-Einheiten des Tages aus den Uhr-Insertionen,
    aufsteigend: [(play_start, play_end, insertion)]. Die Insertion
    nach Song k spielt an der Grenze end(k) - genau dort, wo die Uhr
    sie auch ansetzt. MEHRERE Einheiten an derselben Grenze (Outro+
    News-Block, dann Intro-Zeile, dann Programm-Clip) spielen
    sequenziell und TROCKEN: jede startet nach der vollen Dauer der
    vorherigen (M0.5.9: die .liq-Queues kennen KEINE Ueberblendung,
    to_breaks startet Clips trocken und to_music faded nur den ersten
    Sekundenbereich des Folgesongs hoch - der Clip belegt also seine
    volle Dauer, kein Crossfade-Anteil)."""
    by_idx: dict[int, list] = {}
    for ins in clock.insertions:
        by_idx.setdefault(int(ins.get("after_idx", 0)), []).append(ins)
    out = []
    for idx, group in by_idx.items():
        t = clock.end(idx)
        for ins in group:
            dur = max(float(ins.get("duration_s") or 0), 0.0)
            out.append((t, t + timedelta(seconds=dur), ins))
            t += timedelta(seconds=dur)
    out.sort(key=lambda x: x[0])
    return out


def last_unit(clock, not_after: datetime) -> tuple | None:
    """(play_end, after_idx) der letzten Sprech-Einheit, die bis
    `not_after` (inkl.) gestartet ist - Basis der Rolling-Kette.
    Insertionen entstehen erst mit dem Push (pre_push_s vor dem Rand),
    jede gepushte Einheit ist also echt bzw. unmittelbar imminent."""
    from src import orchestrate as _o
    not_after = _o._vienna(not_after)
    last = None
    for start, end, ins in voice_units(clock):
        if start <= not_after:
            last = (end, int(ins.get("after_idx", 0)))
        else:
            break
    return last


def next_outro_target(clock, nconf, from_t: datetime) -> datetime | None:
    """Start des naechsten Outro+News-Blocks NACH from_t (None = kein
    News-Block im Rest des Tages). Reine Uhr-Rechnung - der Marker
    ist dafuer nicht noetig, die Unterdrueckungs-Regel braucht ihn
    frueh (die Rolling-Kette plant lange vor dem Block)."""
    from src import orchestrate as _o
    from_t = _o._vienna(from_t)
    day = from_t.date()
    for h in range(from_t.hour, from_t.hour + 25):
        hour_dt = _planned(day, h, 0)
        if hour_dt < from_t:
            continue
        if hour_dt.hour not in nconf["hours"]:
            continue
        ns = clockmod_news_slot(clock, hour_dt)
        if ns["at"] > from_t:
            return ns["at"]
    return None


def pending_line_end(state_dir: str, day, now: datetime) -> \
        datetime | None:
    """Ende der letzten noch AUSSTEHENDEN Sprech-Einheit aus Markern
    (News-Block + Outro, Stunden-Intro), soweit ihr Ziel in der Zukunft
    liegt. Die Uhr-Insertion entsteht erst mit dem Push - bis dahin
    haelt der Marker die geplante Ausspielzeit vor (Jakobs Regel: die
    Kette misst sich an der REALen Ausspielung, auch wenn die Zeile
    erst noch kommt, z. B. Intro nach Resume-Rest)."""
    best = None
    for h in (now.hour, now.hour + 1):
        hour_dt = _planned(day, h, 0)
        for btype in ("news", "intro"):
            m = read_marker(state_dir, btype, hour_dt)
            if not m or m.get("status") not in ("rendered", "pushed"):
                continue
            try:
                t = orchestrate._vienna(datetime.fromisoformat(
                    m.get("target") or ""))
            except ValueError:
                continue
            if btype == "news":
                dur = (float(m.get("total_dur") or 0)
                       + float(m.get("outro_dur") or 0))
                if m.get("resume"):
                    dur += float(m.get("rest_s") or 0)  # Song-Rest
            else:
                dur = float(m.get("duration_s") or 0)
            end = t + timedelta(seconds=dur)
            if end > now and (best is None or end > best):
                best = end
    return best


def clockmod_news_slot(clock, hour_dt: datetime) -> dict:
    """news_slot ohne zirkulaeren Import (src.clock lazy)."""
    from src import clock as clockmod
    return clockmod.news_slot(clock, hour_dt)


def _active_backannounce(state_dir: str, day_iso: str) -> list[dict]:
    """Aktive (nicht erledigte) Rolling-Marker des Sende-Tags.

    Rolling-Ziele koennen wandern (Drift/Insertionen); statt eines
    festen Keys adoptiert der Planner das eine aktive Marker-File im
    Tages-Verzeichnis. Der Pfad ist nur Ablage, das echte Ziel steht
    im Marker (slot/target)."""
    d = os.path.join(state_dir, "voice", day_iso)
    out = []
    if not os.path.isdir(d):
        return out
    for name in sorted(os.listdir(d)):
        if not name.endswith("_backannounce.json"):
            continue
        try:
            with open(os.path.join(d, name), encoding="utf-8") as f:
                m = json.load(f)
        except (ValueError, OSError):
            continue
        if (m and m.get("status") in ("planned", "rendering", "rendered")
                and not m.get("pushed")):
            out.append(m)
    return out


def _plan_rolling(clock, flat, conf, station_cfg, formats_cfg, state_dir,
                  onair_dir, ledger, day_iso: str, now: datetime,
                  dispatch, nconf) -> None:
    """Rolling-Hostline (backannounce): Ziel = erste Songgrenze nach
    Ende der letzten Sprech-Einheit + min_gap_s. Unterdrueckt, wenn der
    Outro+News-Block weniger als outro_gap_s danach kaeme. Genau EINE
    aktive Zeile gleichzeitig (die naechste haengt an der Ausspielzeit
    dieser - ihr Insertion liefert die echte Ende-Zeit)."""
    from src import clock as clockmod
    day = orchestrate.sende_day(now)
    active = _active_backannounce(state_dir, day_iso)
    if active:
        m = active[0]
        if m.get("status") in ("rendering", "rendered"):
            if m.get("status") == "rendering" \
                    and not _rendering_fresh(m, now):
                # Director-Neustart mitten im Render: zurueck auf
                # planned, der naechste Tick schickt neu losschicken.
                m["status"] = "planned"
                write_marker(state_dir, "backannounce",
                             datetime.fromisoformat(m["slot"]
                                                    or m["target"]), m)
            return        # in Arbeit bzw. fertig: Push-Teil tut Rest
        if m.get("status") != "planned":
            return
        # Geplante Zeile adoptieren: Render wird faellig, sobald der
        # Lead erreicht ist (geplant war frueher moeglich, wenn die
        # naechste Grenze noch fern lag - selbst heilen, Kette haelt).
        target = datetime.fromisoformat(m["target"])
        idx = int(m.get("idx") or 0)
        if now < target - timedelta(seconds=conf["lead"]):
            return
    else:
        lu = last_unit(clock, now + timedelta(seconds=ROLLING_HORIZON_S))
        pend = pending_line_end(state_dir, day, now)
        if pend is not None and (lu is None or pend > lu[0]):
            last_end, _last_idx = pend, None
        elif lu is not None:
            last_end, _last_idx = lu
        else:
            last_end = None
        t_min = (last_end + timedelta(seconds=conf["min_gap_s"])
                 if last_end is not None else now)
        t_min = max(t_min, now)
        slot = clockmod.boundary_after(clock, t_min)
        if slot.get("dropped"):
            return
        target, idx = slot["at"], slot["idx"]

        # 7-Minuten-Regel: Outro-Block dicht dahinter -> Zeile entfaellt
        outro_at = next_outro_target(clock, nconf, t_min)
        if outro_at is not None and target > outro_at - timedelta(
                seconds=conf["outro_gap_s"]):
            log.debug("Rolling-Hostline bei %s unterdrueckt: Outro-Block "
                      "%s < %d s Abstand", target, outro_at,
                      int(conf["outro_gap_s"]))
            return

        # Show-Politik am Zielrand (die Show, die dort weiterlaeuft)
        allowed = allowed_break_types(formats_cfg, flat, idx, conf,
                                      target.hour)
        if "backannounce" not in allowed:
            return
        # M0.5.11: fmt im Marker fuehren - der Push haengt den
        # Programm-Intro-Clip DERSELBEN Show dahinter.
        fmt_key = show_after(flat, idx).get("format", "")
        marker = {"status": "planned", "type": "backannounce",
                  "slot": target.isoformat(), "target": target.isoformat(),
                  "idx": idx, "fmt": fmt_key, "pushed": False}
        write_marker(state_dir, "backannounce", target, marker)
        if now < target - timedelta(seconds=conf["lead"]):
            return                      # Render noch nicht faellig

    # ---- Render-Teil (frisch geplant oder adoptiert): Kontext JETZT
    # bauen - Ledger-Digest und Gags koennen seit der Planung wachsen.
    win = show_after(flat, idx)
    host_id = resolve_host(station_cfg, formats_cfg,
                           win.get("format", ""), day_iso)
    show_key = win.get("key", "")
    gags = usable_gags(ledger, station_cfg, host_id, show_key, day_iso)
    # Songs seit der letzten Sprech-Einheit: die KI weiss exakt, was
    # seit ihrer letzten Zeile lief (Jakobs Anforderung 18.12.2026)
    lu = last_unit(clock, now + timedelta(seconds=ROLLING_HORIZON_S))
    first_past = (lu[1] + 1) if lu is not None else None
    ctx = context_for_break(flat, target, idx, "backannounce",
                            host_id=host_id,
                            ledger_digest=ledger.digest(host=host_id),
                            gags=gags, first_past_idx=first_past,
                            gag_phrases=all_gag_phrases(station_cfg))
    apply_song_rules(station_cfg, host_id, ctx)
    ctx["station_name"] = persona.speakable_station_name(station_cfg)

    marker = {"status": "rendering", "type": "backannounce",
              "slot": target.isoformat(), "target": target.isoformat(),
              "idx": idx, "fmt": win.get("format", ""), "pushed": False,
              "dispatched_at": now.isoformat()}
    write_marker(state_dir, "backannounce", target, marker)

    def job():
        recent = ledger.recent_lines(12)
        try:
            m = render_break("backannounce", target, target, ctx,
                             recent, ledger, state_dir, onair_dir,
                             speaker_ref=speaker_ref_for(station_cfg,
                                                        host_id,
                                                        state_dir))
        except Exception as exc:  # noqa: BLE001
            log.warning("Render backannounce %s fehlgeschlagen (%s), "
                        "retry", target, exc)
            m0 = read_marker(state_dir, "backannounce", target)
            if m0 and m0.get("status") == "rendering":
                m0["status"] = "planned"
                write_marker(state_dir, "backannounce", target, m0)
            return
        if m is None:
            write_marker(state_dir, "backannounce", target,
                         {"status": "failed", "type": "backannounce",
                          "slot": target.isoformat(),
                          "target": target.isoformat(),
                          "pushed": False})
            return
        m["idx"] = idx
        m["fmt"] = win.get("format", "")
        detect_gags(ledger, station_cfg, host_id, m["text"], show_key,
                    day_iso)
        write_marker(state_dir, "backannounce", target, m)

    dispatch(f"{day_iso}:{target.strftime('%H%M')}:backannounce", job)


def _plan_outro(news_hour_dt: datetime, news_marker: dict, clock, flat,
                conf, station_cfg, formats_cfg, state_dir, onair_dir,
                ledger, day_iso: str, now: datetime, dispatch) -> None:
    """Outro-Zeile des untrennbaren Outro+News-Blocks: Ziel = Block-
    Start (News-Target), Host = die ENDEDE Show. Gepusht wird sie vom
    News-Block-Push (news.py, FIFO: Outro -> News-Intro -> Bloecke),
    die Insertion deckt den GESAMTEN Block ab. Die KI weiss ueber
    news_block, ob der Song nach den News fortgesetzt wird."""
    btype = "outro"
    marker = read_marker(state_dir, btype, news_hour_dt)
    if marker and marker.get("status") in ("rendered", "pushed",
                                           "skipped", "failed"):
        return
    if _rendering_fresh(marker, now):
        return
    if news_marker.get("status") not in ("rendered", "pushed"):
        return          # Block noch nicht entschieden: kein Outro-Ziel
    target = datetime.fromisoformat(news_marker["target"])
    idx = int(news_marker.get("idx") or 0)
    hour = news_hour_dt.hour
    allowed = current_break_types(formats_cfg, flat, idx, conf, hour)
    if "outro" not in allowed:
        if not marker:
            write_marker(state_dir, btype, news_hour_dt,
                        {"status": "skipped", "type": btype,
                         "slot": news_hour_dt.isoformat(),
                         "reason": "Show-Politik schliesst das Outro aus",
                         "pushed": False})
            log.info("Outro %s entfaellt: Show-Politik", news_hour_dt)
        return
    win = (flat[idx][3] or {}) if 0 <= idx < len(flat) else \
        show_after(flat, idx)
    host_id = resolve_host(station_cfg, formats_cfg,
                           win.get("format", ""), day_iso)
    show_key = win.get("key", "")
    gags = usable_gags(ledger, station_cfg, host_id, show_key, day_iso)
    interrupted = (news_marker.get("mode") == "interrupt")
    news_block = {"mode": news_marker.get("mode"),
                  "resume": bool(news_marker.get("resume")),
                  "song_continues": bool(interrupted
                                         and news_marker.get("resume")),
                  "interrupted_song": (_song_line(flat[idx][2])
                                      if interrupted
                                      and 0 <= idx < len(flat) else "")}
    # M0.5.10 Fenster-Zwang: Outro bei Programmunterwechsel - next_show
    # und upcoming muessen die NEUE Show am Sprungziel zeigen, nicht
    # die getilgten Reste des Altfensters.
    jump_next = None
    if (news_marker.get("program_change")
            and news_marker.get("jump_to") is not None):
        jump_next = int(news_marker["jump_to"]) - 1
    ctx = context_for_break(flat, target, idx, btype,
                            host_id=host_id,
                            ledger_digest=ledger.digest(host=host_id),
                            gags=gags, news_block=news_block,
                            gag_phrases=all_gag_phrases(station_cfg),
                            next_idx=jump_next)
    apply_song_rules(station_cfg, host_id, ctx)
    ctx["station_name"] = persona.speakable_station_name(station_cfg)
    if not marker:
        marker = {"status": "planned", "type": btype,
                  "slot": news_hour_dt.isoformat(),
                  "target": target.isoformat(), "idx": idx,
                  "pushed": False}
        write_marker(state_dir, btype, news_hour_dt, marker)
    marker["status"] = "rendering"
    marker["dispatched_at"] = now.isoformat()
    write_marker(state_dir, btype, news_hour_dt, marker)

    def job():
        recent = ledger.recent_lines(12)
        try:
            m = render_break(btype, news_hour_dt, target, ctx, recent,
                             ledger, state_dir, onair_dir,
                             speaker_ref=speaker_ref_for(station_cfg,
                                                          host_id,
                                                          state_dir))
        except Exception as exc:  # noqa: BLE001
            log.warning("Render outro %s fehlgeschlagen (%s), retry",
                        news_hour_dt, exc)
            m0 = read_marker(state_dir, btype, news_hour_dt)
            if m0 and m0.get("status") == "rendering":
                m0["status"] = "planned"
                write_marker(state_dir, btype, news_hour_dt, m0)
            return
        if m is None:
            write_marker(state_dir, btype, news_hour_dt,
                         {"status": "failed", "type": btype,
                          "slot": news_hour_dt.isoformat(),
                          "target": target.isoformat(),
                          "pushed": False})
            return
        m["idx"] = idx
        detect_gags(ledger, station_cfg, host_id, m["text"], show_key,
                    day_iso)
        write_marker(state_dir, btype, news_hour_dt, m)

    dispatch(f"{day_iso}:{news_hour_dt.strftime('%H%M')}:outro", job)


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
    host_id = resolve_host(station_cfg, formats_cfg, fmt_key, day_iso)
    gags = usable_gags(ledger, station_cfg, host_id, show_key, day_iso)
    program_start = win.get("key") != cur_win.get("key")
    ctx = context_for_break(flat, target, idx, btype,
                            host_id=host_id,
                            ledger_digest=ledger.digest(host=host_id),
                            gags=gags, program_start=program_start,
                            gag_phrases=all_gag_phrases(station_cfg))
    apply_song_rules(station_cfg, host_id, ctx)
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
                                                          host_id,
                                                          state_dir))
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
                               win.get("format", ""),
                               day_start.date().isoformat())
        ctx = context_for_break(flat, day_start, -1, btype,
                                host_id=host_id,
                                ledger_digest=ledger.digest(host=host_id),
                                program_start=True,
                                gag_phrases=all_gag_phrases(station_cfg))
        apply_song_rules(station_cfg, host_id, ctx)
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
                                                              host_id,
                                                              state_dir))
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