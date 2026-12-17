#!/usr/bin/env python3
"""directorctl - Bedienungswerkzeug (SPEC 4.7).

  plan      Tagesplan fuer ein Datum erzeugen (braucht config/ + state/)
  build     Tagesplan + echte Musikbloecke + Playlist (Tier-A-Musikbau)
  scan      Musikbibliothek scannen -> state/library.json (mutagen, VM)
  diag      Formate gegen die Bibliothek diagnostizieren (Seed-/Genre-Matches)
  simulate  Komplettdurchlauf mit Fake-Bibliothek: kein Infrastrukturbedarf
  show      gespeicherten Tagesplan anzeigen
  selftest  Testsuite (tests/) ausfuehren

Beispiele:
  python3 director/directorctl.py simulate
  python3 director/directorctl.py scan --music-dir /mnt/jellyfin-media/musik
  python3 director/directorctl.py build --date 2026-12-18
  python3 director/directorctl.py build --fake-library   # ohne Musik-VM testen
  python3 director/directorctl.py show --date 2026-12-18
"""

import argparse
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import cfg, daybuild, musiclib, picker, schedule  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _paths(args) -> tuple:
    # Im Director-Container setzen compose/ENV-Variablen die echten Pfade
    # (STATE_DIR=/state, ONAIR_DIR=/onair): dort sind die Defaults, damit
    # die Befehle ohne Flags funktionieren und der Bibliotheks-Cache
    # tatsaechlich wiederverwendet wird.
    config_dir = args.config_dir or os.path.join(REPO_ROOT, "config")
    state_dir = (args.state_dir or os.environ.get("STATE_DIR")
                 or os.path.join(REPO_ROOT, "state"))
    return config_dir, state_dir


# ---------------------------------------------------------------- simulate

