"""Pluggable TTS-Interface.

Engines melden sich in ENGINES an (Name -> Factory). Die aktive Engine
steht in .env (TTS_ENGINE). Neue Engines: Datei in src/engines/ anlegen,
Klasse mit synthesize(text, wav_out) implementieren, hier registrieren.

Wichtig (Praxistest-Erkenntnis): Engines persistent halten, Modell-
Gelade-Kosten nicht pro Clip neu bezahlen. synthesize() wird daher am
Director-Prozess gehalten, nicht pro Aufruf neu instanziiert.

Slot-Logik v2 (M0.5.4): speaker_ref ist PRO REQUEST moeglich (ein
llama-server bedient beliebig viele Stimmen, SPEC 4.3) - jede Host-
Definition in station.yaml kann ihre eigene Clone-Referenz haben.
None = Engine-Default (LLAMACPP_TTS_SPEAKER_REF). Engines ohne
Cloning (Piper etc.) ignorieren das Argument (tts.synthesize faellt
bei TypeError auf die alte Signatur zurueck).
"""

import logging
from typing import Callable

from config import S

log = logging.getLogger("radiomatically.tts")

# name -> Factory(voice_cfg: str) -> Objekt mit .synthesize(text, wav_out)
ENGINES: dict[str, Callable[[str], object]] = {}

_engine_instance = None


def _register(name: str):
    def deco(factory):
        ENGINES[name] = factory
        return factory
    return deco


def get_engine():
    """Gibt die (persistente) Engine-Instanz der konfigurierten Engine."""
    global _engine_instance
    if _engine_instance is None:
        import src.engines  # noqa: F401  (registriert die Engines)
        name = S.TTS_ENGINE
        if name not in ENGINES:
            raise RuntimeError(
                f"TTS_ENGINE={name!r} unbekannt. Verfuegbar: {sorted(ENGINES)}. "
                "Siehe scripts/probe_clips.py fuer die Engine-Entscheidung.")
        _engine_instance = ENGINES[name](S.PIPER_VOICE)
        log.info("TTS-Engine aktiv: %s", name)
    return _engine_instance


def synthesize(text: str, wav_out: str, speaker_ref: str | None = None) -> str:
    """Text sprechen; speaker_ref (Optional) ueberschreibt pro Request
    die Engine-Default-Referenz (Host-Wechsel, News-Alternierung)."""
    eng = get_engine()
    try:
        eng.synthesize(text, wav_out, speaker_ref=speaker_ref)
    except TypeError:
        # Engine ohne speaker_ref-Parameter (Piper/Kokoro/...): alter Pfad
        eng.synthesize(text, wav_out)
    return wav_out
