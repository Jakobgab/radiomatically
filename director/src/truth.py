"""Wahrheits-Fix (M0.5.2c): die reale Playout-Position ist die Wahrheit.

Problem (on air 17.12.): Der Director plant gegen die Stundenuhr
(Airtimes im Plan), aber das Playout laeuft als FREIE M3U-Sequenz und
kennt keine Uhr. Zwei sichtbare Folgen:

  - Next-up auf der Now-Playing-Seite rechnet gegen Plan-Airtimes und
    driftet von der Realitaet weg - nach jedem Liquidsoap-Neustart
    (der die M3U von Zeile 1 abspielt) um Stunden.
  - Host-Breaks kontextualisieren gegen die Plan-Uhr, waehrend wirklich
    etwas anderes laeuft.

Loesung: Liquidsoap sagt via Icecast-ICY, was WIRKLICH laeuft. Der
Director pollt den Titel (wie die WebUI, src/webui.py), matchet ihn
gegen die flache Tages-Sequenz (= M3U-Reihenfolge, orchestrate._flatten)
und trackt so die reale Position. Daraus: Next-up, Show und Break-
Kontext.

M0.5.2c3 (Plan-Uhr-Disziplin): Zu jeder Zeit wird ZUSAETZLIE die
Plan-Uhr-Position berechnet (truth.plan_position): der Index, an dem
das Playout waere, wenn der Tag seit 02:00 planmaessig liefe - "die
Position, an der man aktuell waere, wenn das Programm bis zur aktuellen
Stelle der Stunde planmaessig abgespielt haette". Ein Ruecksprung der
realen Position (Liquidsoap-Neustart, Replay, Tagesende-Loop) heilt
jetzt nicht mehr nur "hinter der letzten Position weiter", sondern
springt direkt an die Plan-Uhr-Position JETZT (M3U-Schnitt hinter dem
Plan-Song + music.skip): Der Sender steht wieder auf der Uhr, der
lauffende Fehl-Song wird sofort abgeschnitten. Vorauslaufende Drift
(Crossfade-Überlappungen + unterfuellte Bloecke lassen das Playout
minutenweise vorauslaufen) kann niemand zurueckspulen - sie wird nur
gemessen (delta in truth.json / directorctl truth).

M0.5.2c4 (ICY-Unescape): Icecast liefert den Titel in status-json.xsl
HTML-escapt - aus "高中正義 - ふうりん" macht es
"&#39640;&#20013;&#27491;&#32681; - &#12405;&#12358;&#12426;&#12435;". Der
Match gegen den Plan schlug deshalb fuer jeden Nicht-ASCII-Titel fehl
("kein Treffer", Position hielt, bis der naechste West-Titel wieder
passte). Fix: html.unescape() in webui.icecast_now_playing (Quelle,
also auch Tab-Titel sauber) UND hier in poll() (Verteidigung, falls
der Titel auf anderem Weg hereinkommt).

Eigenschaften, die man wissen sollte:

  - Voice-Clips aendern den ICY-Titel ebenfalls (oder lassen ihn
    stehen): ein Treffer ausserhalb des Erwartungsfensters wird
    ignoriert, die Position haelt.
  - Gleichnamige Songs im Tagesplan sind ok: Erst-Sync braucht einen
    eindeutigen Treffer ODER zwei aufeinanderfolgende Titel (Paar-
    Alignment), laufender Betrieb matcht nur im Fenster vorwaerts.
  - Snap nur, wenn nach dem Schnitt noch MIN_TAIL Songs Rest bleiben
    (Tagesende-Loop: kein Schnitt, Position folgt der Realitaet).
  - Alles reine Datenverarbeitung: poll() nimmt das ICY-Dict als
    Argument (Quelle: webui.icecast_now_playing), sandbox-testbar.
"""

import html
import json
import logging
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src import orchestrate

log = logging.getLogger("radiomatically.truth")
TZ = ZoneInfo("Europe/Vienna")


class SkipFailed(OSError):
    """music.skip kam nicht durch (Truth ist trotzdem schon gesetzt)."""

TRUTH_FILE = "truth.json"
LOOKAHEAD = 12        # Match-Fenster vorwaerts (Normallfall: +1; Toleranz
                      # fuer ungepaarte Titel/Metadaten-Schweinereien)
REPEAT_WINDOW = 5     # Treffer in diesem Abstand = Nahdritt-Anpassung
HOLD_MIN = 20         # nach Recovery/Sprung: so lange keine erneute
MIN_TAIL = 3          # Snap/Schnitt nur, wenn mindestens so viele Songs
                      # hinter der Zielposition liegen (Tagesende-Schutz)
