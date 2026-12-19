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
    # M0.5.13: breitere Obergrenze der FENSTER-Fallback-Leiter (Stufe 2).
    # Ueberhang ist die sichere Richtung ("lieber zu viel", der
    # Fenster-Zwang schneidet am Fensterrand).
    "gummi_max_extra_s_relaxed": 300,
    # M0.5.13: Boden der gelockerten Song-Coollist (Leiter-Stufe 2 und
    # Re-Roll 2). Vollstaendigkeit schlaegt Rotation, aber ein Song,
    # der vor weniger als einer Stunde lief, kommt NICHT zurueck -
    # sonst koennte die Leiter den gerade gespielten Titel erneut
    # ansetzen (test_cooldown_blocks_recent_seed).
    "song_cooldown_floor_min": 60,
    # M0.5.13: Boden der gelockerten IN-FENSTER-Artist-Trennung. In den
    # Leiter-Stufen darf ein Artist frueher zurueckkehren als die volle
    # Trennung, aber nie innerhalb dieses Bodens: kein direktes
    # Stacking, die double_shot-Obergrenze bleibt in jeder Stufe aktiv.
    "artist_separation_floor_min": 20,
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


# ------------------------------------------------- M0.5.13: Fenster-Pick

def _screen_pool(cands: list, played: list, now_s: float,
                 cooldown_s: float, sep_s: float, log: list) -> list:
    """Ledger-Screening fuer den Fenster-Pool (Song-Coollist +
    Artist-Sperre gegen den Rest des Tages/die anderen Fenster).
    Aggregiertes Logging: Fenster-Pools sind gross, pro Kandidat
    gescratchte Zeilen waeren Log-Spam (die Block-Details stehen
    weiterhin in screen()-Ausgaben der Schwanz-Runden)."""
    song_ages, artist_ages = _played_map(played, now_s)
    ok = []
    for c in cands:
        s = c["song"]
        k = s["_key"] if "_key" in s else song_key(
            s.get("artist", ""), s.get("title", ""))
        if cooldown_s > 0 and k in song_ages and song_ages[k] < cooldown_s:
            continue
        a = _norm(s.get("artist", ""))
        if sep_s > 0 and a in artist_ages and artist_ages[a] < sep_s:
            continue
        ok.append(c)
    log.append(f"SCREEN: {len(ok)}/{len(cands)} zugelassen (Ledger)")
    return ok


