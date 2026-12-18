"""Redaktionelles Gedächtnis (writ-fm-Prinzip): was wurde angesagt/gespielt?

Ohne Ledger wiederholt sich ein LLM-Hostscherz innerhalb einer Woche.
Der Digest fliesst in jeden Prompt ("sagte zuletzt: ...").

Slot-Logik v2 (M0.5.4): Jede Zeile bekommt die HOST-ID als Attribution.
Die Prompt-Sichten sind zweigeteilt (SPEC 1.5): (a) die eigenen letzten
Zeilen - Phrasen-Dedupe gegen die eigene Sprechweise - und (b) die
thematische Dedupe ueber ALLE Hosts hinweg (keine Schlagzeile vom Host
nacherzaehlt, kein Fakt zweimal). Ein gemeinsames Ledger bleibt die
eine Wahrheit, es wird nur attribuiert.

Running Gags: definiert in der Host-Config (station.yaml), NICHT im
KI-Kopf. Das Ledger zaehlt Einsaetze; Default-Rhythmus ist max. 1x pro
Sendung (pro Programm) je Gag (Jakobs Entscheidung 18.12.2026) - eine
Sendung ist hier (Datum, Fenster-Key) des laufenden Dayparts.
"""

import json
import logging
import os
import time

log = logging.getLogger("radiomatically.ledger")

MAX_LINES = 60
MAX_SONGS = 240
MAX_GAG_USES = 200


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

    def add_line(self, text: str, kind: str = "break", host: str = ""):
        """Eine gesprochene Zeile, mit Host-Attribution (v2).

        host = Host-ID ("" = unattribuiert, z. B. alte Daten/Probe) -
        rueckwaertskompatibel zum M0.5.2-Aufruf.
        """
        self.data["recent_lines"].insert(
            0, {"t": time.time(), "kind": kind, "host": host,
                "text": text[:300]})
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

    # ------------------------------------------------------------- Zeilen

    def recent_lines(self, n_lines: int = 12, window_h: float = 36.0,
                     host: str | None = None,
                     kind: str | None = None) -> list[str]:
        """Letzte gesprochene Zeilen (Validierung gegen Wiederholung).

        host=None: alle Zeilen (thematische Sicht ueber alle Hosts);
        host="x": nur die eigenen (Phrasen-Dedupe der eigenen Stimme);
        kind="news": nur News-Bloecke (Generator-seitiges Story-Dedupe,
        M0.5.7: der News-Prompt muss wissen, was schon gesendet wurde).
        """
        now = time.time()
        out = []
        for l in self.data["recent_lines"]:
            if now - l["t"] >= window_h * 3600:
                continue
            if host is not None and (l.get("host") or "") != host:
                continue
            if kind is not None and (l.get("kind") or "") != kind:
                continue
            out.append(l["text"])
            if len(out) >= n_lines:
                break
        return out

    def digest(self, n_lines: int = 12, window_h: float = 36.0,
               host: str | None = None) -> str:
        """Kompakter Digest fuer den LLM-Prompt (zwei Sichten, SPEC 1.5).

        host gesetzt -> eigene Zeilen separat (Phrasen-Dedupe) PLUS
        alle Zeilen des Senders (thematische Dedupe ueber alle Hosts).
        host=None -> altes Verhalten (eine Liste, unattribuiert).
        """
        now = time.time()

        def _lines(rows):
            return [l["text"] for l in rows
                    if now - l["t"] < window_h * 3600][:n_lines]

        all_lines = _lines(self.data["recent_lines"])
        songs = [f'{s["artist"]} - {s["title"]}'
                 for s in self.data["recent_songs"]
                 if now - s["t"] < window_h * 3600][:24]
        song_block = ("\n\nKuerzlich gespielt (Ankündigungen variieren "
                       "lassen):\n" + ("\n".join(songs) if songs
                                               else "(noch nichts)"))
        if host is None:
            return ("Kuerzlich gesagte Zeilen (NICHT wiederholen):\n"
                    + ("\n".join(all_lines) if all_lines else "(noch nichts)")
                    + song_block)
        own = _lines([l for l in self.data["recent_lines"]
                      if (l.get("host") or "") == host])
        return ("Deine eigenen letzten Zeilen (eigene Phrasen NICHT "
                "wiederholen):\n"
                + ("\n".join(own) if own else "(noch nichts)")
                + "\n\nAlle zuletzt gesagten Zeilen im Sender, auch von "
                "anderen Stimmen (Themen NICHT nochmal bringen):\n"
                + ("\n".join(all_lines) if all_lines else "(noch nichts)")
                + song_block)

    # ------------------------------------------------------- Running Gags

    def _gag_uses(self) -> list:
        uses = self.data.get("gag_uses")
        if not isinstance(uses, list):
            uses = []
            self.data["gag_uses"] = uses
        return uses

    def gag_used_in_show(self, gag: str, show_key: str,
                         day_iso: str) -> bool:
        """True, wenn der Gag in dieser Sendung (Datum + Fenster) schon
        dran war. Default-Rhythmus: max. 1x pro Sendung je Gag."""
        for u in self._gag_uses():
            if (u.get("gag") == gag and u.get("show") == show_key
                    and u.get("date") == day_iso):
                return True
        return False

    def record_gag_use(self, gag: str, show_key: str, day_iso: str,
                       ts: float | None = None) -> None:
        uses = self._gag_uses()
        uses.insert(0, {"gag": gag, "show": show_key, "date": day_iso,
                       "t": time.time() if ts is None else float(ts)})
        del uses[MAX_GAG_USES:]
        self._save()

    def artists_since(self, hours: float) -> set[str]:
        cutoff = time.time() - hours * 3600
        return {s["artist"] for s in self.data["recent_songs"] if s["t"] >= cutoff}

    def song_played_within(self, artist: str, title: str, hours: float) -> bool:
        cutoff = time.time() - hours * 3600
        return any(s["artist"] == artist and s["title"] == title and s["t"] >= cutoff
                   for s in self.data["recent_songs"])
