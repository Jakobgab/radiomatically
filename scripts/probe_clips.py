#!/usr/bin/env python3
"""TTS-Probeclips: gleicher Text, alle Kandidaten-Engines/Stimmen, dann anhoeren.

Stationsprache ist ENGLISCH (Entscheidung 15.12.2026). Der Text testet die
Stolpersteine: Uhrzeiten, Bandnamen, Zahlen, Aufzaehlungen.

Auf einer Maschine mit Internet ausfuehren (z. B. vm-intelligence):

    # llamacpp: llama.cpp-TTS-Server auf der P100 (Empfehlung, kein venv
    # noetig, nur Standardbibliothek; Server vorher starten, siehe
    # docs/DESIGN.md):
    python3 probe_clips.py --engine llamacpp --url http://10.0.0.50:8081 \
        --voice Savannah_en-American_F_1,Imogen_en-British_F_1
    # Chatterbox Turbo als zweiter TTS-Server (Port 8082):
    python3 probe_clips.py --engine llamacpp --url http://10.0.0.50:8082 \
        --voice default
    # Server-Default-Stimme (per --tts-voice im Server gesetzt):
    python3 probe_clips.py --engine llamacpp --voice ""

    # Eigener Probetext (z. B. mit Inline-Tags wie [laughing]/[whisper]/
    # [pause] beim Fish Audio S2 Pro) statt des Standardtexts:
    python3 probe_clips.py --engine llamacpp --url http://10.0.0.50:8083 \
        --voice "" --text "Good evening! [laughing] Never a dull moment here."

    # Piper (Rueckfall-Engine, rendert sicher):
    cd scripts
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements-piper.txt
    python3 probe_clips.py --engine piper

    # Kokoro, mehrere Stimmen nebeneinander (Python 3.12-Env empfohlen,
    # siehe requirements-kokoro.txt wegen des misaki/3.13-Problems):
    source kokoro-env/bin/activate
    python3 probe_clips.py --engine kokoro \
        --voice am_fenrir,am_michael,am_puck,am_adam,am_onyx,af_heart \
        --speed 0.95

    # Chatterbox (Expression-Regler; CPU-torch reicht, laedt beim ersten
    # Render sein Modell ~1 GB):
    pip install chatterbox-tts
    python3 probe_clips.py --engine chatterbox --exaggeration 0.7
    python3 probe_clips.py --engine chatterbox --exaggeration 1.0 --cfg 0.4

    # Qwen3-TTS (Installationsweg vorher auf der Hugging-Face-Modellkarte
    # gegenpruefen):
    pip install transformers accelerate soundfile
    python3 probe_clips.py --engine qwen3 [--voice Eder]

Clips landen in probe_out/ (kokoro-<stimme>.wav, llamacpp-<stimme>.wav, ...).
Mit --text wird der Datei ein "-custom" angehaengt, damit der Standard-
Probetext nicht ueberschrieben wird.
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


def probe_piper(out: str) -> list[str]:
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
    return [path]


def probe_kokoro(out: str, voices: list[str], speed: float) -> list[str]:
    from src.engines.kokoro_engine import make_engine
    paths = []
    for voice in voices:
        os.environ["KOKORO_VOICE"] = voice
        os.environ["KOKORO_SPEED"] = str(speed)
        engine = make_engine("")   # Pipeline-Bau: Modell aus HF-Cache, ~5 s
        path = os.path.join(out, f"kokoro-{voice}.wav")
        engine.synthesize(PROBE_TEXT, path)
        paths.append(path)
    return paths


def probe_chatterbox(out: str, ref: str | None, exaggeration: float,
                     cfg: float) -> list[str]:
    from src.engines.chatterbox_engine import make_engine
    os.environ["CHATTERBOX_REF"] = ref or ""
    os.environ["CHATTERBOX_EXAGGERATION"] = str(exaggeration)
    os.environ["CHATTERBOX_CFG_WEIGHT"] = str(cfg)
    engine = make_engine("")
    path = os.path.join(out, f"chatterbox-x{exaggeration:.2f}-cfg{cfg:.2f}.wav")
    engine.synthesize(PROBE_TEXT, path)
    return [path]


def probe_qwen3(out: str, voice: str) -> list[str]:
    os.environ["QWEN3_TTS_VOICE"] = voice
    from src.engines.qwen3_engine import make_engine
    engine = make_engine("")
    path = os.path.join(out, "qwen3.wav")
    engine.synthesize(PROBE_TEXT, path)
    return [path]


def probe_llamacpp(out: str, url: str, voices: list[str],
                   suffix: str = "", speaker_ref: str = None,
                   model: str = None) -> list[str]:
    from src.engines.llamacpp_engine import make_engine
    os.environ["LLAMACPP_TTS_SPEAKER_REF"] = speaker_ref or ""
    os.environ["LLAMACPP_TTS_MODEL"] = model or ""
    paths = []
    for voice in voices:
        os.environ["LLAMACPP_TTS_URL"] = url
        os.environ["LLAMACPP_TTS_VOICE"] = voice
        engine = make_engine("")
        name = (voice or "default").replace("/", "_")
        ref_suffix = "-ref" if speaker_ref else ""
        path = os.path.join(out, f"llamacpp-{name}{ref_suffix}{suffix}.wav")
        engine.synthesize(PROBE_TEXT, path)
        paths.append(path)
    return paths


def main():
    global PROBE_TEXT

    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True,
                    choices=["piper", "kokoro", "chatterbox", "qwen3", "llamacpp"])
    ap.add_argument("--voice", default="am_fenrir",
                    help="Kokoro/llamacpp: eine oder mehrere Stimmen, Komma-"
                         "getrennt. Kokoro: am_fenrir, am_michael, am_puck, "
                         "am_adam, am_onyx, af_heart, bm_george. llamacpp "
                         "(ZONOS3): Savannah_en-American_F_1, "
                         "Imogen_en-British_F_1 (alle via GET /props); "
                         'leer ("") = Server-Default')
    ap.add_argument("--url", default="http://10.0.0.50:8081",
                    help="llamacpp: Basis-URL des llama-server-TTS "
                         "(z. B. http://10.0.0.50:8081)")
    ap.add_argument("--text", default=None,
                    help="Eigener Probetext statt des Standardtexts "
                         "(z. B. mit Inline-Tags wie [laughing]/[whisper]/"
                         "[pause] fuer das Fish Audio S2 Pro). Clip bekommt "
                         "den Suffix -custom")
    ap.add_argument("--speed", type=float, default=1.0,
                    help="Kokoro: Sprechgeschwindigkeit (0.8-1.2, 0.95 oft natuerlicher)")
    ap.add_argument("--ref", default=None, help="Chatterbox: Referenz-Audio (5-20 s)")
    ap.add_argument("--model", default="s2pro",
                    help="llamacpp: Modell-ID fuer den Variante-A-Router "
                         "(Alias aus GET /v1/models, z. B. s2pro; leer fuer "
                         "dedicatede TTS-Server)")
    ap.add_argument("--speaker-ref", default=None,
                    help="llamacpp: Referenz-WAV (5-20 s) fuer Voice-Cloning "
                         "(Fish Audio S2 Pro auf :8083). Clip bekommt den "
                         "Suffix -ref")
    ap.add_argument("--exaggeration", type=float, default=0.5,
                    help="Chatterbox: Emotionalitaet (0.25-2.0)")
    ap.add_argument("--cfg", type=float, default=0.5,
                    help="Chatterbox: Pacing-Variabilitaet (0.2-0.7, niedriger = variabler)")
    args = ap.parse_args()

    if args.text:
        PROBE_TEXT = args.text

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_out")
    os.makedirs(out, exist_ok=True)

    # Director-Quellcode als Importpfad (engines liegen dort)
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, "..", "director"))

    if args.engine == "piper":
        paths = probe_piper(out)
    elif args.engine == "kokoro":
        paths = probe_kokoro(out, [v.strip() for v in args.voice.split(",")], args.speed)
    elif args.engine == "chatterbox":
        paths = probe_chatterbox(out, args.ref, args.exaggeration, args.cfg)
    elif args.engine == "qwen3":
        paths = probe_qwen3(out, args.voice)
    else:
        suffix = "-custom" if args.text else ""
        paths = probe_llamacpp(out, args.url.rstrip("/"),
                               [v.strip() for v in args.voice.split(",")],
                               suffix, args.speaker_ref, args.model)

    print("\nFertig:")
    for p in paths:
        print(f"  {p}")
    print("Jetzt anhoeren und vergleichen.")


if __name__ == "__main__":
    main()
