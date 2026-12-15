#!/usr/bin/env python3
"""TTS-Probeclips: gleicher Text, alle Kandidaten-Engines, dann anhoeren.

Auf einer Maschine mit Internet ausfuehren (z. B. vm-intelligence):

    cd scripts
    python3 -m venv .venv && source .venv/bin/activate

    # Piper (sicher, schnell):
    pip install -r requirements-piper.txt
    python3 probe_clips.py --engine piper

    # Chatterbox (schwer: laedt torch, braucht ~6 GB VRAM fuer GPU-Mode):
    pip install chatterbox-tts soundfile
    python3 probe_clips.py --engine chatterbox [--ref pfad/zur/referenz.wav]

    # Qwen3-TTS (Testsieger Deutsch; Installationsweg vorher auf der
    # Hugging-Face-Modellkarte "Qwen/Qwen3-TTS-0.6B" gegenpruefen):
    pip install transformers accelerate soundfile
    python3 probe_clips.py --engine qwen3 [--voice Eder]

Clips landen in probe_out/<engine>.wav. Der Text testet die Stolpersteine:
Uhrzeiten, Bandnamen, Zahlen, Aufzaehlungen.
"""

import argparse
import os
import sys

PROBE_TEXT = (
    "Guten Abend und willkommen zur Radiomatically Album Hour. Es ist kurz "
    "nach siebzehn Uhr fuenf, und heute Abend gehoert die Buehne den langen "
    "Songs: King Crimson, Genesis und Pink Floyd. Es ist jetzt siebzehn Uhr "
    "neun, draussen sind es vier Grad, und die Nachrichten gibt's wie immer "
    "um achtzehn Uhr. Erstmal aber: Fleetwood Mac aus dem Jahr neunzehn "
    "hundertfuenfundsiebzig. Dreams, auf Radiomatically."
)


def probe_piper(out: str) -> str:
    from src.engines.piper_engine import make_engine
    import urllib.request

    # Stimme ggf. nachladen (thorsten-high)
    voice_dir = os.path.join(out, "voices")
    os.makedirs(voice_dir, exist_ok=True)
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high"
    onnx = os.path.join(voice_dir, "de_DE-thorsten-high.onnx")
    if not os.path.exists(onnx):
        print("Lade Piper-Stimme thorsten-high ...")
        for url, target in ((base + ".onnx", onnx),
                            (base + ".onnx.json", onnx + ".json")):
            urllib.request.urlretrieve(url, target)
    engine = make_engine(os.path.join(voice_dir, "de_DE-thorsten-high"))
    path = os.path.join(out, "piper.wav")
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
    ap.add_argument("--engine", required=True, choices=["piper", "chatterbox", "qwen3"])
    ap.add_argument("--ref", default=None, help="Chatterbox: Referenz-Audio (deutsch, 5-20 s)")
    ap.add_argument("--voice", default="Eder", help="Qwen3: Stimme (z. B. Eder, Rene)")
    args = ap.parse_args()

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_out")
    os.makedirs(out, exist_ok=True)

    # Director-Quellcode als Importpfad (engines liegen dort)
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, "..", "director"))

    if args.engine == "piper":
        path = probe_piper(out)
    elif args.engine == "chatterbox":
        path = probe_chatterbox(out, args.ref)
    else:
        path = probe_qwen3(out, args.voice)

    print(f"\nFertig: {path}\nJetzt anhoeren und vergleichen.")


if __name__ == "__main__":
    main()