def fake_library(n: int = 120, seed: int = 42) -> list:
    """Deterministische Fake-Bibliothek: kuratierte Seed-Titel + Fuellwerk.

    Nur fuer simulate/Tests. Die Seed-Eintraege entsprechen den Seeds aus
    config/formats.yaml, damit der Format-Kern sichtbar wird.
    """
    # (artist, title, genre, year, dauer_s)
    curated = [
        ("Fleetwood Mac", "Dreams", "classic rock", 1977, 258),
        ("Eagles", "Take It Easy", "classic rock", 1972, 234),
        ("Doobie Brothers", "Listen to the Music", "classic rock", 1972, 290),
        ("Bob Seger", "Night Moves", "classic rock", 1976, 285),
        ("Rolling Stones", "Start Me Up", "classic rock", 1981, 216),
        ("Eagles", "Hotel California", "soft rock", 1976, 391),
        ("Fleetwood Mac", "Go Your Own Way", "classic rock", 1977, 218),
        ("America", "Sister Golden Hair", "soft rock", 1975, 201),
        ("Led Zeppelin", "Rock and Roll", "hard rock", 1971, 220),
        ("Rolling Stones", "Jumpin' Jack Flash", "rock", 1968, 224),
        ("Deep Purple", "Smoke on the Water", "hard rock", 1972, 370),
        ("The Who", "Baba O'Riley", "rock", 1971, 317),
        ("Genesis", "Firth of Fifth", "progressive rock", 1973, 595),
        ("Steely Dan", "Aja", "jazz rock", 1977, 480),
        ("King Crimson", "Epitaph", "progressive rock", 1969, 528),
        ("Yes", "Roundabout", "progressive rock", 1971, 512),
        ("Pink Floyd", "Shine On You Crazy Diamond", "progressive rock", 1975, 810),
        ("Tatsuro Yamashita", "Sparkle", "city pop", 1982, 255),
        ("Mariya Takeuchi", "Plastic Love", "city pop", 1984, 230),
        ("Anri", "Cat's Eye", "city pop funk", 1983, 260),
        ("Miki Matsubara", "Mayonaka no Door", "city pop", 1979, 200),
        ("America", "Ventura Highway", "soft rock", 1972, 228),
        ("Gerry Rafferty", "Baker Street", "soft rock", 1978, 380),
        ("Boz Scaggs", "Lowdown", "yacht rock", 1976, 344),
        ("Steely Dan", "Reeling in the Years", "jazz rock", 1972, 276),
        ("Billy Idol", "Rebel Yell", "hard rock", 1983, 295),
        ("Def Leppard", "Pour Some Sugar on Me", "arena rock", 1987, 270),
        ("ZZ Top", "Sharp Dressed Man", "arena rock", 1983, 260),
        ("Bon Jovi", "You Give Love a Bad Name", "arena rock", 1986, 205),
        ("Billy Idol", "White Wedding", "new wave", 1982, 260),
        ("Toto", "Rosanna", "80s pop rock", 1982, 320),
        ("Survivor", "Eye of the Tiger", "arena rock", 1982, 245),
        ("Def Leppard", "Hysteria", "arena rock", 1987, 327),
        ("Pearl Jam", "Even Flow", "grunge", 1991, 293),
        ("Led Zeppelin", "Good Times Bad Times", "hard rock", 1969, 165),
        ("Jimi Hendrix", "All Along the Watchtower", "blues rock", 1968, 240),
        ("Stevie Ray Vaughan", "Pride and Joy", "blues rock", 1983, 235),
        ("Pink Floyd", "Echoes", "progressive rock", 1971, 1416),
        ("King Crimson", "In the Wake of Poseidon", "progressive rock", 1970, 356),
        ("Genesis", "Supper's Ready", "progressive rock", 1972, 1495),
        ("King Crimson", "Starless", "progressive rock", 1974, 732),
        ("Pink Floyd", "Astronomy Domine", "progressive rock", 1967, 256),
        ("Genesis", "The Cinema Show", "progressive rock", 1973, 641),
        ("Jethro Tull", "Aqualung", "progressive rock", 1971, 378),
        ("Steely Dan", "Deacon Blues", "jazz rock", 1977, 474),
        ("Genesis", "Dancing with the Moonlit Knight", "progressive rock", 1973, 504),
        ("Elton John", "Madman Across the Water", "piano rock", 1971, 342),
        ("Jackson Browne", "The Pretender", "singer-songwriter", 1976, 370),
        ("Fleetwood Mac", "The Chain", "classic rock", 1977, 269),
        ("Eagles", "Life in the Fast Lane", "classic rock", 1976, 279),
        ("Rolling Stones", "Gimme Shelter", "classic rock", 1969, 272),
        ("Queen", "Somebody to Love", "classic rock", 1976, 297),
        ("Tame Impala", "Let It Happen", "psychedelic indie rock", 2015, 467),
        ("Tame Impala", "Elephant", "psychedelic indie rock", 2012, 213),
        ("Unknown Mortal Orchestra", "So Good at Being in Trouble", "psychedelic indie rock", 2013, 245),
        ("Pond", "Sweep Me Off My Feet", "psychedelic indie rock", 2017, 260),
        ("Car Seat Headrest", "Sober to Death", "indie lo-fi rock", 2016, 250),
        ("Car Seat Headrest", "Drunk Drivers/Killer Whales", "indie lo-fi rock", 2016, 350),
        ("Mac DeMarco", "Ode to Viceroy", "indie lo-fi rock", 2012, 245),
        ("Beach House", "Space Song", "dream pop indie", 2015, 217),
        ("Masayoshi Takanaka", "Blue Lagoon", "city pop", 1979, 320),
        ("Fleetwood Mac", "Everywhere", "classic rock", 1987, 230),
        ("Steely Dan", "Do It Again", "jazz rock", 1972, 335),
        ("Tatsuro Yamashita", "Ride on Time", "city pop", 1980, 250),
        ("Radiohead", "No Surprises", "mellow indie rock", 1997, 229),
        ("The Smashing Pumpkins", "1979", "mellow indie rock", 1995, 280),
        ("Fleetwood Mac", "Landslide", "mellow folk rock", 1975, 200),
        ("Nick Drake", "Pink Moon", "mellow folk rock", 1972, 180),
        ("Tycho", "A Walk", "instrumental electronic downtempo", 2011, 325),
        ("Bonobo", "Kerala", "instrumental electronic downtempo", 2013, 300),
        ("Khruangbin", "August 10", "instrumental downtempo", 2015, 320),
        ("Pink Floyd", "Us and Them", "mellow progressive rock", 1973, 470),
        ("Dire Straits", "Brothers in Arms", "mellow classic rock", 1985, 402),
        ("Led Zeppelin", "Stairway to Heaven", "classic rock", 1971, 482),
        ("Queen", "Bohemian Rhapsody", "classic rock", 1975, 354),
        ("Rolling Stones", "Paint It Black", "classic rock", 1966, 205),
    ]
    songs = []
    for artist, title, genre, year, dur in curated:
        songs.append({
            "path": f"/music/{artist}/{title}.mp3".replace(" ", "_"),
            "artist": artist, "title": title,
            "album": f"{artist} Album", "genre": genre,
            "year": year, "duration_s": float(dur),
            "energy": 0.6,
        })

    rng = random.Random(seed)
    artists = {
        "Fleetwood Mac": "classic rock", "Eagles": "classic rock",
        "Steely Dan": "jazz rock", "Genesis": "progressive rock",
        "Tame Impala": "psychedelic indie rock", "Billy Idol": "new wave",
        "Def Leppard": "arena rock", "Toto": "80s pop rock",
        "Car Seat Headrest": "indie lo-fi rock", "Mariya Takeuchi": "city pop",
        "Tycho": "instrumental electronic downtempo",
    }
    titles = ["Night Moves", "Sparkle", "Aja", "Echoes", "Let It Happen",
              "Rebel Yell", "Rosanna", "Hysteria", "No Surprises", "A Walk"]
    for i in range(n):
        artist, genre = rng.choice(list(artists.items()))
        title = f"{rng.choice(titles)} {rng.choice(['', '', 'II', 'Live'])}".strip()
        if any(s["artist"] == artist and s["title"] == title for s in songs):
            continue
        songs.append({
            "path": f"/music/{artist}/{title}_{i}.mp3".replace(" ", "_"),
            "artist": artist, "title": title,
            "album": f"Album {i // 8 + 1}", "genre": genre,
            "year": 1975 + rng.randint(0, 40),
            "duration_s": float(rng.randint(150, 420)),
            "energy": 0.5,
        })
    return songs


