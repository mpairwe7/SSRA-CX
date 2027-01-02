"""CPU speech-to-text server for the Hugging Face Space: Sunbird faster-whisper, int8 (ADR-0033).

Runs in its own virtualenv (`/opt/asr-venv`, hash-locked `requirements.txt`) and binds to loopback
only. The agent runtime calls it as the primary (tier-1) ASR. On an error it uses the outside chain
(Cloudflare Workers AI Whisper, then Gemini when configured), but only if the speaker has agreed to
that for this recording (ADR-0068), and never after a 413: a recording that is refused as too long
or too large goes no further.

Configuration (environment):
    SSRA_ASR_MODEL         Hub repo id (default Sunbird/faster-whisper-51-african-languages)
    SSRA_ASR_REVISION      pinned commit; weights are read from the local HF cache only
    SSRA_ASR_DEVICE        cpu (default)
    SSRA_ASR_COMPUTE_TYPE  int8 (default; quantized on load from the float16 checkpoint)
    SSRA_ASR_CPU_THREADS   4 (default; the Space start script passes min(4, vCPUs))
    SSRA_ASR_BEAM_SIZE     5 (default); 1 = greedy, roughly halves decode time at some accuracy cost
    SSRA_ASR_HOST/PORT     127.0.0.1 / 8003
    SSRA_ASR_MAX_AUDIO_BYTES  request body cap (default 10 MiB)
    SSRA_ASR_MAX_AUDIO_SECONDS  decoded-length cap (default 20 s: the page stops a recording after
                           15 s, `maxClipMs` in apps/web/server.js, and the rest allows for a late
                           stop); checked while decoding, before the model runs
    SSRA_ASR_MAX_DECODE_SECONDS  time limit for one request (default 18 s = the runtime client's own
                           timeout); checked before the model starts and after each segment. A
                           segment that has started is always finished, so a request can hold the
                           slot for longer than this

Endpoints:
    GET  /healthz                 200 once the model is loaded, 503 while loading or unavailable.
                                   `languages` lists every code that /v1/transcribe accepts, so the
                                   runtime sends no recording in another language
    POST /v1/transcribe?language=&timeout_seconds=
                                   raw audio bytes (wav/ogg/mp3/flac/webm); JSON reply with the
                                   text and each segment's Whisper signals. One request runs at a
                                   time; a second gets 503 busy so the caller can try again.
                                   `timeout_seconds` is the time the caller still has; it can only
                                   shorten the server's limit. When a check finds that the limit has
                                   passed, the reply is 504 time_limit_exceeded.

The fine-tune reuses Whisper language-token slots, so the caller's language (ISO 639-1/639-3 or
an SSRA locale) is translated through the model's own `language_map.json`. Automatic language
detection is not used (the model card advises against it): an unmapped language is refused with
422.
"""

from __future__ import annotations

import datetime
import io
import json
import logging
import math
import os
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