def _window_pass(cands: list, fmt_cfg: dict, window_s: float, played: list,
                 start_ts: float, rng: random.Random, cfg: dict,
                 sep_min=None, cooldown_h=None, gummi_extra=None,
                 log_prefix: str = "") -> BlockPick:
    """EIN Greedy-Lauf ueber ein ganzes Programmfenster.

    Artist-Trennung INNERHALB des Fensters ist zeitbasiert auf der
    Content-Uhr (kumulierte Songlaengen + Crossfade), nicht mehr eine
    Block-Zaehlung: ein Artist darf fruehestens nach artist_separation_min
    Minuten Content wiederkehren (double_shot: zweimal im Abstandsfenster).
    Alben analog (max. 1 Albumtrack je Trennfenster, ungelockert).

    Endet der Lauf mit einer Restluecke ueber der Toleranz, laeuft am
    FENSTERENDE die Fallback-Leiter:
      Stufe 0: normaler Gummi (Suchfenster gap-tol .. gap+gummi_max_extra_s)
      Stufe 1: Artist-Trennung (in-Fenster auf artist_separation_floor_min
               Boden, Ledger komplett) gelockert
      Stufe 2: zusaetzlich Song-Coollist auf song_cooldown_floor_min
               gelockert + breiteres Suchfenster bis gap+gummi_max_extra_s_relaxed
    Album-Regel und double_shot-Obergrenze bleiben in jeder Stufe aktiv;
    gelockerte Regeln heissen NIEMALS Behelfsmusik herbei (Kandidatenset
    ist immer Seeds + Similarity des Formats).
    """
    tol = float(cfg["duration_tolerance_s"])
    xf = float(cfg["crossfade_s"])
    sep_s = (float(cfg["artist_separation_min"] if sep_min is None
                   else sep_min)) * 60.0
    cd_s = (float(cfg["song_cooldown_h"] if cooldown_h is None
                  else cooldown_h)) * 3600.0
    max_extra_default = float(cfg["gummi_max_extra_s"])
    max_extra_relaxed = float(cfg.get("gummi_max_extra_s_relaxed", 300))
    max_extra = (max_extra_default if gummi_extra is None
                 else float(gummi_extra))
    max_artist = 2 if "double_shot" in set(fmt_cfg.get("exceptions", [])) else 1
    sep_floor_s = float(cfg.get("artist_separation_floor_min", 20)) * 60.0

    out = BlockPick(target_s=window_s)
    if log_prefix:
        out.log.append(log_prefix)
    pool = _screen_pool(cands, played, start_ts, cd_s, sep_s, out.log)
    if not pool:
        out.log.append("LEER: Screening liess nichts zu -> Fenster stumm "
                       "(Formate justieren, diag laufen lassen)")
        return out

    taken = set()
    artist_uses, album_uses = {}, {}
    used_s = 0.0

    def dur_of(c):
        return max(float(c["song"]["duration_s"]), 30.0)

    def contr(c):
        # Wandzeit-Beitrag: jeder Song belegt seine Laenge minus die
        # 8 s Crossfade-Ueberlappung zur folgenden Songgrenze. Das
        # entspricht _coverage_s (daybuild) und macht das Fensterziel
        # zur echten Wandzeit-Vergleichsgroesse.
        return dur_of(c) - xf

    def in_window_ok(c, ct, artist_sep):
        s = c["song"]
        a = _norm(s.get("artist", ""))
        # Trennfenster: normal die volle Trennung (lockerbar), in den
        # Leiter-Stufen dieser feste Boden - nie 0: kein direktes
        # Stacking desselben Artists, die double_shot-Obergrenze
        # (max_artist) bleibt in jeder Stufe aktiv.
        win_s = artist_sep if artist_sep > 0 else sep_floor_s
        if win_s > 0 and sum(1 for t in artist_uses.get(a, [])
                             if ct - t < win_s) >= max_artist:
            return False
        # Album-Regel: IMMER mit der vollen Trennung (auch in Stufe 1/2)
        al = _norm(s.get("album") or "")
        if al and sep_s > 0 and any(ct - t < sep_s
                                    for t in album_uses.get(al, [])):
            return False
        return True

    def take(c, ct):
        nonlocal used_s
        s = c["song"]
        out.songs.append(s)
        artist_uses.setdefault(_norm(s.get("artist", "")), []).append(ct)
        al = _norm(s.get("album") or "")
        if al:
            album_uses.setdefault(al, []).append(ct)
        used_s += contr(c)
        out.log.append(
            f"PICK: {s['artist']} - {s['title']} "
            f"({_fmt_mmss(s['duration_s'])}, Summe {_fmt_mmss(used_s)}/"
            f"{_fmt_mmss(window_s)}, Gewicht {c['weight']:.1f}"
            f"{' Kern' if c['core'] else ''})"
        )

    # Greedy entlang der Fensterlaenge
    guard = 0
    while guard < 4000:
        guard += 1
        ct = used_s
        eligible = [c for c in pool
                    if id(c) not in taken
                    and in_window_ok(c, ct, sep_s)
                    and used_s + contr(c) <= window_s + tol]
        if not eligible:
            break
        remaining = window_s - used_s
        weights = []
        for c in eligible:
            d = contr(c)
            w = max(c["weight"], 0.1)
            if remaining < 20 * 60:
                w *= 1.0 / (1.0 + abs(d - remaining) / 60.0)
            weights.append(w)
        c = rng.choices(eligible, weights=weights, k=1)[0]
        take(c, ct)
        taken.add(id(c))

    # Gummi + Fallback-Leiter am FENSTERENDE (M0.5.13, Jakob 19.12.2026:
    # "es darf nie ein underfilled geben" - Vollstaendigkeit schlaegt
    # Separation, aber nur als letzte Instanz und immer im Log sichtbar)
    cd_floor_s = float(cfg.get("song_cooldown_floor_min", 60)) * 60.0
    gap = window_s - used_s
    if gap > tol:
        ladder = [
            (sep_s, cd_s, max_extra_default, None),
            (0.0, cd_s, max_extra_default,
             "FENSTER-FALLBACK Stufe 1: Artist-Trennung gelockert"),
            (0.0, cd_floor_s, max_extra_relaxed,
             f"FENSTER-FALLBACK Stufe 2: zusaetzlich Song-Coollist auf "
             f"{int(cd_floor_s // 60)} min Boden gelockert, Gummi bis "
             f"Luecke+{int(max_extra_relaxed)} s"),
        ]
        for a_sep, a_cd, a_extra, note in ladder:
            gap = window_s - used_s
            if gap <= tol:
                break
            if note:
                pool = _screen_pool(cands, played, start_ts, a_cd, a_sep,
                                    out.log)
                out.log.append(note)
            ct = used_s
            filler = [c for c in pool
                      if id(c) not in taken
                      and in_window_ok(c, ct, a_sep)
                      and gap - tol <= contr(c) <= gap + a_extra]
            if not filler:
                continue
            c = min(filler, key=lambda c: abs(contr(c) - gap))
            take(c, ct)
            taken.add(id(c))
            over = used_s - window_s
            out.log.append(
                f"GUMMI: Restluecke {int(gap)} s -> "
                + ("Leiter: " if note else "")
                + (f"Block endet {int(over)} s nach Zielfenster"
                   if over > tol else "(geschlossen)")
            )
            break
        gap = window_s - used_s
        out.mode = ("underfilled" if gap > tol
                    else ("fade_early" if used_s - window_s > tol else "exact"))
        if out.mode == "underfilled":
            out.log.append(
                f"GUMMI: Restluecke {int(gap)} s auch nach der Leiter ohne "
                f"passenden Filler -> unterfilled (Pool diagnostizieren)")
    else:
        out.mode = "exact"

    out.filled_s = used_s
    out.log.append(
        f"ERGEBNIS: {len(out.songs)} Songs, {_fmt_mmss(used_s)} von "
        f"{_fmt_mmss(window_s)} (Modus {out.mode})"
    )
    return out


