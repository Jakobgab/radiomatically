"""Song-Picker (SPEC 3.2): Kandidaten -> Screening -> Duration-Matching.

Vier feste Schritte, jede Entscheidung mit Begruendung im Log (Auditierung:
jede gespielte Song-Wahl ist im Nachhinein erklaerbar).

  1. Kandidatenset: Seeds (Format-Kern, Gewicht 3) + AudioMuse-Similarity
     (SPEC 3.2: Top 50 je Seed). Kein Genre-Fallback, kein NOTFALL aus
     der Gesamtbibliothek: ein Format ohne Kandidaten bleibt stumm
     (Jakobs Entscheidung: lieber Stille als Behelfsmusik).
  2. Screening: Song-Coollist, Artist-Sperre, max. 1 Artist je Block,
     kein Album doppelt im Block. Format-Ausnahmen (double_shot) heben
     Regeln bewusst auf.
  3. Sequenz-Bau: gewichtete Ziehungen entlang der Ziellaufzeit, kumuliert
     werden echte Datei-Laufen (+Crossfade-Puffer).
  4. Gummi: Restluecke durch passgenauen Filler-Song (max. gap +
     gummi_max_extra_s, M0.5.8) oder underfilled (Director fuellt mit
     Bed/Talk-over).

KEIN Era-Filter mehr (M0.3.1): Die year-Tags in Jakobs Bibliothek sind
haeufig Reissue-/Remaster-Jahre (Genesis 2025, King Crimson 2014, Pink
Floyd 2011, Eagles 2009, Queen 2000 ...). Ein Era-Fenster wuerde genau
die Original-Songs rausfiltern, die es treffen soll. Kandidaten sind
ausschliesslich Seeds + AudioMuse-Similarity; die Aehnlichkeit regelt
die Auswahl, nicht der unzuverlaessige Jahr-Tag.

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
    # M0.5.8: Gummi-Obergrenze - ein Filler darf das Zielfenster hoechstens
    # um diesen Betrag ueberragen (vorher: laengster Filler ohne Obergrenze,
    # siehe Schritt 4).
    "gummi_max_extra_s": 120,
}

SIM_WEIGHT_PER_LIST = 1.0   # je Seed-Liste, in der der Song auftaucht
SIM_WEIGHT_CAP = 3.0        # Overlap-Bonus gedeckelt
SIM_OVERLAP_CORE = 2        # in >=2 Seed-Listen -> Format-Kern (SPEC 3.2)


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
                 "genre": getattr(s, "genre", ""), "duration_s": getattr(s, "duration_s", 0.0),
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

def candidate_set(library: list, fmt_cfg: dict, sim: dict = None) -> tuple:
    """Kandidatenset mit Gewichten. Rueckgabe: (kandidaten, log).

    sim = Similarity-Map {seed_key: [{author,title,album,distance},...]}
    (src/similarity.py). None = nur Seeds (z. B. simulate ohne AudioMuse).

    Gewichtung: Seed in der Bibliothek = 3.0 (Kern). Similarity-Treffer
    = 1.0 je Seed-Liste (gedeckelt), Overlap in >= 2 Listen = Kern
    (SPEC 3.2: Overfall-Zaehlung definiert den Format-Kern).

    KEIN Era-Filter: year-Tags sind Reissue-Jahre (siehe Modul-Docstring);
    ein Jahr-Fenster wuerde die eigenen Seeds rausfiltern. Nichts passt
    -> leere Liste; der Aufrufer (daybuild) laesst den Block dann bewusst
    stumm.
    """
    songs = normalize(library)
    seeds = {_norm(s) for s in fmt_cfg.get("seeds", [])}

    # Similarity-Union: wie viele Seed-Listen enthalten den Song?
    sim_hits, sim_rows_total = {}, 0
    for seed_str in fmt_cfg.get("seeds", []):
        for row in (sim or {}).get(_norm(seed_str), []):
            sim_rows_total += 1
            k = song_key(row.get("author", ""), row.get("title", ""))
            if k and k != " - ":
                sim_hits[k] = sim_hits.get(k, 0) + 1

    candidates = {}
    log = []
    n_sim_matched = 0
    for s in songs:
        weight = 0.0
        core = False
        if s["_key"] in seeds:
            weight += 3.0
            core = True
        hits = sim_hits.get(s["_key"], 0)
        if hits:
            n_sim_matched += 1
            weight += min(hits * SIM_WEIGHT_PER_LIST, SIM_WEIGHT_CAP)
            if hits >= SIM_OVERLAP_CORE:
                core = True
        if not weight:
            continue
        if s["_key"] in candidates:
            candidates[s["_key"]]["weight"] = max(candidates[s["_key"]]["weight"], weight)
            candidates[s["_key"]]["core"] = candidates[s["_key"]]["core"] or core
        else:
            candidates[s["_key"]] = {"song": s, "weight": weight, "core": core}

    n_core = sum(1 for c in candidates.values() if c["core"])
    if sim_rows_total:
        log.append(f"SIMILARITY: {sim_rows_total} Zeilen, "
                   f"{n_sim_matched} davon in der Bibliothek")
    if not candidates:
        log.append("KANDIDATEN: leer (kein Seed und kein Similarity-Treffer "
                   "in der Bibliothek) -> Block bleibt stumm")
    else:
        log.append(f"KANDIDATEN: {len(candidates)} Songs "
                   f"({n_core} Kern, {n_sim_matched} Similarity-Treffer)")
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
    mode: str = "underfilled"   # exact | fade_early (max. +gummi_max_extra_s
                                # ueber dem Zielfenster) | underfilled


def pick_block(library: list, fmt_cfg: dict, window_s: float, played: list,
               now_s: float, rng: random.Random, cfg: dict = None,
               sim: dict = None) -> BlockPick:
    """Baut die Songfolge fuer ein Musikblock-Zeitfenster."""
    cfg = {**DEFAULTS, **(cfg or {})}
    tol = cfg["duration_tolerance_s"]
    xf = cfg["crossfade_s"]
    exceptions = set(fmt_cfg.get("exceptions", []))
    allow_artist_repeat = "double_shot" in exceptions
    max_artist = 2 if allow_artist_repeat else 1

    out = BlockPick(target_s=window_s)

    cands, log = candidate_set(library, fmt_cfg, sim)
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

    # Schritt 4: Gummi (M0.5.8: passgenau statt laengster Filler)
    gap = window_s - used_s
    if gap > tol:
        # Frueher nahm der Gummi den LAENGSTEN Kandidaten ab gap-tol und
        # loggte "wird frueher gefadet" - gefadet hat nichts: der Block
        # lief um die Ueberlaenge ueber sein Zielfenster hinaus und die
        # Plan-Zeiten ueberlappten den Folgeblock (On-Air-Fund 18.12.:
        # Echoes 23:21 fuer eine ~100-s-Luecke). Jetzt: der PASSENDE
        # Filler mit Obergrenze gap + gummi_max_extra_s; passt nichts,
        # bleibt der Block underfilled (tote Zeit tolerierbar, SPEC 3.2).
        max_extra = float(cfg["gummi_max_extra_s"])
        filler = [c for c in pool
                  if used_artists.get(_norm(c["song"]["artist"]), 0) < max_artist
                  and not (c["song"].get("album") and _norm(c["song"]["album"]) in used_albums)
                  and gap - tol <= max(float(c["song"]["duration_s"]), 30.0) + xf
                  <= gap + max_extra]
        if filler:
            c = min(filler,
                    key=lambda c: abs(max(float(c["song"]["duration_s"]), 30.0)
                                      + xf - gap))
            take(c)
            over = used_s - window_s
            out.mode = "fade_early" if over > tol else "exact"
            out.log.append(
                f"GUMMI: Restluecke {int(gap)} s -> passgenauer Filler "
                + (f"(Block endet {int(over)} s nach Zielfenster)"
                   if over > tol else "(geschlossen)"))
            gap = window_s - used_s
        else:
            out.mode = "underfilled"
            out.log.append(
                f"GUMMI: Restluecke {int(gap)} s ohne passenden Filler "
                f"(Suchfenster {int(gap - tol)}-{int(gap + max_extra)} s) "
                "-> unterfilled")
    else:
        out.mode = "exact"

    out.filled_s = used_s
    out.log.append(
        f"ERGEBNIS: {len(out.songs)} Songs, {_fmt_mmss(used_s)} von "
        f"{_fmt_mmss(window_s)} (Modus {out.mode})"
    )
    return out
