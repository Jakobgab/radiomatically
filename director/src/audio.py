"""ffmpeg-Post-Processing fuer Voice-Clips (Radio-Kette).

EQ -> Kompressor -> Loudness-Normalisierung auf Sendepegel.
Sendepegel -16 LUFS / TP -1.5 dB ist ein solider Internetradio-Wert.
"""

import logging
import os
import subprocess

log = logging.getLogger("radiomatically.audio")


def voice_chain(wav_in: str, mp3_out: str) -> str:
    """Rendert einen rohen TTS-WAV in einen sendefertigen MP3-Clip."""
    os.makedirs(os.path.dirname(mp3_out), exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", wav_in,
        "-af", (
            "highpass=f=80,"
            "acompressor=threshold=-18dB:ratio=3:attack=10:release=200:makeup=2,"
            "loudnorm=I=-16:TP=-1.5:LRA=11"
        ),
        "-ar", "44100",
        "-b:a", "192k",
        mp3_out,
    ]
    subprocess.run(cmd, check=True)
    log.info("Voice-Clip gerendert: %s", mp3_out)
    return mp3_out
