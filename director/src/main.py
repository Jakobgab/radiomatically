"""Radiomatically Director: Scheduler + Jobs.

Jobs (siehe docs/DESIGN.md "Chunking"):
  plan_day    taeglich 04:30  -> Programmskelett + playlist.m3u
  gen_window  alle 30 min     -> Host-Lines naechste ~3 h: LLM -> TTS -> ffmpeg
                                 -> planbare Clips, Push per Date-Job zum Sendezeitpunkt
  news        :48             -> News-Sendung zur vollen Stunde, Push um :00
"""

import logging
import os
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from config import S
from src import audio, hostlines, library, news, planner, queue, tts
from src.ledger import Ledger

log = logging.getLogger("radiomatically")
logging.basicConfig(level=S.LOG_LEVEL, format="%(asctime)s %(name)s %(levelname)s %(message)s")

TZ = ZoneInfo("Europe/Vienna")
ledger = Ledger(os.path.join(S.STATE_DIR, "ledger.json"))
scheduler = BlockingScheduler(timezone=TZ)


# ----------------------------------------------------------------- Clips
def render_clip(text: str, name: str) -> str:
    """LLM-Text -> sendefertiger MP3-Clip in /onair (Queue-faehig)."""
    wav = os.path.join(S.ONAIR_DIR, f"{name}.wav")
    mp3 = os.path.join(S.ONAIR_DIR, f"{name}.mp3")
    tts.synthesize(text, wav)
    clip = audio.voice_chain(wav, mp3)
    os.remove(wav)
    return clip


def push_now(clip: str):
    try:
        queue.push_clip(clip)
        ledger.add_line(os.path.basename(clip), kind=os.path.basename(clip).split(".")[0])
    except Exception:
        log.exception("Queue-Push fehlgeschlagen (Sender laeuft weiter)")


def schedule_push(clip: str, when: datetime):
    scheduler.add_job(push_now, DateTrigger(run_date=when - timedelta(seconds=2)),
                      args=[clip], id=f"push-{os.path.basename(clip)}")


# ----------------------------------------------------------------- Jobs
def plan_day_job():
    tomorrow = datetime.now(TZ) + timedelta(days=1)
    songs = library.scan(S.MUSIC_DIR, os.path.join(S.STATE_DIR, "library.json"))
    planner.plan_day(songs, ledger, tomorrow)
    write_state()


def gen_window_job():
    now = datetime.now(TZ)
    plan = planner.load_plan(now) or _plan_today_fallback()
    if not plan:
        return
    for slot, hour in planner.next_breaks(plan, now, S.WINDOW_MIN):
        if scheduler.get_job(f"push-break-{slot.strftime('%Y%m%d-%H%M')}"):
            continue
        context = {
            "time": slot.strftime("%H:%M"),
            "show": hour["show"],
            "daypart": hour["daypart"],
            "vibe": hour["vibe"],
            "upcoming": "; ".join(planner.songs_around(plan, slot)),
            "ledger_digest": ledger.digest(),
        }
        try:
            text = hostlines.generate_break(context)
        except hostlines.LLMError:
            log.exception("Host-Break %s ohne LLM uebersprungen", slot.strftime("%H:%M"))
            continue
        name = f"break-{slot.strftime('%Y%m%d-%H%M')}"
        try:
            clip = render_clip(text, name)
        except Exception:
            log.exception("TTS fehlgeschlagen fuer %s", name)
            continue
        ledger.add_line(text, kind="break")
        schedule_push(clip, slot)
        log.info("Host-Break geplant: %s", name)
    write_state()


def news_job():
    """:48: News-Sendung fuer die kommende volle Stunde bauen."""
    now = datetime.now(TZ)
    airtime = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    try:
        text = news.build_news_show(airtime.hour)
    except Exception:
        log.exception("News-Generierung fehlgeschlagen")
        return
    name = f"news-{airtime.strftime('%Y%m%d-%H')}"
    try:
        clip = render_clip(text, name)
    except Exception:
        log.exception("News-TTS fehlgeschlagen")
        return
    schedule_push(clip, airtime)
    log.info("News geplant fuer %s", airtime.strftime("%H:00"))
    write_state()


def _plan_today_fallback() -> dict | None:
    """Beim ersten Start existiert noch kein Plan: heute nachplanen."""
    today = datetime.now(TZ)
    plan = planner.load_plan(today)
    if plan:
        return plan
    songs = library.scan(S.MUSIC_DIR, os.path.join(S.STATE_DIR, "library.json"))
    return planner.plan_day(songs, ledger, today)


# ----------------------------------------------------------------- State/API
def write_state():
    """now_playing/schedule-Datei fuer die API (Best-Effort aus dem Plan)."""
    now = datetime.now(TZ)
    plan = planner.load_plan(now)
    if not plan:
        return
    hour = next((h for h in plan["hours"] if h["hour"] == now.hour), None)
    state = {
        "updated": now.isoformat(),
        "show": hour["show"] if hour else "",
        "daypart": hour["daypart"] if hour else "",
        "next_breaks": hour["breaks"] if hour else [],
    }
    os.makedirs(S.STATE_DIR, exist_ok=True)
    with open(os.path.join(S.STATE_DIR, "now_playing.json"), "w", encoding="utf-8") as f:
        import json
        json.dump(state, f, ensure_ascii=False)


def run_api():
    from src.api import app
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8010, log_level="warning")


def main():
    os.makedirs(S.ONAIR_DIR, exist_ok=True)
    os.makedirs(S.STATE_DIR, exist_ok=True)

    threading.Thread(target=run_api, daemon=True).start()

    scheduler.add_job(plan_day_job, CronTrigger(hour=4, minute=30, timezone=TZ), id="plan_day")
    scheduler.add_job(gen_window_job, CronTrigger(minute=f"*/{S.WINDOW_EVERY_MIN}", timezone=TZ),
                      id="gen_window")
    scheduler.add_job(news_job, CronTrigger(minute=48, timezone=TZ), id="news")

    # Beim Start: heute planen (falls noch nichts da) + erstes Fenster
    _plan_today_fallback()
    gen_window_job()

    log.info("Director startet (Engine: %s, LLM: %s)", S.TTS_ENGINE, S.LLAMA_BASE_URL)
    scheduler.start()


if __name__ == "__main__":
    main()
