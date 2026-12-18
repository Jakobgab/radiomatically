#!/usr/bin/env python3
"""directorctl - Bedienungswerkzeug (SPEC 4.7).

  plan      Tagesplan fuer ein Datum erzeugen (braucht config/ + state/)
  build     Tagesplan + echte Musikbloecke + Playlist (Tier-A-Musikbau)
  scan      Musikbibliothek scannen -> state/library.json (mutagen, VM)
  simfetch  AudioMuse-Similarity je Seed holen -> state/similarity.json
  diag      Formate gegen Bibliothek + Similarity-Cache diagnostizieren
  simulate  Komplettdurchlauf mit Fake-Bibliothek: kein Infrastrukturbedarf
  show      gespeicherten Tagesplan anzeigen
  slots     Playout-Uhr + geplante Slots anzeigen (News/Breaks, Debug)
  news      Nachrichten-Zyklus rendern (Probe: kein Push/Marker/Ledger)
  truth     reale Playout-Position (ICY-Wahrheit) anzeigen
  truth-jump  Playout an die Plan-Uhr-Position vorspulen (M3U-Schnitt,
             nach Neustart-Verwerfung; laufender Song spielt aus)
  selftest  Testsuite (tests/) ausfuehren

Beispiele:
  python3 director/directorctl.py simulate
  python3 director/directorctl.py scan --music-dir /mnt/jellyfin-media/musik
  python3 director/directorctl.py simfetch
  python3 director/directorctl.py build --date 2026-12-18
  python3 director/directorctl.py build --fake-library   # ohne Musik-VM testen
  python3 director/directorctl.py show --date 2026-12-18
  python3 director/directorctl.py news            # Probe-Clip nach <state>/probes/
"""

import argparse
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import cfg, daybuild, musiclib, orchestrate, picker, schedule, similarity  # noqa: E402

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


# ---------------------------------------------------------------- AudioMuse
# audiomuse_conf + all_seeds leben in src/orchestrate.py (M0.4): directorctl
# (Handbetrieb) und der laufende Director (src/main.py night_job) teilen sie.

def _audiomuse_conf(config_dir: str) -> tuple:
    return orchestrate.audiomuse_conf(config_dir)


def _all_seeds(formats_cfg: dict) -> list:
    return orchestrate.all_seeds(formats_cfg)


# ---------------------------------------------------------------- simulate