HISTORY_MAX = 8       # ICY-Historie (Debug/Sync)


# ---------------------------------------------------------------- State I/O

def truth_path(state_dir: str) -> str:
    return os.path.join(state_dir, TRUTH_FILE)


def load_truth(state_dir: str) -> dict:
    p = truth_path(state_dir)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (ValueError, OSError):
            log.warning("truth.json unlesbar, starte neu")
    return {}


def save_truth(state_dir: str, truth: dict) -> None:
    p = truth_path(state_dir)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(truth, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


# ---------------------------------------------------------------- Matching

def _norm(s: str) -> str:
    """Robuster Vergleich: casefold, Whitespace, Apostroph-Varianten."""
    s = (s or "").casefold().replace("\u2019", "'").replace("\u02bc", "'")
    return " ".join(s.split())


def parse_icy(title: str) -> tuple:
    """'Artist - Title' -> (artist, title); ohne ' - ': (None, title)."""
    i = (title or "").find(" - ")
    if i <= 0:
        return None, (title or "").strip()
    return title[:i].strip(), title[i + 3:].strip()


def song_matches(song: dict, artist: str, title: str) -> bool:
    if not artist or not title:
        return False
    return (_norm(song.get("artist")) == _norm(artist)
            and _norm(song.get("title")) == _norm(title))


def candidates(flat: list, artist: str, title: str) -> list:
    """Indizes in der Tages-Sequenz, auf die der ICY-Titel passt."""
    return [i for i, (_t0, _t1, s, _w) in enumerate(flat)
            if song_matches(s, artist, title)]


def _in_hold(truth: dict, now: datetime) -> bool:
    try:
        hold = datetime.fromisoformat(truth.get("hold_until"))
        return hold > now
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- M3U-Schnitt

def cut_playlist_after(flat: list, pos: int, onair_dir: str) -> int:
    """/onair/playlist.m3u auf den Rest ab pos+1 neu schneiden (atomar).

    Liquidsoaps watch-Reload behaelt den laufenden Track, danach laeuft
    die neue Liste von oben - also genau songs[pos+1]. Rueckgabe:
    Anzahl der geschriebenen Zeilen.
    """
    lines = ["#EXTM3U"]
    lines += [s.get("path") for (_t0, _t1, s, _w) in flat[pos + 1:]
              if s.get("path")]
    dst = os.path.join(onair_dir, "playlist.m3u")
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, dst)
    return len(lines) - 1


def cut_playlist_to(flat: list, start_idx: int, onair_dir: str) -> int:
    """M3U NEU schneiden, sodass songs[start_idx] der naechste Track ist
    (M0.5.10 Fenster-Zwang). Wie cut_playlist_after, aber mit explizitem
    Ziel-Index statt pos+1 - der Fenster-Sprung braucht das, weil er
    beliebig viele Songs ueberspringt. Rueckgabe: Zeilenzahl."""
    lines = ["#EXTM3U"]
    lines += [s.get("path") for (_t0, _t1, s, _w) in flat[max(0, start_idx):]
              if s.get("path")]
    dst = os.path.join(onair_dir, "playlist.m3u")
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, dst)
    return len(lines) - 1


def jump_anchor(now: datetime, state_dir: str, pos: int, pos_at: datetime,
                jumped_from: int | None = None) -> dict:
    """Wahrheit auf einen PROJIZIERTEN Start setzen (M0.5.10 Fenster-
    Zwang): Song `pos` startet real um `pos_at` (z. B. nach dem News-
    Block). Anders als jump_to_position laeuft kein Song aus: Der
    Anker sitzt genau auf dem Sprungziel, alle Folge-Grenzen rechnen
    von dort. Hold (HOLD_MIN) schuetzt die Folgepolls davor, den
    Sprung als Neustart zu missverstehen; der erste ICY-Titel des
    Sprungziels aktualisiert die Uhr danach von selbst (Nahdritt)."""
    now = orchestrate._vienna(now)
    truth = load_truth(state_dir)
    truth.update({
        "day": orchestrate.sende_day(now).isoformat(),
        "position": int(pos),
        "pos_at": orchestrate._vienna(pos_at).isoformat(),
        "title": None,
        "pending": [],
        "synced_at": now.isoformat(),
        "updated": now.isoformat(),
        "hold_until": (now + timedelta(minutes=HOLD_MIN)).isoformat(),
    })
    if jumped_from is not None:
        truth["jumped_from"] = int(jumped_from)
    save_truth(state_dir, truth)
    return truth


