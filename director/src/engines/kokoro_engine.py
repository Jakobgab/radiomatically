"""Kokoro-Engine (Kandidat): 82M, Apache 2.0, exzellente englische Stimmen.

Seit der Sprach-Entscheidung (Englisch) ist Kokoro der Top-Kandidat:
schnell auf CPU (RTF deutlich < 1), Qualitaet laut Benchmark deutlich
ueber Piper. writ-fm setzt es produktiv ein.

Voraussetzungen (nicht im Standard-Director-Image):
    pip install "kokoro>=0.7.9" soundfile
    apt install espeak-ng          # fuer out-of-dictionary Woerter (misaki)

Stimmen: 'a'/'b' = amerikanisches/britisches Englisch, 'f'/'m' = weiblich/
maennlich. Gute Host-Stimmen: am_michael, am_fenrir, af_heart, bm_george.
Kategorie-Prefix der Stimme legt die Pipeline-Sprache fest.
"""

import logging
import os

from src.tts import _register

log = logging.getLogger("radiomatically.tts.kokoro")


@_register("kokoro")
def make_engine(voice_cfg: str):
    voice = os.environ.get("KOKORO_VOICE", voice_cfg or "am_fenrir").strip()

    try:
        from kokoro import KPipeline
    except ImportError as e:
        raise RuntimeError(
            'kokoro nicht installiert: pip install "kokoro>=0.7.9" soundfile '
            "und systemweit espeak-ng installieren"
        ) from e

    lang_code = voice[0] if voice[:1] in ("a", "b") else "a"
    pipeline = KPipeline(lang_code=lang_code)

    class KokoroEngine:
        def synthesize(self, text: str, wav_out: str) -> str:
            import numpy as np
            import soundfile as sf
            chunks = [audio for _gs, _ps, audio in pipeline(text, voice=voice)]
            if not chunks:
                raise RuntimeError("Kokoro lieferte kein Audio")
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            sf.write(wav_out, np.concatenate(chunks), 24000)
            log.info("Kokoro (%s): %s", voice, wav_out)
            return wav_out

    return KokoroEngine()
