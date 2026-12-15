# Engines importieren, damit sie sich in tts.ENGINES registrieren.
from src.engines import piper_engine  # noqa: F401

# Chatterbox / Qwen3-TTS bewusst NICHT automatisch importieren: schwere
# Abhaengigkeiten (torch & Co.), die nicht in jedem Director-Image landen
# sollen. Aktivieren via requirements + Import hier, sobald die
# Engine-Entscheidung gefallen ist (siehe scripts/probe_clips.py).
# from src.engines import chatterbox_engine  # noqa: F401
# from src.engines import qwen3_engine       # noqa: F401
