"""LLM-Client fuer Host-Lines (llama.cpp OpenAI-API auf vm-intelligence)."""

import logging

import requests

from config import S
from src import persona

log = logging.getLogger("radiomatically.hostlines")


class LLMError(RuntimeError):
    pass


def chat(system: str, user: str, max_tokens: int = 300) -> str:
    payload = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": S.LLAMA_TEMPERATURE,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if S.LLAMA_MODEL:
        payload["model"] = S.LLAMA_MODEL
    try:
        r = requests.post(f"{S.LLAMA_BASE_URL}/chat/completions",
                          json=payload, timeout=120)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        raise LLMError(f"llama.cpp nicht erreichbar/fehlerhaft: {e}") from e


def generate_break(context: dict) -> str:
    """Host-Ansage fuer einen Break-Slot. context siehe persona.break_user_prompt."""
    text = chat(persona.HOST_SYSTEM_PROMPT, persona.break_user_prompt(context))
    log.info("Host-Break %s: %s", context["time"], text[:80])
    return text