def cmd_simulate(args) -> int:
    config_dir, state_dir = _paths(args)
    from datetime import date
    day = date.fromisoformat(args.date) if args.date else date.today()
    os.makedirs(state_dir, exist_ok=True)

    conf = cfg.load_configs(config_dir)["formats"]

    plan = schedule.plan_day(day, conf, state_dir)
    print(schedule.render_plan(plan))
    print()

    # Nach dem Tagesplan: ein Musikblock des Nachmittagsfensters durchspielen
    win = next((w for w in plan["windows"] if w["key"] == "afternoon"), plan["windows"][0])
    fmt_key = win["format"]
    fmt = conf["formats"][fmt_key]
    print(f"Simulierter Musikblock im Fenster '{win['key']}' ({win['format_name']}):")
    print(f"  Seeds: {', '.join(fmt['seeds'][:3])} ...")
    print()

    lib = fake_library()
    now_s = 12 * 3600.0
    played = [{"artist": "Fleetwood Mac", "title": "Dreams", "ts": now_s - 120 * 60}]
    pick = picker.pick_block(lib, fmt, window_s=20 * 60, played=played,
                             now_s=now_s, rng=random.Random(1))
    print("Songfolge:")
    for s in pick.songs:
        print(f"  - {s['artist']} - {s['title']} "
              f"({int(s['duration_s']) // 60}:{int(s['duration_s']) % 60:02d})")
    print(f"\nModus: {pick.mode} | gefuellt: {int(pick.filled_s)}s von {int(pick.target_s)}s")
    print("\nEntscheidungs-Log:")
    for line in pick.log:
        print(f"  | {line}")
    print("\nPlan gespeichert unter:", schedule.plan_path(state_dir, day))
    return 0


# ---------------------------------------------------------------- plan/show

