#!/usr/bin/env python3
"""TTS-Probeclips: gleicher Text, alle Kandidaten-Engines, dann anhoeren.

Stationsprache ist ENGLISCH (Entscheidung 15.12.2026). Der Text testet die
Stolpersteine: Uhrzeiten, Bandnamen, Zahlen, Aufzaehlungen.

Auf einer Maschine mit Internet ausfuehren (z. B. vm-intelligence):

    cd scripts
    python3 -m venv .venv && source .venv/bin/activate

    # Piper (sicher, schnell; laedt en_US-ryan-high):
    pip install -r requirements-piper.txt
    python3 probe_clips.py --engine piper

    # Kokoro (Top-Kandidat fuer Englisch; Modell ~330 MB):
    pip install -r requirements-kokoro.txt
    apt install espeak-ng        # einmalig auf dem Host
    python3 probe_clips.py --engine kokoro [--voice am_fenrir]

    # Chatterbox (schwer: laedt torch, ~2 GB Download):
    pip install chatterbox-tts soundfile
    python3 probe_clips.py --engine chatterbox

    # Qwen3-TTS (Installationsweg vorher auf der Hugging-Face-Modellkarte
    # "Qwen/Qwen3-TTS-0.6B" gegenpruefen):
    pip install transformers accelerate soundfile
    python3 probe_clips.py --engine qwen3 [--voice Eder]

Clips landen in probe_out/<engine>.wav.
"""

import argparse
import os
import sys

PROBE_TEXT = (
    "Good evening and welcome to the Radiomatically Album Hour. It's just "
    "gone nine past seven, and tonight the stage belongs to the long ones: "
    "King Crimson, Genesis, and Pink Floyd. It's seven degrees outside "
    "Vienna, and the news comes your way, as always, at the top of the "
    "hour. But first, from nineteen seventy-five: Fleetwood Mac. This is "
    "Dreams, on Radiomatically."
)


def probe_piper(out: str) -> str:
    from src.engines.piper_engine import make_engine
    import urllib.request

    # Stimme ggf. nachladen (en_US-ryan-high)
    voice_dir = os.path.join(out, "voices")
    os.makedirs(voice_dir, exist_ok=True)
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/high/en_US-ryan-high"
    onnx = os.path.join(voice_dir, "en_US-ryan-high.onnx")
    if not os.path.exists(onnx):
        print("Lade Piper-Stimme en_US-ryan-high (~110 MB, ohne Fortschrittsanzeige) ...")
        for url, target in ((base + ".onnx", onnx),
                            (base + ".onnx.json", onnx + ".json")):
            urllib.request.urlretrieve(url, target)
    engine = make_engine(os.path.join(voice_dir, "en_US-ryan-high"))
    path = os.path.join(out, "piper.wav")
    engine.synthesize(PROBE_TEXT, path)
    return path


def probe_kokoro(out: str, voice: str) -> str:
    os.environ.setdefault("KOKORO_VOICE", voice)
    from src.engines.kokoro_engine import make_engine
    engine = make_engine("")
    path = os.path.join(out, "kokoro.wav")
    engine.synthesize(PROBE_TEXT, path)
    return path


def probe_chatterbox(out: str, ref: str | None) -> str:
    from src.engines.chatterbox_engine import make_engine
    os.environ.setdefault("CHATTERBOX_REF", ref or "")
    engine = make_engine("")
    path = os.path.join(out, "chatterbox.wav")
    engine.synthesize(PROBE_TEXT, path)
    return path


def probe_qwen3(out: str, voice: str) -> str:
    os.environ.setdefault("QWEN3_TTS_VOICE", voice)
    from src.engines.qwen3_engine import make_engine
    engine = make_engine("")
    path = os.path.join(out, "qwen3.wav")
    engine.synthesize(PROBE_TEXT, path)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True,
                    choices=["piper", "kokoro", "chatterbox", "qwen3"])
    ap.add_argument("--voice", default="am_fenrir",
                    help="Kokoro: Stimme (am_fenrir, am_michael, af_heart, bm_george ...)")
    ap.add_argument("--ref", default=None, help="Chatterbox: Referenz-Audio (5-20 s)")
    args = ap.parse_args()

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_out")
    os.makedirs(out, exist_ok=True)

    # Director-Quellcode als Importpfad (engines liegen dort)
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, "..", "director"))

    if args.engine == "piper":
        path = probe_piper(out)
    elif args.engine == "kokoro":
        path = probe_kokoro(out, args.voice)
    elif args.engine == "chatterbox":
        path = probe_chatterbox(out, args.ref)
    else:
        path = probe_qwen3(out, args.voice)

    print(f"\nFertig: {path}\nJetzt anhoeren und vergleichen.")


if __name__ == "__main__":
    main()
