"""Orchestrierung des Musikbetriebs (M0.4): die Jobs des Directors.

Gemeinsame Schicht zwischen src/main.py (Scheduler im Director-Container)
und directorctl (Handbetrieb): Integration-Config lesen, Tier-A-Musiktag
bauen, Playlist datiert ablegen, zur Sendezeit umschalten, Now-Playing-
State schreiben. Alles hier ist reine Datenverarbeitung ohne Scheduler-
Abhaengigkeit und damit ohne Infrastruktur testbar.

Sende-Tag-Konzept (daybuild: Die M3U eines Tages laeuft 02:00 bis 02:00
des Folgetags, der Nachtschwanz 23-26 gehoert zum Vortag):

  - vor 02:00 Uhr laeuft noch der Sende-Tag des Vortags
  - der naechtliche Tier-A-Job (~03:00, SPEC 4.1) baut den Folgetag
    (inkl. datierter Playlist unter state/playlists/)
  - die Umschaltung um 02:00 aktiviert die neue Playlist auf
    /onair/playlist.m3u (Liquidsoap watch-mode laedt neu)

Tier B/C (Host-Lines, News) sind bewusst NICHT hier: sie folgen in M0.5
gegen das sequenzielle Rendering (SPEC 4.3). Bis dahin sendet der
Director reine Musik.
"""

import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src import cfg, daybuild, schedule

TZ = ZoneInfo("Europe/Vienna")

# Der Sende-Tag wechselt um 02:00 (daybuild-M3U laeuft 02:00 bis 02:00)
DAY_BOUNDARY_HOUR = 2


def _vienna(now: datetime) -> datetime:
    """`now` als Europe/Vienna-Zeit. Naive Eingaben gelten als Wien-Zeit
    (NICHT als UTC: 01:30 bleibt 01:30, nicht nach astimezone 02:30)."""
    if now.tzinfo is None:
        return now.replace(tzinfo=TZ)
    return now.astimezone(TZ)


# ---------------------------------------------------------------- Integrationen

def audiomuse_conf(config_dir: str) -> tuple:
    """(base_url, token, top_n) aus integrations.yaml + ENV.

    Frueher privat in directorctl; jetzt hier, weil auch der laufende
    Director (night_job) AudioMuse anspricht.
    """
    am = {}
    p = os.path.join(config_dir, "integrations.yaml")
    if os.path.exists(p):
        am = cfg.load_yaml(p).get("audiomuse") or {}
    base_url = (os.environ.get("AUDIOMUSE_URL")
                or am.get("base_url") or "http://10.0.0.50:8000")
    token_env = am.get("token_env") or "AUDIOMUSE_TOKEN"
    token = os.environ.get(token_env, "")
    try:
        top_n = int(am.get("top_per_seed") or 50)
    except (TypeError, ValueError):
        top_n = 50
    return base_url, token, top_n


def all_seeds(formats_cfg: dict) -> list:
    """Alle Seeds aller Formate, dedupliziert, stabil sortiert."""
    seeds = set()
    for fmt in (formats_cfg.get("formats") or {}).values():
        seeds.update(fmt.get("seeds") or [])
    return sorted(seeds)


# ---------------------------------------------------------------- Sende-Tag / Playlists

def sende_day(now: datetime) -> date:
    """Der Sende-Tag, der zu `now` on air ist (vorm 02:00: gestern)."""
    now = _vienna(now)
    if now.hour < DAY_BOUNDARY_HOUR:
        return (now - timedelta(days=1)).date()
    return now.date()


def dated_playlist_path(state_dir: str, day: date) -> str:
    """Datierte Playlist je Sende-Tag (stabil, auch nach Neustarts)."""
    return os.path.join(state_dir, "playlists", f"{day.isoformat()}.m3u")


def active_playlist_path(onair_dir: str) -> str:
    """Die Playlist, die Liquidsoap watcht (SPEC 4.8)."""
    return os.path.join(onair_dir, "playlist.m3u")


def _marker_path(state_dir: str) -> str:
    return os.path.join(state_dir, "active_playlist.json")


def active_day(state_dir: str) -> str | None:
    """ISO-Datum der laut Marker aktiven Playlist (None = unbekannt)."""
    p = _marker_path(state_dir)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return (json.load(f) or {}).get("date")
    except (ValueError, OSError):
        return None


