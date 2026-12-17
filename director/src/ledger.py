"""Redaktionelles Gedächtnis (writ-fm-Prinzip): was wurde angesagt/gespielt?

Ohne Ledger wiederholt sich ein LLM-Hostscherz innerhalb einer Woche.
Der Digest fliesst in jeden Prompt ("sagte zuletzt: ...").
"""

import json
import logging
import os
import time

log = logging.getLogger("radiomatically.ledger")

MAX_LINES = 60
MAX_SONGS = 240


class Ledger:
    def __init__(self, path: str):
        self.path = path
        self.data = {"recent_lines": [], "recent_songs": []}
        self._load()

    def _load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except Exception as e:
                log.warning("Ledger neu starten (%s)", e)

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def add_line(self, text: str, kind: str = "break"):
        self.data["recent_lines"].insert(0, {"t": time.time(), "kind": kind, "text": text[:300]})
        del self.data["recent_lines"][MAX_LINES:]
        self._save()

    def add_song(self, artist: str, title: str, ts: float | None = None, fmt: str = ""):
        """ts = Airtime (Epoch-Sekunden). Default: jetzt (v1-Verhalten).

        Der Tagesbau (daybuild) traegt geplante Songs mit ihrer Sendezeit
        ein, damit Coollists/Artist-Sperren taguebergreifend korrekt
        rechnen. fmt = Format-Key des Fensters (Basis fuer Spaeter:
        Wochen-Countdown, SPEC 2).
        """
        t = time.time() if ts is None else float(ts)
        self.data["recent_songs"].insert(0, {"t": t, "artist": artist, "title": title, "fmt": fmt})
        del self.data["recent_songs"][MAX_SONGS:]
        self._save()

    def add_songs(self, entries: list):
        """Bulk-Variante von add_song, ein einziger Schreibvorgang.

        entries: [{artist, title, ts, fmt, plan_date}, ...] in Sende-Reihenfolge.
        plan_date = Plantag (ISO-Datum); geplante Latenight-Stunden nach
        Mitternacht zaehlen weiterhin zum Plantag (day_offset 1).
        """
        rows = [{"t": float(e.get("ts", time.time())),
                 "artist": e["artist"], "title": e["title"],
                 "fmt": e.get("fmt", ""), "plan_date": e.get("plan_date", "")}
                for e in entries]
        self.data["recent_songs"] = rows[::-1] + self.data["recent_songs"]
        del self.data["recent_songs"][MAX_SONGS:]
        self._save()

    def replace_day_plays(self, plan_date: str, entries: list):
        """Ersetzt alle Plays eines Plantags (idempotenter Rebuild).

        Der zweite Build desselben Tages darf nicht die alten Eintraege
        behalten (Duplikate) und auch nicht selbstgesperrt sein: alte
        Eintraege raus, neue rein, ein Schreibvorgang.
        """
        kept = [s for s in self.data["recent_songs"]
                if s.get("plan_date") != plan_date]
        self.data["recent_songs"] = kept
        self.add_songs(entries)

    def recent_plays(self, window_h: float = 36.0, exclude_plan: str = "") -> list:
        """Spiele-Historie als Picker-Played-Liste [{artist,title,ts}].

        exclude_plan: Plays dieses Plantags weglassen (Rebuild desselben
        Tages, sonst sperrt der Tag sich selbst).
        """
        cutoff = time.time() - window_h * 3600
        return [{"artist": s["artist"], "title": s["title"], "ts": s["t"]}
                for s in self.data["recent_songs"]
                if s["t"] >= cutoff
                and not (exclude_plan and s.get("plan_date") == exclude_plan)]

    def digest(self, n_lines: int = 12, window_h: float = 36.0) -> str:
        """Kompakter Digest fuer den LLM-Prompt."""
        now = time.time()
        lines = [l["text"] for l in self.data["recent_lines"]
                 if now - l["t"] < window_h * 3600][:n_lines]
        songs = [f'{s["artist"]} - {s["title"]}' for s in self.data["recent_songs"]
                 if now - s["t"] < window_h * 3600][:24]
        return "Kuerzlich gesagte Zeilen (NICHT wiederholen):\n" + \
            ("\n".join(lines) if lines else "(noch nichts)") + \
            "\n\nKuerzlich gespielt (Ankündigungen variieren lassen):\n" + \
            ("\n".join(songs) if songs else "(noch nichts)")

    def recent_lines(self, n_lines: int = 12, window_h: float = 36.0) -> list[str]:
        """Letzte gesprochene Zeilen als Liste (Validierung gegen Wiederholung)."""
        now = time.time()
        return [l["text"] for l in self.data["recent_lines"]
                if now - l["t"] < window_h * 3600][:n_lines]

    def artists_since(self, hours: float) -> set[str]:
        cutoff = time.time() - hours * 3600
        return {s["artist"] for s in self.data["recent_songs"] if s["t"] >= cutoff}

    def song_played_within(self, artist: str, title: str, hours: float) -> bool:
        cutoff = time.time() - hours * 3600
        return any(s["artist"] == artist and s["title"] == title and s["t"] >= cutoff
                   for s in self.data["recent_songs"])
