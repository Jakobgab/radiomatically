# Engines importieren, damit sie sich in tts.ENGINES registrieren.
from src.engines import piper_engine     # noqa: F401
from src.engines import llamacpp_engine   # noqa: F401  (nur stdlib: llama-server per HTTP)

# Kokoro / Chatterbox / Qwen3 als Python-Engines bewusst NICHT automatisch
# importieren: schwere Abhaengigkeiten (torch & Co.), die nicht in jedes
# Director-Image gehoeren. Die llama.cpp-nativen Varianten (ZONOS3-Mini,
# Chatterbox Turbo als GGUF im llama-server) machen sie ohnehin obsolet;
# sie bleiben als CPU-Rueckfall im Repo. Aktivieren via requirements +
# Import hier, falls doch gebraucht (siehe scripts/probe_clips.py).
# from src.engines import kokoro_engine      # noqa: F401
# from src.engines import chatterbox_engine  # noqa: F401
# from src.engines import qwen3_engine       # noqa: F401
