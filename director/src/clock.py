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
    Clip, statischer Programm-Intro-Clip) verschiebt alles Danach
    um ihre Dauer minus einmal Overlap (der Fade in den Folgesong),
  - der Anker ist die Wahrheit: truth.json (pos, pos_at) - bei jedem
    ICY-Positionswechsel wird die Uhr neu verankert, Drift kann nur
    innerhalb des laufenden Songs entstehen.

Eingefuegte Einheiten werden persistiert (state/playclock.json),
pro Sende-Tag gegkeyt - nach einem Director-Neustart baut sich die
Uhr aus Wahrheit + Insertionen deterministisch wieder auf.

Slot-Berechnung (SPEC 1.5):

  host_slot()   Suchfenster +-1 Minute um die Planzeit: naechst-
                liegende Grenze gewinnt, Gleichstand -> die spaetere.
                Keine Grenze im Fenster -> erste Grenze danach, aber
                nie spaeter als Planzeit + 10 Minuten, sonst entfaellt
                der Slot komplett (News ausgenommen, sie sind erzwungen).
  news_slot()   Asymmetrisches Fenster x:00:00 bis x:00:59: Grenze
                darin -> News starten dort (Grace-Treffer, Fall A),
                sonst exakt x:00:00 mit Interrupt (Fall B).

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
DEFAULT_SLOT_WINDOW_S = 60.0   # Suchfenster +-1 Minute
DEFAULT_MAX_LATE_S = 600.0     # 10-Minuten-Obergrenze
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

    def _ins_shift(self, from_idx: int, to_idx: int) -> float:
        """Zeit, die Insertionen zwischen from_idx (inkl.) und to_idx
        (exkl.) belegen: jede Einheit nach Song k verschiebt alles
        hinter k um duration - overlap (der Fade in den Folgesong
        ueberlappt nominell wie bei jedem Songwechsel)."""
        return sum(max(i["duration_s"] - self.overlap, 0.0)
                   for i in self.insertions
                   if from_idx <= int(i.get("after_idx", 0)) < to_idx)

    def start(self, idx: int) -> datetime:
        """Realer Start von Song idx: Plan-Start + Anker-Drift +
        Insertionen dazwischen - und pro vorheriger Songgrenze einmal
        Overlap frueher (der Plan zaehnt nominell volle Dauern, das
        Playout ueberlappt je Grenze um crossfade_s). Die Block-Luecken
        des Plans (z. B. :28-Block zu Ende, naechster Block :05)
        bleiben erhalten - die Uhr KLEBT nicht alle Songs aneinander."""
        if not (0 <= idx < len(self.flat)):
            return self.anchor_at
        secs = (self._anchor_delta()
                - (idx - self.anchor_pos) * self.overlap
                + self._ins_shift(self.anchor_pos, idx))
        return orchestrate._vienna(self.flat[idx][0]) + timedelta(
            seconds=secs)

    def end(self, idx: int) -> datetime:
        """Realer End-Grenzzeitpunkt von Song idx (Uhrzeit)."""
        if not (0 <= idx < len(self.flat)):
            return self.anchor_at
        return self.start(idx) + timedelta(
            seconds=max(self._dur(idx) - self.overlap, 0.0))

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

def host_slot(clock: PlayClock, planned: datetime,
              window_s: float = DEFAULT_SLOT_WINDOW_S,
              max_late_s: float = DEFAULT_MAX_LATE_S,
              earliest: datetime | None = None) -> dict:
    """Tatsaechlicher Slot-Zeitpunkt fuer einen geplanten Host-Break.

    Rueckgabe: {'at': datetime, 'idx': int} oder {'dropped': grund}.

      1. Grenzen im Fenster [planned-window, planned+window]: die mit
         dem kleinsten Abstand gewinnt; bei exakt gleichem Abstand die
         spaetere (Jakobs Entscheidung 18.12.).
      2. Keine Grenze im Fenster: die erste Grenze nach planned+window -
         aber nie spaeter als planned+max_late (10-Minuten-Regel),
         sonst entfaellt der Slot komplett (geloggt, Musik laeuft
         weiter). Fuer News gilt die Obergrenze nicht (news_slot).
    """
    planned = orchestrate._vienna(planned)
    earliest = (orchestrate._vienna(earliest) if earliest is not None
                else planned - timedelta(days=1))
    cand = clock.boundaries_in(
        planned - timedelta(seconds=window_s),
        planned + timedelta(seconds=window_s + max_late_s + 120))
    in_win = [(idx, e) for idx, e in cand
              if planned - timedelta(seconds=window_s) <= e
              <= planned + timedelta(seconds=window_s) and e >= earliest]
    if in_win:
        best = min(
            in_win,
            key=lambda x: (abs((x[1] - planned).total_seconds()),
                           -x[1].timestamp()))
        # min mit (-timestamp) als Sekundaerkriterium: bei Gleichstand
        # gewinnt die spaetere Grenze.
        return {"at": best[1], "idx": best[0]}
    after = [(idx, e) for idx, e in cand
             if e > planned + timedelta(seconds=window_s)
             and e >= earliest]
    if after:
        idx, e = after[0]
        if e <= planned + timedelta(seconds=max_late_s):
            return {"at": e, "idx": idx}
        return {"dropped": f"erste Grenze {e.strftime('%H:%M:%S')} "
                           f"jenseits der 10-Minuten-Obergrenze"}
    return {"dropped": "keine Songgrenze im Fenster"}


def news_slot(clock: PlayClock, hour_start: datetime,
              grace_s: float = DEFAULT_NEWS_GRACE_S) -> dict:
    """News-Slot einer Stunde: immer zwischen x:00:00 und x:00:59.

      mode "boundary" (Fall A): eine Songgrenze liegt in der Grace-
      Minute -> die News starten exakt dort, nichts wird geschnitten.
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
