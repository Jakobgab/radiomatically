"""Kokoro-Engine (Kandidat): 82M, Apache 2.0, exzellente englische Stimmen.

Schnell auf CPU (RTF deutlich < 1), Qualitaet laut Benchmark deutlich
ueber Piper. writ-fm setzt es produktiv ein.

Bekannte Schwaeche (Jakobs Hoereindruck + Community): eher entspannt-
monotone Delivery, wenig Emotionsumfang. Gegensteuern per Stimmenwahl
(am_puck/am_michael sind lebhafter als am_fenrir) und speed-Parameter
(KOKORO_SPEED, 0.8-1.2; leicht unter 1.0 klingt oft natuerlicher).

Voraussetzungen (nicht im Standard-Director-Image):
    pip install "kokoro>=0.7.9" soundfile
    apt install espeak-ng          # fuer out-of-dictionary Woerter (misaki)

Stimmen: 'a'/'b' = amerikanisches/britisches Englisch, 'f'/'m' = weiblich/
maennlich. Host-Kandidaten: am_michael, am_fenrir, am_puck, am_adam,
am_onyx, af_heart, bm_george.
"""

import logging
import os

from src.tts import _register

log = logging.getLogger("radiomatically.tts.kokoro")


@_register("kokoro")
def make_engine(voice_cfg: str):
    voice = os.environ.get("KOKORO_VOICE", voice_cfg or "am_fenrir").strip()
    speed = float(os.environ.get("KOKORO_SPEED", "1.0"))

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
            chunks = [audio for _gs, _ps, audio in pipeline(text, voice=voice, speed=speed)]
            if not chunks:
                raise RuntimeError("Kokoro lieferte kein Audio")
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            sf.write(wav_out, np.concatenate(chunks), 24000)
            log.info("Kokoro (%s, speed %.2f): %s", voice, speed, wav_out)
            return wav_out

    return KokoroEngine()
