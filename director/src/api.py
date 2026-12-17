"""Kleine HTTP-API: Now-Playing / Schedule / Health (fuer WebUI & Apps).

M0.4.7: Route "/" serviert die Now-Playing-Seite (src/webui.py), deren
Tab-Titel live den echten Song zeigt; "/live" proxyst das ICY-Metadata
vom Icecast (gleicher Ursprung, kein CORS noetig).
"""

import json
import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from config import S
from src import webui

app = FastAPI(title="Radiomatically Director API")


def _read_state(name: str):
    path = os.path.join(S.STATE_DIR, name)
    if not os.path.exists(path):
        return {"error": f"{name} noch nicht vorhanden"}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@app.get("/", response_class=HTMLResponse)
def index():
    """Now-Playing-Seite: Browser-Tab zeigt live den aktuellen Song."""
    return webui.PAGE


@app.get("/live")
def live():
    """Echtes ICY-Metadata vom Icecast (was gerade wirklich laeuft)."""
    return webui.icecast_now_playing()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/now-playing")
def now_playing():
    return _read_state("now_playing.json")


@app.get("/truth")
def truth():
    """Reale Playout-Position (Wahrheits-Fix M0.5.2c, Debug/Transparenz)."""
    return _read_state("truth.json")


@app.get("/schedule")
def schedule():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("Europe/Vienna")).date().isoformat()
    return _read_state(os.path.join("plans", f"{today}.json"))
