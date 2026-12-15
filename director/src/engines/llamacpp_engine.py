"""llama.cpp-TTS-Engine: Sprache von einem zweiten llama-server auf der P100.

Stand 15.12.2026: Orpheus ist NICHT mehr im aktuellen llama.cpp (die TTS-
Unterstuetzung lief auf libmtmd um, Orpheus steht nicht mehr auf der Liste
der unterstuetzten Modelle). Der Nachfolgeplan: ein zweiter llama-server
auf vm-intelligence laedt ein aktuelles TTS-Modell als GGUF (z. B.
ggml-org/ZONOS3-Mini-GGUF oder ggml-org/chatterbox-turbo-GGUF), und diese
Engine spricht ihn per HTTP an: zuerst OpenAI-kompatibel
POST /v1/audio/speech, Rueckfall auf das native POST /tts (dort gibt es
z. B. speed/loudness bei ZONOS3).

Nur Standardbibliothek: kein pip-Install noetig, laeuft im Director-Image
und in scripts/probe_clips.py ganz ohne venv.

Env:
    LLAMACPP_TTS_URL      Basis-URL des TTS-Servers (Default http://10.0.0.50:8081)
    LLAMACPP_TTS_VOICE    Stimme (ZONOS3 z. B. Savannah_en-American_F_1,
                          Chatterbox Turbo: 'default'; Liste via GET /props).
                          Leer = Default-Stimme des Servers (--tts-voice).
    LLAMACPP_TTS_SPEED    optional, Sprechrate, nur nativer /tts-Endpoint
    LLAMACPP_TTS_LOUDNESS optional, LUFS, nur nativer /tts-Endpoint
"""

import json
import logging
import os
import urllib.error
import urllib.request

from src.tts import _register

log = logging.getLogger("radiomatically.tts.llamacpp")


@_register("llamacpp")
def make_engine(voice_cfg: str):
    base = os.environ.get("LLAMACPP_TTS_URL", "http://10.0.0.50:8081").rstrip("/")
    voice = os.environ.get("LLAMACPP_TTS_VOICE", "").strip()
    if not voice and voice_cfg and not voice_cfg.startswith("/"):
        voice = voice_cfg.strip()   # Piper-Pfad (/voices/...) ist kein gueltiger Fallback
    speed = os.environ.get("LLAMACPP_TTS_SPEED", "").strip()
    loudness = os.environ.get("LLAMACPP_TTS_LOUDNESS", "").strip()

    def _post(url: str, payload: dict) -> bytes:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            ctype = resp.headers.get("Content-Type", "")
            if "audio" not in ctype and "octet-stream" not in ctype:
                raise RuntimeError(f"{url}: unerwarteter Content-Type {ctype!r}")
            return resp.read()

    class LlamaCppEngine:
        def synthesize(self, text: str, wav_out: str) -> str:
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            openai = {"model": "tts", "input": text, "response_format": "wav"}
            native = {"text": text}
            if voice:
                openai["voice"] = voice
                native["voice"] = voice
            try:
                audio = _post(base + "/v1/audio/speech", openai)
            except urllib.error.HTTPError as e:
                log.warning("/v1/audio/speech: %s -> versuche nativen /tts", e)
                if speed:
                    native["speed"] = float(speed)
                if loudness:
                    native["loudness"] = float(loudness)
                audio = _post(base + "/tts", native)
            with open(wav_out, "wb") as f:
                f.write(audio)
            log.info("llama.cpp-TTS (%s): %s", voice or "Server-Default", wav_out)
            return wav_out

    return LlamaCppEngine()
