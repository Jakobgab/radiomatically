"""Kleine HTTP-API: Now-Playing / Schedule / Health (fuer WebUI & Apps)."""

import json
import os

from fastapi import FastAPI

from config import S

app = FastAPI(title="Radiomatically Director API")


def _read_state(name: str):
    path = os.path.join(S.STATE_DIR, name)
    if not os.path.exists(path):
        return {"error": f"{name} noch nicht vorhanden"}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/now-playing")
def now_playing():
    return _read_state("now_playing.json")


@app.get("/schedule")
def schedule():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("Europe/Vienna")).date().isoformat()
    return _read_state(os.path.join("plans", f"{today}.json"))