def cmd_scan(args) -> int:
    config_dir, state_dir = _paths(args)
    music_dir = args.music_dir or os.environ.get("MUSIC_DIR", "/music")
    cache = musiclib.cache_path_for(state_dir)
    songs = musiclib.scan(music_dir, cache, force=args.force)
    st = musiclib.stats(songs)
    if not songs:
        print("Keine Songs gefunden. --music-dir korrekt? Erst scannen lassen?")
        return 1
    print(f"Bibliothek: {st['songs']} Songs, {st['artists']} Artists, "
          f"{st['albums']} Alben, {st['total_h']} h Musik")
    print(f"Durchschnittliche Songlaenge {st['avg_s']} s | "
          f"ohne Jahr: {st['no_year']} | ohne Genre: {st['no_genre']} | "
          f"ohne Laufzeit: {st['no_duration']}")
    print("Top-Genres:", ", ".join(f"{g} ({n})" for g, n in st["top_genres"]))
    print("Cache:", cache)
    return 0


def cmd_build(args) -> int:
    from datetime import date

    from src.ledger import Ledger

    config_dir, state_dir = _paths(args)
    day = date.fromisoformat(args.date) if args.date else date.today()
    os.makedirs(state_dir, exist_ok=True)

    conf = cfg.load_configs(config_dir)
    station, formats = conf["station"], conf["formats"]

    if args.fake_library:
        lib = fake_library()
        print(f"Bibliothek: Fake ({len(lib)} Songs, nur zum Testen)")
    else:
        music_dir = args.music_dir or os.environ.get("MUSIC_DIR", "/music")
        lib = musiclib.scan(music_dir, musiclib.cache_path_for(state_dir))
        print(f"Bibliothek: {len(lib)} Songs aus {music_dir}")
        if not lib:
            print("Leere Bibliothek: erst 'scan' ausfuehren oder --fake-library.")
            return 1

    ledger = Ledger(os.path.join(state_dir, "ledger.json"))
    plan_date = day.isoformat()
    played = ledger.recent_plays(exclude_plan=plan_date)

    plan, plays = daybuild.build_day(day, formats, station, lib,
                                      played, state_dir)
    for p in plays:
        p["plan_date"] = plan_date
    ledger.replace_day_plays(plan_date, plays)

    m3u_default = os.path.join(os.environ.get("ONAIR_DIR") or state_dir,
                                 f"playlist-{day.isoformat()}.m3u")
    m3u = args.m3u or m3u_default
    n = daybuild.write_m3u(plan, m3u)

    print()
    print(daybuild.day_summary(plan))
    print(f"\nPlaylist: {n} Titel -> {m3u}")
    print("Plan:", schedule.plan_path(state_dir, day))
    print(f"Ledger: {len(plays)} Spiele eingetragen "
          f"(Plantag {plan_date} ersetzt, Airtime-ts)")
    return 0


def cmd_diag(args) -> int:
    """Format-Diagnose gegen die echte Bibliothek (Seed-/Genre-Matches).

    Zeigt pro Format: Kandidatenzahl, Seed-Treffer (Fehltreffer mit Liste),
    Genre-Keyword-Match-Zahlen. Grundlage zum Justieren von formats.yaml.
    """
    from src import picker

    config_dir, state_dir = _paths(args)
    conf = cfg.load_configs(config_dir)
    fmts = conf["formats"]["formats"]

    if args.fake_library:
        lib = fake_library()
    else:
        music_dir = args.music_dir or os.environ.get("MUSIC_DIR", "/music")
        lib = musiclib.scan(music_dir, musiclib.cache_path_for(state_dir))
    if not lib:
        print("Leere Bibliothek: erst 'scan' ausfuehren oder --fake-library.")
        return 1

    norm = picker.normalize(lib)
    keys = {s["_key"] for s in norm}
    print(f"Format-Diagnose gegen {len(lib)} Songs:\n")
    empty = 0
    for fkey, fmt in fmts.items():
        seeds = fmt.get("seeds", [])
        misses = [s for s in seeds if picker._norm(s) not in keys]
        music = fmt.get("music") or {}
        kw_counts = {}
        for k in music.get("genre_keywords", []):
            klow = picker._norm(k)
            kw_counts[k] = sum(1 for s in norm if klow and klow in picker._norm(s.get("genre", "")))
        cands, _log = picker.candidate_set(lib, fmt)
        n_core = sum(1 for c in cands if c.get("core"))
        flag = ""
        if not cands:
            flag = "  <-- LEER! (lauft in den NOTFALL: Formate justieren)"
            empty += 1
        print(f"{fkey} ({fmt.get('name', fkey)}): {len(cands)} Kandidaten, "
              f"{n_core} Kern | Seeds {len(seeds) - len(misses)}/{len(seeds)}{flag}")
        if kw_counts:
            print("    Genre:", ", ".join(f"{k}={v}" for k, v in kw_counts.items()))
        if misses:
            print("    Seeds ohne Treffer:", " | ".join(misses))
    if empty:
        print(f"\n{empty} Format(e) ohne Kandidaten: Diese Fenster laufen in den NOTFALL.")
    print("\nHinweis: Seeds muessen 'Artist - Titel' exakt wie getaggt sein "
          "(case-insensitiv); Genre-Keywords sind Substring-Matches.")
    return 0


