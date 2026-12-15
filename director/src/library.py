"""Musikbibliothek: Scan + automatische Kategorien-Zuweisung.

Zuweisung nach Era/Genre als Basis (Ausreisser manuell in library.json
korrigieren). Spaeter kann die Kategorisierung zusaetzlich die
AudioMuse-Analyse (Stimmung/Tempo) einbeziehen (siehe DESIGN.md Roadmap).
"""

import json
import logging
import os
from dataclasses import dataclass, asdict

import mutagen

log = logging.getLogger("radiomatically.library")

AUDIO_EXT = (".mp3", ".flac", ".m4a", ".ogg", ".opus")

# Genre-Schluesselwoerter -> Kategorie-Voreinstellung (Era entscheidet mit).
GENRE_HINTS = {
    "specialty_keywords": ("indie", "psychedel", "city pop", "progressive",
                           "experimental", "alternative", "art rock"),
}


@dataclass
class Song:
    path: str
    artist: str
    title: str
    album: str = ""
    genre: str = ""
    year: int = 0       # release year, 0 wenn unbekannt
    duration_s: float = 0.0
    category: str = "gold"


def _categorize(genre: str, year: int, duration_s: float) -> str:
    g = (genre or "").lower()
    if any(k in g for k in GENRE_HINTS["specialty_keywords"]):
        return "specialty"
    if year:
        if year < 1980:
            return "gold"
        if year < 2000:
            return "recurrent"
        return "power"  # modernes Vertrautes; Feinschliff via library.json
    if duration_s > 300:
        return "specialty"
    return "gold"


def scan(music_dir: str, cache_path: str, force: bool = False) -> list[Song]:
    """Scannt MUSIC_DIR (rekursiv) und schreibt einen Cache (library.json)."""
    if os.path.exists(cache_path) and not force:
        with open(cache_path, encoding="utf-8") as f:
            return [Song(**s) for s in json.load(f)]

    songs = []
    for root, _dirs, files in os.walk(music_dir):
        for name in files:
            if not name.lower().endswith(AUDIO_EXT):
                continue
            path = os.path.join(root, name)
            try:
                meta = mutagen.File(path, easy=True)
                if meta is None:
                    continue
                artist = str(meta.get("artist", [""])[0])
                title = str(meta.get("title", [""])[0])
                album = str(meta.get("album", [""])[0])
                genre = str(meta.get("genre", [""])[0])
                year = 0
                try:
                    year = int(str(meta.get("date", ["0"])[0])[:4])
                except ValueError:
                    pass
                dur = float(getattr(meta.info, "length", 0.0) or 0.0)
                if not artist or not title:
                    log.debug("skip (keine Tags): %s", path)
                    continue
                songs.append(Song(
                    path=path, artist=artist, title=title, album=album,
                    genre=genre, year=year, duration_s=dur,
                    category=_categorize(genre, year, dur),
                ))
            except Exception as e:  # kaputte Dateien duerfen den Scan nicht killen
                log.warning("skip %s: %s", path, e)

    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump([asdict(s) for s in songs], f, ensure_ascii=False, indent=1)
    log.info("Library-Scan: %d Songs", len(songs))
    return songs