def fake_library(n: int = 120, seed: int = 42) -> list:
    """Deterministische Fake-Bibliothek: kuratierte Seed-Titel + Fuellwerk.

    Nur fuer simulate/Tests. Die Seed-Eintraege entsprechen den Seeds aus
    config/formats.yaml (M0.3.1-Kalibrierung: exakte Tags inkl. Reissue-
    Jahreszahlen wie in der echten Bibliothek), damit der Format-Kern
    sichtbar wird.
    """
    # (artist, title, genre, year, dauer_s)
    curated = [
        ('America', 'A Horse With No Name', 'Rock', 1975, 255),
        ('America', 'Ventura Highway', 'Pop', 1995, 214),
        ('Beach House', 'Space Song', 'Dream Pop', 2015, 311),
        ('Billy Idol', 'Rebel Yell', 'Rock', 1985, 288),
        ('Billy Idol', 'White Wedding, Pt. 1', 'Rock', 2017, 251),
        ('Blue Öyster Cult', 'Burnin’ for You', 'Hard Rock', 2011, 295),
        ('Bob Seger & the Silver Bullet Band', 'Night Moves', 'Rock', 1976, 324),
        ('Boston', 'More Than a Feeling', 'Rock', 1978, 285),
        ('Boz Scaggs', 'Lido Shuffle', 'Rock', 2023, 223),
        ('Boz Scaggs', 'Lowdown', 'Rock', 2023, 317),
        ('Car Seat Headrest', 'Drunk Drivers/Killer Whales', 'Indie Rock', 2026, 370),
        ('Car Seat Headrest', 'Sober to Death', 'Indie Rock', 2018, 304),
        ('Creedence Clearwater Revival', 'Fortunate Son', 'Rock', 2008, 140),
        ('Deep Purple', 'Smoke on the Water', 'Hard Rock', 2024, 340),
        ('Def Leppard', 'Photograph', 'Hard Rock', 1983, 251),
        ('Def Leppard', 'Rock of Ages', 'Hard Rock', 1983, 248),
        ('Dire Straits', 'Brothers in Arms', 'Rock', 2019, 421),
        ('Dire Straits', 'Why Worry', 'Rock', 2019, 510),
        ('Eagles', 'Hotel California', 'Country Rock', 2009, 390),
        ('Eagles', 'Life in the Fast Lane', 'Country Rock', 2009, 286),
        ('Eagles', 'Take It Easy', 'Rock', 1990, 212),
        ('Empire of the Sun', 'Alive', 'Electronic', 2013, 204),
        ('Empire of the Sun', 'Walking on a Dream', 'New Wave', 2009, 198),
        ('Empire of the Sun', 'We Are the People', 'New Wave', 2009, 267),
        ('Fleetwood Mac', 'Dreams', 'Rock', 2011, 258),
        ('Fleetwood Mac', 'Everywhere', 'Rock', 1987, 227),
        ('Fleetwood Mac', 'Go Your Own Way', 'Rock', 2011, 223),
        ('Fleetwood Mac', 'Landslide', 'Rock', 2018, 199),
        ('Fleetwood Mac', 'The Chain', 'Rock', 2011, 269),
        ('Foo Fighters', 'Everlong', 'Alternative Rock', 1997, 250),
        ('Foo Fighters', 'My Hero', 'Alternative Rock', 1997, 260),
        ('Genesis', 'Dancing With the Moonlit Knight', 'Progressive Rock', 1973, 483),
        ('Genesis', 'Firth of Fifth', 'Progressive Rock', 1973, 576),
        ('Genesis', 'Supper’s Ready', 'Progressive Rock', 1994, 1377),
        ('Genesis', 'The Cinema Show / Aisle of Plenty', 'Progressive Rock', 1973, 759),
        ('Gerry Rafferty', 'Baker Street', 'Rock', 2007, 370),
        ('Gordon Lightfoot', 'Sundown', 'Folk', 2010, 217),
        ('King Crimson', 'Epitaph (including March for No Reason and Tomorrow and Tomorrow)', 'Progressive Rock', 2014, 526),
        ('King Crimson', 'In the Wake of Poseidon', 'Progressive Rock', 2015, 476),
        ('King Crimson', 'Starless', 'Progressive Rock', 2014, 744),
        ('King Crimson', 'The Court of the Crimson King (including The Return of the Fire Witch and The Dance of the Puppets)', 'Progressive Rock', 2014, 602),
        ('Led Zeppelin', 'Good Times Bad Times', 'Hard Rock', 2015, 166),
        ('Led Zeppelin', 'Rock and Roll', 'Hard Rock', 0, 220),
        ('Led Zeppelin', 'Stairway to Heaven', 'Hard Rock', 0, 482),
        ('Men at Work', 'Down Under', 'Rock', 1982, 222),
        ('Pearl Jam', 'Daughter', 'Grunge', 1993, 234),
        ('Pink Floyd', 'Astronomy Domine', 'Psychedelic Rock', 2011, 512),
        ('Pink Floyd', 'Echoes', 'Progressive Rock', 1994, 1401),
        ('Pink Floyd', 'Shine On You Crazy Diamond, Pts. 1–5', 'Progressive Rock', 2025, 814),
        ('Pink Floyd', 'Us and Them', 'Progressive Rock', 0, 469),
        ('Pixies', 'Where Is My Mind?', 'Alternative Rock', 2009, 234),
        ('Queen', 'Bohemian Rhapsody', 'Hard Rock', 2000, 355),
        ('Queen', 'I Want It All', 'Rock', 2011, 281),
        ('Queen', 'Somebody to Love', 'Hard Rock', 0, 297),
        ('Radiohead', 'Everything in Its Right Place', 'Electronic', 2016, 244),
        ('Radiohead', 'No Surprises', 'Alternative Rock', 2009, 228),
        ('Slowdive', 'Souvlaki Space Station', 'Shoegaze', 2010, 359),
        ('Steely Dan', 'Aja', 'Jazz Rock', 2023, 477),
        ('Steely Dan', 'Deacon Blues', 'Jazz Rock', 2023, 455),
        ('Steely Dan', 'Do It Again', 'Pop Rock', 2022, 357),
        ('Steely Dan', 'Reelin’ In the Years', 'Pop Rock', 2022, 277),
        ('Supertramp', 'Goodbye Stranger', 'Rock', 1990, 350),
        ('Tame Impala', 'Borderline', 'Rock', 2020, 237),
        ('Tame Impala', 'Elephant', 'Psychedelic Rock', 2012, 209),
        ('Tame Impala', 'Feels Like We Only Go Backwards', 'Psychedelic Rock', 2012, 193),
        ('Tame Impala', 'Let It Happen', 'Psychedelic Rock', 2015, 466),
        ('The Alan Parsons Project', 'Eye in the Sky', 'Progressive Rock', 2022, 275),
        ('The Doobie Brothers', 'China Grove', 'Rock', 1987, 196),
        ('The Doobie Brothers', 'What a Fool Believes', 'Rock', 1978, 226),
        ('The Rolling Stones', 'Brown Sugar', 'Rock', 2015, 229),
        ('The Rolling Stones', 'Can’t You Hear Me Knocking', 'Rock', 2015, 435),
        ('The Rolling Stones', 'Street Fighting Man', 'Rock', 2010, 196),
        ('The Rolling Stones', 'Sympathy for the Devil', 'Rock', 2010, 380),
        ('The Smashing Pumpkins', '1979', 'Alternative Rock', 2025, 266),
        ('Tom Petty', 'Free Fallin’', 'Rock', 1989, 256),
        ('Toto', 'Georgy Porgy', 'Pop Rock', 2020, 247),
        ('Toto', 'Rosanna', 'Pop Rock', 2001, 330),
        ('高中正義', 'AN INSATIABLE HIGH', 'City Pop', 2005, 608),
        ('高中正義', 'E. S. P.', 'City Pop', 2005, 251),
        ('高中正義', 'MALIBU', 'City Pop', 2005, 378),
        ('高中正義', 'SEXY DANCE', 'City Pop', 2005, 355),
        ('高中正義', 'SUNDROPS', 'City Pop', 2005, 309),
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
        "Car Seat Headrest": "indie lo-fi rock", "高中正義": "city pop",
        "Empire of the Sun": "electronic synth-pop",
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


def cmd_simfetch(args) -> int:
    """AudioMuse-Similarity fuer alle Seeds holen/erneuern (Cache fuellen)."""
    config_dir, state_dir = _paths(args)
    os.makedirs(state_dir, exist_ok=True)
    conf = cfg.load_configs(config_dir)
    base_url, token, top_n = _audiomuse_conf(config_dir)
    if args.top:
        top_n = args.top
    seeds = _all_seeds(conf["formats"])
    print(f"AudioMuse: {base_url} | {len(seeds)} Seeds, Top {top_n} je Seed")
    if not token:
        print("WARNUNG: AUDIOMUSE_TOKEN ist nicht gesetzt - bei aktivierter "
              "Auth schlagen alle Calls fehl (API-Token der AudioMuse-Config).")

    sim, notes, fetched = similarity.ensure(
        seeds, base_url, token, state_dir, top_n=top_n, force=args.force)

    entries = similarity.load_cache(state_dir)["entries"]
    total, have, _missing = similarity.coverage(seeds, sim)
    print(f"\n{fetched} Calls gemacht | Cache: {have}/{total} Seeds mit Daten")
    for s in seeds:
        k = similarity.seed_key(s)
        rows = sim.get(k) or []
        entry = entries.get(k) or {}
        if rows:
            print(f"  ok    {s}: {len(rows)} aehnliche Songs")
        elif entry.get("error"):
            print(f"  FEHL  {s}: {entry['error']}")
        else:
            print(f"  --    {s}: keine Daten")
    if not have:
        print("\nKeine Similarity-Daten: AudioMuse erreichbar? Analyse fertig?")
        return 1
    return 0


def cmd_build(args) -> int:
    from datetime import date

    from src.ledger import Ledger

    config_dir, state_dir = _paths(args)
    day = date.fromisoformat(args.date) if args.date else date.today()
    os.makedirs(state_dir, exist_ok=True)

    conf = cfg.load_configs(config_dir)
    formats = conf["formats"]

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

    # Similarity (SPEC 3.2 Schritt 1): je Seed Top-N Nachbarn von AudioMuse.
    # Fehler sind hier nur Warnungen: der Build laeuft mit dem weiter, was
    # im Cache ist (Seeds selbst spielen trotzdem).
    seeds = _all_seeds(formats)
    if args.no_similarity:
        sim, notes, fetched = {}, [], 0
    else:
        base_url, token, top_n = _audiomuse_conf(config_dir)
        sim, notes, fetched = similarity.ensure(
            seeds, base_url, token, state_dir, top_n=top_n)
        n_cov = sum(1 for s in seeds if similarity.seed_key(s) in sim)
        print(f"Similarity: {n_cov}/{len(seeds)} Seeds mit Daten "
              f"({fetched} frisch geholt, AudioMuse {base_url})")
        if not token:
            print("  Hinweis: AUDIOMUSE_TOKEN nicht gesetzt.")
        for line in notes:
            print("  !", line)

    ledger = Ledger(os.path.join(state_dir, "ledger.json"))
    # Kern identisch zum Director night_job (src/orchestrate.py, M0.4):
    # daybuild + Ledger + datierte M3U (state/playlists/<date>.m3u).
    plan, plays, m3u_dated, _n_dated = orchestrate.build_music_day(
        day, conf, lib, state_dir, ledger, sim=sim)

    # Manuelles Ziel (--m3u): zusaetzlich/woanders hinschreiben, z. B.
    # direkt /onair/playlist.m3u zum sofortigen Aktivieren.
    m3u = m3u_dated
    if args.m3u:
        m3u = args.m3u
        daybuild.write_m3u(plan, m3u)

    print()
    print(daybuild.day_summary(plan))
    n = len(daybuild.m3u_lines(plan))
    print(f"\nPlaylist: {n} Titel -> {m3u}"
          + (f"  (datiert: {m3u_dated})" if m3u != m3u_dated else ""))
    print("Plan:", schedule.plan_path(state_dir, day))
    print(f"Ledger: {len(plays)} Spiele eingetragen "
          f"(Plantag {day.isoformat()} ersetzt, Airtime-ts)")
    return 0


def cmd_diag(args) -> int:
    """Format-Diagnose gegen Bibliothek + Similarity-Cache.

    Zeigt pro Format: Kandidaten (Seeds + Similarity), Kern-Anteil,
    Seed-Treffer in der Bibliothek (Fehltreffer mit Liste) und ob
    Similarity-Daten vorliegen. Grundlage zum Justieren von formats.yaml.
    """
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

    sim = similarity.cached_sim(state_dir)
    all_seeds = _all_seeds(conf["formats"])
    total, have, _missing = similarity.coverage(all_seeds, sim)

    norm = picker.normalize(lib)
    keys = {s["_key"] for s in norm}
    print(f"Format-Diagnose gegen {len(lib)} Songs:")
    print(f"Similarity-Cache: {have}/{total} Seeds mit Daten"
          + ("" if sim else "  (noch keine: 'simfetch' laufen lassen)"))
    print()
    empty = 0
    for fkey, fmt in fmts.items():
        seeds = fmt.get("seeds", [])
        misses = [s for s in seeds if picker._norm(s) not in keys]
        sim_seeds = sum(1 for s in seeds if picker._norm(s) in sim)
        cands, _log = picker.candidate_set(lib, fmt, sim)
        n_core = sum(1 for c in cands if c.get("core"))
        flag = ""
        if not cands:
            flag = "  <-- STUMM! (Seeds/Similarity matchen nicht)"
            empty += 1
        print(f"{fkey} ({fmt.get('name', fkey)}): {len(cands)} Kandidaten, "
              f"{n_core} Kern | Seeds {len(seeds) - len(misses)}/{len(seeds)}, "
              f"Sim {sim_seeds}/{len(seeds)}{flag}")
        if misses:
            print("    Seeds ohne Treffer:", " | ".join(misses))
    if empty:
        print(f"\n{empty} Format(e) ohne Kandidaten: Diese Bloecke bleiben stumm.")
    print("\nHinweis: Kandidaten = Seeds + AudioMuse-Similarity (Top N je Seed).")
    print("Seeds muessen 'Artist - Titel' exakt wie getaggt sein; Similarity")
    print("braucht eine abgeschlossene AudioMuse-Analyse der Bibliothek.")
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


def cmd_news(args) -> int:
    """News-Zyklus on demand: rendern, NICHT on air (Probe).

    Feeds -> Gemma -> S2-Pro -> MP3 im State-Verzeichnis (Default
    <state>/probes/news_<timestamp>.mp3). Kein Queue-Push, kein
    Marker, kein Ledger: Der laufende Sender bleibt unberuehrt.
    """
    from datetime import datetime
    from src import news
    config_dir, state_dir = _paths(args)
    station = cfg.load_configs(config_dir)["station"]
    try:
        text, path = news.render_probe(station, out_path=args.out,
                                       now=datetime.now(), state_dir=state_dir)
    except Exception as exc:  # noqa: BLE001 - Probe darf scheitern
        print(f"News-Probe fehlgeschlagen: {exc}")
        return 1
    print(text)
    print(f"\nAudio: {path}")
    print("(Probe: kein Queue-Push, kein Marker, kein Ledger-Eintrag)")
    return 0


def cmd_slots(args) -> int:
    """Playout-Uhr + geplante Slots anzeigen (Debug fuer Slot-Logik v2).

    Zeigt je Stunde: News-Slot (boundary am Songrand / interrupt mit
    Resume-Entscheidung) und die geplanten Host-Breaks (intro nach
    News, backannounce :25, outro :57; Fenster +-1 min, +10-Min-Cap).
    Damit laesst sich on air verifizieren, wo die naechsten Clips
    landen werden - die Uhr ist deterministisch (Anker = ICY-Wahrheit).
    """
    from datetime import datetime
    from src import clock as clockmod, truth as truthmod, voice
    from src import news as newsmod
    config_dir, state_dir = _paths(args)
    conf = cfg.load_configs(config_dir)
    station = conf["station"]
    now = datetime.now(orchestrate.TZ)
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        print(f"Kein Plan fuer {day.isoformat()} - Uhr nicht "
              "verfuegbar.")
        return 1
    clock = clockmod.build_clock(state_dir, plan,
                                truthmod.load_truth(state_dir), station)
    if clock is None:
        print("Kein Wahrheits-Anker (ICY) - Uhr erst nach dem ersten "
              "Poll verfuegbar.")
        return 1
    vconf = voice.voice_conf(station)
    nconf = newsmod.news_conf(station)
    flat = orchestrate._flatten(plan)
    print(f"Playout-Uhr {day.isoformat()} (Position "
          f"{clock.anchor_pos}/{len(flat) - 1}, Stand "
          f"{now.strftime('%H:%M:%S')})")
    for h in range(now.hour, min(now.hour + args.hours, 24)):
        hour = now.replace(hour=h, minute=0, second=0, microsecond=0)
        if hour.hour in nconf["hours"]:
            ns = clockmod.news_slot(clock, hour)
            mode = ("Rand " + ns["at"].strftime("%H:%M:%S")
                    if ns["mode"] == "boundary" else "Interrupt "
                    + hour.strftime("%H:%M:00"))
            extra = ""
            if ns["mode"] == "interrupt":
                extra = (f", Rest {ns['rest_s']:.0f}s"
                          f" -> {'Resume' if ns.get('resume')
                                else 'Skip/Neustart'}")
            print(f"  {hour.strftime('%H')}:00 News: {mode}{extra}")
        else:
            print(f"  {hour.strftime('%H')}:00 News: keine (Autopilot)")
        for btype, minute in sorted(vconf["slots"].items(),
                                     key=lambda kv: kv[1]):
            if btype == "intro":
                continue
            planned = hour.replace(minute=int(minute))
            if planned < now:
                continue
            slot = clockmod.host_slot(clock, planned,
                                      int(vconf["window_s"]),
                                      int(vconf["max_late_s"]))
            if slot.get("dropped"):
                print(f"  {planned.strftime('%H:%M')} {btype}: "
                      f"entfaellt ({slot['dropped']})")
            else:
                print(f"  {planned.strftime('%H:%M')} {btype}: "
                      f"{slot['at'].strftime('%H:%M:%S')} "
                      f"(Song {slot['idx']})")
    return 0


def cmd_truth(args) -> int:
    from datetime import datetime
    from src import truth as truthmod
    _, state_dir = _paths(args)
    now = datetime.now(truthmod.TZ)
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    flat = orchestrate._flatten(plan) if plan else []
    t = truthmod.load_truth(state_dir)
    pos = t.get("position")
    if pos is None:
        print(f"Sende-Tag {day.isoformat()}: Position NICHT SYNC "
              f"({len(flat)} Songs im Plan)")
    else:
        print(f"Sende-Tag {day.isoformat()}: Position {pos}/{len(flat) - 1}")
    if t.get("title"):
        print("ICY zuletzt:", t["title"])
    if t.get("updated"):
        print("Stand:", t["updated"])
    if t.get("plan_position") is not None:
        delta = (pos - t["plan_position"]) if pos is not None else None
        lag = ("auf der Uhr" if delta == 0 else
               f"{delta} Songs voraus" if (delta or 0) > 0 else
               f"{-delta} Songs dahinter")
        print(f"Plan-Uhr: Position {t['plan_position']}"
              + (f" (Ist: {lag})" if delta is not None else ""))
    if pos is not None and flat and 0 <= pos < len(flat):
        for k, (_t0, _t1, s, _w) in enumerate(flat[pos:pos + 4]):
            mark = "laeuft" if k == 0 else f"next +{k}"
            print(f"  [{mark}] {s.get('artist', '?')} - {s.get('title', '?')}")
    return 0


def cmd_truth_jump(args) -> int:
    from datetime import datetime
    from src import truth as truthmod
    _, state_dir = _paths(args)
    onair_dir = (args.onair_dir or os.environ.get("ONAIR_DIR")
                 or os.path.join(REPO_ROOT, "onair"))
    now = datetime.now(truthmod.TZ)
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        print(f"Kein Plan fuer {day.isoformat()}")
        return 1
    flat = orchestrate._flatten(plan)
    if args.position is not None:
        target = int(args.position)
    else:
        target = truthmod.plan_clock_position(plan, now)
        cur = truthmod.load_truth(state_dir).get("position")
        if cur is not None and cur >= target:
            print(f"Kein Sprung noetig: Truth-Position {cur} liegt schon "
                  f"bei/vor der Plan-Uhr-Position {target}.")
            return 0
    skip = not args.no_skip
    try:
        p, n, s, skipped = truthmod.jump_to_position(
            now, plan, state_dir, onair_dir, target, skip=skip)
    except OSError as exc:
        # Schnitt ist durch, nur der Skip kam nicht durch: Der laufende
        # Song spielt dann eben aus (altes Verhalten), kein Absturz.
        print(f"Achtung: {exc} - der laufende Song spielt aus, "
              f"danach geht es korrekt weiter.")
        return 0
    print(f"Sprung auf Position {p} "
          f"({s.get('artist', '?')} - {s.get('title', '?')})")
    print(f"M3U neu geschnitten: {n} Zeilen ab Position {p + 1}.")
    if skipped:
        print("Laufender Song abgeschnitten (music.skip): direkt der "
              "korrekte Titel.")
    else:
        print("Der laufende Song spielt aus, danach geht es dort weiter.")
    return 0


def cmd_selftest(args) -> int:
    import subprocess
    r = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s",
         os.path.join(REPO_ROOT, "tests"), "-v"],
        cwd=REPO_ROOT,
    )
    return r.returncode