# ---------------------------------------------------------------- Sync

def _try_sync(flat: list, pending: list) -> int | None:
    """Erst-Sync: eindeutiger Treffer oder zwei Titel hintereinander."""
    if not pending:
        return None
    artist, title = parse_icy(pending[-1])
    cands = candidates(flat, artist, title)
    if len(cands) == 1:
        return cands[0]
    if len(pending) >= 2:
        artist2, title2 = parse_icy(pending[-2])
        for i, (_t0, _t1, s, _w) in enumerate(flat[:-1]):
            if song_matches(s, artist2, title2) \
                    and song_matches(flat[i + 1][2], artist, title):
                return i + 1
    return None


# ---------------------------------------------------------------- Poll

def poll(now: datetime, plan: dict, icy: dict, state_dir: str,
         onair_dir: str, settle_s: float = 1.5, skip_fn=None) -> tuple:
    """Ein ICY-Poll-Schritt. Rueckgabe (truth, events); events nur fuer
    Log/Tests (lesbare Strings). settle_s/skip_fn: Skip-Injektion fuer
    Tests (sonst src/queue.skip_source, siehe jump_to_position)."""
    now = orchestrate._vienna(now)
    truth = load_truth(state_dir)
    events = []

    day = orchestrate.sende_day(now)
    if truth.get("day") != day.isoformat():
        truth = {"day": day.isoformat(), "position": None, "title": None,
                 "pending": [], "synced_at": None, "updated": None}
        events.append("neuer Sende-Tag: Truth zurueckgesetzt")
    # M0.5.2d: pos_at nur bei echtem Positionswechsel setzen (siehe unten)
    prev_pos = truth.get("position")
    truth["updated"] = now.isoformat()
    if (icy or {}).get("listeners") is not None:
        truth["listeners"] = icy.get("listeners")

    title = (icy or {}).get("title")
    if title:
        # Icecast escapt den Titel HTML-maessig (Nicht-ASCII wird zu
        # numerischen Referenzen wie &#39640;): unescape BEFORE matchen
        # (M0.5.2c4) - doppelt gesichert mit webui.icecast_now_playing.
        title = html.unescape(title)
    if not title or title == truth.get("title"):
        # Auch ohne Titelwechsel: Plan-Uhr-Position auffrischen
        if plan:
            flat0 = orchestrate._flatten(plan)
            if flat0 and truth.get("position") is not None:
                truth["plan_position"] = plan_clock_position(plan, now)
        save_truth(state_dir, truth)
        return truth, events

    flat = orchestrate._flatten(plan) if plan else []
    if not flat:
        truth["title"] = title
        save_truth(state_dir, truth)
        events.append("kein Plan: Titel nur mitgeschrieben")
        return truth, events

    artist, t = parse_icy(title)
    pos = truth.get("position")

    if pos is None:
        # Erst-Sync: Titel sammeln, eindeutig oder als Paar hintereinander
        pending = list((truth.get("pending") or [])[-(HISTORY_MAX - 1):])
        pending.append(title)
        truth["pending"] = pending
        new_pos = _try_sync(flat, pending)
        if new_pos is not None:
            truth["position"] = new_pos
            truth["synced_at"] = now.isoformat()
            truth["pending"] = []
            events.append(f"sync auf Position {new_pos} ({title})")
    else:
        cands = candidates(flat, artist, t)
        forward = next((i for i in cands
                        if pos < i <= pos + LOOKAHEAD), None)
        if forward is not None:
            truth["position"] = forward
            events.append(f"Position {forward} ({title})")
        else:
            back = [i for i in cands if i < pos - REPEAT_WINDOW]
            if back:
                if _in_hold(truth, now):
                    events.append(
                        f"Ruecksprung ignoriert (Hold): {title}")
                else:
                    # Neustart/Replay/Loop erkannt: direkt an die Plan-Uhr
                    # Position JETZT springen (Schnitt + Skip), nicht nur
                    # "hinter der letzten Position" weiterlaufen. Guards:
                    # Ziel liegt vor dem Treffer (sonst folgt die Realitaet
                    # schon der Uhr) und hinter dem Ziel bleiben noch
                    # MIN_TAIL Songs (Tagesende-Schutz).
                    k = min(back)
                    target = plan_clock_position(plan, now)
                    if (k < target and target >= 1
                            and len(flat) - target >= MIN_TAIL):
                        try:
                            p2, n, s, skipped = jump_to_position(
                                now, plan, state_dir, onair_dir,
                                target - 1, skip=True, settle_s=settle_s,
                                skip_fn=skip_fn)
                            truth = load_truth(state_dir)  # Sprung schrieb
                            events.append(
                                f"NEUSTART/REPLAY ERKANNT (Position {pos}, "
                                f"Treffer {k}): Sprung an die Plan-Uhr-"
                                f"Position {target}, M3U auf {n} Zeilen "
                                f"geschnitten"
                                + (", laufender Song geskippt"
                                   if skipped else
                                   ", Skip fehlgeschlagen"))
                        except SkipFailed as exc:
                            truth = load_truth(state_dir)
                            events.append(
                                f"NEUSTART/REPLAY ERKANNT (Position {pos}): "
                                f"Sprung an Plan-Uhr-Position {target}, "
                                f"{exc}")
                    else:
                        truth["position"] = k
                        truth["synced_at"] = now.isoformat()
                        events.append(
                            f"Ruecksprung ohne Schnitt (Tagesende/voraus): "
                            f"Position folgt Realitaet {k} ({title})")
            else:
                near = [i for i in cands
                        if abs(i - pos) <= REPEAT_WINDOW]
                if near:
                    truth["position"] = min(near)
                    events.append(
                        f"Nahdritt-Anpassung auf {min(near)} ({title})")
                elif cands:
                    truth["position"] = min(cands)
                    truth["synced_at"] = now.isoformat()
                    events.append(
                        f"weit entfernter Treffer: resync auf {min(cands)}")
                else:
                    events.append(
                        f"kein Treffer (Voice-Clip/Metadaten), "
                        f"Position {pos} haelt: {title[:40]}")

    # Plan-Uhr-Soll-Position (M0.5.2c3): wo waeren wir planmaessig?
    if truth.get("position") is not None:
        truth["plan_position"] = plan_clock_position(plan, now)
    # M0.5.2d: Track-Startzeit merken - remaining_s() daraus ist die
    # Grundlage der Album-Disziplin (Break/News-Timing am Song-Rand).
    if truth.get("position") != prev_pos:
        truth["pos_at"] = now.isoformat()
    truth["title"] = title
    hist = [title] + [h for h in (truth.get("history") or [])
                      if h != title]
    truth["history"] = hist[:HISTORY_MAX]
    save_truth(state_dir, truth)
    return truth, events