def _window_score(pick: BlockPick, window_s: float, cfg: dict) -> float:
    """Je voller (bis leichter Ueberhang), desto besser - fuer den
    Vergleich der Re-Roll-Versuche."""
    cap = window_s + float(cfg.get("gummi_max_extra_s_relaxed", 300))
    return min(pick.filled_s, cap)


def pick_window(library: list, fmt_cfg: dict, window_s: float,
                played: list, start_ts: float, seed: str,
                cfg: dict = None, sim: dict = None) -> BlockPick:
    """Songs fuer ein GANZES Programmfenster (M0.5.13, Jakobs Modell:
    Planungseinheit ist der Programmslot, nicht die Stundenblock-Uhr).

    Deterministisch: Seed = seed-String (daybuild haengt Praefix + Datum
    + Fenster an), Re-Rolls bekommen abgeleitete Seeds (-R1/-R2).
    Reine Funktion: `played` wird nicht veraendert (der Aufrufer bucht
    die Picks mit echten kumulierten Airtimes, damit die Trennung
    taguebergreifend gegen echte Abstaende rechnet).

    Unterfuellung die Leiter: Bleibt nach Stufe 0-2 eine Luecke, gibt
    es zunaechst EINEN Re-Roll mit normalen Regeln (anderer Seed -
    derselbe Pool kann mit anderer Ziehungsreihenfolge exakt landen),
    dann einen mit gelockerten. Der beste Versuch gewinnt; underfilled
    bleibt nur, wenn selbst voll gelockert kein Kandidat IRGENDEINER
    passender Laenge existiert - dann ist der Pool das Problem
    (diag), nicht der Picker.
    """
    cfg = {**DEFAULTS, **(cfg or {})}
    tol = float(cfg["duration_tolerance_s"])

    cands, clog = candidate_set(library, fmt_cfg, sim)
    if not cands:
        out = BlockPick(target_s=window_s)
        out.log.extend(clog)
        out.log.append("LEER: keine Kandidaten (Seeds/Similarity matchen "
                       "nicht) -> Fenster bleibt stumm (Formate justieren)")
        return out

    best = _window_pass(cands, fmt_cfg, window_s, played, start_ts,
                        random.Random(seed), cfg)
    if best.mode == "underfilled":
        attempts = [
            ("-R1", {}, "FENSTER-RE-ROLL 1: normaler Re-Versuch (anderer Seed)"),
            ("-R2", {"sep_min": 0,
                     "cooldown_h": float(cfg.get("song_cooldown_floor_min", 60)) / 60.0,
                     "gummi_extra": cfg.get("gummi_max_extra_s_relaxed", 300)},
             "FENSTER-RE-ROLL 2: gelockerte Regeln (Vollstaendigkeit vor "
             "Rotation, Song-Coollist nur bis Boden)"),
        ]
        for suffix, relaxed, note in attempts:
            alt = _window_pass(cands, fmt_cfg, window_s, played, start_ts,
                               random.Random(seed + suffix), cfg,
                               log_prefix=note, **relaxed)
            if _window_score(alt, window_s, cfg) > _window_score(
                    best, window_s, cfg):
                best = alt
            else:
                # Verlorener Versuch bleibt im Log sichtbar (Audit:
                # jeder Re-Roll ist nachvollziehbar, nicht nur der Sieg)
                best.log.append(
                    f"{note}: kein besserer Versuch "
                    f"({_fmt_mmss(alt.filled_s)} gegen "
                    f"{_fmt_mmss(best.filled_s)})")
            if best.mode != "underfilled" and best.filled_s >= window_s - tol:
                break
    return best