def build_parser():
    ap = argparse.ArgumentParser(prog="directorctl",
                                 description="Radiomatically Director CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--date", help="YYYY-MM-DD (Default: heute)")
        p.add_argument("--config-dir", help="Default: config/ im Repo")
        p.add_argument("--state-dir", help="Default: state/ im Repo")

    common(sub.add_parser("simulate", help="Tagesplan + Picker mit Fake-Bibliothek"))
    common(sub.add_parser("plan", help="Tagesplan erzeugen (nur Format-Clock)"))
    common(sub.add_parser("show", help="Tagesplan anzeigen"))

    p_news = sub.add_parser("news",
                            help="Nachrichten-Zyklus rendern (Probe, kein Push)")
    p_news.add_argument("--out",
                        help="MP3-Ziel (Default: <state>/probes/news_<ts>.mp3)")
    common(p_news)

    p_slots = sub.add_parser("slots",
                             help="Playout-Uhr + geplante Slots (News/Breaks)")
    p_slots.add_argument("--hours", type=int, default=3,
                          help="Zeitraum ab jetzt (Default: 3 Stunden)")
    common(p_slots)

    p_truth = sub.add_parser("truth",
                             help="Reale Playout-Position anzeigen (Wahrheit)")
    p_truth.add_argument("--date", help=argparse.SUPPRESS)
    p_truth.add_argument("--config-dir", help=argparse.SUPPRESS)
    p_truth.add_argument("--state-dir", help="Default: $STATE_DIR oder state/ im Repo")

    p_jump = sub.add_parser("truth-jump",
                           help="Playout an Plan-Position (oder --position N) vorspulen: M3U-Schnitt + Skip")
    p_jump.add_argument("--position", type=int,
                        help="Explizite Zielposition (Default: Plan-Uhr jetzt)")
    p_jump.add_argument("--no-skip", action="store_true",
                        help="Laufenden Song ausspielen lassen statt sofort zu skippen")
    p_jump.add_argument("--onair-dir", help="Default: $ONAIR_DIR oder onair/ im Repo")
    p_jump.add_argument("--date", help=argparse.SUPPRESS)
    p_jump.add_argument("--config-dir", help=argparse.SUPPRESS)
    p_jump.add_argument("--state-dir", help="Default: $STATE_DIR oder state/ im Repo")


    p_build = sub.add_parser("build", help="Musiktag bauen: Bloecke + Playlist (Tier A)")
    common(p_build)
    p_build.add_argument("--music-dir", help="Default: $MUSIC_DIR oder /music")
    p_build.add_argument("--fake-library", action="store_true",
                         help="Fake-Bibliothek statt echtem Scan (Testmodus)")
    p_build.add_argument("--no-similarity", action="store_true",
                         help="AudioMuse ueberspringen (nur Seeds als Kandidaten)")
    p_build.add_argument("--m3u", help="Playlist-Ziel (Default: state/playlists/<date>.m3u, der Director aktiviert daraus)")

    p_scan = sub.add_parser("scan", help="Musikbibliothek scannen -> state/library.json")
    p_scan.add_argument("--music-dir", help="Default: $MUSIC_DIR oder /music")
    p_scan.add_argument("--force", action="store_true", help="Cache ignorieren")
    p_scan.add_argument("--state-dir", help="Default: state/ im Repo")
    p_scan.add_argument("--config-dir", help=argparse.SUPPRESS)

    p_sim = sub.add_parser("simfetch", help="AudioMuse-Similarity je Seed holen (Cache fuellen)")
    p_sim.add_argument("--force", action="store_true", help="Cache ignorieren, alles neu holen")
    p_sim.add_argument("--top", type=int, help="Top N je Seed (Default: integrations.yaml)")
    p_sim.add_argument("--config-dir", help="Default: config/ im Repo")
    p_sim.add_argument("--state-dir", help="Default: state/ im Repo")

    p_diag = sub.add_parser("diag", help="Formate gegen Bibliothek + Similarity diagnostizieren")
    p_diag.add_argument("--music-dir", help="Default: $MUSIC_DIR oder /music")
    p_diag.add_argument("--fake-library", action="store_true", help="Fake-Bibliothek statt echtem Scan")
    p_diag.add_argument("--state-dir", help="Default: state/ im Repo")
    p_diag.add_argument("--config-dir", help="Default: config/ im Repo")

    sub.add_parser("selftest", help="Testsuite ausfuehren")

    return ap


def main():
    ap = build_parser()
    args = ap.parse_args()
    fn = {"simulate": cmd_simulate, "plan": cmd_plan, "build": cmd_build,
          "scan": cmd_scan, "simfetch": cmd_simfetch, "diag": cmd_diag,
          "show": cmd_show, "news": cmd_news, "truth": cmd_truth,
          "truth-jump": cmd_truth_jump, "slots": cmd_slots,
          "selftest": cmd_selftest}[args.cmd]
    sys.exit(fn(args))


if __name__ == "__main__":
    main()