def cmd_plan(args) -> int:
    from datetime import date
    config_dir, state_dir = _paths(args)
    day = date.fromisoformat(args.date) if args.date else date.today()
    conf = cfg.load_configs(config_dir)["formats"]
    plan = schedule.plan_day(day, conf, state_dir)
    print(schedule.render_plan(plan))
    print("\nPlan gespeichert unter:", schedule.plan_path(state_dir, day))
    return 0


def cmd_show(args) -> int:
    from datetime import date
    _, state_dir = _paths(args)
    day = date.fromisoformat(args.date) if args.date else date.today()
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        print(f"Kein Plan fuer {day.isoformat()} gefunden.")
        return 1
    print(schedule.render_plan(plan))
    return 0


def cmd_selftest(args) -> int:
    import subprocess
    r = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s",
         os.path.join(REPO_ROOT, "tests"), "-v"],
        cwd=REPO_ROOT,
    )
    return r.returncode


def main():
    ap = argparse.ArgumentParser(prog="directorctl",
                                 description="Radiomatically Director CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--date", help="YYYY-MM-DD (Default: heute)")
        p.add_argument("--config-dir", help="Default: config/ im Repo")
        p.add_argument("--state-dir", help="Default: state/ im Repo")

    common(sub.add_parser("simulate", help="Tagesplan + Picker mit Fake-Bibliothek"))
    common(sub.add_parser("plan", help="Tagesplan erzeugen (nur Format-Clock)"))
    sub.add_parser("show", help="Tagesplan anzeigen")

    p_build = sub.add_parser("build", help="Musiktag bauen: Bloecke + Playlist (Tier A)")
    common(p_build)
    p_build.add_argument("--music-dir", help="Default: $MUSIC_DIR oder /music")
    p_build.add_argument("--fake-library", action="store_true",
                         help="Fake-Bibliothek statt echtem Scan (Testmodus)")
    p_build.add_argument("--m3u", help="Playlist-Ziel (Default: state/playlist-<date>.m3u)")

    p_scan = sub.add_parser("scan", help="Musikbibliothek scannen -> state/library.json")
    p_scan.add_argument("--music-dir", help="Default: $MUSIC_DIR oder /music")
    p_scan.add_argument("--force", action="store_true", help="Cache ignorieren")
    p_scan.add_argument("--state-dir", help="Default: state/ im Repo")
    p_scan.add_argument("--config-dir", help=argparse.SUPPRESS)

    p_diag = sub.add_parser("diag", help="Formate gegen Bibliothek diagnostizieren (Seed-/Genre-Matches)")
    p_diag.add_argument("--music-dir", help="Default: $MUSIC_DIR oder /music")
    p_diag.add_argument("--fake-library", action="store_true", help="Fake-Bibliothek statt echtem Scan")
    p_diag.add_argument("--state-dir", help="Default: state/ im Repo")
    p_diag.add_argument("--config-dir", help="Default: config/ im Repo")

    sub.add_parser("selftest", help="Testsuite ausfuehren")

    args = ap.parse_args()
    fn = {"simulate": cmd_simulate, "plan": cmd_plan, "build": cmd_build,
          "scan": cmd_scan, "diag": cmd_diag, "show": cmd_show,
          "selftest": cmd_selftest}[args.cmd]
    sys.exit(fn(args))


if __name__ == "__main__":
    main()
