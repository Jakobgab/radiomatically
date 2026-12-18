#!/usr/bin/env python3
"""directorctl - Bedienungswerkzeug (SPEC 4.7).

  plan      Tagesplan fuer ein Datum erzeugen (braucht config/ + state/)
  build     Tagesplan + echte Musikbloecke + Playlist (Tier-A-Musikbau)
  scan      Musikbibliothek scannen -> state/library.json (mutagen, VM)
  simfetch  AudioMuse-Similarity je Seed holen -> state/similarity.json
  diag      Formate gegen Bibliothek + Similarity-Cache diagnostizieren
  simulate  Komplettdurchlauf mit Fake-Bibliothek: kein Infrastrukturbedarf
  show      gespeicherten Tagesplan anzeigen
  slots     Playout-Uhr + ALLE Slots zeigen: News/Intro/Breaks/Songs,
            Marker-Status + Prognose (--json, --at, --no-songs)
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
  python3 director/directorctl.py slots --hours 6        # Uhr + Slots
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


def _song_info(flat_entry) -> dict:
    """Kompakte Song-Infos fuer die Slot-Anzeige."""
    s = (flat_entry[2] or {}) if flat_entry else {}
    return {"artist": str(s.get("artist") or "?"),
            "title": str(s.get("title") or "?"),
            "duration_s": s.get("duration_s")}


def _iso(dt) -> str | None:
    return dt.isoformat() if dt is not None else None


def _slots_data(args) -> dict:
    """Alles, was die Playout-Uhr ueber die naechsten Stunden weiss.

    Datenbasis fuer cmd_slots (Menschenleser) und --json (Skripte).
    Reine Lesearbeit: nichts wird geplant, gerendert oder gepusht -
    deshalb kann man damit gefahrlos auf der Produktions-VM schauen.

    Marker (bereits entschieden) haben Vorrang; alles andere wird
    aus der deterministischen Uhr PROGNOSTIZIERT und als forecast
    markiert. Die Prognose benutzt dieselben Funktionen wie der
    laufende Director (news._news_slot_for, clock.boundary_after,
    voice.next_outro_target, voice._intro_target) - es gibt keine
    zweite Rechenlogik.
    """
    from datetime import datetime, timedelta
    from src import clock as clockmod, truth as truthmod, voice
    from src import news as newsmod, schedule
    config_dir, state_dir = _paths(args)
    onair_dir = (getattr(args, "onair_dir", None)
                 or os.environ.get("ONAIR_DIR")
                 or os.path.join(REPO_ROOT, "onair"))
    conf = cfg.load_configs(config_dir)
    station, formats = conf["station"], conf["formats"]

    at = getattr(args, "at", None)
    if at:
        now = datetime.fromisoformat(at)
        if now.tzinfo is None:
            now = now.replace(tzinfo=orchestrate.TZ)
        now = orchestrate._vienna(now)
    else:
        now = orchestrate._vienna(datetime.now(orchestrate.TZ))
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(state_dir, day)
    if not plan:
        return {"error": f"Kein Plan fuer {day.isoformat()} "
                         f"(state/plans/) - Uhr nicht verfuegbar."}
    truth_state = truthmod.load_truth(state_dir)
    clock = clockmod.build_clock(state_dir, plan, truth_state, station)
    if clock is None:
        return {"error": "Playout-Uhr nicht baubar (leerer Plan)."}
    flat = orchestrate._flatten(plan)
    day_iso = plan.get("date") or day.isoformat()
    vconf = voice.voice_conf(station)
    nconf = newsmod.news_conf(station)
    news_pair = voice.news_host_ids(station)

    plan_start = flat[clock.anchor_pos][0] \
        if 0 <= clock.anchor_pos < len(flat) else None
    drift_s = ((clock.anchor_at - orchestrate._vienna(plan_start))
               .total_seconds()) if plan_start is not None else None
    playing = clock.playing_at(now)
    data = {
        "now": now.isoformat(), "day": day_iso,
        "hours_shown": int(getattr(args, "hours", 3)),
        "songs_total": len(flat),
        "crossfade_s": clock.overlap,
        "anchor": {"position": clock.anchor_pos,
                   "pos_at": _iso(clock.anchor_at),
                   "plan_start": _iso(plan_start),
                   "drift_s": round(drift_s, 1) if drift_s is not None
                   else None},
        "playing": ({"idx": playing[0], "offset_s": round(playing[1], 1),
                     **_song_info(flat[playing[0]])}
                    if playing else None),
        "windows": [{"key": w.get("key", ""), "format": w.get("format", ""),
                     "name": w.get("format_name", ""),
                     "mood": w.get("mood", ""),
                     "start_hour": w.get("start_hour"),
                     "end_hour": w.get("end_hour")}
                    for w in plan.get("windows", [])],
        "insertions": [dict(i) for i in clock.insertions],
        "imaging": {
            "onair_dir": onair_dir,
            "news_intro": {
                "name": nconf["intro_clip"],
                "duration_s": (clockmod.clip_duration_s(
                    os.path.join(onair_dir, "imaging",
                                 nconf["intro_clip"]))
                    if nconf["intro_clip"] else None)},
            "program_intro": {"name": vconf["program_intro_clip"]},
        },
        "news_hours": sorted(nconf["hours"]),
        "news_hosts": list(news_pair),
        "min_gap_s": vconf["min_gap_s"],
        "outro_gap_s": vconf["outro_gap_s"],
        "min_rest_resume_s": nconf["min_rest_resume_s"],
        "voice_units": [
            {"start": _iso(st), "end": _iso(en),
             "after_idx": int(i.get("after_idx", 0)),
             "kind": i.get("kind"), "duration_s": i.get("duration_s"),
             "key": i.get("key")}
            for st, en, i in voice.voice_units(clock)],
        "hours": [],
    }
    ins_after: dict = {}
    for i in clock.insertions:
        ins_after.setdefault(int(i.get("after_idx", 0)), []).append(i)

    # ----- Rolling-Kette (v2.1) ------------------------------------
    # Marker haben Vorrang; die Prognose simuliert dieselbe Kette, die
    # der Director plant: Basis = reale Ausspielzeit der letzten
    # Sprech-Einheit (+ min_gap_s), Ziel = erste Songgrenze, nomina-
    # le Zeilendauer NOMINAL_LINE_DUR_S. Unterdrueckte Zeilen (Outro+
    # News-Block < outro_gap_s spaeter) bleiben sichtbar.
    rolling_by_hour: dict = {}
    active_roll = voice._active_backannounce(state_dir, day_iso)
    active_t = {}
    for m in active_roll:
        try:
            active_t[datetime.fromisoformat(m["target"])] = m
        except (KeyError, ValueError):
            continue
    lu = voice.last_unit(clock, now + timedelta(
        seconds=voice.ROLLING_HORIZON_S))
    chain_base = lu[0] if lu else None
    pend = voice.pending_line_end(state_dir, day, now)
    if pend is not None and (chain_base is None or pend > chain_base):
        chain_base = pend

    def _roll_hour(target):
        # Stunden-Bucket relativ zur AKTUELLEN Stunde (wie der Loop
        # mit _planned(day, h_abs, 0)); Mitternachts-Wrapp via % 24.
        return (target.hour - now.hour) % 24

    for m in active_roll:
        try:
            mt = datetime.fromisoformat(m["target"])
        except (KeyError, ValueError):
            continue
        rd = {"type": "backannounce", "forecast": False,
              "status": m.get("status"),
              "pushed": bool(m.get("pushed")),
              "target": m.get("target"), "idx": m.get("idx"),
              "duration_s": m.get("duration_s"),
              "text": m.get("text"), "reason": m.get("reason")}
        t = mt
        if rd.get("idx") is None:
            # Marker ohne idx: naechste Songgrenze am Target ableiten
            best_j, best_d = None, None
            for j in range(len(flat)):
                d = (clock.end(j) - t).total_seconds()
                if d >= -60 and (best_d is None or abs(d) < abs(best_d)):
                    best_j, best_d = j, d
            rd["idx"] = best_j
        j = rd.get("idx")
        if j is not None and 0 <= j < len(flat):
            rd["song"] = _song_info(flat[j])
            w = voice.show_after(flat, j)
            rd["show_after"] = w.get("key", "")
            rd["host"] = voice.resolve_host(
                station, formats, w.get("format", ""), day_iso)
            rd["allowed"] = "backannounce" in voice.allowed_break_types(
                formats, flat, j, vconf, mt.hour)
        rolling_by_hour.setdefault(_roll_hour(mt), []).append(rd)

    hours_n = max(int(getattr(args, "hours", 3)), 0)
    days_after = max((now.date() - day).days, 0)
    hod_now = now.hour + 24 * days_after
    chain_end = voice._planned(day, hod_now + hours_n, 0)
    sim_now, guard = now, 0
    while guard < 60:
        guard += 1
        t_min = max(chain_base + timedelta(seconds=vconf["min_gap_s"])
                    if chain_base is not None else sim_now, sim_now)
        slot = clockmod.boundary_after(clock, t_min)
        if slot.get("dropped") or slot["at"] >= chain_end:
            break
        target, idx = slot["at"], slot["idx"]
        hit = next((mt for mt in active_t if abs((mt - target).total_seconds()) <= 120), None)
        if hit is not None:
            chain_base = hit + timedelta(
                seconds=float(active_t[hit].get("duration_s")
                              or voice.NOMINAL_LINE_DUR_S))
            continue
        outro_at = voice.next_outro_target(clock, nconf, t_min)
        suppressed = (outro_at is not None and target > outro_at
                     - timedelta(seconds=vconf["outro_gap_s"]))
        if suppressed:
            rd = {"type": "backannounce", "forecast": True,
                  "target": _iso(target), "idx": idx,
                  "suppressed": True, "block": _iso(outro_at)}
            rolling_by_hour.setdefault(_roll_hour(target), []).append(rd)
            chain_base = outro_at + timedelta(seconds=120)  # Block+Naehe
            continue
        w = voice.show_after(flat, idx)
        allowed = "backannounce" in voice.allowed_break_types(
            formats, flat, idx, vconf, target.hour)
        rd = {"type": "backannounce", "forecast": True,
              "target": _iso(target), "idx": idx,
              "host": voice.resolve_host(station, formats,
                                         w.get("format", ""),
                                         day_iso),
              "allowed": allowed,
              "song": _song_info(flat[idx]) if 0 <= idx < len(flat) else None,
              "show_after": w.get("key", ""),
              "show_format": w.get("format", "")}
        rolling_by_hour.setdefault(_roll_hour(target), []).append(rd)
        if allowed:
            chain_base = target + timedelta(
                seconds=voice.NOMINAL_LINE_DUR_S)
        else:
            # Zeile spielt nicht: Zeit vergeht - und zwar strikt UEBER
            # die Grenze hinaus. boundary_after ist INKLUSIV: ohne den
            # 1-s-Schritt findet die Suche dieselbe Grenze wieder, die
            # Prognose haengt bis zum Guard an ihr fest und druckt sie
            # 60x (Anzeige-Bug 18.12.2026). Der echte Planner ist nicht
            # betroffen (plant pro Tick genau eine Zeile, verweigerte
            # Ziele still) - reine Anzeige-Korrektur.
            sim_now = target + timedelta(seconds=1)

    hod_now = now.hour + 24 * days_after
    for k in range(max(int(getattr(args, "hours", 3)), 0)):
        h_abs = hod_now + k
        hour_dt = voice._planned(day, h_abs, 0)
        win = orchestrate._show_for(plan, hour_dt)
        hd = {"hour": hour_dt.strftime("%H:%M"), "hod_abs": h_abs,
              "past": hour_dt + timedelta(hours=1) <= now,
              "show": {"key": win.get("window", ""),
                       "format": win.get("format", ""),
                       "name": win.get("show", ""),
                       "mood": win.get("mood", "")},
              "news": {"enabled": False}, "intro": None,
              "rolling": [], "songs": []}

        # ----- News ------------------------------------------------
        if hour_dt.hour in nconf["hours"]:
            nd = {"enabled": True}
            marker = voice.read_marker(state_dir, "news", hour_dt)
            ready = marker and marker.get("status") in ("rendered",
                                                       "pushed")
            if ready:
                nd.update({
                    "status": marker.get("status"),
                    "pushed": bool(marker.get("pushed")),
                    "forecast": False,
                    "reason": marker.get("reason"),
                    "mode": marker.get("mode"),
                    "target": marker.get("target"),
                    "idx": marker.get("idx"),
                    "rest_s": marker.get("rest_s"),
                    "resume": marker.get("resume"),
                    "program_change": marker.get("program_change"),
                    "jump_to": marker.get("jump_to"),
                    "jump_songs": marker.get("jump_songs"),
                    "early_s": marker.get("early_s"),
                    "intro_dur": marker.get("intro_dur"),
                    "total_dur": marker.get("total_dur"),
                    "blocks": [{"host": b.get("host"),
                                "duration_s": b.get("duration_s"),
                                "text": b.get("text")}
                               for b in marker.get("blocks") or []]})
            elif marker:
                # geplant/rendering/failed/skipped: Entscheidung steht
                # (noch) nicht fest oder ist negativ - Status zeigen.
                nd.update({"status": marker.get("status"),
                           "pushed": bool(marker.get("pushed")),
                           "forecast": False,
                           "reason": marker.get("reason")})
            else:
                ns = newsmod._news_slot_for(state_dir, station, hour_dt,
                                            onair_dir, 0.0, 0.0)
                nd.update({"status": None, "pushed": False,
                           "forecast": True,
                           "mode": ns["mode"],
                           "target": _iso(ns["at"]), "idx": ns["idx"],
                           "rest_s": round(float(ns["rest_s"] or 0), 1),
                           "resume": ns["resume"],
                           "program_change": ns["program_change"],
                           "jump_to": ns.get("jump_to"),
                           "jump_songs": ns.get("jump_songs"),
                           "early_s": ns.get("early_s")})
            if nd.get("mode") == "interrupt":
                if nd.get("resume"):
                    nd["resume_reason"] = "Resume: Song setzt danach fort"
                elif nd.get("program_change"):
                    js = int(nd.get("jump_songs") or 0)
                    nd["resume_reason"] = (
                        f"Fenster-Zwang: neue Show startet, {js} Songs "
                        f"uebersprungen" if js else
                        "Fenster-Zwang: naechster Song = Fensterstart")
                elif nd.get("early_s"):
                    nd["resume_reason"] = (
                        f"FRUEH-Verstoss: Kette {float(nd.get('early_s') or 0):.0f} s"
                        " vor dem Fenster (nicht reparierbar)")
                elif nd.get("idx") is None and nd.get("forecast"):
                    nd["resume_reason"] = ("kein laufender Song im "
                                           "Fenster (Luecke oder vor "
                                           "dem Anker)")
                elif nd.get("forecast"):
                    nd["resume_reason"] = (
                        f"Rest {nd.get('rest_s', 0):.0f}s, Resume-Schwelle "
                        f"{nconf['min_rest_resume_s']:.0f}s: Rest wird "
                                           "verworfen")
            if nd.get("idx") is not None and 0 <= nd["idx"] < len(flat):
                nd["song"] = _song_info(flat[nd["idx"]])
            if not nd.get("blocks"):
                nd["hosts"] = list(news_pair)
            else:
                nd["hosts"] = [b.get("host") for b in nd["blocks"]]
            # ----- Outro (Teil des Blocks, v2.1) ------------------
            om = voice.read_marker(state_dir, "outro", hour_dt)
            od = {"status": None, "forecast": True,
                  "target": nd.get("target")}
            if om:
                od = {"status": om.get("status"),
                      "pushed": bool(om.get("pushed")),
                      "forecast": False,
                      "target": om.get("target") or nd.get("target"),
                      "idx": om.get("idx"),
                      "duration_s": om.get("duration_s"),
                      "text": om.get("text"),
                      "reason": om.get("reason")}
            elif nd.get("status") in ("failed", "skipped"):
                od = {"status": "skipped", "forecast": False,
                      "reason": "entfaellt mit den News"}
            if od.get("idx") is None and od.get("target") \
                    and nd.get("idx") is not None:
                od["idx"] = nd["idx"]      # Block-Rand = Song-Rand
            j = od.get("idx")
            if j is not None and 0 <= j < len(flat):
                od["song"] = _song_info(flat[j])
                w = (flat[j][3] or {})
                od["host"] = voice.resolve_host(
                    station, formats, w.get("format", ""),
                    day_iso)
                od["allowed"] = "outro" in voice.current_break_types(
                    formats, flat, j, vconf, hour_dt.hour)
            nd["outro"] = od
            hd["news"] = nd

            # ----- Intro (haengt an den News) ----------------------
            im = voice.read_marker(state_dir, "intro", hour_dt)
            if im:
                hd["intro"] = {"status": im.get("status"),
                               "pushed": bool(im.get("pushed")),
                               "forecast": False,
                               "case": im.get("case"),
                               "target": im.get("target"),
                               "idx": im.get("idx"),
                               "duration_s": im.get("duration_s"),
                               "clip_only": bool(im.get("clip_only")),
                               "program_clip": im.get("program_clip"),
                               "text": im.get("text"),
                               "reason": im.get("reason")}
            elif marker and marker.get("status") in ("rendered", "pushed",
                                                     "failed", "skipped"):
                t = voice._intro_target(marker, clock)
                if t.get("case") == "dropped":
                    hd["intro"] = {"status": None, "forecast": True,
                                   "reason": t.get("reason")}
                else:
                    hd["intro"] = {"status": None, "forecast": True,
                                   "case": t["case"],
                                   "target": _iso(t["at"]),
                                   "idx": t["idx"]}
            else:
                hd["intro"] = {"status": None, "forecast": True,
                               "reason": "wartet auf News-Render"}

        # ----- Rolling-Hostlines der Stunde -------------------------
        hd["rolling"] = sorted(
            rolling_by_hour.pop(k, []),
            key=lambda r: r.get("target") or "")

        # ----- Songs der Stunde (Playout-Uhr-Zeiten) ---------------
        t0, t1 = hour_dt, hour_dt + timedelta(hours=1)
        for idx in range(len(flat)):
            s = clock.start(idx)
            if s >= t1:
                break
            if s < t0:
                continue
            hd["songs"].append({
                "idx": idx, "start": _iso(s),
                "show": (flat[idx][3] or {}).get("key", ""),
                "insertions_after": [i.get("key")
                                     for i in ins_after.get(idx, [])],
                **_song_info(flat[idx])})
        data["hours"].append(hd)
    return data


def _mmss(sec) -> str:
    try:
        sec = int(float(sec))
    except (TypeError, ValueError):
        return "?"
    return f"{sec // 60}:{sec % 60:02d}"


def _hms(iso_str) -> str:
    from datetime import datetime
    try:
        return datetime.fromisoformat(iso_str).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return "?"


def _print_slots(data: dict, show_songs: bool = True) -> None:
    """Menschenlesbare Ausgabe der Slot-Daten (siehe _slots_data)."""
    if data.get("error"):
        print(data["error"])
        return
    from datetime import datetime
    now = datetime.fromisoformat(data["now"])
    print(f"Playout-Uhr Sende-Tag {data['day']} - "
          f"Stand {now.strftime('%H:%M:%S')}")
    print(f"  Plan: {data['songs_total']} Songs, "
          f"Crossfade {data['crossfade_s']:.0f} s")
    a = data["anchor"]
    if a.get("plan_start"):
        print(f"  Anker: Song {a['position']}, Plan-Start "
              f"{_hms(a['plan_start'])}, real {_hms(a['pos_at'])}, "
              f"Drift {a['drift_s']:+.1f} s")
    p = data.get("playing")
    if p:
        print(f"  On air: [{p['idx']}] {p['artist']} - {p['title']} "
              f"(seit {_mmss(p['offset_s'])})")
    wins = ", ".join(
        f"{w['name'] or w['key']} {w['start_hour']}-{w['end_hour']}h"
        for w in data["windows"])
    if wins:
        print(f"  Sendefenster: {wins}")
    img = data["imaging"]["news_intro"]
    if img.get("name"):
        d = img.get("duration_s")
        print(f"  News-Intro-Clip: {img['name']} "
              + (f"({d:.1f} s)" if d else "(Datei FEHLT - laeuft ohne)"))
    nh = ", ".join(str(x) for x in data["news_hosts"])
    print(f"  News-Stunden: {len(data['news_hours'])}, "
          f"News-Hosts im Wechsel: {nh}")
    print(f"  Rolling: min. {_mmss(data['min_gap_s'])} Abstand zwischen "
          f"Hostlines, Unterdrueckung ab "
          f"{_mmss(data['outro_gap_s'])} vor dem Outro+News-Block")
    units = data.get("voice_units") or []
    if units:
        print(f"  Sprech-Einheiten heute (Uhr): {len(units)}")
        for u in units:
            print(f"    {_hms(u['start'])}-{_hms(u['end'])} "
                  f"{u.get('kind')} {float(u.get('duration_s', 0)):.1f} s "
                  f"(nach Song {u.get('after_idx')}, {u.get('key')})")
    ins = data["insertions"]
    print(f"  Insertionen heute: {len(ins)}")
    for i in ins:
        print(f"    nach Song {i.get('after_idx')}: {i.get('kind')} "
              f"{float(i.get('duration_s', 0)):.1f} s "
              f"({i.get('key')})")

    for hd in data["hours"]:
        print()
        past = " (vergangen)" if hd["past"] else ""
        if hd["hour"] in ("00:00", "01:00") and now.hour >= 2:
            past += " (naechster Tag)"
        sh = hd["show"]
        head = f"{hd['hour']}{past} {sh['name'] or sh['key'] or '?'}"
        if sh["format"]:
            head += f" [{sh['format']}]"
        print(head)
        n = hd["news"]
        if not n or not n.get("enabled"):
            print("  News:   keine (Autopilot)")
        else:
            if n.get("status") in ("failed", "skipped"):
                print(f"  News:   ENTFAELLT ({n.get('reason')})")
            elif n.get("status") == "rendering":
                print("  News:   wird gerade gerendert ...")
            elif not n.get("target"):
                print(f"  News:   Status {n.get('status') or 'ohne Marker'}"
                      f" ({n.get('reason') or 'kein Ziel bekannt'})")
            elif n.get("mode") == "boundary":
                note = ""
                if n.get("program_change"):
                    note = (f", FENSTER-ZWANG: M3U auf den Fensterstart "
                            f"geschnitten ({int(n.get('jump_songs') or 0)} "
                            f"Songs verworfen)")
                print(f"  News:   Songrand {_hms(n['target'])} "
                      f"(nichts wird geschnitten){note}")
            else:
                reason = n.get("resume_reason") or ""
                print(f"  News:   Interrupt {_hms(n['target'])}, "
                      f"Rest {n.get('rest_s', 0):.0f} s -> {reason}")
            tag = "Prognose" if n.get("forecast") else n.get("status")
            o = n.get("outro") or {}
            if o:
                if o.get("status") in ("skipped", "failed"):
                    print(f"  Outro:  {o.get('status')} "
                          f"({o.get('reason')})")
                else:
                    osong = o.get("song") or {}
                    otxt = (f", {o['duration_s']:.1f} s"
                            if o.get("duration_s") else "")
                    oline = (f"  Outro:  -> {_hms(o.get('target'))}{otxt}"
                             f" direkt vor den News, Host "
                             f"{o.get('host') or '?'}")
                    if o.get("allowed") is False:
                        oline += ", SHOW-POLITIK SCHLIESST AUS"
                    print(oline)
                    if o.get("text"):
                        txt = o["text"].replace("\n", " ")
                        if len(txt) > 60:
                            txt = txt[:57] + "..."
                        print(f"          | {txt}")
            blocks = n.get("blocks") or []
            if blocks:
                hosts = ", ".join(str(h) for h in n.get("hosts") or [])
                print(f"          Bulletin: {len(blocks)} Bloecke, "
                      f"gesamt {n.get('total_dur', 0):.0f} s "
                      f"(Intro {n.get('intro_dur', 0):.0f} s), "
                      f"Hosts: {hosts}")
            print(f"          Status: {tag}")
        i = hd["intro"]
        if i is not None:
            if i.get("status") in ("skipped", "failed"):
                print(f"  Intro:  {i.get('status')} "
                      f"({i.get('reason')})")
            elif i.get("reason") and not i.get("target"):
                print(f"  Intro:  {i['reason']}")
            else:
                case = {"after_news": "nach den News",
                        "after_resume": "nach News + Song-Rest",
                        "news_failed": "News entfielen"}.get(
                            i.get("case"), i.get("case") or "?")
                extra = ""
                if i.get("clip_only"):
                    extra = f", nur Clip {i.get('program_clip')}"
                elif i.get("duration_s"):
                    extra = f", {i['duration_s']:.1f} s"
                print(f"  Intro:  {case} -> {_hms(i.get('target'))}"
                      f"{extra}")
        for sd in hd["rolling"]:
            label = f"  backannounce {_hms(sd.get('target'))}: "
            if sd.get("suppressed"):
                print(label + f"UNTERDRUECKT (Outro+News-Block "
                      f"{_hms(sd.get('block'))} < "
                      f"{data['outro_gap_s']:.0f} s spaeter)")
                continue
            if sd.get("status") in ("skipped", "failed"):
                print(label + f"{sd.get('status')} ({sd.get('reason')})")
                continue
            song = sd.get("song") or {}
            line = (label + f"nach Song [{sd.get('idx')}] "
                    f"{song.get('artist') or '?'} - "
                    f"{song.get('title') or '?'}"
                    + (f", Host {sd['host']}" if sd.get("host") else ""))
            if sd.get("allowed") is False:
                line += (", SHOW-POLITIK SCHLIESST AUS (Show: "
                         + (sd.get("show_format")
                            or sd.get("show_after") or "?") + ")")
            tag = sd.get("status") or "Prognose"
            print(line + f" [{tag}]")
            if sd.get("status") == "rendered":
                clip = (f" Clip {sd['duration_s']:.1f} s"
                        if sd.get("duration_s") else "")
                txt = (sd.get("text") or "").replace("\n", " ")
                if len(txt) > 60:
                    txt = txt[:57] + "..."
                print(f"                gerendert{clip}"
                      + (f" | {txt}" if txt else ""))
            elif sd.get("status") and sd.get("status") != "rendered":
                extra = f", {sd.get('reason')}" if sd.get("reason") else ""
                print(f"                Status {sd['status']}{extra}")
        if show_songs and hd["songs"]:
            print(f"  Songs ({len(hd['songs'])}):")
            for e in hd["songs"]:
                print(f"    {_hms(e['start'])}  {_mmss(e['duration_s']):>5}"
                      f"  [{e['idx']:>3}] {e['artist']} - {e['title']}")
                for key in e.get("insertions_after") or []:
                    print(f"        -> danach Insertion {key}")


def cmd_slots(args) -> int:
    """Playout-Uhr + ALLE geplanten Slots anzeigen (Slot-Logik v2.1).

    Je Stunde: Outro+News-Block (Rand/Interrupt, Resume-Entscheidung,
    Outro-Zeile der endenden Show), Stunden-Intro und die Rolling-
    Hostlines (echte Marker zuerst, sonst Kette-Prognose: min.
    min_gap_s nach der letzten Sprech-Einheit, erste Songluecke,
    unterdrueckte Zeilen bleiben sichtbar) - plus die Sprech-Einheiten
    der Uhr und die komplette Songliste auf Playout-Uhr-Zeiten. Marker
    haben Vorrang, der Rest ist Prognose aus derselben Uhr, mit der
    auch der Director plant.

    --json liefert das rohe Datenmodell, --at friert den Zeitpunkt
    ein (Debug/Tests), --no-songs spart die Songliste.
    """
    import json
    data = _slots_data(args)
    rc = 1 if data.get("error") else 0
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=1,
                         default=str))
        return rc
    _print_slots(data, show_songs=not getattr(args, "no_songs", False))
    return rc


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
                             help="Playout-Uhr + ALLE Slots: News/Intro/"
                                  "Breaks/Songs (Debug, Slot-Logik v2)")
    p_slots.add_argument("--hours", type=int, default=3,
                          help="Zeitraum ab jetzt (Default: 3 Stunden)")
    p_slots.add_argument("--at",
                         help="Zeitpunkt statt jetzt (ISO, z. B. "
                              "2026-12-18T21:30 oder mit Offset)")
    p_slots.add_argument("--no-songs", action="store_true",
                         help="Songliste je Stunde weglassen")
    p_slots.add_argument("--json", action="store_true",
                         help="rohes Datenmodell als JSON ausgeben")
    p_slots.add_argument("--onair-dir",
                         help="Default: $ONAIR_DIR oder onair/ im Repo")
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