class _AsrJsonFormatter(logging.Formatter):
    """Single-line JSON formatter for ASR structured logs (no PII/audio payloads)."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": datetime.datetime.fromtimestamp(
                    record.created, tz=datetime.UTC
                ).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "service": "ssra-asr-whisper",
                "message": record.getMessage(),
            }
        )


_asr_handler = logging.StreamHandler()
_asr_handler.setFormatter(_AsrJsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_asr_handler], force=True)
log = logging.getLogger("ssra-asr")

MODEL_ID = os.environ.get("SSRA_ASR_MODEL", "Sunbird/faster-whisper-51-african-languages")
REVISION = os.environ.get("SSRA_ASR_REVISION", "") or None
DEVICE = os.environ.get("SSRA_ASR_DEVICE", "cpu")
COMPUTE_TYPE = os.environ.get("SSRA_ASR_COMPUTE_TYPE", "int8")
CPU_THREADS = max(1, int(os.environ.get("SSRA_ASR_CPU_THREADS", "4")))


def _resolve_beam_size(raw: str | None, cpu_threads: int) -> int:
    """Resolve beam size: 'auto' adapts to vCPU budget (1 on <=2, 2 on <=4, 3 on >4); unset stays 5."""
    val = (raw or "").strip().lower()
    if not val:
        return 5
    if val == "auto":
        if cpu_threads <= 2:
            return 1
        if cpu_threads <= 4:
            return 2
        return 3
    try:
        return max(1, int(val))
    except ValueError:
        return 2


BEAM_SIZE = _resolve_beam_size(os.environ.get("SSRA_ASR_BEAM_SIZE"), CPU_THREADS)
# Reserve 4 tokens for faster-whisper's multilingual timestamp-free prompt within Whisper's 448 cap.
MAX_NEW_TOKENS = max(32, min(444, int(os.environ.get("SSRA_ASR_MAX_NEW_TOKENS", "224"))))
VAD_MIN_SILENCE_MS = max(100, int(os.environ.get("SSRA_ASR_VAD_MIN_SILENCE_MS", "350")))
VAD_SPEECH_PAD_MS = max(50, int(os.environ.get("SSRA_ASR_VAD_SPEECH_PAD_MS", "200")))
SILENCE_PEAK_THRESHOLD = 1e-4
HOST = os.environ.get("SSRA_ASR_HOST", "127.0.0.1")
PORT = int(os.environ.get("SSRA_ASR_PORT", "8003"))
MAX_AUDIO_BYTES = int(os.environ.get("SSRA_ASR_MAX_AUDIO_BYTES", str(10 * 1024 * 1024)))
MAX_AUDIO_SECONDS = float(os.environ.get("SSRA_ASR_MAX_AUDIO_SECONDS", "20"))
MAX_DECODE_SECONDS = max(1.0, float(os.environ.get("SSRA_ASR_MAX_DECODE_SECONDS", "18")))
SAMPLE_RATE = 16000

# SSRA locale / ISO 639-1 -> ISO 639-3 keys that the model's language map may use.
_ISO3 = {
    "en": "eng", "ar": "ara", "pga": "pga", "din": "din", "nus": "nus", "bfa": "bfa",
    "zne": "zne", "shk": "shk", "sw": "swa", "fr": "fra", "ach": "ach", "luo": "luo",
}  # fmt: skip

_state: dict[str, Any] = {
    "model": None,
    "error": None,
    "language_map": {},
    "warmup_ms": None,
    "completed_requests": 0,
    "speech_decode_requests": 0,
    "silence_fast_bypasses": 0,
    "total_decode_ms": 0.0,
    "total_speech_decode_ms": 0.0,
    "total_bypass_ms": 0.0,
    "time_limit_stops": 0,
}
_lock = threading.Lock()
_busy = threading.BoundedSemaphore(1)  # CPU inference is serial; never queue work behind a stall


class AudioTooLongError(ValueError):
    """The decoded audio is longer than SSRA_ASR_MAX_AUDIO_SECONDS."""


class TimeLimitError(RuntimeError):
    """A check found the caller's time, or SSRA_ASR_MAX_DECODE_SECONDS, used up."""


def resolve_time_limit(raw: str) -> float:
    """Return the request's time limit in seconds: the caller's figure, at most the server's own."""
    try:
        requested = float(raw)
    except ValueError:
        return MAX_DECODE_SECONDS
    if not math.isfinite(requested) or requested <= 0:
        return MAX_DECODE_SECONDS
    return min(requested, MAX_DECODE_SECONDS)


def _check_time_limit(started: float, limit_seconds: float, segments: int) -> None:
    """Raise TimeLimitError if the time is used up, so that the slot is freed.

    Called before the model starts and after each segment; it does not interrupt a running segment.
    """
    elapsed = time.monotonic() - started
    if elapsed < limit_seconds:
        return
    with _lock:
        _state["time_limit_stops"] = int(_state["time_limit_stops"]) + 1
    log.info(
        "transcription stopped at the time limit limit_s=%.1f elapsed_s=%.1f segments=%d",
        limit_seconds,
        elapsed,
        segments,
    )
    raise TimeLimitError("transcription time limit reached")


def decode_audio_bounded(audio: bytes, max_seconds: float = MAX_AUDIO_SECONDS) -> Any:
    """Decode to 16 kHz mono float32, stopping as soon as the decoded length passes the cap.

    The caller's `duration_seconds` is not trusted: a small, highly compressed upload can decode to
    far longer audio, so the limit is enforced on decoded samples before any model work.
    """
    import av
    import numpy as np

    max_samples = int(max_seconds * SAMPLE_RATE)
    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks: list[Any] = []
    total = 0

    def _take(frames: Any) -> None:
        nonlocal total
        for out in frames:
            pcm = out.to_ndarray().reshape(-1)
            total += int(pcm.size)
            if total > max_samples:
                raise AudioTooLongError(f"decoded audio exceeds {max_seconds:g} s")
            chunks.append(pcm)

    # metadata_errors is accepted by PyAV < 19 (pinned in requirements.in, as faster-whisper needs).
    with av.open(io.BytesIO(audio), mode="r", metadata_errors="ignore") as container:
        frames = container.decode(audio=0)
        while True:
            try:
                frame = next(frames)
            except StopIteration:
                break
            except av.error.InvalidDataError:
                continue  # skip a corrupt frame, as faster_whisper.audio.decode_audio does
            _take(resampler.resample(frame))
        _take(resampler.resample(None))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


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