def activate_playlist(day: date, state_dir: str, onair_dir: str) -> bool:
    """Datierte M3U des Tages auf /onair/playlist.m3u schalten.

    Erst tmp-Datei schreiben, dann os.replace: Liquidsoaps watch-mode
    sieht nie eine halb geschriebene Playlist. Rueckgabe False = datierte
    Playlist fehlt (erst bauen).
    """
    src = dated_playlist_path(state_dir, day)
    if not os.path.exists(src):
        return False
    dst = active_playlist_path(onair_dir)
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".tmp"
    with open(src, encoding="utf-8") as f, \
            open(tmp, "w", encoding="utf-8") as g:
        g.write(f.read())
    os.replace(tmp, dst)
    os.makedirs(state_dir, exist_ok=True)
    with open(_marker_path(state_dir), "w", encoding="utf-8") as f:
        json.dump({"date": day.isoformat(), "activated_at":
                   datetime.now(TZ).isoformat()}, f, ensure_ascii=False)
    return True


# ---------------------------------------------------------------- Tier-A-Build

def build_music_day(day: date, conf: dict, lib: list, state_dir: str,
                    ledger, sim: dict = None) -> tuple:
    """Kompletter Tier-A-Musiktag: daybuild + Ledger + datierte M3U.

    Rueckgabe: (plan, plays, m3u_path, n_titel). Identisch zum Kern von
    directorctl build -- nur zentral und vom Scheduler nutzbar. Der
    gleiche Tag laesst sich idempotent neu bauen (Ledger replace_day_plays,
    exclude_plan gegen Selbstsperre).
    """
    formats_cfg, station_cfg = conf["formats"], conf["station"]
    played = ledger.recent_plays(exclude_plan=day.isoformat())
    if day == sende_day(datetime.now(TZ)):
        # M0.5.12 (On-Air-Fund 19.12.2026, 09:45): Same-Day-Rebuild.
        # Der Plantag des MORGENS (ts in der ZUKUNFT) sperrt via Picker-
        # _played_map jedes seiner Artists auch fuer HEUTE (age < 0 ist
        # immer < Separation UND < Song-Cooldown). Rebuild von 19.12.
        # bei vorhandenem 20.12.-Plan: Overnight und Album Marathon
        # LEER, Morning/Deep Cuts ausgehungert (der morgige Plan deckt
        # jede Genre-Pool ab). Beim Rebuild DES LAUFENDEN Tags blockieren
        # Zukunftseintraege deshalb bewusst NICHT: Zwei Plaene konkur-
        # rieren unloesbar um dieselbe Bibliothek; die moegliche Artist-
        # Wiederholung gegen morgen ist die kleinere Suende (weiche
        # Regel, nur Planung). Der naechtliche Tier A ist unberuehrt,
        # er baut nie den laufenden Tag.
        now_s = datetime.now(TZ).timestamp()
        played = [p for p in played if float(p.get("ts", 0)) <= now_s]
    plan, plays = daybuild.build_day(day, formats_cfg, station_cfg, lib,
                                     played, state_dir, sim=sim)
    for p in plays:
        p["plan_date"] = day.isoformat()
    ledger.replace_day_plays(day.isoformat(), plays)
    m3u = dated_playlist_path(state_dir, day)
    n = daybuild.write_m3u(plan, m3u)
    return plan, plays, m3u, n


def ensure_active_day(now: datetime, conf: dict, lib: list, state_dir: str,
                      ledger, onair_dir: str, sim: dict = None) -> tuple:
    """Sende-Tag ist on air? Rueckgabe: (tag, status).

    status:
      "aktiv"              Playlist des Sende-Tags laeuft bereits
      "umschaltet"         datierte Playlist war da, nur aktivieren
      "gebaut+aktiviert"   Sende-Tag fehlte komplett: gebaut + aktiviert
      "gebaut, AKTIV FEHL" gebaut, aber Aktivierung schlug fehl (Log pruefen)

    Aufrufer: Director-Start (cold start nachruessig) und die
    Umschalt-Jobs um 02:00. sim = Similarity-Map (Cache reicht hier:
    der naechtliche Job haelt den Cache frisch).
    """
    day = sende_day(now)
    if (active_day(state_dir) == day.isoformat()
            and os.path.exists(active_playlist_path(onair_dir))):
        return day, "aktiv"
    if activate_playlist(day, state_dir, onair_dir):
        return day, "umschaltet"
    plan, _plays, _m3u, _n = build_music_day(
        day, conf, lib, state_dir, ledger, sim=sim)
    ok = activate_playlist(day, state_dir, onair_dir)
    return day, ("gebaut+aktiviert" if ok else "gebaut, AKTIV FEHL")


