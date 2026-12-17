"""AudioMuse-Similarity (SPEC 3.2 Schritt 1): je Seed die aehnlichsten Songs.

Der Kandidatensatz eines Formats besteht aus den Seeds selbst (Format-Kern)
plus der Similarity-Union ihrer AudioMuse-Nachbarn. Es gibt bewusst KEINEN
Genre-Fallback und keinen NOTFALL aus der Gesamtbibliothek: ein Format, das
weder Seeds noch Similarity-Treffer in der Bibliothek hat, bleibt stumm
(Config justieren), statt Behelfsmusik zu senden (Jakobs Entscheidung).

Core-Endpoint (verifiziert gegen NeptuneHub/AudioMuse-AI, app_ivf.py):

  GET /api/similar_tracks?artist=..&title=..&n=..&eliminate_duplicates=true
  Authorization: Bearer <AUDIOMUSE_TOKEN>
  -> [{"item_id","title","author","album","distance"}, ...]

Identifikation laeuft komplett ueber Artist+Titel (gleiche Tags wie in der
Bibliothek, da AudioMuse seine Daten aus derselben Jellyfin-Mediathek
zieht). Keine Jellyfin-item_ids noetig.

Der Cache (state/similarity.json) ist der Kern der Robustheit: Ein Build
ohne erreichbares AudioMuse faellt auf gecachte Ergebnisse zurueck; nur
fehlende Seeds werden nachgeladen, Fehler-Eintrage werden nach
`retry_after_h` wieder versucht. Das Modul benutzt ausschliesslich die
stdlib (urllib), damit es ueberall laeuft.
"""

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("radiomatically.similarity")

CACHE_VERSION = 1
DEFAULTS = {
    "top_per_seed": 50,     # SPEC 3.2: Top 50 je Seed
    "timeout_s": 10,
    "retry_after_h": 6,     # Fehler-Eintraege erst nach X Stunden erneut versuchen
}

# Circuit-Breaker: nach X Netzwerk-Fehlern in Folge (Server weg, Routing
# schwarz) werden die restlichen Seeds uebersprungen, statt 77 x timeout_s
# zu warten. HTTP-Fehler (404 falsch getaggt usw.) zaehlen NICHT, der
# Server antwortet ja.
NET_FAIL_LIMIT = 3

ROW_KEYS = ("author", "title", "album", "distance")


class SimilarityError(Exception):
    """AudioMuse-Antwort nicht nutzbar (netzwerk-seitig oder inhaltlich)."""


# ---------------------------------------------------------------- Seed-Parsing

def parse_seed(seed: str) -> tuple:
    """"Artist - Titel" -> (artist, title). Titel duerfen ' - ' enthalten:
    beim ERSTEN Trennzeichen getrennt (Konvention in formats.yaml)."""
    if " - " in seed:
        artist, title = seed.split(" - ", 1)
        return artist.strip(), title.strip()
    return seed.strip(), ""


def seed_key(seed: str) -> str:
    """Normalisierter Schluessel, identisch zu picker.song_key(Seed)."""
    from src import picker
    artist, title = parse_seed(seed)
    return picker.song_key(artist, title)


# ---------------------------------------------------------------- HTTP

def _http_get(url: str, headers: dict, timeout_s: float) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return resp.read()


def similar_tracks(base_url: str, artist: str, title: str, n: int,
                   token: str = "", timeout_s: float = 10.0,
                   transport=None) -> list:
    """Ein AudioMuse-Call. Rueckgabe: [{author,title,album,distance}, ...].

    transport: callable(url, headers, timeout) -> bytes. Nur fuer Tests;
    produktiv bleibt es None und es geht via urllib los.
    """
    qs = urllib.parse.urlencode({
        "artist": artist, "title": title, "n": int(n),
        "eliminate_duplicates": "true",
    })
    url = f"{base_url.rstrip('/')}/api/similar_tracks?{qs}"
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    fetch = transport or _http_get
    try:
        body = fetch(url, headers, timeout_s)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        raise SimilarityError(f"HTTP {e.code}: {detail or e.reason}") from e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise SimilarityError(f"nicht erreichbar: {e}") from e
    try:
        data = json.loads(body)
    except (ValueError, TypeError) as e:
        raise SimilarityError(f"Antwort ist kein JSON: {e}") from e
    if isinstance(data, dict):
        # json_error() der AudioMuse-API: {"error": ...} o. ae.
        msg = data.get("error") or data.get("message") or str(data)[:200]
        raise SimilarityError(str(msg))
    if not isinstance(data, list):
        raise SimilarityError(f"unerwartetes Antwortformat: {type(data).__name__}")
    rows = []
    for r in data:
        if not isinstance(r, dict):
            continue
        author = (r.get("author") or "").strip()
        title_ = (r.get("title") or "").strip()
        if not author or not title_:
            continue  # Seed selbst faellt weg (eliminate_duplicates)
        try:
            distance = float(r.get("distance"))
        except (TypeError, ValueError):
            distance = None
        rows.append({"author": author, "title": title_,
                     "album": (r.get("album") or "").strip() or "",
                     "distance": distance})
    return rows


