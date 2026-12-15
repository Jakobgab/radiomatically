"""Chatterbox-Engine (Kandidat): MIT, Voice-Cloning, bei writ-fm produktiv.

Voraussetzungen (nicht im Standard-Director-Image):
    pip install chatterbox-tts
Fuer eine deutsche Host-Stimme braucht Chatterbox ein Referenz-Audio
eines echten menschlichen Sprechers (kein synthetisches Referenz-Clip!
Wulff-Praxistest: Cloning interpoliert Referenz-Artefakte). Referenz
ueber env CHATTERBOX_REF angeben (wav/mp3, 5-20 s, sauber gesprochen).

TODO nach Engine-Entscheidung: GPUs-Offload (P100, Pascal-Fallstricke
siehe vm-intelligence-Doku) oder CPU-Batch akzeptieren.
"""

import logging
import os

from src.tts import _register

log = logging.getLogger("radiomatically.tts.chatterbox")


@_register("chatterbox")
def make_engine(voice_cfg: str):
    # voice_cfg hier: Pfad zum Referenz-Audio (CHATTERBOX_REF via .env, oder leer)
    ref = os.environ.get("CHATTERBOX_REF", voice_cfg or "").strip()

    try:
        from chatterbox.tts import ChatterboxTTS
    except ImportError as e:
        raise RuntimeError(
            "chatterbox-tts nicht installiert: pip install chatterbox-tts"
        ) from e

    model = ChatterboxTTS.from_pretrained()

    class ChatterboxEngine:
        def synthesize(self, text: str, wav_out: str) -> str:
            wav = model.generate(text, audio_prompt_path=ref or None)
            import soundfile as sf
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            sf.write(wav_out, wav, model.sr)
            log.info("Chatterbox: %s", wav_out)
            return wav_out

    return ChatterboxEngine()
