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
                          json=payload, timeout=S.LLAMA_TIMEOUT_S)
        r.raise_for_status()
        choice = r.json()["choices"][0]
        content = (choice["message"]["content"] or "").strip()
        finish = choice.get("finish_reason")
    except Exception as e:
        raise LLMError(f"llama.cpp nicht erreichbar/fehlerhaft: {e}") from e
    # M0.5.3h: finish_reason=length heisst, die Generierung wurde bei
    # max_tokens MITTEN IN DER ANTWORT abgeschnitten (On-Air-Fund
    # 18.12.: Bulletin endete bei "Meanwhile, in ..." - Gemma-Reasoning
    # hatte das 4096er-Budget aufgebraucht, der Rest des Weltblocks und
    # der Sign-off fehlten, die Validierung liess den halben Text durch).
    # Ein abgeschnittener Text ist KEIN sendbarer Text: klarer Fehler,
    # Live-Pfad = unmarkiert = Retry naechster Tick.
    if finish == "length":
        raise LLMError(
            f"LLM-Antwort bei max_tokens={max_tokens} abgeschnitten "
            "(finish_reason=length) - Budget erhoehen")
    # M0.5.3b: Gemma 4 ist ein Reasoning-Modell: laeuft das Token-Budget
    # im Nachdenken aus, bleibt content LEER (die Antwort steckt in
    # reasoning_content). Das ist KEIN gueltiger Text: Frueher kaskadierte
    # die leere Zeile stumm in TTS-400er (Probe 18.12.: "multipart /tts
    # ... HTTP Error 400"). Klarer Fehler -> Aufrufer behandelt ihn wie
    # jeden Render-Fehler (Live: unmarkiert = Retry; Probe: Meldung).
    if not content:
        raise LLMError(
            "leere LLM-Antwort (reasoning_content ausgeschöpft? "
            "max_tokens erhoehen oder Task kuerzen)")
    return content


def generate_break(btype: str, context: dict) -> str:
    """Host-Ansage fuer einen Break-Slot (intro/backannounce/outro).

    Gemma 4 ist ein Reasoning-Modell: bei zu kleinem max_tokens denkt es
    das gesamte Budget weg und content bleibt LEER (Live-Test 17.12.).
    Deshalb 2048 und nur 'content' parsen, reasoning_content ignorieren.
    """
    context = dict(context, type=btype)
    text = chat(persona.host_system_prompt(context.get("station_name", "")),
                persona.break_user_prompt(context),
                max_tokens=2048)
    log.info("Host-Break %s (%s): %s", context.get("time"), btype, text[:80])
    return text
