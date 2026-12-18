"""Playout-Uhr & Slot-Berechnung (Slot-Logik v2, M0.5.4).

Die zentrale Idee der v2: Weil die komplette Tages-Playlist bekannt
ist, wird fuer jeden geplanten Host-Slot der TATSAECHLICHE Zeitpunkt
vorausberechnet - die Songgrenze, die dem geplanten Zeitpunkt am
naechsten liegt - statt Clips nach Minuten-Takt in eine Queue zu
werfen und auf track_sensitive zu hoffen.

Die Uhr ist deterministisch:

  - Songdauern sind echt (Bibliotheks-Scan, steht im Plan),
  - jede Songgrenze ueberlappt nominal um audio.crossfade_s (derselbe
    Wert, mit dem der Tagesplan gebaut wird),
  - jede eingefuegte Voice-Einheit (News-Intro, News-Bloecke, Host-
    Clip, statischer Programm-Intro-Clip) verschiebt alles Danach um
    ihre VOLEN Dauer - die Clips laufen trocken in den Queues, die
    Songgrenze mit Insertion bekommt keinen Crossfade-Anteil (M0.5.9),
  - der Anker ist die Wahrheit: truth.json (pos, pos_at) - bei jedem
    ICY-Positionswechsel wird die Uhr neu verankert, Drift kann nur
    innerhalb des laufenden Songs entstehen.

Eingefuegte Einheiten werden persistiert (state/playclock.json),
pro Sende-Tag gegkeyt - nach einem Director-Neustart baut sich die
Uhr aus Wahrheit + Insertionen deterministisch wieder auf.

Slot-Berechnung (Slot-Logik v2.1 "Rolling", SPEC 1.5):

  boundary_after()  Erste Songgrenze >= Zeitpunkt (Rolling-Regel: nach
                    der Ausspielzeit der letzten Sprech-Einheit plus
                    mind. voice.min_gap_s, dann die erste Luecke).
  news_slot()      Asymmetrisches Fenster x:00:00 bis x:00:59: Grenze
                    darin -> Block (Outro + News) startet dort (Grace-
                    Treffer, Fall A), sonst exakt x:00:00 mit Interrupt
                    (Fall B). Die 30-Sekunden-Regel (Rest verwerfen
                    statt fortsetzen) gilt fuer den GESAMTEN Block.

Dieses Modul ist reine Datenverarbeitung ohne Netzwerk (sandbox-
testbar); die Clip-Dauer-Messung statischer Dateien nutzt mutagen
lazy (im Director-Image vorhanden) und kann injiziert werden.
"""

import json
import logging
import os
from datetime import datetime, timedelta

from src import orchestrate

log = logging.getLogger("radiomatically.clock")

CLOCK_FILE = "playclock.json"
DEFAULT_OVERLAP_S = 8.0        # nominal; identisch zum Tagesplan-Bau
DEFAULT_MIN_GAP_S = 600.0      # Rolling: mind. 10 min zwischen Sprech-Einheiten
DEFAULT_OUTRO_GAP_S = 420.0    # Rolling: 7 min Abstand zum Outro+News-Block
DEFAULT_PRE_PUSH_S = 60.0      # Queue-Eintrag vor dem Ziel-Boundary
DEFAULT_NEWS_GRACE_S = 60.0    # x:00:00 bis x:00:59


def overlap_conf(station_cfg: dict | None) -> float:
    """Nominale Crossfade-Überlappung je Grenze (audio.crossfade_s)."""
    try:
        return float(((station_cfg or {}).get("audio") or {})
                     .get("crossfade_s", DEFAULT_OVERLAP_S))
    except (TypeError, ValueError):
        return DEFAULT_OVERLAP_S


# ------------------------------------------------------------- Insertionen

def clock_path(state_dir: str) -> str:
    return os.path.join(state_dir, CLOCK_FILE)


