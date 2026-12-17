"""Tests fuer die llamacpp-TTS-Engine (M0.5.1: speaker_ref-Cloning-Pfad).

Netzwerkfrei: urllib.request.urlopen wird gemockt. Verifiziert werden
die drei Pfade der Engine:

  1. speaker_ref gesetzt  -> multipart-POST /tts (Feld speaker_ref, Textfeld
     "input"), Fallback auf JSON /tts mit speaker_ref_b64
  2. kein speaker_ref    -> /v1/audio/speech, Rueckfall nativer /tts
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

from src.engines import llamacpp_engine  # noqa: E402


class _FakeResp:
    def __init__(self, data=b"RIFF-AUDIO", ctype="audio/wav"):
        self._data = data
        self.headers = {"Content-Type": ctype}

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Recorder:
    def __init__(self, results):
        self.calls = []
        self._results = list(results)

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class LlamaCppEngineTestCase(unittest.TestCase):
    """Env setzen, Engine bauen, Aufrufe aufzeichnen, Env aufraeumen."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_env = {k: os.environ.get(k)
                         for k in ("LLAMACPP_TTS_URL", "LLAMACPP_TTS_VOICE",
                                   "LLAMACPP_TTS_SPEED",
                                   "LLAMACPP_TTS_LOUDNESS",
                                   "LLAMACPP_TTS_SPEAKER_REF",
                                   "LLAMACPP_TTS_MODEL")}
        os.environ["LLAMACPP_TTS_URL"] = "http://tts.test:8083"
        for k in ("LLAMACPP_TTS_VOICE", "LLAMACPP_TTS_SPEED",
                  "LLAMACPP_TTS_LOUDNESS", "LLAMACPP_TTS_SPEAKER_REF",
                  "LLAMACPP_TTS_MODEL"):
            os.environ.pop(k, None)
        self.ref_wav = os.path.join(self._tmp.name, "host_ref.wav")
        with open(self.ref_wav, "wb") as f:
            f.write(b"REFWAV-BYTES")

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _engine(self):
        return llamacpp_engine.make_engine("")

    def _wav_out(self):
        return os.path.join(self._tmp.name, "out", "clip.wav")

    def test_speaker_ref_als_multipart(self):
        os.environ["LLAMACPP_TTS_SPEAKER_REF"] = self.ref_wav
        rec = _Recorder([_FakeResp()])
        with mock.patch.object(urllib.request, "urlopen", rec):
            path = self._engine().synthesize("Hello homelab", self._wav_out())
        self.assertEqual(len(rec.calls), 1)
        req = rec.calls[0]
        self.assertTrue(req.full_url.endswith("/tts"))
        self.assertIn("multipart/form-data", req.headers["Content-type"])
        body = req.data
        self.assertIn(b'name="input"', body)
        self.assertIn(b"Hello homelab", body)
        self.assertIn(b'name="speaker_ref"; filename="host_ref.wav"', body)
        self.assertIn(b"REFWAV-BYTES", body)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"RIFF-AUDIO")

    def test_speaker_ref_json_fallback_b64(self):
        os.environ["LLAMACPP_TTS_SPEAKER_REF"] = self.ref_wav
        http_err = urllib.error.HTTPError(
            "http://tts.test:8083/tts", 500, "boom", None, None)
        rec = _Recorder([http_err, _FakeResp()])
        with mock.patch.object(urllib.request, "urlopen", rec):
            self._engine().synthesize("Hello again", self._wav_out())
        self.assertEqual(len(rec.calls), 2)
        second = rec.calls[1]
        payload = json.loads(second.data)
        self.assertEqual(payload["input"], "Hello again")
        self.assertIn(b"REFWAV", base64dec(payload["speaker_ref_b64"]))

    def test_ohne_ref_erst_openai_endpoint(self):
        rec = _Recorder([_FakeResp()])
        with mock.patch.object(urllib.request, "urlopen", rec):
            self._engine().synthesize("Plain voice", self._wav_out())
        req = rec.calls[0]
        self.assertTrue(req.full_url.endswith("/v1/audio/speech"))
        payload = json.loads(req.data)
        self.assertEqual(payload["input"], "Plain voice")

    def test_ohne_ref_rueckfall_nativer_tts(self):
        http_err = urllib.error.HTTPError(
            "http://tts.test:8083/v1/audio/speech", 404, "nope", None, None)
        rec = _Recorder([http_err, _FakeResp()])
        os.environ["LLAMACPP_TTS_VOICE"] = "default"
        with mock.patch.object(urllib.request, "urlopen", rec):
            self._engine().synthesize("Fallback", self._wav_out())
        second = rec.calls[1]
        self.assertTrue(second.full_url.endswith("/tts"))
        payload = json.loads(second.data)
        self.assertEqual(payload["input"], "Fallback")
        self.assertEqual(payload["voice"], "default")

    def test_router_model_feld_in_allen_pfaden(self):
        """Variante A: LLAMACPP_TTS_MODEL muss in multipart, b64-JSON und
        OpenAI-Payload mitgeschickt werden (Router-Alias, z. B. 's2pro')."""
        # multipart (mit speaker_ref)
        os.environ["LLAMACPP_TTS_SPEAKER_REF"] = self.ref_wav
        os.environ["LLAMACPP_TTS_MODEL"] = "s2pro"
        rec = _Recorder([_FakeResp()])
        with mock.patch.object(urllib.request, "urlopen", rec):
            self._engine().synthesize("Router", self._wav_out())
        self.assertIn(b'name="model"\r\n\r\ns2pro', rec.calls[0].data)

        # b64-Fallback
        http_err = urllib.error.HTTPError(
            "http://tts.test:8083/tts", 500, "boom", None, None)
        rec = _Recorder([http_err, _FakeResp()])
        with mock.patch.object(urllib.request, "urlopen", rec):
            self._engine().synthesize("Router b64", self._wav_out())
        self.assertEqual(json.loads(rec.calls[1].data)["model"], "s2pro")

    def test_router_model_ohne_ref_im_openai_payload(self):
        os.environ["LLAMACPP_TTS_MODEL"] = "s2pro"
        rec = _Recorder([_FakeResp()])
        with mock.patch.object(urllib.request, "urlopen", rec):
            self._engine().synthesize("Plain", self._wav_out())
        self.assertEqual(json.loads(rec.calls[0].data)["model"], "s2pro")

    def test_falscher_content_type_wirft(self):
        rec = _Recorder([_FakeResp(ctype="application/json"),
                         _FakeResp(ctype="application/json")])
        os.environ["LLAMACPP_TTS_SPEAKER_REF"] = self.ref_wav
        with mock.patch.object(urllib.request, "urlopen", rec):
            with self.assertRaises(RuntimeError):
                self._engine().synthesize("x", self._wav_out())


def base64dec(s: str) -> bytes:
    import base64
    return base64.b64decode(s)


if __name__ == "__main__":
    unittest.main()
