"""Tier-A-Musikbau (M0.2): Tagesplan -> Stundenuhr-Bloecke -> Playlist.

Stundenuhr (SPEC 1.1): Musikblock A :05-:25 (20 min), Block B :27-:57
(30 min). :00-:05 bleibt fuer News/Show-Intro reserviert (News kommen
in M1; bis dahin laeuft dort einfach der vorherige Block weiter aus).
Bloecke sind Zeitfenster, KEINE Songlisten: der Picker fuellt sie per
Duration-Matching mit echten Datei-Laufen.

Der Builder ist reine Datenverarbeitung: kein Netzwerk, keine VM. Zwei
Eigenschaften sind bewusst so:

  - Deterministisch: Seed = seed_prefix + Datum + Fenster + Stunde +
    Block. Der Musiktag eines Datums laesst sich exakt reproduzieren.
  - Airtime-Timestamps: geplante Songs werden im Played-Verlauf mit
    ihrer SENDEZEIT (nicht Planzeit) gefuehrt. Coollists und Artist-
    Sperren rechnen damit taguebergreifend korrekt, auch wenn ein Tag
    im Voraus gebaut wird.

Kandidaten kommen aus Seeds + AudioMuse-Similarity (src/similarity.py,
via sim-Parameter). Es gibt KEINEN NOTFALL aus der Gesamtbibliothek:
Ein Format ohne Kandidaten bleibt stumm (lieber Luecke als Behelfsmusik,
Jakobs Entscheidung). Die Fallback-Leiter lockert nur die Spielregeln:

  Stufe 1: Artist-Sperre lockern. Stufe 2: + Song-Coollist.

Fenster ueber Mitternacht (latenight 23-26): Stunden 23, 0, 1 mit
day_offset 0, 1, 1. Die M3U eines Tages laeuft daher 02:00 bis 02:00
des Folgetags (ueber Nacht gehoert der Folgetags-Schwanz zum Vortag).
"""

import json
import os
import random
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src import picker, schedule

TZ = ZoneInfo("Europe/Vienna")

# (key, start_minute, end_minute) je Stunde, SPEC 1.1
BLOCKS = (("A", 5, 25), ("B", 27, 57))


def _airtime(day: date, hour_absolute: int, minute: int) -> datetime:
    hod, off = hour_absolute % 24, hour_absolute // 24
    return datetime(day.year, day.month, day.day, hod, minute,
                    tzinfo=TZ) + timedelta(days=off)


def _rules_from(station_cfg: dict) -> dict:
    """Station-Regeln (station.yaml) auf Picker-DEFAULTS mergen."""
    rules = {**picker.DEFAULTS, **(station_cfg.get("rules") or {})}
    audio = station_cfg.get("audio") or {}
    if audio.get("crossfade_s") is not None:
        rules["crossfade_s"] = audio["crossfade_s"]
    return rules


