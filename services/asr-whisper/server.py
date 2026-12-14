"""CPU speech-to-text server for the Hugging Face Space: Sunbird faster-whisper, int8 (ADR-0033).

Runs in its own virtualenv (`/opt/asr-venv`, hash-locked `requirements.txt`) and binds to loopback
only. The agent runtime calls it as the primary (tier-1) ASR; on any error it falls back to the
existing chain (Cloudflare Workers AI Whisper, then Gemini when configured).

Configuration (environment):
    SSRA_ASR_MODEL         Hub repo id (default Sunbird/faster-whisper-51-african-languages)
    SSRA_ASR_REVISION      pinned commit; weights are read from the local HF cache only
    SSRA_ASR_DEVICE        cpu (default)
    SSRA_ASR_COMPUTE_TYPE  int8 (default; quantized on load from the float16 checkpoint)
    SSRA_ASR_CPU_THREADS   4 (default)
    SSRA_ASR_HOST/PORT     127.0.0.1 / 8003
    SSRA_ASR_MAX_AUDIO_BYTES  request body cap (default 10 MiB)

Endpoints:
    GET  /healthz                 200 once the model is loaded, 503 while loading or unavailable
    POST /v1/transcribe?language=  raw audio bytes (wav/ogg/mp3/flac/webm); JSON reply

The fine-tune reuses Whisper language-token slots, so the caller's language (ISO 639-1/639-3 or
an SSRA locale) is translated through the model's own `language_map.json`. Automatic language
detection is not used (the model card advises against it): an unmapped language is refused with
422 so the caller falls back.
"""

from __future__ import annotations

import io
import json
import logging
import os
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

logging.basicConfig(level=logging.INFO, format="%(asctime)s asr %(levelname)s %(message)s")
log = logging.getLogger("ssra-asr")

MODEL_ID = os.environ.get("SSRA_ASR_MODEL", "Sunbird/faster-whisper-51-african-languages")
REVISION = os.environ.get("SSRA_ASR_REVISION", "") or None
DEVICE = os.environ.get("SSRA_ASR_DEVICE", "cpu")
COMPUTE_TYPE = os.environ.get("SSRA_ASR_COMPUTE_TYPE", "int8")
CPU_THREADS = int(os.environ.get("SSRA_ASR_CPU_THREADS", "4"))
HOST = os.environ.get("SSRA_ASR_HOST", "127.0.0.1")
PORT = int(os.environ.get("SSRA_ASR_PORT", "8003"))
MAX_AUDIO_BYTES = int(os.environ.get("SSRA_ASR_MAX_AUDIO_BYTES", str(10 * 1024 * 1024)))

# SSRA locale / ISO 639-1 -> ISO 639-3 keys that the model's language map may use.
_ISO3 = {
    "en": "eng", "ar": "ara", "pga": "pga", "din": "din", "nus": "nus", "bfa": "bfa",
    "zne": "zne", "shk": "shk", "sw": "swa", "fr": "fra", "ach": "ach", "luo": "luo",
}  # fmt: skip

_state: dict[str, Any] = {"model": None, "error": None, "language_map": {}}
_lock = threading.Lock()


def _parse_language_map(raw: Any) -> dict[str, str]:
    """Return {code: whisper_code} from the model's language_map.json, accepting flat or nested forms."""
    out: dict[str, str] = {}
    items = raw.items() if isinstance(raw, dict) else []
    for key, value in items:
        code: str | None = None
        if isinstance(value, str):
            code = value
        elif isinstance(value, dict):
            for field in ("faster_whisper", "whisper", "whisper_code", "code", "token"):
                if isinstance(value.get(field), str):
                    code = value[field]
                    break
        if code:
            out[str(key).lower()] = code.strip("<|>").lower()
    return out


def resolve_language(requested: str, language_map: dict[str, str]) -> str | None:
    """Translate a caller language to the Whisper code the fine-tune expects, or None if unsupported."""
    req = requested.strip().lower()
    if not req:
        return None
    for key in (req, _ISO3.get(req, "")):
        if key and key in language_map:
            return language_map[key]
    return None


def _load_model() -> None:
    try:
        from faster_whisper import WhisperModel
        from huggingface_hub import snapshot_download

        started = time.monotonic()
        path = snapshot_download(MODEL_ID, revision=REVISION, local_files_only=True)
        lang_file = Path(path) / "language_map.json"
        if lang_file.is_file():
            _state["language_map"] = _parse_language_map(
                json.loads(lang_file.read_text(encoding="utf-8"))
            )
        model = WhisperModel(
            path,
            device=DEVICE,
            compute_type=COMPUTE_TYPE,  # quantizes the float16 checkpoint on the fly
            cpu_threads=CPU_THREADS,
        )
        with _lock:
            _state["model"] = model
        log.info(
            "model loaded id=%s device=%s compute_type=%s cpu_threads=%d languages=%d in %.1fs",
            MODEL_ID,
            DEVICE,
            COMPUTE_TYPE,
            CPU_THREADS,
            len(_state["language_map"]),
            time.monotonic() - started,
        )
    except Exception as exc:
        _state["error"] = type(exc).__name__
        log.error("model unavailable: %s", type(exc).__name__)


def transcribe(audio: bytes, language: str) -> dict[str, Any]:
    model = _state["model"]
    segments, info = model.transcribe(
        io.BytesIO(audio),
        language=language,
        beam_size=5,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    texts: list[str] = []
    no_speech: list[float] = []
    logprobs: list[float] = []
    ratios: list[float] = []
    for seg in segments:
        texts.append(seg.text.strip())
        no_speech.append(float(seg.no_speech_prob))
        logprobs.append(float(seg.avg_logprob))
        ratios.append(float(seg.compression_ratio))
    n = max(1, len(texts))
    return {
        "text": " ".join(t for t in texts if t),
        "language": language,
        "duration_seconds": round(float(info.duration), 2),
        "segments": len(texts),
        # Aggregate Whisper signals so the runtime can reject hallucinated text on silence/noise.
        "no_speech_prob": round(max(no_speech, default=0.0), 4),
        "avg_logprob": round(sum(logprobs) / n, 4) if logprobs else 0.0,
        "compression_ratio": round(max(ratios, default=0.0), 4),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ssra-asr"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        return  # no access log: requests may carry personal speech

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/healthz":
            self._json(404, {"error": "not_found"})
            return
        if _state["model"] is not None:
            self._json(200, {"status": "ok", "model": MODEL_ID, "revision": REVISION})
        else:
            self._json(503, {"status": "loading" if _state["error"] is None else "unavailable"})

    def do_POST(self) -> None:
        url = urlparse(self.path)
        if url.path != "/v1/transcribe":
            self._json(404, {"error": "not_found"})
            return
        if _state["model"] is None:
            self._json(503, {"error": "model_not_ready"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_AUDIO_BYTES:
            self._json(413 if length > 0 else 400, {"error": "bad_audio_length"})
            return
        requested = (parse_qs(url.query).get("language") or [""])[0]
        language = resolve_language(requested, _state["language_map"])
        if language is None:
            self._json(422, {"error": "language_not_supported", "language": requested[:16]})
            return
        audio = self.rfile.read(length)
        try:
            self._json(HTTPStatus.OK, transcribe(audio, language))
        except Exception as exc:
            log.warning("transcribe failed: %s", type(exc).__name__)
            self._json(500, {"error": "transcription_failed"})


def main() -> None:
    threading.Thread(target=_load_model, name="asr-load", daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log.info("listening on %s:%d (model loading in background)", HOST, PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
