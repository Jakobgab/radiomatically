"""Radiomatically Director v2 (M0.4): Scheduler-Jobs auf dem Plan-Stack v2.

Ersetzt den v1-Scheduler (planner/clock/library sind GESTRICHEN). Jobs:

  night_job    03:00  Tier A (SPEC 4.1): Musiktag fuer MORGEN bauen
                      Bibliotheks-Vollscan (Loeschungen werden Realitaet)
                      + AudioMuse-Similarity auffrischen (Cache-Fenster
                      respektiert) + daybuild + Ledger + datierte M3U
  swap_job     02:00  Playlist auf den neuen Sende-Tag umschalten
                      (daybuild-M3U laeuft 02:00 bis 02:00; fehlt der
                      Tag, wird er jetzt nachgebaut: idempotent)
  nowplaying   */5min now_playing.json fuer die API (Best-Effort)
  api          Daemon Now-Playing/Schedule-API auf :8010
  startup             Sende-Tag sicherstellen (cold start baut nach)

Tier B/C (Host-Lines rollierend, News :48) folgen in M0.5: Sie brauchen
das sequenzielle Rendering gegen vm-intelligence (SPEC 4.3, Variante A
verifizieren) und Host-Lines gegen Plan v2. Bis dahin: reiner Musikbetrieb,
Fehler = Logs, Musik laeuft weiter (Jakobs Redundanz-Verzicht).
"""

import logging
import os
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config import S
from src import cfg, musiclib, orchestrate, schedule, similarity
from src.ledger import Ledger

log = logging.getLogger("radiomatically")
TZ = ZoneInfo("Europe/Vienna")

# Im Image: /app/director/src/main.py -> Config unter /app/config
CONFIG_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "config")


def _conf() -> dict:
    """Configs je Job frisch lesen: Config-Edit = sofort wirksam (SPEC 4.7)."""
    return cfg.load_configs(CONFIG_DIR)


def _ledger() -> Ledger:
    return Ledger(os.path.join(S.STATE_DIR, "ledger.json"))


def _lib(force: bool = False) -> list:
    return musiclib.scan(S.MUSIC_DIR, musiclib.cache_path_for(S.STATE_DIR),
                         force=force)


# ---------------------------------------------------------------- Jobs

def night_job():
    """03:00 Tier A: Musiktag fuer morgen (Scan + Similarity + build)."""
    day = datetime.now(TZ).date() + timedelta(days=1)
    conf = _conf()
    lib = _lib(force=True)   # naechtlicher Vollscan: neue/geloeschte Songs
    if not lib:
        log.error("Tier A abgebrochen: Bibliotheksscan fand nichts "
                  "(MUSIC_DIR=%s)", S.MUSIC_DIR)
        return
    log.info("Tier A: Bibliothek %d Songs, baue Musiktag %s", len(lib), day)

    base_url, token, top_n = orchestrate.audiomuse_conf(CONFIG_DIR)
    seeds = orchestrate.all_seeds(conf["formats"])
    sim, notes, fetched = similarity.ensure(
        seeds, base_url, token, S.STATE_DIR, top_n=top_n)
    if fetched:
        log.info("Similarity: %d frisch geholt (AudioMuse %s)",
                  fetched, base_url)
    for note in notes:
        log.warning("Similarity: %s", note)

    plan, plays, m3u, n = orchestrate.build_music_day(
        day, conf, lib, S.STATE_DIR, _ledger(), sim=sim)
    log.info("Tier A: Musiktag %s: %d Titel, %d Spiele im Ledger -> %s",
             day, n, len(plays), m3u)
    from src import daybuild
    for line in daybuild.day_summary(plan).splitlines()[1:]:
        log.info("Tier A: %s", line)


def swap_job():
    """02:00: Playlist auf den neuen Sende-Tag schalten (ggf. nachbauen)."""
    ensure_on_air()


def ensure_on_air():
    """Sende-Tag aktiv? Startup- und Umschalt-Logik (idempotent)."""
    now = datetime.now(TZ)
    conf = _conf()
    lib = _lib()
    if not lib:
        log.error("Sende-Tag-Sicherung: Bibliothek leer, nichts zu tun")
        return
    # Cache reicht: der naechtliche Job haelt die Similarity frisch.
    sim = similarity.cached_sim(S.STATE_DIR)
    day, status = orchestrate.ensure_active_day(
        now, conf, lib, S.STATE_DIR, _ledger(), S.ONAIR_DIR, sim=sim)
    log.info("Sende-Tag %s: %s", day, status)


def now_playing_job():
    """now_playing.json aus dem Plan des laufenden Sende-Tags (API-State)."""
    now = datetime.now(TZ)
    day = orchestrate.sende_day(now)
    plan = schedule.load_plan(S.STATE_DIR, day)
    if not plan or "hours" not in plan.get("windows", [{}])[0]:
        log.warning("Now-Playing: kein gebauter Plan fuer %s", day)
        return
    state = orchestrate.now_playing_from_plan(plan, now)
    os.makedirs(S.STATE_DIR, exist_ok=True)
    with open(os.path.join(S.STATE_DIR, "now_playing.json"), "w",
              encoding="utf-8") as f:
        import json
        json.dump(state, f, ensure_ascii=False)


# ---------------------------------------------------------------- API

def run_api():
    try:
        from src.api import app
        import uvicorn
    except ImportError:
        log.warning("API deaktiviert: fastapi/uvicorn fehlen im Image")
        return
    uvicorn.run(app, host="0.0.0.0", port=8010, log_level="warning")


# ---------------------------------------------------------------- Scheduler

def main():
    logging.basicConfig(level=S.LOG_LEVEL,
                         format="%(asctime)s %(name)s %(levelname)s %(message)s")
    os.makedirs(S.ONAIR_DIR, exist_ok=True)
    os.makedirs(S.STATE_DIR, exist_ok=True)

    threading.Thread(target=run_api, daemon=True).start()

    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger
    scheduler = BlockingScheduler(timezone=TZ)

    # Tier A nachts (~03:00, SPEC 4.1); Umschaltung exakt zur Sende-Tag-
    # Grenze 02:00 (daybuild-M3U laeuft 02:00 bis 02:00).
    scheduler.add_job(night_job, CronTrigger(hour=3, minute=0, timezone=TZ),
                      id="night_tier_a")
    scheduler.add_job(swap_job, CronTrigger(hour=2, minute=0, timezone=TZ),
                      id="playlist_swap")
    scheduler.add_job(now_playing_job,
                      CronTrigger(minute="*/5", timezone=TZ),
                      id="now_playing")

    # Cold start: heutiger Sende-Tag fehlt? Nachbauen (idempotent).
    ensure_on_air()
    now_playing_job()

    log.info("Director v2 startet (STATE_DIR=%s, ONAIR_DIR=%s, "
             "MUSIC_DIR=%s, Config=%s)", S.STATE_DIR, S.ONAIR_DIR,
             S.MUSIC_DIR, CONFIG_DIR)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Director gestoppt")


if __name__ == "__main__":
    main()
