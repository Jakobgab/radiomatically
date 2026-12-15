"""Qwen3-TTS-Engine (Kandidat): Testsieger Deutsch im Wulff-Praxistest.

0.6B-Modell, Apache 2.0. CPU RTF ~4,3x (Ryzen-Referenz) - fuer Batch-
Rendering im Director unkritisch, fuer Live-Ausloesung zu langsam.

Voraussetzungen (nicht im Standard-Director-Image): siehe jeweils
aktuelle Installations-Doku des Modells auf Hugging Face
("Qwen/Qwen3-TTS-0.6B"). Die unten stehende Anbindung folgt dem
transformators-Pipeline-Kontrakt; beim Aktivieren einmal gegen die
aktuelle Modell-Karte verifizieren, das Modell ist jung und die API
kann sich noch aendern.
"""

import logging
import os

from src.tts import _register

log = logging.getLogger("radiomatically.tts.qwen3")

DEFAULT_MODEL = os.environ.get("QWEN3_TTS_MODEL", "Qwen/Qwen3-TTS-0.6B")
DEFAULT_VOICE = os.environ.get("QWEN3_TTS_VOICE", "Eder")


@_register("qwen3")
def make_engine(voice_cfg: str):
    try:
        from transformers import pipeline
    except ImportError as e:
        raise RuntimeError(
            "transformers nicht installiert: pip install transformers accelerate"
        ) from e

    pipe = pipeline("text-to-speech", model=DEFAULT_MODEL)

    class Qwen3Engine:
        def synthesize(self, text: str, wav_out: str) -> str:
            import soundfile as sf
            out = pipe(text, forward_params={"speaker": DEFAULT_VOICE})
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            sf.write(wav_out, out["audio"], out["sampling_rate"])
            log.info("Qwen3: %s", wav_out)
            return wav_out

    return Qwen3Engine()