def load_insertions(state_dir: str, day_iso: str) -> list[dict]:
    """Gespeicherte Uhr-Insertionen eines Sende-Tags."""
    p = clock_path(state_dir)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("day") == day_iso:
                return list(data.get("insertions") or [])
        except (ValueError, OSError):
            log.warning("playclock.json unlesbar, Insertionen leer")
    return []


def save_insertions(state_dir: str, day_iso: str, insertions: list[dict],
                    position: int | None = None) -> None:
    p = clock_path(state_dir)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"day": day_iso, "position": position,
                   "insertions": insertions}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def add_insertion(state_dir: str, day_iso: str, key: str, after_idx: int,
                  duration_s: float, kind: str, note: str = "") -> list[dict]:
    """Insertion (Clip zwischen Song after_idx und after_idx+1) idempotent
    erfassen und persistieren. Rueckgabe: aktualisierte Liste."""
    ins = load_insertions(state_dir, day_iso)
    if any(i.get("key") == key for i in ins):
        return ins
    ins.append({"key": key, "after_idx": int(after_idx),
                "duration_s": float(duration_s), "kind": kind,
                "note": note})
    ins.sort(key=lambda i: i.get("after_idx", 0))
    save_insertions(state_dir, day_iso, ins)
    return ins


# ------------------------------------------------------------- Statik-Dauer

def clip_duration_s(path: str) -> float | None:
    """Dauer einer statischen Clip-Datei (Imaging/News-Intro/Programm-Intro).

    mutagen, lazy importiert (im Director-Image vorhanden, in Tests
    patchbar). None = Datei unlesbar -> der Clip wird uebersprungen.
    """
    if not path or not os.path.exists(path):
        return None
    try:
        from mutagen.mp3 import MP3        # noqa: PLC0415 - lazy, nur Produktion
        return float(MP3(path).info.length)
    except Exception:  # noqa: BLE001 - keine MP3 = Finger weg
        return None


# ------------------------------------------------------------- Playout-Uhr