# ---------------------------------------------------------------- Now-Playing

def _flatten(plan: dict) -> list:
    """Alle Songs eines Plans mit absoluter Airtime [(start, end, song, win)].

    M0.5.8: verkettete Zeitlinie. Die M3U (daybuild.m3u_lines) spielt
    dieselbe Songfolge kontinuierlich und ohne Pausen, deshalb klebt
    _flatten jeden Block an das Ende des Vorgaengerblocks statt an
    seine nominelle Planminute; nur der ERSTE Block startet nominal.
    On-Air-Fund 18.12.2026: ein per Gummi ueberlanger Filler (Echoes,
    23:21 fuer eine ~100-s-Restluecke) lief im Plan bis 20:18, der
    Folgeblock begann nominal um 20:05 - die Plan-Zeiten UEBERLAPPEN,
    die PlayClock (ein globaler Anker-Drift) projizierte alles hinter
    der Ueberlappung um 13:38 zu frueh, und directorctl slots zeigte
    den naechsten Song 13:38 vor dem realen Ende von Echoes. Die
    Verkettung entspricht exakt dem durchlaufenden Playout: Luecken
    gibt es in der M3U nicht, Underfill/Overflow sammeln sich im
    Anker-Drift, der bei jedem ICY-Titelwechsel neu gemessen wird.
    Reihenfolge = m3u_lines (Fenster nach start_hour sortiert, Stunden
    und Bloecke in gespeicherter Reihenfolge), damit Truth-Indizes
    und M3U-Zeilennummern zusammenpassen.
    """
    day = date.fromisoformat(plan["date"])
    out = []
    t = None
    for win in sorted(plan.get("windows", []),
                      key=lambda w: w.get("start_hour") or 0):
        for hour in win.get("hours", []):
            off = int(hour.get("day_offset", 0))
            for block in hour.get("blocks", []):
                h, m = (int(x) for x in block["start"].split(":"))
                start = datetime(day.year, day.month, day.day, h, m,
                                 tzinfo=TZ) + timedelta(days=off)
                if t is None:
                    t = start           # erster Block: nominal
                for s in block.get("songs", []):
                    dur = max(float(s.get("duration_s") or 0), 1.0)
                    out.append((t, t + timedelta(seconds=dur), s, win))
                    t = t + timedelta(seconds=dur)
    out.sort(key=lambda x: x[0])
    return out


def _show_for(plan: dict, now: datetime) -> dict:
    """Fenster-Info zur Uhrzeit `now` (auch in Luecken zwischen Bloecken).

    Stunden 0/1 gehoeren (via day_offset) zum Sende-Tag des Vortags;
    hod_abs rechnet sie auf 24/25 zurueck, damit die Fenster-Range passt.
    """
    now = _vienna(now)
    day = date.fromisoformat(plan["date"])
    days_after = (now.date() - day).days
    hod_abs = now.hour + 24 * max(days_after, 0)
    for win in plan.get("windows", []):
        if win.get("start_hour", 0) <= hod_abs < win.get("end_hour",
                                                        win["start_hour"] + 1):
            return {"window": win.get("key", ""), "format": win.get("format", ""),
                    "show": win.get("format_name", ""), "mood": win.get("mood", "")}
    return {}


def now_playing_from_plan(plan: dict, now: datetime, n_next: int = 3) -> dict:
    """Now-Playing-State (state/now_playing.json) aus einem Plan v2.

    'now' = laufender Song (Airtime-Fenster), None in Luecken (:00-:05
    ist fuer News reserviert, unterfuellte Bloecke). 'next' = die
    naechsten geplanten Songs.
    """
    now = _vienna(now)
    flat = _flatten(plan)
    cur = next((x for x in flat if x[0] <= now < x[1]), None)

    def song_info(s):
        return {k: s.get(k) for k in ("artist", "title", "album", "duration_s")}

    return {
        "updated": now.isoformat(),
        "date": plan["date"],
        "show": _show_for(plan, now),
        "now": song_info(cur[2]) if cur else None,
        "next": [song_info(x[2]) for x in flat if x[0] > now][:n_next],
    }
