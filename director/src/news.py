"""News zur vollen Stunde: RSS-Ingest + LLM-Sendung + Clip-Render."""

import logging

import feedparser

from config import S
from src import persona
from src.hostlines import chat

log = logging.getLogger("radiomatically.news")


def fetch_items() -> list[str]:
    """Zieht die konfigurierten Feeds, dedupliziert, sortiert einfach nach Quelle."""
    items: list[str] = []
    seen: set[str] = set()
    for url in S.NEWS_FEEDS:
        feed = feedparser.parse(url)
        for e in feed.entries[:S.NEWS_NUM_ITEMS]:
            key = (e.get("title", "") + e.get("summary", ""))[:200]
            if not e.get("title") or key in seen:
                continue
            seen.add(key)
            summary = " ".join(e.get("summary", "").split())[:350]
            items.append(f"- {e['title']}. {summary}")
            if len(items) >= S.NEWS_NUM_ITEMS:
                break
    log.info("News-Ingest: %d Meldungen", len(items))
    return items


def build_news_show(hour: int) -> str:
    items = fetch_items()
    if not items:
        raise RuntimeError("Keine News-Meldungen verfuegbar")
    user = persona.news_user_prompt({
        "hour": hour,
        "items": "\n".join(items),
    })
    text = chat(persona.NEWS_SYSTEM_PROMPT, user, max_tokens=400)
    log.info("News-Sendung fuer %02d:00 fertig (%d Zeichen)", hour, len(text))
    return text