# ---------------------------------------------------------------- Now-Playing

def now_playing_from_truth(plan: dict, truth: dict, now: datetime,
                           n_next: int = 3) -> dict | None:
    """now_playing-Struktur auf Basis der REAL gespielten Position.

    None = Truth nicht synchronisiert (Aufrufer faellt auf die Plan-Uhr
    zurueck). 'show' = Fenster des laufenden Songs, nicht Wanduhr -
    nach einem Neustart/Drift sendet der Sender real ein anderes
    Fenster als die Uhr sagt.
    """
    pos = (truth or {}).get("position")
    if pos is None:
        return None
    flat = orchestrate._flatten(plan)
    if not (0 <= pos < len(flat)):
        return None
    now = orchestrate._vienna(now)
    cur = flat[pos]

    def song_info(s):
        return {k: s.get(k) for k in ("artist", "title", "album",
                                      "duration_s")}

    win = cur[3] or {}
    return {
        "updated": now.isoformat(),
        "date": plan.get("date"),
        "source": "truth",
        "position": pos,
        "plan_position": (truth or {}).get("plan_position"),
        "delta_songs": (pos - truth["plan_position"]
                        if (truth or {}).get("plan_position") is not None
                        else None),
        "show": {"window": win.get("key", ""),
                 "format": win.get("format", ""),
                 "show": win.get("format_name", ""),
                 "mood": win.get("mood", "")},
        "now": song_info(cur[2]),
        "next": [song_info(x[2]) for x in flat[pos + 1:pos + 1 + n_next]],
    }


# ---------------------------------------------------------------- Kontext

def truth_windows(flat: list, pos: int) -> tuple:
    """(Fenster an Position pos, naechstes ANDERES Fenster danach).

    Fuer Break-Kontext: 'next_show' ist der erste Show-Wechsel, der im
    Playout WIRKLICH kommt, nicht der, den die Uhr verspricht.
    """
    if not (0 <= pos < len(flat)):
        return {}, {}
    cur = flat[pos][3] or {}
    nxt = {}
    for _t0, _t1, _s, w in flat[pos + 1:]:
        if (w or {}).get("key") != cur.get("key"):
            nxt = w or {}
            break
    return cur, nxt


