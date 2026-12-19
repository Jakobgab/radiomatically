"""Tier-A-Musikbau (M0.2): Tagesplan -> Programmfenster -> Playlist.

M0.5.13 (Jakob 19.12.2026): Die Planungseinheit ist das GANZE
Programmfenster (der Programmslot), nicht mehr die Stundenuhr mit
zwei Blocken pro Stunde. Pro Fenster EIN Picker-Lauf auf Wandlaenge
+ day.window_margin_min; die Artist-Trennung innerhalb des Fensters
ist zeitbasiert auf der Content-Uhr; endet das Fenster mit einer
Restluecke, laeuft am FENSTERENDE die Fallback-Leiter
(picker.pick_window: Gummi -> Artist-Trennung lockern -> + Song-
Coollist + breiteres Gummi -> Re-Rolls). "underfilled" kann danach
praktisch nicht mehr auftreten - die einzige verbleibende Ursache
waere ein Pool, in dem selbst voll gelockert kein Song irgendeiner
passenden Laenge existiert (dann ist der Pool das Problem: diag).

News/Host-Intros sind INSERTIONS OBENDRAUF (Voice-Queues) und zur
Planzeit(Runtime-)Sache: die M3U spielt lueckenlos durch, der
Fenster-Zwang (M0.5.10) erzwingt die Fensterrander on air. Deshalb
rechnet die Fensterfuellung Insertions bewusst NICHT an ("lieber zu
viel" - Ueberschuss schneidet der Laufzeit-Sprung ab).

Der Builder ist reine Datenverarbeitung: kein Netzwerk, keine VM. Zwei
Eigenschaften sind bewusst so:

  - Deterministisch: Seed = seed_prefix + Datum + Fenster (+
    abgeleitete Re-Roll-Seeds). Der Musiktag eines Datums laesst sich
    exakt reproduzieren.
  - Airtime-Timestamps: geplante Songs werden im Played-Verlauf mit
    ihrer kumulierten Content-Zeit gefuehrt (M0.5.13, vorher
    Positionsschaetzung start + i*60). Coollists und Artist-Sperren
    rechnen damit tage- und fensteruebergreifend gegen echte Abstaende.

Kandidaten kommen aus Seeds + AudioMuse-Similarity (src/similarity.py,
via sim-Parameter). Es gibt KEINEN NOTFALL aus der Gesamtbibliothek:
Ein Format ohne Kandidaten bleibt stumm (lieber Luecke als Behelfsmusik,
Jakobs Entscheidung). Die Fallback-Leiter lockert nur die Spielregeln,
nie das Kandidatenset.

Fenster ueber Mitternacht (latenight 23-26): Stunden 23, 0, 1 mit
day_offset 0, 1, 1. Die M3U eines Tages laeuft daher 02:00 bis 02:00
des Folgetags (ueber Nacht gehoert der Folgetags-Schwanz zum Vortag).
Die Stunden/Blocke im Plan-JSON sind seit M0.5.13 reine Container
(Schema-Kompatibilitaet fuer _flatten/truth/slots): Songs werden nach
Content-Zeit der Stunde zugeteilt, in der sie planmaessig starten.
"""

import json
import os
import random
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src import picker, schedule

TZ = ZoneInfo("Europe/Vienna")