# ---------------------------------------------------------------- Cache

def cache_path_for(state_dir: str) -> str:
    return os.path.join(state_dir, "similarity.json")


def load_cache(state_dir: str) -> dict:
    """{"version": 1, "entries": {seed_key: {...}}} (leer bei Fehlern)."""
    path = cache_path_for(state_dir)
    if not os.path.exists(path):
        return {"version": CACHE_VERSION, "entries": {}}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != CACHE_VERSION or not isinstance(data.get("entries"), dict):
            log.warning("Similarity-Cache hat falsche Version -> neu aufbauen")
            return {"version": CACHE_VERSION, "entries": {}}
        return data
    except Exception as e:
        log.warning("Similarity-Cache unlesbar (%s) -> neu aufbauen", e)
        return {"version": CACHE_VERSION, "entries": {}}


def save_cache(state_dir: str, cache: dict) -> None:
    os.makedirs(state_dir, exist_ok=True)
    path = cache_path_for(state_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp, path)


def sim_map_from_cache(cache: dict) -> dict:
    """Nur nutzbare Eintraege: {seed_key: [rows, ...]} (ohne Fehler-Eintraege)."""
    out = {}
    for k, v in (cache.get("entries") or {}).items():
        rows = v.get("results")
        if isinstance(rows, list) and rows:
            out[k] = rows
    return out


# ---------------------------------------------------------------- Ensure

def _entry_usable(entry: dict, top_n: int) -> bool:
    rows = entry.get("results")
    return (isinstance(rows, list) and rows
            and int(entry.get("n") or 0) >= top_n)


def ensure(seeds, base_url: str, token: str, state_dir: str,
           top_n: int = None, timeout_s: float = None,
           retry_after_h: float = None, transport=None,
           force: bool = False) -> tuple:
    """Bringt den Cache auf Stand und liefert die Similarity-Map.

    Rueckgabe: (sim, log) mit sim = {seed_key: [rows]} und log = Liste von
    Hinweiszeilen (Fehler pro Seed). Nie werfend: Ein nicht erreichbares
    AudioMuse ist ein Logeintrag, kein Build-Abbruch.
    """
    cfg = {**DEFAULTS, **{"top_per_seed": top_n or DEFAULTS["top_per_seed"],
                         "timeout_s": timeout_s or DEFAULTS["timeout_s"],
                         "retry_after_h": retry_after_h or DEFAULTS["retry_after_h"]}}
    top_n = int(cfg["top_per_seed"])
    cache = load_cache(state_dir)
    entries = cache["entries"]
    now = time.time()
    notes = []
    fetched = 0
    skipped = []
    net_fails = 0

    for seed in seeds:
        k = seed_key(seed)
        entry = entries.get(k)
        if not force and _entry_usable(entry or {}, top_n):
            continue
        if (not force and entry and entry.get("error")
                and now - entry.get("fetched_at", 0) < cfg["retry_after_h"] * 3600):
            continue  # kuerzlich gescheitert: nicht hammlen

        if net_fails >= NET_FAIL_LIMIT:
            # AudioMuse ist offenbar weg: Rest ueberspringen, alte
            # Cache-Eintraege bleiben unangetastet stehen.
            skipped.append(seed)
            continue

        artist, title = parse_seed(seed)
        if not title:
            entries[k] = {"fetched_at": now, "n": top_n, "results": [],
                          "error": "Seed ist nicht 'Artist - Titel'"}
            notes.append(f"{seed}: Seed-Format unbrauchbar")
            continue
        try:
            rows = similar_tracks(base_url, artist, title, top_n,
                                 token=token, timeout_s=cfg["timeout_s"],
                                 transport=transport)
            entries[k] = {"fetched_at": now, "n": top_n, "results": rows}
            fetched += 1
            net_fails = 0
            if not rows:
                notes.append(f"{seed}: 0 aehnliche Songs (Tags/Analyse pruefen)")
        except SimilarityError as e:
            entries[k] = {"fetched_at": now, "n": top_n, "results": [],
                         "error": str(e)}
            notes.append(f"{seed}: {e}")
            if "nicht erreichbar" in str(e):
                net_fails += 1
            else:
                net_fails = 0

    if skipped:
        notes.append(f"AudioMuse nicht erreichbar: {len(skipped)} Seeds "
                     "dieser Runde uebersprungen (Circuit-Breaker)")

    cache["entries"] = entries
    save_cache(state_dir, cache)
    sim = sim_map_from_cache(cache)
    if notes:
        log.warning("Similarity: %d Problem(e)", len(notes))
    return sim, notes, fetched


def cached_sim(state_dir: str) -> dict:
    """Similarity-Map nur aus dem Cache (fuer diag ohne Netzwerk)."""
    return sim_map_from_cache(load_cache(state_dir))


def coverage(seeds, sim: dict) -> tuple:
    """(n_seeds, n_mit_daten, fehlende_seed_namen) - fuer diag/simfetch."""
    have, missing = 0, []
    for seed in seeds:
        if seed_key(seed) in sim:
            have += 1
        else:
            missing.append(seed)
    return len(seeds), have, missing