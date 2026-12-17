"""Song-Picker (SPEC 3.2): Kandidaten -> Screening -> Duration-Matching.

Vier feste Schritte, jede Entscheidung mit Begruendung im Log (Auditierung:
jede gespielte Song-Wahl ist im Nachhinein erklaerbar).

  1. Kandidatenset: Seeds (Format-Kern, Gewicht 3) + Genre-Treffer (+1 je
     Keyword). AudioMuse-Similarity (SPEC: Top 50 je Seed) wird spaeter als
     Provider daruebergelegt; dieser Fallback bleibt vom Interface identisch.
  2. Screening: Song-Coollist, Artist-Sperre, max. 1 Artist je Block,
     kein Album doppelt im Block. Format-Ausnahmen (double_shot) heben
     Regeln bewusst auf.
  3. Sequenz-Bau: gewichtete Ziehungen entlang der Ziellaufzeit, kumuliert
     werden echte Datei-Laufen (+Crossfade-Puffer).
  4. Gummi: Restluecke durch Filler-Song (fade_early) oder unterfilled
     (Director fuellt mit Bed/Talk-over).

Energiedaten kommen spaeter von AudioMuse in song["energy"] (0..1); bis dahin
wird der Wert einfach mitgefuehrt, wenn vorhanden.
"""

import random
from dataclasses import dataclass, field


DEFAULTS = {
    "song_cooldown_h": 8,
    "artist_separation_min": 60,
    "duration_tolerance_s": 30,
    "crossfade_s": 8,
}


# ---------------------------------------------------------------- Normalisierung

def _norm(s: str) -> str:
    return " ".join((s or "").lower().split())


def song_key(artist: str, title: str) -> str:
    return f"{_norm(artist)} - {_norm(title)}"


def normalize(songs) -> list:
    """Macht Bibliothekseintraege einheitlich (Song-Objekte oder Dicts)."""
    out = []
    for s in songs:
        if isinstance(s, dict):
            d = s
        else:
            d = {"path": getattr(s, "path", ""), "artist": s.artist,
                 "title": s.title, "album": getattr(s, "album", ""),
                 "genre": getattr(s, "genre", ""),
                 "duration_s": getattr(s, "duration_s", 0.0),
                 "energy": getattr(s, "energy", None)}
        d = dict(d)
        d["_key"] = song_key(d.get("artist", ""), d.get("title", ""))
        d.setdefault("album", "")
        d.setdefault("genre", "")
        d.setdefault("duration_s", 0.0)
        d.setdefault("energy", None)
        out.append(d)
    return out


def _fmt_mmss(sec: float) -> str:
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


# ---------------------------------------------------------------- Schritt 1

def candidate_set(library: list, fmt_cfg: dict) -> tuple:
    """Kandidatenset mit Gewichten. Rueckgabe: (kandidaten, log).

    Kandidaten sind Dicts {song, weight, core}. Seeds = Format-Kern (weight 3),
    Genre-Treffer +1 je Keyword. Nichts passt -> leere Liste (Aufrufer
    entscheidet ueber Fallback-Verhalten, SPEC 3.2).
    """
    songs = normalize(library)
    seeds = {_norm(s) for s in fmt_cfg.get("seeds", [])}
    keywords = [(_norm(k), k) for k in
                (fmt_cfg.get("music", {}) or {}).get("genre_keywords", [])]
    era = (fmt_cfg.get("music", {}) or {}).get("era") or None

    candidates = {}
    log = []
    for s in songs:
        weight = 0.0
        core = False
        if s["_key"] in seeds:
            weight += 3.0
            core = True
        for klow, korig in keywords:
            if klow and klow in _norm(s.get("genre", "")):
                weight += 1.0
        if not weight:
            continue
        if era and len(era) == 2 and s.get("year"):
            if not (era[0] <= s["year"] <= era[1]):
                continue
        if s["_key"] in candidates:
            candidates[s["_key"]]["weight"] = max(candidates[s["_key"]]["weight"], weight)
            candidates[s["_key"]]["core"] = candidates[s["_key"]]["core"] or core
        else:
            candidates[s["_key"]] = {"song": s, "weight": weight, "core": core}

    if not candidates:
        if fmt_cfg.get("fallback_all"):
            # NOTFALL (daybuild Stufe 3): Format matcht nichts in der
            # Bibliothek -> ganze Bibliothek, Gewicht 1, keine Era-Filter.
            for s in songs:
                candidates[s["_key"]] = {"song": s, "weight": 1.0, "core": False}
            log.append(f"NOTFALL: Kandidatenset leer -> ganze Bibliothek "
                       f"({len(candidates)} Songs, Gewicht 1.0)")
        else:
            log.append("KANDIDATEN: leer (Seeds/Genre matchen nicht in der Bibliothek)")
    else:
        n_core = sum(1 for c in candidates.values() if c["core"])
        log.append(f"KANDIDATEN: {len(candidates)} Songs ({n_core} Seed-Treffer)")
    return list(candidates.values()), log


# ---------------------------------------------------------------- Schritt 2

def _played_map(played: list, now_s: float) -> dict:
    """{key: seconds_ago} fuer Songs und {artist: seconds_ago} fuer Artists."""
    songs, artists = {}, {}
    for p in played or []:
        age = now_s - float(p.get("ts", 0))
        k = song_key(p.get("artist", ""), p.get("title", ""))
        if k not in songs or age < songs[k]:
            songs[k] = age
        a = _norm(p.get("artist", ""))
        if a and (a not in artists or age < artists[a]):
            artists[a] = age
    return songs, artists