def build_day(day: date, formats_cfg: dict, station_cfg: dict, songs: list,
              played: list, state_dir: str, sim: dict = None) -> tuple:
    """Baut alle Musikbloecke eines Tages. Rueckgabe: (plan, plays).

    plan: Schema v2, Fenster um 'hours' mit Bloecken erweitert und
          zurueckgeschrieben (state/plans/YYYY-MM-DD.json).
    plays: geplante Spiele [{artist, title, ts, fmt}] in Sende-Reihenfolge,
           fuer das Ledger (Airtime-ts).
    sim:  Similarity-Map {seed_key: [rows]} aus src/similarity.py. None
          = nur Seeds als Kandidaten (Tests/simulate ohne AudioMuse).
    """
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        plan = schedule.plan_day(day, formats_cfg, state_dir)
    elif "hours" in plan.get("windows", [{}])[0]:
        # Wiederholter Lauf: alte Bloecke weg, frisch fuellen
        for win in plan["windows"]:
            win.pop("hours", None)

    rules = _rules_from(station_cfg)
    fmts = formats_cfg["formats"]
    prefix = (formats_cfg.get("planner") or {}).get("seed_prefix", "radiomatically")

    played = list(played)
    plays = []

    for win in sorted(plan["windows"], key=lambda w: w["start_hour"]):
        fmt = fmts.get(win["format"], {})
        hours_out = []
        for h in range(win["start_hour"], win["end_hour"]):
            blocks_out = []
            for key, m0, m1 in BLOCKS:
                start = _airtime(day, h, m0)
                target_s = (m1 - m0) * 60
                rng = random.Random(
                    f"{prefix}-{day.isoformat()}-{win['key']}-{h:02d}-{key}")
                pick = picker.pick_block(
                    songs, fmt, target_s, played, start.timestamp(), rng,
                    rules, sim=sim)
                # Fallback-Leiter (SPEC 3.2: Aufrufer entscheidet): Regeln
                # sind Praeferenzen, tote Zeit ist tolerierbar (bewusst kein
                # Behelfsmusik). Stufe 1: Artist-Sperre lockern.
                # Stufe 2: + Song-Coollist.
                for relaxed, note in (
                    ({**rules, "artist_separation_min": 0},
                     "FALLBACK Stufe 1: Artist-Sperre fuer diesen Block gelockert"),
                    ({**rules, "artist_separation_min": 0, "song_cooldown_h": 0},
                     "FALLBACK Stufe 2: zusaetzlich Song-Coollist gelockert"),
                ):
                    if pick.songs:
                        break
                    pick = picker.pick_block(
                        songs, fmt, target_s, played, start.timestamp(), rng,
                        relaxed, sim=sim)
                    pick.log.insert(0, note)
                if not pick.songs:
                    # Bewusst STUMM statt Behelf: Der Director sieht die
                    # Luecke im Log (und in day_summary), Jakob justiert
                    # die Formate. Liquidsoap laesst dann den vorherigen
                    # Block auslaufen bzw. sendet Stille.
                    pick.log.insert(
                        0, "LEER: keine Kandidaten (Seeds/Similarity matchen "
                           "nicht) -> Block bleibt stumm (Formate justieren)")
                for i, s in enumerate(pick.songs):
                    ts = start.timestamp() + i * 60  # naeherungsweise Position
                    entry = {"artist": s["artist"], "title": s["title"],
                             "ts": ts, "fmt": win["format"]}
                    plays.append(entry)
                    played.append({"artist": s["artist"], "title": s["title"], "ts": ts})
                blocks_out.append({
                    "key": key,
                    "start": f"{h % 24:02d}:{m0:02d}",
                    "end": f"{h % 24:02d}:{m1:02d}",
                    "target_s": target_s,
                    "filled_s": round(pick.filled_s, 1),
                    "mode": pick.mode,
                    "songs": [{k: s.get(k) for k in
                               ("artist", "title", "album", "path", "duration_s")}
                              for s in pick.songs],
                    "log": pick.log,
                })
            hours_out.append({"hour": h % 24, "day_offset": h // 24,
                              "blocks": blocks_out})
        win["hours"] = hours_out

    with open(schedule.plan_path(state_dir, day), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    return plan, plays


# ---------------------------------------------------------------- M3U

def m3u_lines(plan: dict) -> list:
    """Flache Playlist in Sende-Reihenfolge (reine Funktion)."""
    lines = []
    for win in sorted(plan.get("windows", []), key=lambda w: w["start_hour"]):
        for hour in win.get("hours", []):
            for block in hour.get("blocks", []):
                for s in block.get("songs", []):
                    if s.get("path"):
                        lines.append(s["path"])
    return lines


def write_m3u(plan: dict, path: str) -> int:
    lines = m3u_lines(plan)
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        f.write("\n".join(lines) + ("\n" if lines else ""))
    return len(lines)


# ---------------------------------------------------------------- Zusammenfassung

def day_summary(plan: dict) -> str:
    """Menschenlesbare Zusammenfassung fuer directorctl build."""
    from src.picker import _fmt_mmss  # noqa: ökonomisch, Modul-intern
    lines = [f"Musiktag {plan['date']}:"]
    total_s, n_songs, n_blocks, under, empty = 0.0, 0, 0, 0, 0
    for win in sorted(plan["windows"], key=lambda w: w["start_hour"]):
        win_s, win_n = 0.0, 0
        for hour in win.get("hours", []):
            for block in hour["blocks"]:
                n_blocks += 1
                if not block["songs"]:
                    empty += 1
                    continue
                if block["mode"] == "underfilled":
                    under += 1
                for s in block["songs"]:
                    win_s += float(s["duration_s"])
                    win_n += 1
        total_s += win_s
        n_songs += win_n
        lines.append(f"  {win['start_hour']:02d}-{win['end_hour']:02d}  "
                     f"{win['format_name']:<26} {win_n:>3} Songs, "
                     f"{_fmt_mmss(win_s)} Musik")
    lines.append(f"Gesamt: {n_songs} Songs in {n_blocks} Bloecken, "
                 f"{_fmt_mmss(total_s)} Musik, {under} unterfilled, "
                 f"{empty} stumm")
    if empty:
        lines.append("Stumme Bloecke: Seeds/Similarity matchen nicht -> "
                     "Formate justieren (diag laufen lassen)")
    return "\n".join(lines)