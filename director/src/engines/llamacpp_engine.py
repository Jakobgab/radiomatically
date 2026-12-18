"""llama.cpp-TTS-Engine: Sprache vom llama-server auf der P100 (vm-intelligence).

Entscheidungskette (15.-17.12.2026): Orpheus ist raus (aus dem aktuellen
llama.cpp entfernt, TTS lief auf libmtmd um), ZONOS3 durchgefallen
(robotisch), **S2 Pro (Fish Audio) + Jakobs Clone-Referenz ist die
Stimme** (Höreindruck-Entscheidung 17.12., ~02:00). Der llama-server
nimmt die Clone-Referenz PRO REQUEST entgegen - d. h. ein einziger
TTS-Dienst bedient spaeter beliebig viele Stimmen (Host, News-Reader),
ohne VRAM-Mehrbedarf. Details: docs/SPEC.md 4.3/4.8, Knowledge.

Pfade (Stand 17.12.2026):
  - s2-tts laeuft auf vm-intelligence :8083 (llama-server mit S2-GGUF)
  - Variante A (EIN Router mit --models-dir + --models-max 1, on-demand
    Gemma<->S2-Swap) ist noch zu verifizieren; diese Engine ist davon
    unabhaengig, sie spricht einfach einen llama-server mit TTS an.

Nur Standardbibliothek: kein pip-Install noetig, laeuft im Director-Image
und in scripts/probe_clips.py ganz ohne venv.

Env:
    LLAMACPP_TTS_URL          Basis-URL des TTS-Servers (Default :8083)
    LLAMACPP_TTS_VOICE        Stimme (nur ohne speaker_ref; Server-Default
                              per --tts-voice, wenn leer)
    LLAMACPP_TTS_SPEED        optional, Sprechrate (nativer /tts)
    LLAMACPP_TTS_LOUDNESS     optional, LUFS (nativer /tts)
    LLAMACPP_TTS_SPEAKER_REF  Pfad zu einer Referenz-WAV (5-20 s) fuer
                              Voice-Cloning. Wenn gesetzt: multipart-POST
                              an /tts mit Feld "speaker_ref" (Textfeld
                              heisst "input", Return: raw WAV - so lief
                              der positive Clone-Test). Fallback bei
                              HTTP-Fehler: JSON /tts mit "speaker_ref_b64".
    LLAMACPP_TTS_MODEL        Modell-ID fuer den Variante-A-Router (SPEC
                              4.3, verifiziert 17.12.2026): Alias aus
                              GET /v1/models, z. B. "s2pro". Leer lassen
                              nur bei einem DEDICATEDEN TTS-Server (der
                              hat genau ein Modell geladen).

Slot-Logik v2 (M0.5.4): synthesize() nimmt speaker_ref PRO REQUEST
entgegen (None = Env-Default). Ein Router/Server bedient so beliebig
viele Stimmen (Hosts aus station.yaml, News-Alternierung) ohne
VRAM-Mehrbedarf.
"""

import base64
import json
import logging
import os
import urllib.error
import urllib.request
import uuid

from src.tts import _register

log = logging.getLogger("radiomatically.tts.llamacpp")


@_register("llamacpp")
def make_engine(voice_cfg: str):
    base = os.environ.get("LLAMACPP_TTS_URL", "http://10.0.0.50:8083").rstrip("/")
    voice = os.environ.get("LLAMACPP_TTS_VOICE", "").strip()
    if not voice and voice_cfg and not voice_cfg.startswith("/"):
        voice = voice_cfg.strip()   # Piper-Pfad (/voices/...) ist kein gueltiger Fallback
    speed = os.environ.get("LLAMACPP_TTS_SPEED", "").strip()
    loudness = os.environ.get("LLAMACPP_TTS_LOUDNESS", "").strip()
    speaker_ref_env = os.environ.get("LLAMACPP_TTS_SPEAKER_REF", "").strip()
    model = os.environ.get("LLAMACPP_TTS_MODEL", "").strip()

    def _read_audio(resp, url: str) -> bytes:
        ctype = resp.headers.get("Content-Type", "")
        if "audio" not in ctype and "octet-stream" not in ctype:
            raise RuntimeError(f"{url}: unerwarteter Content-Type {ctype!r}")
        return resp.read()

    def _post_json(url: str, payload: dict) -> bytes:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            return _read_audio(resp, url)

    def _post_multipart(url: str, fields: dict, files: dict) -> bytes:
        boundary = "radiomatically-" + uuid.uuid4().hex
        parts = []
        for name, value in fields.items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode())
        for name, path in files.items():
            with open(path, "rb") as f:
                data = f.read()
            parts.append(
                (f"--{boundary}\r\n"
                 f'Content-Disposition: form-data; name="{name}"; '
                 f'filename="{os.path.basename(path)}"\r\n'
                 f"Content-Type: audio/wav\r\n\r\n").encode())
            parts.append(data)
            parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            url,
            data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            return _read_audio(resp, url)

    class LlamaCppEngine:
        def synthesize(self, text: str, wav_out: str,
                       speaker_ref: str | None = None) -> str:
            """speaker_ref (v2): PRO Request ueberschreibbar (Host-Wechsel,
            News-Alternierung); None/leer = Engine-Default aus der Env."""
            ref = (speaker_ref or "").strip() or speaker_ref_env
            os.makedirs(os.path.dirname(wav_out), exist_ok=True)
            if ref:
                audio = self._with_speaker_ref(text, ref)
                label = "ref:" + os.path.basename(ref)
            else:
                audio = self._plain(text)
                label = voice or "Server-Default"
            with open(wav_out, "wb") as f:
                f.write(audio)
            log.info("llama.cpp-TTS (%s): %s", label, wav_out)
            return wav_out

        def _with_speaker_ref(self, text: str, ref: str) -> bytes:
            """Clone-Stimme: /tts multipart mit speaker_ref, JSON-b64-Rueckfalle."""
            fields = {"input": text}
            if model:
                fields["model"] = model
            if speed:
                fields["speed"] = speed
            if loudness:
                fields["loudness"] = loudness
            try:
                return _post_multipart(base + "/tts", fields,
                                        {"speaker_ref": ref})
            except (urllib.error.HTTPError, RuntimeError, OSError) as e:
                log.warning("multipart /tts mit speaker_ref fehl (%s) -> "
                            "JSON-Fallback speaker_ref_b64", e)
            with open(ref, "rb") as f:
                payload = {"input": text,
                           "speaker_ref_b64":
                               base64.b64encode(f.read()).decode()}
            if model:
                payload["model"] = model
            if speed:
                payload["speed"] = float(speed)
            if loudness:
                payload["loudness"] = float(loudness)
            return _post_json(base + "/tts", payload)

        def _plain(self, text: str) -> bytes:
            """Ohne Clone-Referenz: OpenAI-Endpoint, Rueckfall nativer /tts."""
            openai = {"model": model or "tts", "input": text,
                      "response_format": "wav"}
            native = {"input": text}
            if model:
                native["model"] = model
            if voice:
                openai["voice"] = voice
                native["voice"] = voice
            try:
                return _post_json(base + "/v1/audio/speech", openai)
            except urllib.error.HTTPError as e:
                log.warning("/v1/audio/speech: %s -> nativer /tts", e)
                if speed:
                    native["speed"] = float(speed)
                if loudness:
                    native["loudness"] = float(loudness)
                return _post_json(base + "/tts", native)

    return LlamaCppEngine()
