"""Zentrale Konfiguration aus Environment-Variablen (siehe .env.example)."""

import os


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


class Settings:
    # Pfade
    MUSIC_DIR = _get("MUSIC_DIR", "/music")
    ONAIR_DIR = _get("ONAIR_DIR", "/onair")
    STATE_DIR = _get("STATE_DIR", "/state")

    # Liquidsoap
    LS_TELNET_HOST = _get("LIQUIDSOAP_TELNET_HOST", "liquidsoap")
    LS_TELNET_PORT = int(_get("LIQUIDSOAP_TELNET_PORT", "1234"))

    # LLM (llama.cpp auf vm-intelligence)
    LLAMA_BASE_URL = _get("LLAMA_BASE_URL", "http://10.0.0.50:8080/v1").rstrip("/")
    LLAMA_MODEL = _get("LLAMA_MODEL", "")
    LLAMA_TEMPERATURE = float(_get("LLAMA_TEMPERATURE", "0.9"))
    # Gemma-Kaltswap (~66 s Router) + Reasoning-Generierung: 120 s waren
    # zu knapp (Probe 18.12.: Read timed out bei 4096 Token). Default
    # 360 deckt seit M0.5.3h auch das News-Budget 8192 ab (8192 Token
    # ~ 29 t/s auf der P100 ~ 280 s + Kaltswap). Konfigurierbar via
    # LLAMA_TIMEOUT_S - der Director rendert eh sequentiell.
    LLAMA_TIMEOUT_S = int(_get("LLAMA_TIMEOUT_S", "360"))

    # TTS
    TTS_ENGINE = _get("TTS_ENGINE", "piper")
    PIPER_VOICE = _get("PIPER_VOICE", "/voices/de_DE-thorsten-high")

    # News: NEWS_FEEDS in .env ist DIE einzige Quelle (Jakobs Regel
    # 18.12.2026: kein Code-Default). Ohne Eintrag gibt es keine News.
    # NEWS_NUM_ITEMS = max. Schlagzeilen JE FEED (vor Cross-Feed-
    # Dedupe; Gemma waehlt daraus 3-4 Stories fuers Bulletin).
    NEWS_FEEDS = [f.strip() for f in _get(
        "NEWS_FEEDS", "").split(",") if f.strip()]
    NEWS_NUM_ITEMS = int(_get("NEWS_NUM_ITEMS", "8"))

    # Rotationsregeln
    ARTIST_SEPARATION_H = int(_get("ARTIST_SEPARATION_H", "3"))
    SONG_COOLDOWN_H = int(_get("SONG_COOLDOWN_H", "8"))

    LOG_LEVEL = _get("LOG_LEVEL", "INFO")

    # Generierungs-Fenster: alle 30 min Lines fuer die naechsten N Minuten
    WINDOW_MIN = int(_get("WINDOW_MIN", "180"))
    WINDOW_EVERY_MIN = int(_get("WINDOW_EVERY_MIN", "30"))


S = Settings()