# M0.5.9g: Auffuell-Schwanz (Block C, letzte Stunde des Tages). Effektive
# Deckung = Musiksumme minus Crossfade-Ersparnis (je Songgrenze spart der
# 8-s-Crossfade overlap Sekunden Wandzeit). Ziel = Sende-Tag-Laenge +
# Puffer. Ueberschuss schneidet der 02:00-Swap ab (besser als Stille vor
# ihm). M0.5.10-Block F (fenster-weite Fuellung) ist mit dem Fenster-Bau
# obsolet: das Fensterziel wird direkt gepickt.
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
    besser als eine unnoetige Zusatzrunde). Kern des Tages-Schwanzes
    (Block C).

    BUGT `played` live: spaete Runden sehen die fruehen Fuell-Songs
    (Artist-Sperren/Coollisten gelten auch innerhalb der Fuellung).

    M0.5.13: Liefert eine Runde ein LOCH (underfilled, Songs aber
    vorhanden), wird sie einmal mit gelockerten Regeln wiederholt und
    der bessere Versuch genommen - auch am Schwanz darf kein underfilled
    uebrig bleiben.

    Rueckgabe: (songs, log, mode).
    """
    out, log, mode = [], [], "underfilled"
    cd_floor_h = float(rules.get("song_cooldown_floor_min", 60)) / 60.0
    relaxed_rules = {**rules, "artist_separation_min": 0,
                     "song_cooldown_h": cd_floor_h,
                     "gummi_max_extra_s": float(
                         rules.get("gummi_max_extra_s_relaxed", 300))}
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
            ({**rules, "artist_separation_min": 0,
              "song_cooldown_h": cd_floor_h},
             "FALLBACK Stufe 2: zusaetzlich Song-Coollist auf Boden "
             "gelockert"),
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
        if pick.mode == "underfilled":
            pick2 = picker.pick_block(songs, fmt, gap, played, start_ts,
                                      rng, relaxed_rules, sim=sim)
            pick2.log.insert(
                0, "FALLBACK: Schwanz-Runde gelockert (Artist-Sperre + "
                   "Coollist + breiteres Gummi), besserer Versuch gewinnt")
            if pick2.songs and pick2.filled_s > pick.filled_s:
                pick = pick2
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
    """Baut alle Musikfenster eines Tages. Rueckgabe: (plan, plays).

    plan: Schema v2, Fenster um 'hours' (reine Container) erweitert
          und zurueckgeschrieben (state/plans/YYYY-MM-DD.json); je
          Fenster build_target_s/build_filled_s/build_mode/log als
          Bau-Audit.
    plays: geplante Spiele [{artist, title, ts, fmt}] in Sende-Reihenfolge,
           fuer das Ledger (kumulierte Content-Airtime).
    sim:  Similarity-Map {seed_key: [rows]} aus src/similarity.py. None
          = nur Seeds als Kandidaten (Tests/simulate ohne AudioMuse).
    """
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        plan = schedule.plan_day(day, formats_cfg, state_dir)
    elif "hours" in plan.get("windows", [{}])[0]:
        # Wiederholter Lauf: alte Container weg, frisch fuellen
        for win in plan["windows"]:
            win.pop("hours", None)
            for k in ("build_target_s", "build_filled_s", "build_mode", "log"):
                win.pop(k, None)

    rules = _rules_from(station_cfg)
    fmts = formats_cfg["formats"]
    prefix = (formats_cfg.get("planner") or {}).get("seed_prefix", "radiomatically")
    day_cfg = station_cfg.get("day") or {}
    win_margin_min = float(day_cfg.get("window_margin_min",
                                       WINDOW_MARGIN_MIN))
    xf = float(rules.get("crossfade_s", 8))

    played = list(played)
    plays = []

    # -------- M0.5.13: Fenster-Bau ----------------------------------
    for win in sorted(plan["windows"], key=lambda w: w["start_hour"]):
        fmt = fmts.get(win["format"], {})
        win_len_s = (int(win["end_hour"]) - int(win["start_hour"])) * 3600
        target_cov = max(win_len_s + win_margin_min * 60, 0.0)
        start_ts = _airtime(day, int(win["start_hour"]), 0).timestamp()
        pick = picker.pick_window(
            songs, fmt, target_cov, played, start_ts,
            f"{prefix}-{day.isoformat()}-{win['key']}", rules, sim=sim)

        # Plays/Ledger mit kumulierten Content-Airtimes: Trennung und
        # Coollisten rechnen gegen echte Abstaende (M0.5.13).
        hours = list(range(int(win["start_hour"]), int(win["end_hour"])))
        n_hours = len(hours)
        buckets = [[] for _ in range(n_hours)]
        cum = 0.0
        for s in pick.songs:
            dur = max(float(s.get("duration_s") or 0), 30.0)
            idx = min(int(cum // 3600), n_hours - 1)
            buckets[idx].append(s)
            ts = start_ts + cum
            plays.append({"artist": s["artist"], "title": s["title"],
                          "ts": ts, "fmt": win["format"]})
            played.append({"artist": s["artist"], "title": s["title"],
                           "ts": ts})
            cum += dur - xf   # Wandzeit-Beitrag wie picker._window_pass

        hours_out = []
        for i, h in enumerate(hours):
            hod, off = h % 24, h // 24
            hs = buckets[i]
            hours_out.append({
                "hour": hod, "day_offset": off,
                "blocks": [{
                    "key": "M",
                    "start": f"{hod:02d}:00",
                    "end": f"{hod:02d}:59",
                    "target_s": 3600,
                    "filled_s": round(sum(
                        max(float(s.get("duration_s") or 0), 30.0)
                        for s in hs), 1),
                    "mode": pick.mode,
                    "songs": [{k: s.get(k) for k in
                               ("artist", "title", "album", "path",
                                "duration_s")} for s in hs],
                    "log": [],
                }],
            })
        win["hours"] = hours_out
        win["build_target_s"] = round(target_cov, 1)
        win["build_filled_s"] = round(pick.filled_s, 1)
        win["build_mode"] = pick.mode
        win["log"] = pick.log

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
                               ("artist", "title", "album", "path",
                                "duration_s")} for s in c_songs],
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
    """Menschenlesbare Zusammenfassung fuer directorctl build.

    M0.5.13: Fenster-Sicht. 'unterfilled' zaehlt Fenster mit
    Restluecke nach der kompletten Leiter (sollte nie auftreten),
    'stumm' Fenster ohne Songs. Ein '*' markiert Fenster, die erst
    nach Lockerung der Spielregeln (FENSTER-FALLBACK/RE-ROLL) voll
    wurden - der Pool des Formats wird duenn, beobachten (diag).
    """
    from src.picker import _fmt_mmss  # noqa: ökonomisch, Modul-intern
    lines = [f"Musiktag {plan['date']}:"]
    total_s, n_songs, n_windows, under, empty, ladder = 0.0, 0, 0, 0, 0, 0
    for win in sorted(plan["windows"], key=lambda w: w["start_hour"]):
        w_songs = [s for h in win.get("hours", [])
                   for b in h.get("blocks", []) for s in b.get("songs", [])]
        win_s = sum(float(s["duration_s"]) for s in w_songs)
        total_s += win_s
        n_songs += len(w_songs)
        n_windows += 1
        if not w_songs:
            empty += 1
        elif win.get("build_mode") == "underfilled":
            under += 1
        wl = win.get("log") or []
        relaxed = any("FALLBACK" in l or "RE-ROLL" in l for l in wl)
        if relaxed and w_songs:
            ladder += 1
        mark = " *" if relaxed else ""
        lines.append(f"  {win['start_hour']:02d}-{win['end_hour']:02d}  "
                     f"{win['format_name']:<26} {len(w_songs):>3} Songs, "
                     f"{_fmt_mmss(win_s)} Musik{mark}")
    summary = (f"Gesamt: {n_songs} Songs in {n_windows} Fenstern, "
               f"{_fmt_mmss(total_s)} Musik, {under} unterfilled, "
               f"{empty} stumm")
    if ladder:
        summary += f", {ladder} mit gelockerten Regeln *"
    lines.append(summary)
    if ladder:
        lines.append("* Fenster wurde erst nach Lockerung der Spielregeln "
                     "voll (Artist-Trennung/Coollist): Pool des Formats "
                     "beobachten (diag).")
    if empty:
        lines.append("Stumme Fenster: Seeds/Similarity matchen nicht -> "
                     "Formate justieren (diag laufen lassen)")
    return "\n".join(lines)
