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

    # TTS
    TTS_ENGINE = _get("TTS_ENGINE", "piper")
    PIPER_VOICE = _get("PIPER_VOICE", "/voices/de_DE-thorsten-high")

    # News (Jakobs Quellen, 18.12.2026): ORF Oesterreich /
    # Tagesschau Europa / Tagesschau International (ausland) - das
    # Bulletin gliedert sich in die Bloecke Austria/Europe/World
    # (src/news.py block_for_url, persona NEWS_SYSTEM_PROMPT).
    NEWS_FEEDS = [f.strip() for f in _get(
        "NEWS_FEEDS",
        "https://rss.orf.at/oesterreich.xml,"
        "https://www.tagesschau.de/ausland/europa/index~rss2.xml,"
        "https://www.tagesschau.de/ausland/index~rss2.xml",
    ).split(",") if f.strip()]
    NEWS_NUM_ITEMS = int(_get("NEWS_NUM_ITEMS", "8"))

    # Rotationsregeln
    ARTIST_SEPARATION_H = int(_get("ARTIST_SEPARATION_H", "3"))
    SONG_COOLDOWN_H = int(_get("SONG_COOLDOWN_H", "8"))

    LOG_LEVEL = _get("LOG_LEVEL", "INFO")

    # Generierungs-Fenster: alle 30 min Lines fuer die naechsten N Minuten
    WINDOW_MIN = int(_get("WINDOW_MIN", "180"))
    WINDOW_EVERY_MIN = int(_get("WINDOW_EVERY_MIN", "30"))


S = Settings()
