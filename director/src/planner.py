"""Tagesplaner: baut das Programmskelett nach Format-Clock.

Ausgabe:
  - state/plans/YYYY-MM-DD.json : strukturierter Plan (Songs + Break-Slots)
  - onair/playlist.m3u          : flache Musik-Playlist (watch-mode in Liquidsoap)
  - Eintraege im Ledger (gespielte Songs)
"""

import json
import logging
import os
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config import S
from src.clock import daypart_for_hour, BREAK_MINUTES
from src.library import Song

log = logging.getLogger("radiomatically.planner")

TZ = ZoneInfo("Europe/Vienna")


def _pick_song(songs: list[Song], categories: dict, ledger) -> Song | None:
    """Gewichtete Auswahl nach Kategorie, unter Rotationsregeln."""
    weights = []
    pool = []
    for song in songs:
        w = categories.get(song.category, 0)
        if w == 0:
            continue
        if ledger.artists_since(S.ARTIST_SEPARATION_H) & {song.artist}:
            continue
        if ledger.song_played_within(song.artist, song.title, S.SONG_COOLDOWN_H):
            continue
        pool.append(song)
        weights.append(w)
    if not pool:
        pool, weights = songs, [1] * len(songs)
    return random.choices(pool, weights=weights, k=1)[0] if pool else None


def plan_day(songs: list[Song], ledger, day: datetime) -> dict:
    """Plant 00:00-24:00 des Tages `day` (Europe/Vienna)."""
    day = day.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    hours = []
    for h in range(24):
        dp = daypart_for_hour(h)
        hour_songs = []
        # ~55 Minuten fuellen (Breaks und News brauchen Restzeit)
        target_s = 55 * 60
        filled = 0
        guard = 0
        while filled < target_s and guard < 30:
            song = _pick_song(songs, dp.categories, ledger)
            if song is None:
                break
            hour_songs.append({
                "artist": song.artist, "title": song.title,
                "path": song.path, "duration_s": song.duration_s,
            })
            ledger.add_song(song.artist, song.title)
            filled += max(song.duration_s, 60) + 10  # +Crossfade-Puffer
            guard += 1
        breaks = [f"{h:02d}:{m:02d}" for m in BREAK_MINUTES.get(dp.key, (20, 50))]
        hours.append({
            "hour": h, "daypart": dp.key, "show": dp.show, "vibe": dp.vibe,
            "breaks": breaks, "news": f"{h:02d}:00", "songs": hour_songs,
        })
        log.info("Stunde %02d (%s): %d Songs", h, dp.key, len(hour_songs))

    plan = {"date": day.date().isoformat(), "hours": hours}

    # Plan speichern
    plans_dir = os.path.join(S.STATE_DIR, "plans")
    os.makedirs(plans_dir, exist_ok=True)
    plan_path = os.path.join(plans_dir, f"{day.date().isoformat()}.json")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)

    # Flache Playlist fuer Liquidsoap (watch-mode laedt neu)
    m3u = os.path.join(S.ONAIR_DIR, "playlist.m3u")
    os.makedirs(S.ONAIR_DIR, exist_ok=True)
    with open(m3u, "w", encoding="utf-8") as f:
        for hour in hours:
            for song in hour["songs"]:
                f.write(song["path"] + "\n")
    log.info("Plan fuer %s geschrieben (%s)", day.date(), plan_path)
    return plan


def load_plan(day: datetime) -> dict | None:
    plan_path = os.path.join(S.STATE_DIR, "plans", f"{day.date().isoformat()}.json")
    if not os.path.exists(plan_path):
        return None
    with open(plan_path, encoding="utf-8") as f:
        return json.load(f)


def next_breaks(plan: dict, now: datetime, window_min: int) -> list[tuple[datetime, dict]]:
    """Break-Slots im Zeitfenster [now, now+window_min] inkl. Tageskontext."""
    out = []
    horizon = now + timedelta(minutes=window_min)
    for hour in plan["hours"]:
        for hm in hour["breaks"]:
            hh, mm = (int(x) for x in hm.split(":"))
            slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if now - timedelta(seconds=30) <= slot <= horizon:
                out.append((slot, hour))
    return out


def songs_around(plan: dict, slot: datetime, n: int = 3) -> list[str]:
    """Kommende Songs im Umfeld eines Breaks, fuer die Ansage im Prompt."""
    hh = slot.hour
    hour = next((x for x in plan["hours"] if x["hour"] == hh), None)
    if not hour:
        return []
    return [f'{s["artist"]} - {s["title"]}' for s in hour["songs"][:n]]
