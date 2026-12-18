"""Tier-A-Musikbau (M0.2): Tagesplan -> Stundenuhr-Bloecke -> Playlist.

Stundenuhr (SPEC 1.1): Musikblock A :00-:28 (28 min), Block B :28-:57
(29 min) = 57 min Musik je Stunde (M0.5.9g, s.u.). Bloecke sind
Zeitfenster, KEINE Songlisten: der Picker fuellt sie per
Duration-Matching mit echten Datei-Laufen. News/Intros sind INSERTIONS
OBENDRAUF (Voice-Queues), die M3U selbst spielt lueckenlos durch -
Stundenuhr-Luecken existieren im Playout deshalb NIE.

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
#
# M0.5.9g (19.12.2026, On-Air-Fund 18.12.): 57 statt 50 min Musik je
# Stunde. Mit 50 min/h gewann die verkettete Uhr real ~7 min/h gegen
# die Wanduhr (Late-Night-Fenster startete real 21:44 statt 23:00, die
# M3U war um ~23:35 erschöpft = Stille bis 02:00). Die alten
# Stundenuhr-Luecken waren dafuer verantwortlich: sie existieren nur im
# Plan, das Playout spielt die M3U kontinuierlich. 57 min/h sind gegen
# den Picker-Ueberschuss (Toleranz + Gummi, am 18.12. beobachtet
# ~ +5-7 %) und die Crossfade-Ersparnis (~ -2 % Wandzeit je Musik)
# kalibriert; die Restdeckung bis zum vollen Sende-Tag macht der
# Auffuell-Schwanz (Block C, unten).
BLOCKS = (("A", 0, 28), ("B", 28, 57))

# M0.5.9g: Auffuell-Schwanz. Effektive Deckung = Musiksumme minus
# Crossfade-Ersparnis (je Songgrenze spart der 8-s-Crossfade overlap
# Sekunden Wandzeit). Ziel = Sende-Tag-Laenge + Puffer. Insertions
# (News/Hostlines) verlaengern den Tag zusaetzlich, sind aber nicht
# garantiert - deshalb zaehlt nur die Musik. Ueberschuss schneidet der
# 02:00-Swap ab (besser als Stille vor ihm).
SEND_DAY_S = 24 * 3600
FILL_MARGIN_MIN = 15   # station.yaml day.fill_margin_min (Default hier)
WINDOW_MARGIN_MIN = 2  # station.yaml day.window_margin_min (Default hier)


def _coverage_s(songs: list, crossfade_s: float) -> float:
    """Effektive Wandzeit-Deckung einer Songliste.

    Musiksumme minus Crossfade-Ersparnis je Grenze. Insertions bleiben
    bewusst unberuecksichtigt (nicht garantiert); Insertions-Grenzen
    sparen real gar nichts, das Modell unterschaetzt die Deckung also
    leicht - der Schwanz fuellt lieber etwas zu viel.
    """
    total = sum(max(float(s.get("duration_s") or 0), 1.0)
               for s in songs or [])
    if songs:
        total -= float(crossfade_s) * (len(songs) - 1)
    return max(total, 0.0)


def _fill_to_target(songs: list, fmt: dict, target_cov: float,
                    base: list, played: list, start_ts: float, rng,
                    rules: dict, crossfade_s: float, sim: dict,
                    empty_note: str) -> tuple:
    """Songs picken, bis die Deckung von base + Rueckgabe das Ziel
    erreicht (max. 12 Picker-Runden, Fallback-Leiter wie jeder Block;
    die letzte Runde darf ueberziehen - Restluecken < Songlaenge sind
    besser als eine unnoetige Zusatzrunde). Gemeinsamer Kern von
    Block F (Fenster-Fuellung) und Block C (Tages-Schwanz).

    BUGT `played` live: spaete Runden sehen die fruehen Fuell-Songs
    (Artist-Sperren/Coollisten gelten auch innerhalb der Fuellung).

    Rueckgabe: (songs, log, mode)."""
    out, log, mode = [], [], "underfilled"
    for _attempt in range(12):
        gap = target_cov - _coverage_s(base + out, crossfade_s)
        if gap <= 0:
            break
        pick = picker.pick_block(songs, fmt, gap, played, start_ts,
                                 rng, rules, sim=sim)
        for relaxed, note in (
            ({**rules, "artist_separation_min": 0},
             "FALLBACK Stufe 1: Artist-Sperre fuer den Auffuell-Block "
             "gelockert"),
            ({**rules, "artist_separation_min": 0, "song_cooldown_h": 0},
             "FALLBACK Stufe 2: zusaetzlich Song-Coollist gelockert"),
        ):
            if pick.songs:
                break
            pick = picker.pick_block(songs, fmt, gap, played, start_ts,
                                     rng, relaxed, sim=sim)
            pick.log.insert(0, note)
        if not pick.songs:
            pick.log.insert(0, empty_note)
            log.extend(pick.log)
            break
        log.extend(pick.log)
        mode = pick.mode
        for i, s in enumerate(pick.songs):
            played.append({"artist": s["artist"], "title": s["title"],
                           "ts": start_ts + i * 60})
        out.extend(pick.songs)
    return out, log, mode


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

    # -------- M0.5.10: Fenster-Fuellung (Block F) --------------------
    # Fenster-Zwang (Jakob 18.12.2026: "die Programmfenster sind
    # heilig"): Die Runtime erzwingt den Fensterstart am laufenden
    # Betrieb (news.py _news_slot_for/Sprung), aber reparieren kann sie
    # nur "zu spaet". "Zu frueh" (Kette laeuft dem Fenster davon) ist
    # runtime-UNFIXIERBAR - deshalb deckt die Build-Seite jedes Fenster
    # einzeln ab: Effektive Fensterdeckung (Musiksumme minus Crossfade)
    # gegen Wandlaenge des Fensters + window_margin_min. Insertions
    # werden bewusst NICHT gutgeschrieben (nicht garantiert - ohne
    # Feeds keine News, ohne News keine Insertionszeit). Fehlt Musik,
    # haengt der Builder der letzten Stunde DES FENSTERS einen Block F
    # an. Kosten: Der Laufzeit-Sprung schneidet am Fensterstart 1-3
    # Songs des Ueberhangs ab - "lieber zu viel" ist die sichere
    # Richtung (Jakobs Kalibrations-Doktrin, M0.5.9g).
    day_cfg = station_cfg.get("day") or {}
    win_margin_min = float(day_cfg.get("window_margin_min",
                                       WINDOW_MARGIN_MIN))
    xf = float(rules.get("crossfade_s", 8))
    for win in sorted(plan["windows"], key=lambda w: w["start_hour"]):
        win_len_s = (int(win["end_hour"]) - int(win["start_hour"])) * 3600
        w_songs = [s for h in win.get("hours", [])
                   for b in h.get("blocks", []) for s in b.get("songs", [])]
        target_cov = win_len_s + win_margin_min * 60
        if _coverage_s(w_songs, xf) >= target_cov:
            continue
        last_h, last_hod = None, -1
        for h in win.get("hours", []):
            hod = 24 * int(h.get("day_offset", 0)) + int(h["hour"])
            if hod >= last_hod:
                last_h, last_hod = h, hod
        if last_h is None:
            continue
        fmt = fmts.get(win["format"], {})
        start = _airtime(day, last_hod, 57)
        rng = random.Random(
            f"{prefix}-{day.isoformat()}-{win['key']}-"
            f"{last_h['hour']:02d}-F")
        f_songs, f_log, mode = _fill_to_target(
            songs, fmt, target_cov, w_songs, played, start.timestamp(),
            rng, rules, xf, sim,
            "LEER: keine Kandidaten fuer die Fenster-Fuellung")
        if f_songs:
            filled = sum(max(float(s.get("duration_s") or 0), 1.0)
                         for s in f_songs)
            f_log.insert(
                0, f"FENSTER-FUELLUNG (F): {len(f_songs)} Songs, "
                   f"{picker._fmt_mmss(filled)} Musik -> Fensterdeckung "
                   f"{picker._fmt_mmss(_coverage_s(w_songs + f_songs, xf))} "
                   f"von {picker._fmt_mmss(target_cov)}")
            for i, s in enumerate(f_songs):
                ts = start.timestamp() + i * 60
                plays.append({"artist": s["artist"], "title": s["title"],
                              "ts": ts, "fmt": win["format"]})
            last_h["blocks"].append({
                "key": "F",
                "start": f"{last_h['hour']:02d}:57",
                "end": f"{(last_h['hour'] + 1) % 24:02d}:00",
                "target_s": round(target_cov - _coverage_s(w_songs, xf)),
                "filled_s": round(filled, 1),
                "mode": mode,
                "songs": [{k: s.get(k) for k in
                           ("artist", "title", "album", "path", "duration_s")}
                          for s in f_songs],
                "log": f_log,
            })

    # -------- M0.5.9g: Auffuell-Schwanz (Block C) --------------------
    # Bloecke + Picker-Ueberschuss decken den Sende-Tag nur ungefaehr.
    # Fehlt Musik, haengt der Builder der LETZTEN Stunde (flat-Reihen-
    # folge) einen Block C an, bis die effektive Deckung reicht. Der
    # Schwanz gehoert zum letzten Fenster (Nachtschwanz = Vortag),
    # 02:00-Swap schneidet einen Ueberhang ab - Stille waere der einzige
    # echte Fehler. Ohne Kandidaten bleibt der Schwanz aus (LEER-Log).
    margin_min = float(day_cfg.get("fill_margin_min", FILL_MARGIN_MIN))
    target_cov = SEND_DAY_S + margin_min * 60
    base_songs = [s for win in plan["windows"] for h in win.get("hours", [])
                  for b in h.get("blocks", []) for s in b.get("songs", [])]
    base_cov = _coverage_s(base_songs, xf)
    if base_cov < target_cov:
        last_win, last_hour, last_hod = None, None, -1
        for win in sorted(plan["windows"], key=lambda w: w["start_hour"]):
            for h in win.get("hours", []):
                hod = 24 * int(h.get("day_offset", 0)) + int(h["hour"])
                if hod >= last_hod:
                    last_win, last_hour, last_hod = win, h, hod
        if last_hour is not None:
            fmt = fmts.get(last_win["format"], {})
            h_abs = 24 * int(last_hour["day_offset"]) + int(last_hour["hour"])
            start = _airtime(day, h_abs, 57)
            rng = random.Random(
                f"{prefix}-{day.isoformat()}-{last_win['key']}-"
                f"{last_hour['hour']:02d}-C")
            c_songs, c_log, mode = _fill_to_target(
                songs, fmt, target_cov, base_songs, played,
                start.timestamp(), rng, rules, xf, sim,
                "LEER: keine Kandidaten fuer den Auffuell-Schwanz")
            if c_songs:
                filled = sum(max(float(s.get("duration_s") or 0), 1.0)
                             for s in c_songs)
                c_log.insert(
                    0, f"AUFFUELL-SCHWANZ: {len(c_songs)} Songs, "
                       f"{picker._fmt_mmss(filled)} Musik -> Tagesdeckung "
                       f"{picker._fmt_mmss(_coverage_s(base_songs + c_songs, xf))} "
                       f"von {picker._fmt_mmss(target_cov)}")
                for i, s in enumerate(c_songs):
                    ts = start.timestamp() + i * 60
                    plays.append({"artist": s["artist"], "title": s["title"],
                                  "ts": ts, "fmt": last_win["format"]})
                last_hour["blocks"].append({
                    "key": "C",
                    "start": f"{last_hour['hour']:02d}:57",
                    "end": f"{(last_hour['hour'] + 1) % 24:02d}:00",
                    "target_s": round(target_cov - base_cov),
                    "filled_s": round(filled, 1),
                    "mode": mode,
                    "songs": [{k: s.get(k) for k in
                               ("artist", "title", "album", "path", "duration_s")}
                              for s in c_songs],
                    "log": c_log,
                })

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