"""Musikbibliothek v2 (M0.2): Scan -> state/library.json -> Picker-Dicts.

Unterschied zu src/library.py (v1): Die Ausgabe sind schlichte Dicts im
Picker-Format (src/picker.py versteht Song-Objekte UND Dicts), zusaetzlich
werden Disc-/Track-Nummern mitgenommen (Basis fuer die Core-Disc-Logik,
SPEC 3.3, M2).

Der Scan selbst braucht mutagen und laeuft auf der VM. Cache, Stats und
Normalisierung sind ohne jede Abhaengigkeit (auch in der Sandbox) testbar.

Cache-Schema (state/library.json):
  {"version": 2, "music_dir": "...", "scanned_at": <epoch>,
   "songs": [{path, artist, title, album, genre, year, duration_s,
              disc, track}]}
"""

import json
import logging
import os

log = logging.getLogger("radiomatically.musiclib")

AUDIO_EXT = (".mp3", ".flac", ".m4a", ".ogg", ".opus")
CACHE_VERSION = 2

# Feld-Reihenfolge ist zugleich das Ausgabeformat je Song
SONG_KEYS = ("path", "artist", "title", "album", "genre", "year",
             "duration_s", "disc", "track")


# ---------------------------------------------------------------- Hilfen

def parse_year(value) -> int:
    """'1987-06-15' / '1987' / 1987 -> 1987; unbrauchbar -> 0.

    SPEC 3.3: Jahres-Tags sind in Jakobs Bibliothek bekanntermassen
    unzuverlaessig -- der Wert ist nur ein Filter-Rueckfall, die Wahrheit
    fuer on-air-Fakten kommt spaeter aus MusicBrainz.
    """
    if value is None:
        return 0
    s = str(value).strip()[:4]
    try:
        y = int(s)
    except ValueError:
        return 0
    return y if 1000 <= y <= 3000 else 0


def _clean(value) -> str:
    return " ".join((value or "").split())


def _leading_int(value) -> int:
    """'3/12' -> 3, '1' -> 1, Muell -> 0 (Disc-/Track-Nummern)."""
    s = str(value or "").split("/")[0].strip()
    try:
        return int(s)
    except ValueError:
        return 0


def finalize(raw_songs: list) -> list:
    """Bereinigt eine Rohliste: leere Tags raus, Duplikate (Pfad) raus,
    stabil sortiert. Reine Funktion, gut testbar."""
    seen, out = set(), []
    for s in raw_songs:
        s = {k: s.get(k, "" if k != "duration_s" else 0.0) for k in SONG_KEYS}
        s["artist"] = _clean(s["artist"])
        s["title"] = _clean(s["title"])
        if not s["artist"] or not s["title"]:
            continue
        if s["path"] in seen:
            continue
        seen.add(s["path"])
        try:
            s["duration_s"] = float(s["duration_s"] or 0.0)
        except (TypeError, ValueError):
            s["duration_s"] = 0.0
        out.append(s)
    out.sort(key=lambda s: (s["artist"].lower(), s["title"].lower()))
    return out


# ---------------------------------------------------------------- Cache

def cache_path_for(state_dir: str) -> str:
    return os.path.join(state_dir, "library.json")


def load_cache(cache_path: str) -> dict | None:
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != CACHE_VERSION or not isinstance(data.get("songs"), list):
            log.warning("Library-Cache hat falsche Version -> neu scannen")
            return None
        return data
    except Exception as e:
        log.warning("Library-Cache unlesbar (%s) -> neu scannen", e)
        return None


def save_cache(cache_path: str, music_dir: str, songs: list) -> None:
    import time
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    data = {"version": CACHE_VERSION, "music_dir": music_dir,
            "scanned_at": time.time(), "songs": songs}
    tmp = cache_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, cache_path)


# ---------------------------------------------------------------- Scan

def scan(music_dir: str, cache_path: str, force: bool = False) -> list:
    """Scannt MUSIC_DIR (rekursiv, mutagen) -> Picker-Dict-Liste.

    Ohne force wird ein gueltiger Cache verwendet (gleicher music_dir),
    dann laeuft kein Datei-I/O auf die Musik.
    """
    if not force:
        cached = load_cache(cache_path)
        if cached is not None and cached.get("music_dir") == music_dir:
            songs = finalize(cached["songs"])
            log.info("Library aus Cache: %d Songs", len(songs))
            return songs

    try:
        import mutagen
    except ImportError:
        raise RuntimeError(
            "Kein Cache und kein mutagen. Zwei Wege:\n"
            "(a) im Director-Container (hat mutagen): docker compose run --rm "
            "director python3 director/directorctl.py scan --state-dir /state\n"
            "(b) auf dem Host: apt install python3-mutagen"
            " (oder pip install mutagen)")

    import sys
    raw = []
    seen_files = 0
    for root, _dirs, files in os.walk(music_dir):
        for name in sorted(files):
            if not name.lower().endswith(AUDIO_EXT):
                continue
            seen_files += 1
            if seen_files % 1000 == 0:
                print(f"  ... {seen_files} Audiodateien gelesen ({root})",
                      file=sys.stderr, flush=True)
            path = os.path.join(root, name)
            try:
                meta = mutagen.File(path, easy=True)
                if meta is None:
                    continue
                get = lambda k: str(meta.get(k, [""])[0]) if meta.get(k) else ""
                dur = float(getattr(meta.info, "length", 0.0) or 0.0)
                raw.append({
                    "path": path,
                    "artist": _clean(get("artist")),
                    "title": _clean(get("title")),
                    "album": _clean(get("album")),
                    "genre": _clean(get("genre")),
                    "year": parse_year(get("date")),
                    "duration_s": dur,
                    "disc": _leading_int(get("discnumber")),
                    "track": _leading_int(get("tracknumber")),
                })
            except Exception as e:  # kaputte Datei darf den Scan nie killen
                log.warning("skip %s: %s", path, e)

    songs = finalize(raw)
    save_cache(cache_path, music_dir, songs)
    log.info("Library-Scan: %d Songs aus %s", len(songs), music_dir)
    return songs


# ---------------------------------------------------------------- Stats

def stats(songs: list) -> dict:
    """Kompakte Uebersicht fuer `directorctl scan`."""
    n = len(songs)
    if not n:
        return {"songs": 0}
    total_s = sum(s["duration_s"] for s in songs)
    genres = {}
    for s in songs:
        g = s["genre"] or "(ohne Genre)"
        genres[g] = genres.get(g, 0) + 1
    top = sorted(genres.items(), key=lambda kv: -kv[1])[:8]
    return {
        "songs": n,
        "artists": len({s["artist"] for s in songs}),
        "albums": len({s["album"] for s in songs if s["album"]}),
        "total_h": round(total_s / 3600, 2),
        "avg_s": int(total_s / n),
        "no_year": sum(1 for s in songs if not s["year"]),
        "no_genre": sum(1 for s in songs if not s["genre"]),
        "no_duration": sum(1 for s in songs if not s["duration_s"]),
        "top_genres": top,
    }