def screen(candidates: list, played: list, now_s: float,
           cfg: dict = None, allow_artist_repeat: bool = False) -> tuple:
    """Screening nach harten Regeln. Rueckgabe: (zugelassen, log)."""
    cfg = {**DEFAULTS, **(cfg or {})}
    song_ages, artist_ages = _played_map(played, now_s)
    cooldown_s = cfg["song_cooldown_h"] * 3600
    sep_s = cfg["artist_separation_min"] * 60

    ok, log = [], []
    for c in candidates:
        s = c["song"]
        k = s["_key"] if "_key" in s else song_key(s.get("artist", ""), s.get("title", ""))
        reasons = []
        if k in song_ages and song_ages[k] < cooldown_s:
            reasons.append(f"Song-Coollist (zuletzt vor {int(song_ages[k] // 60)} min)")
        a = _norm(s["artist"])
        if a in artist_ages and artist_ages[a] < sep_s:
            reasons.append(f"Artist-Sperre (vor {int(artist_ages[a] // 60)} min)")
        if reasons:
            log.append(f"SCREEN OUT: {s['artist']} - {s['title']} ({'; '.join(reasons)})")
        else:
            ok.append(c)
    log.append(f"SCREEN: {len(ok)}/{len(candidates)} zugelassen")
    return ok, log


# ---------------------------------------------------------------- Schritt 3+4

@dataclass
class BlockPick:
    songs: list = field(default_factory=list)
    log: list = field(default_factory=list)
    filled_s: float = 0.0
    target_s: float = 0.0
    mode: str = "underfilled"   # exact | fade_early | underfilled


def pick_block(library: list, fmt_cfg: dict, window_s: float, played: list,
               now_s: float, rng: random.Random, cfg: dict = None) -> BlockPick:
    """Baut die Songfolge fuer ein Musikblock-Zeitfenster."""
    cfg = {**DEFAULTS, **(cfg or {})}
    tol = cfg["duration_tolerance_s"]
    xf = cfg["crossfade_s"]
    exceptions = set(fmt_cfg.get("exceptions", []))
    allow_artist_repeat = "double_shot" in exceptions
    max_artist = 2 if allow_artist_repeat else 1

    out = BlockPick(target_s=window_s)

    cands, log = candidate_set(library, fmt_cfg)
    out.log.extend(log)
    if not cands:
        out.log.append("ABBRUCH: keine Kandidaten")
        return out
    cands, slog = screen(cands, played, now_s, cfg, allow_artist_repeat)
    out.log.extend(slog)
    if not cands:
        out.log.append("ABBRUCH: Screening liess nichts zu")
        return out

    used_artists: dict = {}
    used_albums: set = set()
    pool = list(cands)
    used_s = 0.0

    def take(c):
        nonlocal used_s, pool
        pool.remove(c)
        s = c["song"]
        out.songs.append(s)
        used_s += max(float(s["duration_s"]), 30.0) + xf
        a = _norm(s["artist"])
        used_artists[a] = used_artists.get(a, 0) + 1
        if s.get("album"):
            used_albums.add(_norm(s["album"]))
        out.log.append(
            f"PICK: {s['artist']} - {s['title']} "
            f"({_fmt_mmss(s['duration_s'])}, Summe {_fmt_mmss(used_s)}/{_fmt_mmss(window_s)}, "
            f"Gewicht {c['weight']:.1f}{' Kern' if c['core'] else ''})"
        )

    # Greedy entlang der Ziellaufzeit
    guard = 0
    while pool and guard < 200:
        guard += 1
        eligible = []
        for c in pool:
            s = c["song"]
            a = _norm(s["artist"])
            if used_artists.get(a, 0) >= max_artist:
                continue
            if s.get("album") and _norm(s["album"]) in used_albums:
                continue
            if used_s + max(float(s["duration_s"]), 30.0) + xf > window_s + tol:
                continue
            eligible.append(c)
        if not eligible:
            break
        remaining = window_s - used_s
        weights = []
        for c in eligible:
            d = max(float(c["song"]["duration_s"]), 30.0) + xf
            w = max(c["weight"], 0.1)
            if remaining < 20 * 60:
                # Laengen-Bias am Blockende (Duration-Matching): je naeher die
                # Kandidatenlaenge an der Restluecke liegt, desto hoeher das
                # Gewicht. Ohne den Bias bleiben Bloecke mit langen Tracks
                # systematisch unterfilled (Rest passt in keinen Track mehr).
                w *= 1.0 / (1.0 + abs(d - remaining) / 60.0)
            weights.append(w)
        take(rng.choices(eligible, weights=weights, k=1)[0])

    # Schritt 4: Gummi
    gap = window_s - used_s
    if gap > tol:
        filler = [c for c in pool
                  if used_artists.get(_norm(c["song"]["artist"]), 0) < max_artist
                  and not (c["song"].get("album") and _norm(c["song"]["album"]) in used_albums)
                  and max(float(c["song"]["duration_s"]), 30.0) + xf >= gap - tol]
        if filler:
            c = max(filler, key=lambda c: float(c["song"]["duration_s"]))
            take(c)
            out.mode = "fade_early"
            out.log.append(
                f"GUMMI: Restluecke {int(gap)} s -> Laengster Filler, "
                "letzter Song wird frueher gefadet"
            )
            gap = window_s - used_s
        else:
            out.mode = "underfilled"
            out.log.append(f"GUMMI: Restluecke {int(gap)} s ohne Filler -> unterfilled")
    else:
        out.mode = "exact"

    out.filled_s = used_s
    out.log.append(
        f"ERGEBNIS: {len(out.songs)} Songs, {_fmt_mmss(used_s)} von "
        f"{_fmt_mmss(window_s)} (Modus {out.mode})"
    )
    return out