def known_languages(language_map: dict[str, str]) -> list[str]:
    """Every code that `resolve_language` accepts, so that a caller can ask before it sends sound."""
    short = (code for code in _ISO3 if resolve_language(code, language_map) is not None)
    return sorted({*language_map, *short})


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
            num_workers=1,
        )
        _warm_up(model)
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


def _one_second_of_silence() -> Any:
    import numpy as np

    return np.zeros(SAMPLE_RATE, dtype=np.float32)


def _warm_up(model: Any) -> None:
    """Run one short deterministic decode before reporting ready, so the first caller does not pay
    for CPU kernel selection, buffer allocation and page-in of the int8 weights."""
    try:
        language = _state["language_map"].get("eng", "en")
        started = time.monotonic()
        segments, _ = model.transcribe(
            _one_second_of_silence(),
            language=language,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            without_timestamps=True,
            condition_on_previous_text=False,
            max_new_tokens=4,
            vad_filter=False,
        )
        for _ in segments:
            pass
        warmup_ms = round((time.monotonic() - started) * 1000.0, 1)
        _state["warmup_ms"] = warmup_ms
        log.info("warm-up decode took %.1fs", warmup_ms / 1000.0)
    except Exception as exc:  # a failed warm-up never blocks serving
        log.warning("warm-up skipped: %s", type(exc).__name__)


def _is_near_digital_silence(pcm: Any) -> tuple[bool, float]:
    """Return (is_silent, duration_seconds) when PCM float32 array is empty or below digital silence."""
    if isinstance(pcm, (bytes, bytearray, memoryview, str)):
        return False, 0.0
    size_attr = getattr(pcm, "size", None)
    if isinstance(size_attr, int):
        n_samples = size_attr
    else:
        try:
            n_samples = len(pcm)
        except TypeError:
            return False, 0.0
    if n_samples <= 0:
        return True, 0.0
    duration = round(n_samples / float(SAMPLE_RATE), 2)
    try:
        peak = float(max(abs(float(pcm.max())), abs(float(pcm.min()))))
    except AttributeError:
        try:
            peak = max((abs(float(x)) for x in pcm), default=0.0)
        except (TypeError, ValueError):
            return False, 0.0
    return peak < SILENCE_PEAK_THRESHOLD, duration