def advance_estimate(flat: list, pos: int, seconds: float) -> int:
    """Erwartete Position nach `seconds` Playout-Sekunden (Song-Laengen).

    Der laufende Song zaehlt zur Haelfte (Unbekannt: wie viel von ihm
    noch bleibt). Das ist eine Schaetzung fuer den Break-Kontext: Der
    Clip wird im Lead-Fenster gerendert, aber je ~1 Song weiter vorn
    gespielt werden. Crossfade-Uberlappungen (wenige Sekunden je Rand)
    sind bei Song-Groesse egal.
    """
    if not flat:
        return 0
    pos = max(0, min(pos, len(flat) - 1))
    acc = float(flat[pos][2].get("duration_s") or 0) / 2.0
    i = pos
    while i + 1 < len(flat):
        d = float(flat[i + 1][2].get("duration_s") or 0)
        if acc + d > seconds:
            break
        acc += d
        i += 1
    return i


def remaining_s(flat: list, truth: dict | None,
                now: datetime) -> float | None:
    """Restlaufzeit des REAL laufenden Tracks in Sekunden (M0.5.2d).

    None = unbekannt: keine Truth-Position, kein pos_at (alte truth.
    json vor M0.5.2d) oder keine Trackdauer im Plan. pos_at setzt
    poll() bei jedem Positionswechsel (ICY-Takt <= 15 s, die Schaetzung
    ist fuer grobe Schwellen genau genug). Negative Werte (Poll-Lag)
    clampen auf 0.
    """
    pos = (truth or {}).get("position")
    if pos is None or not (0 <= pos < len(flat)):
        return None
    try:
        started = datetime.fromisoformat((truth or {}).get("pos_at"))
    except (TypeError, ValueError):
        return None
    dur = float(flat[pos][2].get("duration_s") or 0)
    if dur <= 0:
        return None
    elapsed = (orchestrate._vienna(now) - started).total_seconds()
    return max(dur - elapsed, 0.0)


# ---------------------------------------------------------------- Sprung (Handbetrieb)

def plan_clock_position(plan: dict, now: datetime) -> int:
    """Index des laut Plan-UHR laufenden Songs (letzter Start <= jetzt)."""
    now = orchestrate._vienna(now)
    flat = orchestrate._flatten(plan)
    idx = 0
    for i, (t0, _t1, _s, _w) in enumerate(flat):
        if t0 <= now:
            idx = i
        else:
            break
    return idx


def jump_to_position(now: datetime, plan: dict, state_dir: str,
                     onair_dir: str, pos: int, skip: bool = False,
                     settle_s: float = 1.5, skip_fn=None) -> tuple:
    """Manueller Sprung (directorctl truth-jump): M3U hinter `pos`
    schneiden, Truth auf pos setzen.

    skip=False: der laufende (falsche) Song spielt aus, dann geht es
    mit songs[pos+1] weiter. skip=True: nach dem Schnitt settle_s
    Sekunden warten (bis Liquidsoaps watch-Reload die neue Liste
    gezogen hat) und dann music.skip senden - der falsche Song wird
    sofort abgeschnitten und direkt der korrekte kommt. skip_fn ist
    nur fuer Tests (sonst src/queue.skip_source).

    Hold schuetzt die Folgepolls davor, den Sprung als Neustart zu
    misszuverstehen."""
    import time
    now = orchestrate._vienna(now)
    flat = orchestrate._flatten(plan)
    pos = max(0, min(int(pos), len(flat) - 1))
    n = cut_playlist_after(flat, pos, onair_dir)
    skipped = False
    skip_error = None
    if skip:
        if settle_s:
            time.sleep(settle_s)
        try:
            if skip_fn is not None:
                skip_fn()
            else:
                from src import queue
                queue.skip_source("music")
            skipped = True
        except OSError as exc:
            # Schnitt ist durch, nur der Skip kam nicht durch: Truth
            # trotzdem sauber setzen, der laufende Song spielt dann eben
            # aus (die Folgepolls tracken die neue Realitaet von selbst).
            skip_error = exc
    truth = load_truth(state_dir)
    truth.update({
        "day": orchestrate.sende_day(now).isoformat(),
        "position": pos,
        "pos_at": now.isoformat(),
        "title": None,
        "pending": [],
        "synced_at": now.isoformat(),
        "updated": now.isoformat(),
        "hold_until": (now + timedelta(minutes=HOLD_MIN)).isoformat(),
    })
    save_truth(state_dir, truth)
    if skip_error is not None:
        raise SkipFailed(f"Skip nicht moeglich: {skip_error}") from skip_error
    return pos, n, flat[pos][2], skipped