"""Chatterbox-Engine (Kandidat): MIT, Voice-Cloning, Expression-Regler.

Stark fuer den "enthusiastischen Radio-Host": Chatterbox legt neben der
Klon-Stimme zwei Regler frei:
  CHATTERBOX_EXAGGERATION  Emotionalitaet/Intensitaet (0.25-2.0, Default 0.5)
  CHATTERBOX_CFG_WEIGHT    Pacing-Streue (0.2-0.7, Default 0.5;
                           niedriger = mehr Variabilitaet im Redetempo)

Varianten: Regular (Englisch), Multilingual, Turbo. Paralinguistik
(Lachen, Seufzen) wird unterstuetzt. writ-fm setzt Chatterbox produktiv
ein; die Community fuehrt es als die ausdrucksstarke lokale Wahl gegen
Kokoros eher monotone Delivery.

Voraussetzungen (nicht im Standard-Director-Image):
    pip install chatterbox-tts
CPU-torch reicht (der Director rendert im Voraus, RTF egal); fuer eine
individuelle Stimme: Referenz-Audio eines echten Menschen via
CHATTERBOX_REF (wav/mp3, 5-20 s, sauber gesprochen; synthetische
Referenzen verschlechtern das Cloning - Wulff-Praxistest-Lektion #3).
GPU-Offload auf der P100: siehe Pascal-Fallstricke in der
vm-intelligence-Doku.
"""

import logging
import os

from src.tts import _register

log = logging.getLogger("radiomatically.tts.chatterbox")


@_register("chatterbox")
def make_engine(voice_cfg: str):
    ref = os.environ.get("CHATTERBOX_REF", voice_cfg or "").strip()
    exaggeration = float(os.environ.get("CHATTERBOX_EXAGGERATION", "0.5"))
    cfg_weight = float(os.environ.get("CHATTERBOX_CFG_WEIGHT", "0.5"))

    try:
        from chatterbox.tts import ChatterboxTTS
    except ImportError as e:
        raise RuntimeError(
            "chatterbox-tts nicht installiert: pip install chatterbox-tts"
        ) from e

    model = ChatterboxTTS.from_pretrained()

    class ChatterboxEngine:
        def synthesize(self, text: str, wav_out: str) -> str:
            import soundfile as sf
            wav = model.generate(text, audio_prompt_path=ref or None,
                                 exaggeration=exaggeration, cfg_weight=cfg_weight)
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            sf.write(wav_out, wav, model.sr)
            log.info("Chatterbox (exagg=%.2f, cfg=%.2f): %s",
                     exaggeration, cfg_weight, wav_out)
            return wav_out

    return ChatterboxEngine()
