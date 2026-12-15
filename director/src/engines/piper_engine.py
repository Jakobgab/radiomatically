"""Piper-Engine (Rueckfall): blitzschnell auf CPU, klingt "nach 2020".

Nutzt die `piper`-CLI (pip install piper-tts), weil der CLI-Kontrakt ueber
Versionen stabiler ist als die Python-API.
"""

import logging
import os
import subprocess

from src.tts import _register

log = logging.getLogger("radiomatically.tts.piper")


@_register("piper")
def make_engine(voice: str):
    voice_onnx = voice if voice.endswith(".onnx") else voice + ".onnx"
    if not os.path.exists(voice_onnx):
        raise RuntimeError(f"Piper-Stimme nicht gefunden: {voice_onnx}")

    class PiperEngine:
        def synthesize(self, text: str, wav_out: str) -> str:
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            subprocess.run(
                ["piper", "--model", voice_onnx, "--output_file", wav_out],
                input=text.encode(), check=True,
            )
            log.info("Piper: %s", wav_out)
            return wav_out

    return PiperEngine()