def transcribe(
    audio: bytes, language: str, time_limit_seconds: float = MAX_DECODE_SECONDS
) -> dict[str, Any]:
    started = time.monotonic()
    pcm = decode_audio_bounded(audio)
    is_silent, silent_duration = _is_near_digital_silence(pcm)
    if is_silent:
        decode_ms = round((time.monotonic() - started) * 1000.0, 1)
        with _lock:
            _state["completed_requests"] = int(_state["completed_requests"]) + 1
            _state["silence_fast_bypasses"] = int(_state["silence_fast_bypasses"]) + 1
            _state["total_decode_ms"] = float(_state["total_decode_ms"]) + decode_ms
            _state["total_bypass_ms"] = float(_state["total_bypass_ms"]) + decode_ms
        return {
            "text": "",
            "language": language,
            "duration_seconds": silent_duration,
            "decode_ms": decode_ms,
            "beam_size": BEAM_SIZE,
            "cpu_threads": CPU_THREADS,
            "segments": 0,
            "segment_signals": [],
            "no_speech_prob": 1.0,
            "avg_logprob": 0.0,
            "compression_ratio": 0.0,
            "fast_silence_bypass": True,
        }

    _check_time_limit(started, time_limit_seconds, 0)
    model = _state["model"]
    # December 2026 CTranslate2 CPU tuning: disable unused timestamp tokens, single deterministic
    # temperature=0.0 / best_of=1 pass (eliminates 6x fallback retry cascades), bounded decoder
    # tokens, aligned Whisper thresholds, and tight conversational Silero VAD.
    segments, info = model.transcribe(
        pcm,
        language=language,
        beam_size=BEAM_SIZE,
        best_of=1,
        temperature=0.0,
        without_timestamps=True,
        max_new_tokens=MAX_NEW_TOKENS,
        no_speech_threshold=0.6,
        compression_ratio_threshold=2.4,
        log_prob_threshold=-1.0,
        vad_filter=True,
        vad_parameters={
            "min_silence_duration_ms": VAD_MIN_SILENCE_MS,
            "speech_pad_ms": VAD_SPEECH_PAD_MS,
        },
        condition_on_previous_text=False,
    )
    seg_signals: list[dict[str, Any]] = []
    for seg in segments:
        seg_signals.append(
            {
                "text": seg.text.strip(),
                "no_speech_prob": round(float(seg.no_speech_prob), 4),
                "avg_logprob": round(float(seg.avg_logprob), 4),
                "compression_ratio": round(float(seg.compression_ratio), 4),
            }
        )
        # Segments are decoded lazily: stopping here means that no further one is decoded.
        _check_time_limit(started, time_limit_seconds, len(seg_signals))
    decode_ms = round((time.monotonic() - started) * 1000.0, 1)
    with _lock:
        _state["completed_requests"] = int(_state["completed_requests"]) + 1
        _state["speech_decode_requests"] = int(_state["speech_decode_requests"]) + 1
        _state["total_decode_ms"] = float(_state["total_decode_ms"]) + decode_ms
        _state["total_speech_decode_ms"] = float(_state["total_speech_decode_ms"]) + decode_ms
    return {
        "text": " ".join(str(s["text"]) for s in seg_signals if s["text"]),
        "language": language,
        "duration_seconds": round(float(info.duration), 2),
        "decode_ms": decode_ms,
        "beam_size": BEAM_SIZE,
        "cpu_threads": CPU_THREADS,
        "segments": len(seg_signals),
        # Each segment's Whisper signals, so the runtime's hallucination guard judges every segment
        # and a clean segment can never hide an unreliable one.
        "segment_signals": seg_signals,
        # Worst-case aggregates, kept for older clients: any bad segment makes these fail the guard.
        "no_speech_prob": max((s["no_speech_prob"] for s in seg_signals), default=0.0),
        "avg_logprob": min((s["avg_logprob"] for s in seg_signals), default=0.0),
        "compression_ratio": max((s["compression_ratio"] for s in seg_signals), default=0.0),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ssra-asr"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        return  # no access log: requests may carry personal speech

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            log.info("client disconnected before ASR response status=%d was written", status)

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/healthz":
            self._json(404, {"error": "not_found"})
            return
        with _lock:
            model_loaded = _state["model"] is not None
            completed = int(_state["completed_requests"])
            speech_requests = int(_state["speech_decode_requests"])
            total_decode_ms = float(_state["total_decode_ms"])
            total_speech_ms = float(_state["total_speech_decode_ms"])
            silence_bypasses = int(_state["silence_fast_bypasses"])
            total_bypass_ms = float(_state["total_bypass_ms"])
            warmup_ms = _state["warmup_ms"]
            time_limit_stops = int(_state["time_limit_stops"])
        if model_loaded:
            avg_decode_ms = round(total_decode_ms / completed, 1) if completed > 0 else 0.0
            avg_speech_decode_ms = (
                round(total_speech_ms / speech_requests, 1) if speech_requests > 0 else 0.0
            )
            avg_bypass_ms = (
                round(total_bypass_ms / silence_bypasses, 1) if silence_bypasses > 0 else 0.0
            )
            self._json(
                200,
                {
                    "status": "ok",
                    "model": MODEL_ID,
                    "revision": REVISION,
                    "languages": known_languages(_state["language_map"]),
                    "beam_size": BEAM_SIZE,
                    "max_new_tokens": MAX_NEW_TOKENS,
                    "cpu_threads": CPU_THREADS,
                    "warmup_ms": warmup_ms,
                    "completed_requests": completed,
                    "speech_decode_requests": speech_requests,
                    "silence_fast_bypasses": silence_bypasses,
                    "time_limit_stops": time_limit_stops,
                    "avg_speech_decode_ms": avg_speech_decode_ms,
                    "avg_bypass_ms": avg_bypass_ms,
                    "avg_decode_ms": avg_decode_ms,
                },
            )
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
        query = parse_qs(url.query)
        requested = (query.get("language") or [""])[0]
        time_limit = resolve_time_limit((query.get("timeout_seconds") or [""])[0])
        language = resolve_language(requested, _state["language_map"])
        if language is None:
            self._json(422, {"error": "language_not_supported", "language": requested[:16]})
            return
        audio = self.rfile.read(length)
        if not _busy.acquire(blocking=False):
            self._json(503, {"error": "busy"})
            return
        # Release the slot before replying, so a client's next request never sees a stale "busy".
        try:
            status, payload = HTTPStatus.OK, transcribe(audio, language, time_limit)
        except AudioTooLongError:
            status, payload = 413, {"error": "audio_too_long", "max_seconds": MAX_AUDIO_SECONDS}
        except TimeLimitError:
            status, payload = HTTPStatus.GATEWAY_TIMEOUT, {"error": "time_limit_exceeded"}
        except Exception as exc:
            log.warning("transcribe failed: %s", type(exc).__name__)
            status, payload = 500, {"error": "transcription_failed"}
        finally:
            _busy.release()
        self._json(status, payload)


def main() -> None:
    threading.Thread(target=_load_model, name="asr-load", daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log.info("listening on %s:%d (model loading in background)", HOST, PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