class PlayClock:
    """Deterministische vorausberechnete Playout-Uhr eines Sende-Tags.

    flat = orchestrate._flatten(plan); Anker = Wahrheit (position +
    pos_at: wann der Song an der Position real gestartet ist).
    """

    def __init__(self, flat: list, anchor_pos: int, anchor_at: datetime,
                 overlap_s: float = DEFAULT_OVERLAP_S,
                 insertions: list[dict] | None = None):
        self.flat = flat
        self.anchor_pos = max(0, min(int(anchor_pos), max(len(flat) - 1, 0)))
        self.anchor_at = orchestrate._vienna(anchor_at)
        self.overlap = float(overlap_s)
        self.insertions = list(insertions or [])

    # -- Basiszeiten ------------------------------------------------

    def _dur(self, idx: int) -> float:
        if not (0 <= idx < len(self.flat)):
            return 0.0
        return max(float(self.flat[idx][2].get("duration_s") or 0), 0.0)

    def _anchor_delta(self) -> float:
        """Drift des Ankers gegenueber der Plan-Uhr (Wahrheit - Plan)."""
        a0 = self.flat[self.anchor_pos][0] \
            if 0 <= self.anchor_pos < len(self.flat) else None
        if a0 is None:
            return 0.0
        return (self.anchor_at - orchestrate._vienna(a0)).total_seconds()

    def _ins_between(self, from_idx: int, to_idx: int) -> list[dict]:
        """Insertionen, die an Songgrenzen in [from_idx, to_idx) haengen."""
        return [i for i in self.insertions
                if from_idx <= int(i.get("after_idx", 0)) < to_idx]

    def _ins_shift(self, from_idx: int, to_idx: int) -> float:
        """Zeit, die Insertionen zwischen from_idx (inkl.) und to_idx
        (exkl.) belegen. M0.5.9: die VOLEN Dauer - die .liq-Queues
        spielen Clips trocken (to_breaks: kein Fade-In, to_music: nur
        ein Fade-In des Folgesongs, der dessen Start nicht verschiebt),
        ein Clip belegt also duration und keinen Crossfade-Anteil.
        Vorher stand hier 'duration - overlap' UND die Grenze zog
        zusaetzlich einmal Overlap ab - Prognosen hinter einem Break
        liefen damit ~2x crossfade_s zu frueh."""
        return sum(max(float(i.get("duration_s") or 0), 0.0)
                   for i in self._ins_between(from_idx, to_idx))

    def start(self, idx: int) -> datetime:
        """Realer Start von Song idx: Plan-Start + Anker-Drift +
        Insertionen dazwischen - und pro vorheriger Songgrenze OHNE
        Insertion einmal Overlap frueher (der Plan zaehnt nominell
        volle Dauern, das Playout ueberlappt je Grenze um crossfade_s).
        Grenzen MIT Insertion sind trockene harte Schnitte (Clip vor
        dem Folgesong, keine Ueberblendung) und bekommen keine Overlap-
        Gutschrift (M0.5.9, siehe _ins_shift). M0.5.8: die
        Plan-Zeitleiste ist VERKETTET (orchestrate._flatten klebt jeden
        Block an das Ende des Vorgaengers, wie die durchlaufende M3U),
        der Anker-Drift sammelt Underfill/Overflow des gesamten Tags."""
        if not (0 <= idx < len(self.flat)):
            return self.anchor_at
        ins = self._ins_between(self.anchor_pos, idx)
        crossed = len({int(i.get("after_idx", 0)) for i in ins})
        secs = (self._anchor_delta()
                - (idx - self.anchor_pos - crossed) * self.overlap
                + sum(max(float(i.get("duration_s") or 0), 0.0)
                      for i in ins))
        return orchestrate._vienna(self.flat[idx][0]) + timedelta(
            seconds=secs)

    def end(self, idx: int) -> datetime:
        """Realer End-Grenzzeitpunkt von Song idx (Uhrzeit). Grenze
        mit Insertion = trockener Schnitt (kein Crossfade-Anteil),
        sonst Ende - overlap (= Start des ueberblendenden Naechsten)."""
        if not (0 <= idx < len(self.flat)):
            return self.anchor_at
        has_ins = any(int(i.get("after_idx", -1)) == idx
                      for i in self.insertions)
        tail = self._dur(idx) - (0.0 if has_ins else self.overlap)
        return self.start(idx) + timedelta(seconds=max(tail, 0.0))

    def boundaries_in(self, t0: datetime, t1: datetime) -> list[tuple]:
        """Songgrenzen (idx, Uhrzeit) im Fenster [t0, t1], aufsteigend."""
        t0 = orchestrate._vienna(t0)
        t1 = orchestrate._vienna(t1)
        out = []
        for idx in range(self.anchor_pos, len(self.flat)):
            e = self.end(idx)
            if e > t1:
                break
            if e >= t0:
                out.append((idx, e))
        return out

    def playing_at(self, at: datetime) -> tuple[int, float] | None:
        """(Song-Index, Sekunden in den Song hinein) zur Uhrzeit at.

        None = Uhr weicht ab (at vor dem Anker oder hinter dem letzten
        Song des Plans).
        """
        at = orchestrate._vienna(at)
        if at < self.start(self.anchor_pos):
            return None
        for idx in range(self.anchor_pos, len(self.flat)):
            s, e = self.start(idx), self.end(idx)
            if s <= at < e:
                return idx, (at - s).total_seconds()
            if s > at:
                break
        return None

    def remaining_at(self, at: datetime) -> tuple[int, float] | None:
        """(Song-Index, Restlaufzeit) zur Uhrzeit at (Interrupt-Rechnung)."""
        p = self.playing_at(at)
        if p is None:
            return None
        idx, offset = p
        return idx, max(self._dur(idx) - self.overlap - offset, 0.0)


def build_clock(state_dir: str, plan: dict, truth_state: dict | None,
                station_cfg: dict | None = None) -> PlayClock | None:
    """Uhr aus Plan + Wahrheit bauen (oder aus der Plan-Uhr als Anker).

    Mit Truth-Anker (position + pos_at) ist die Uhr echt; ohne Truth
    faellt sie auf die Plan-Uhr zurueck (flat[idx].start als Anker) -
    dasselbe Fundament wie die alte Plan-Uhr-Position, also nie schlimmer
    als vorher. Insertionen kommen aus state/playclock.json.
    """
    flat = orchestrate._flatten(plan)
    if not flat:
        return None
    day_iso = plan.get("date") or orchestrate.sende_day(
        orchestrate._vienna(datetime.now())).isoformat()
    ins = load_insertions(state_dir, day_iso)
    ov = overlap_conf(station_cfg)
    pos = (truth_state or {}).get("position")
    try:
        pos_at = datetime.fromisoformat((truth_state or {}).get("pos_at"))
    except (TypeError, ValueError):
        pos_at = None
    if pos is not None and pos_at is not None and 0 <= pos < len(flat):
        return PlayClock(flat, pos, pos_at, ov, ins)
    # Plan-Uhr-Fallback: letzter geplanter Start <= jetzt
    idx = 0
    now = orchestrate._vienna(datetime.now())
    for i, (t0, _t1, _s, _w) in enumerate(flat):
        if t0 <= now:
            idx = i
        else:
            break
    return PlayClock(flat, idx, flat[idx][0], ov, ins)


# ------------------------------------------------------------- Slot-Suche

def boundary_after(clock: PlayClock, not_before: datetime,
                   horizon_s: float = 7200.0) -> dict:
    """Erste Songgrenze AB (inkl.) einem Zeitpunkt (Rolling-Regel).

    Rueckgabe: {'at': datetime, 'idx': int} oder {'dropped': grund}.
    Die Rolling-Hostlines haben keine Planminute mehr: ihr Ziel IST die
    naechste Luecke nach der Ausspielzeit der letzten Sprech-Einheit
    plus min_gap_s (voice.min_gap_s, Default 600 s) - es gibt kein
    Suchfenster und keine 10-Minuten-Obergrenze mehr.
    """
    t0 = orchestrate._vienna(not_before)
    cand = clock.boundaries_in(t0, t0 + timedelta(seconds=horizon_s))
    if not cand:
        return {"dropped": "keine Songgrenze mehr im Horizont"}
    idx, e = cand[0]
    return {"at": e, "idx": idx}


def news_slot(clock: PlayClock, hour_start: datetime,
              grace_s: float = DEFAULT_NEWS_GRACE_S) -> dict:
    """Block-Slot einer Stunde (Outro + News, unteilbar): immer zwischen
    x:00:00 und x:00:59 - die 30-Sekunden-Regel gilt fuer den Block.

      mode "boundary" (Fall A): eine Songgrenze liegt in der Grace-
      Minute -> der Block (Outro-Zeile, dann News) startet exakt dort,
      nichts wird geschnitten.
      mode "interrupt" (Fall B): keine Grenze in der Minute -> exakt
      um x:00:00 mit Fade-Interrupt (Rueckgabe idx = unterbrochener
      Song, dafuer merkt der Aufrufer Position/Rest fuer Resume).

    Vor der vollen Stunde werden News NIE vorgezogen (asymmetrisch).
    """
    hour_start = orchestrate._vienna(hour_start)
    cand = clock.boundaries_in(hour_start,
                               hour_start + timedelta(seconds=grace_s))
    if cand:
        idx, e = cand[0]
        return {"mode": "boundary", "at": e, "idx": idx}
    p = clock.remaining_at(hour_start)
    idx, rest = p if p else (None, 0.0)
    return {"mode": "interrupt", "at": hour_start, "idx": idx,
            "rest_s": rest}
