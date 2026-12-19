"""CPU text-to-speech server for Orpheus-3B Multilingual Q4_K_M GGUF + SNAC 24 kHz ONNX (ADR-039).

Runs in `/opt/asr-venv` (reusing pinned CPU `onnxruntime` and `numpy`; zero PyTorch/CUDA wheels)
and binds to loopback only. Talks to the co-located CPU `llama-server` (`127.0.0.1:8005`) loading
`mradermacher/orpheus-3b-tts-multilingual-GGUF` (`orpheus-3b-tts-multilingual.Q4_K_M.gguf`) to
generate SNAC audio tokens, then decodes them into 24 kHz mono 16-bit PCM WAV bytes via the
SHA-256-pinned `onnx-community/snac_24khz-ONNX` (`onnx/decoder_model.onnx`) CPU vocoder.

Configuration (environment):
    SSRA_TTS_HOST                 127.0.0.1 (default; loopback only)
    SSRA_TTS_PORT                 8004 (default)
    SSRA_TTS_LLAMA_HOST           127.0.0.1 (default; loopback only)
    SSRA_TTS_LLAMA_PORT           8005 (default)
    SSRA_TTS_SNAC_ONNX_PATH       /opt/models/snac_24khz_decoder.onnx (default)
    SSRA_TTS_CPU_THREADS          auto (min(4, vCPUs))
    SSRA_TTS_MAX_TOKENS           auto (700 on <=2 vCPUs, 1200 on >2 vCPUs)
    SSRA_TTS_LLAMA_TIMEOUT_SECONDS 22 (default)
    SSRA_TTS_MAX_BODY_BYTES       65536 (default)
    SSRA_TTS_MAX_CHARS            480 (default)

Endpoints:
    GET  /healthz                 200 once SNAC ONNX is loaded AND llama-server /health is 200
    POST /v1/synthesize           JSON {text, language, voice?} -> audio/wav (24 kHz 16-bit mono)
                                  Returns 422 on unmapped locale, 503 while loading or busy.
"""

from __future__ import annotations

import datetime
import http.client
import io
import json
import logging
import math
import os
import re
import struct
import threading
import time
import wave
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


class _TtsJsonFormatter(logging.Formatter):
    """Single-line JSON formatter for Orpheus TTS structured logs (never logs raw text/audio)."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": datetime.datetime.fromtimestamp(
                    record.created, tz=datetime.UTC
                ).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "service": "ssra-tts-orpheus",
                "message": record.getMessage(),
            }
        )


_tts_handler = logging.StreamHandler()
_tts_handler.setFormatter(_TtsJsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_tts_handler], force=True)
log = logging.getLogger("ssra-tts")

# Exact special token IDs from Sunbird/orpheus-3b-tts-multilingual model card & tokenizer_config.json
BOS_TOKEN = 128000
END_OF_TEXT = 128009
CUSTOM_TOKEN_BASE = 128256
START_OF_SPEECH = 128257  # <custom_token_1>
END_OF_SPEECH = 128258  # <custom_token_2>
START_OF_HUMAN = 128259  # <custom_token_3>
END_OF_HUMAN = 128260  # <custom_token_4>
START_OF_AI = 128261  # <custom_token_5>
END_OF_AI = 128262  # <custom_token_6>
AUDIO_TOKEN_LO = 128266  # <custom_token_10>
AUDIO_TOKEN_HI = AUDIO_TOKEN_LO + 7 * 4096  # 156938 (exclusive)
SNAC_SAMPLE_RATE = 24000
SNAC_CODEBOOK_MAX = 4095
_CUSTOM_TOKEN_RE = re.compile(r"<custom_token_(\d+)>")

ORPHEUS_REPO = os.environ.get("ORPHEUS_REPO", "mradermacher/orpheus-3b-tts-multilingual-GGUF")
ORPHEUS_REVISION = os.environ.get("ORPHEUS_REVISION", "c3f6b05d876c51cc9e2321d705e9a856b26304cc")
SNAC_ONNX_PATH = os.environ.get("SSRA_TTS_SNAC_ONNX_PATH", "/opt/models/snac_24khz_decoder.onnx")
HOST = os.environ.get("SSRA_TTS_HOST", "127.0.0.1")
PORT = int(os.environ.get("SSRA_TTS_PORT", "8004"))
LLAMA_HOST = os.environ.get("SSRA_TTS_LLAMA_HOST", "127.0.0.1")
LLAMA_PORT = int(os.environ.get("SSRA_TTS_LLAMA_PORT", "8005"))
MAX_BODY_BYTES = max(1024, int(os.environ.get("SSRA_TTS_MAX_BODY_BYTES", "65536")))
MAX_TTS_CHARS = max(32, int(os.environ.get("SSRA_TTS_MAX_CHARS", "480")))
LLAMA_TIMEOUT_SECONDS = max(2.0, float(os.environ.get("SSRA_TTS_LLAMA_TIMEOUT_SECONDS", "22.0")))


def _resolve_cpu_threads(raw: str | None) -> int:
    val = (raw or "").strip().lower()
    if not val or val == "auto":
        cpus = os.cpu_count() or 2
        return max(1, min(4, cpus))
    return max(1, int(val))


def _resolve_max_tokens(raw: str | None, cpu_threads: int) -> int:
    val = (raw or "").strip().lower()
    if not val or val == "auto":
        return 700 if cpu_threads <= 2 else 1200
    return max(140, min(2048, int(val)))


CPU_THREADS = _resolve_cpu_threads(os.environ.get("SSRA_TTS_CPU_THREADS"))
MAX_TOKENS_CAP = _resolve_max_tokens(os.environ.get("SSRA_TTS_MAX_TOKENS"), CPU_THREADS)

# Exact speaker IDs verified from Sunbird/orpheus-3b-tts-multilingual model card.
# Stored as a static dict mapping to constant strings so HTTP response headers never carry tainted input.
ALLOWED_CHECKPOINT_SPEAKERS: dict[str, str] = {
    speaker: speaker
    for speaker in (
        "salt_eng_0001",
        "salt_eng_0002",
        "salt_eng_0003",
        "salt_ach_0001",
        "waxal_ach_0001",
        "waxal_ach_0005",
        "waxal_ach_0006",
        "waxal_ach_0008",
        "waxal_swa_0006",
        "waxal_swa_0007",
        "salt_lug_0001",
        "salt_nyn_0001",
        "salt_teo_0001",
        "slr129_lin_0001",
        "waxal_luo_0001",
    )
}

SSRA_VOICE_TO_ORPHEUS_SPEAKER: dict[str, str] = {
    "ssra_eng_0001": "salt_eng_0001",
    "ssra_eng_0002": "salt_eng_0002",
    "ssra_eng_0003": "salt_eng_0003",
}

DEFAULT_SPEAKER_BY_LOCALE: dict[str, str] = {
    "en": "salt_eng_0001",
    "eng": "salt_eng_0001",
    "ach": "salt_ach_0001",
    "sw": "waxal_swa_0006",
    "swa": "waxal_swa_0006",
}


def resolve_orpheus_speaker(language: str, voice: str | None = None) -> str | None:
    """Resolve an SSRA locale/voice pair to a verified constant Orpheus speaker_id, or None if unmapped."""
    raw_voice = (voice or "").strip()
    if raw_voice in ALLOWED_CHECKPOINT_SPEAKERS:
        return ALLOWED_CHECKPOINT_SPEAKERS[raw_voice]
    if raw_voice in SSRA_VOICE_TO_ORPHEUS_SPEAKER:
        return SSRA_VOICE_TO_ORPHEUS_SPEAKER[raw_voice]
    lang = (language or "").strip().lower().split("-", 1)[0]
    return DEFAULT_SPEAKER_BY_LOCALE.get(lang)


def build_prompt_token_ids(text_token_ids: list[int]) -> list[int]:
    """Assemble the exact Orpheus-3B Sunbird training prompt: [SOH, BOS, *text_ids, EOT, EOH]."""
    cleaned = [int(t) for t in text_token_ids if isinstance(t, int) and not isinstance(t, bool)]
    if cleaned and cleaned[0] == BOS_TOKEN:
        cleaned = cleaned[1:]
    return [START_OF_HUMAN, BOS_TOKEN, *cleaned, END_OF_TEXT, END_OF_HUMAN]


def extract_audio_tokens(completion_payload: dict[str, Any]) -> list[int]:
    """Extract SNAC codebook tokens after the final START_OF_SPEECH from llama-server /completion."""
    raw_tokens: list[int] = []
    tokens_field = completion_payload.get("tokens")
    if isinstance(tokens_field, list) and tokens_field:
        raw_tokens = [
            int(t) for t in tokens_field if isinstance(t, int) and not isinstance(t, bool)
        ]
    else:
        content = str(completion_payload.get("content") or "")
        raw_tokens = [
            CUSTOM_TOKEN_BASE + int(m.group(1)) for m in _CUSTOM_TOKEN_RE.finditer(content)
        ]

    if not raw_tokens:
        return []

    last_sos = -1
    for idx, tok in enumerate(raw_tokens):
        if tok == START_OF_SPEECH:
            last_sos = idx
    sliced = raw_tokens[last_sos + 1 :] if last_sos >= 0 else raw_tokens

    audio_only: list[int] = []
    for tok in sliced:
        if tok in (END_OF_SPEECH, END_OF_AI):
            break
        if AUDIO_TOKEN_LO <= tok < AUDIO_TOKEN_HI:
            audio_only.append(tok - AUDIO_TOKEN_LO)
    return audio_only


def redistribute_snac_codes(audio_codes: list[int]) -> tuple[list[int], list[int], list[int]]:
    """De-interleave 7-token Orpheus frames into the 3 hierarchical SNAC 24 kHz codebook layers."""
    n_frames = len(audio_codes) // 7
    if n_frames <= 0:
        return [], [], []
    layer_1: list[int] = []
    layer_2: list[int] = []
    layer_3: list[int] = []

    def _clamp(val: int) -> int:
        return max(0, min(SNAC_CODEBOOK_MAX, val))

    for i in range(n_frames):
        base = 7 * i
        layer_1.append(_clamp(audio_codes[base]))
        layer_2.append(_clamp(audio_codes[base + 1] - 4096))
        layer_3.append(_clamp(audio_codes[base + 2] - 2 * 4096))
        layer_3.append(_clamp(audio_codes[base + 3] - 3 * 4096))
        layer_2.append(_clamp(audio_codes[base + 4] - 4 * 4096))
        layer_3.append(_clamp(audio_codes[base + 5] - 5 * 4096))
        layer_3.append(_clamp(audio_codes[base + 6] - 6 * 4096))
    return layer_1, layer_2, layer_3


def compute_max_predict_tokens(text: str, *, max_tokens_cap: int = MAX_TOKENS_CAP) -> int:
    """Scale Orpheus n_predict cleanly to text length (multiple of 7) within the configured cap."""
    estimated = min(max_tokens_cap, max(168, len(text) * 8 + 168))
    return max(7, (estimated // 7) * 7)


def _flatten_floats(obj: Any) -> list[float]:
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        return [float(obj)]
    if hasattr(obj, "tolist"):
        return _flatten_floats(obj.tolist())
    out: list[float] = []
    if isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_flatten_floats(item))
    return out


def pcm_float32_to_wav_bytes(samples: Any, *, sample_rate: int = SNAC_SAMPLE_RATE) -> bytes:
    """Encode float32 [-1.0, 1.0] mono audio samples into a 16-bit little-endian RIFF/WAVE clip."""
    try:
        import numpy as np

        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
        clipped = np.clip(arr, -1.0, 1.0)
        raw_pcm = (clipped * 32767.0).astype("<i2").tobytes()
    except ModuleNotFoundError:
        flat = _flatten_floats(samples)
        ints: list[int] = []
        for val in flat:
            if math.isnan(val):
                clamped = 0.0
            elif math.isinf(val):
                clamped = 1.0 if val > 0 else -1.0
            else:
                clamped = max(-1.0, min(1.0, val))
            ints.append(int(clamped * 32767.0))
        raw_pcm = struct.pack(f"<{len(ints)}h", *ints) if ints else b""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(raw_pcm)
    return buf.getvalue()


def _is_loopback_host(host: str) -> bool:
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


def _llama_request_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    host: str = LLAMA_HOST,
    port: int = LLAMA_PORT,
    timeout: float = LLAMA_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, Any]]:
    """Send a loopback-only HTTP request to the co-located Orpheus llama-server."""
    if not _is_loopback_host(host):
        raise ValueError("SSRA_TTS_LLAMA_HOST must be a loopback address")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(8 * 1024 * 1024)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            parsed = {}
        return resp.status, parsed if isinstance(parsed, dict) else {}
    finally:
        conn.close()


_lock = threading.Lock()
_synth_lock = threading.Lock()
_state: dict[str, Any] = {"snac": None, "error": None}


def _load_snac_model() -> None:
    try:
        import onnxruntime as ort

        model_path = Path(SNAC_ONNX_PATH)
        if not model_path.is_file():
            raise FileNotFoundError(f"SNAC ONNX decoder missing at {model_path}")
        started = time.monotonic()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = CPU_THREADS
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(
            str(model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        with _lock:
            _state["snac"] = session
            _state["error"] = None
        log.info(
            "SNAC 24kHz ONNX decoder loaded path=%s threads=%d in %.2fs",
            model_path,
            CPU_THREADS,
            time.monotonic() - started,
        )
    except Exception as exc:
        with _lock:
            _state["error"] = type(exc).__name__
        log.error("SNAC ONNX decoder unavailable: %s", type(exc).__name__)


def decode_snac_codes_to_wav(
    audio_codes: list[int],
    *,
    snac_session: Any,
) -> tuple[bytes, int]:
    """Decode SNAC audio codes into 24 kHz WAV bytes via the CPU ONNX Runtime session."""
    l1, l2, l3 = redistribute_snac_codes(audio_codes)
    if not l1:
        raise ValueError("no_audio_frames_generated")
    try:
        import numpy as np

        feeds: dict[str, Any] = {
            "audio_codes.0": np.asarray([l1], dtype=np.int64),
            "audio_codes.1": np.asarray([l2], dtype=np.int64),
            "audio_codes.2": np.asarray([l3], dtype=np.int64),
        }
    except ModuleNotFoundError:
        feeds = {
            "audio_codes.0": [l1],
            "audio_codes.1": [l2],
            "audio_codes.2": [l3],
        }
    outputs = snac_session.run(["audio_values"], feeds)
    wav_bytes = pcm_float32_to_wav_bytes(outputs[0], sample_rate=SNAC_SAMPLE_RATE)
    return wav_bytes, len(l1)


def synthesize_speech(
    text: str,
    *,
    speaker_id: str,
    snac_session: Any | None = None,
    llama_requester: Any | None = None,
    max_tokens_cap: int = MAX_TOKENS_CAP,
) -> tuple[bytes, int]:
    """Run full Orpheus-3B GGUF tokenization, token generation, and SNAC 24 kHz ONNX decoding."""
    session = snac_session if snac_session is not None else _state["snac"]
    if session is None:
        raise RuntimeError("snac_decoder_not_loaded")
    requester = _llama_request_json if llama_requester is None else llama_requester

    tagged = f"{speaker_id}: {text}"
    tok_status, tok_body = requester(
        "POST",
        "/tokenize",
        {"content": tagged, "add_special": False, "parse_special": False},
    )
    if tok_status != 200 or not isinstance(tok_body.get("tokens"), list):
        raise RuntimeError(f"orpheus_tokenize_failed:{tok_status}")

    prompt_ids = build_prompt_token_ids(tok_body["tokens"])
    n_predict = compute_max_predict_tokens(text, max_tokens_cap=max_tokens_cap)
    comp_status, comp_body = requester(
        "POST",
        "/completion",
        {
            "prompt": prompt_ids,
            "n_predict": n_predict,
            "temperature": 0.6,
            "top_p": 0.95,
            "repeat_penalty": 1.1,
            "return_tokens": True,
            "cache_prompt": False,
            "stop": ["<custom_token_2>", "<custom_token_6>"],
        },
    )
    if comp_status != 200:
        raise RuntimeError(f"orpheus_completion_failed:{comp_status}")

    if _completion_hit_token_limit(comp_body):
        raise RuntimeError("orpheus_completion_truncated")

    audio_codes = extract_audio_tokens(comp_body)
    return decode_snac_codes_to_wav(audio_codes, snac_session=session)


def _completion_hit_token_limit(completion_payload: dict[str, Any]) -> bool:
    """Return True when llama-server exhausted n_predict before emitting a speech terminator."""
    hit_limit = (
        completion_payload.get("stopped_limit") is True
        or str(completion_payload.get("stop_type") or "").strip().lower() == "limit"
    )
    if not hit_limit:
        return False
    if (
        completion_payload.get("stopped_eos") is True
        or completion_payload.get("stopped_word") is True
    ):
        return False
    tokens_field = completion_payload.get("tokens")
    if isinstance(tokens_field, list) and any(
        tok in (END_OF_SPEECH, END_OF_AI) for tok in tokens_field
    ):
        return False
    content = str(completion_payload.get("content") or "")
    return "<custom_token_2>" not in content and "<custom_token_6>" not in content


def _llama_is_ready() -> bool:
    try:
        status, _ = _llama_request_json("GET", "/health", timeout=2.0)
        return status == 200
    except Exception:
        return False


class Handler(BaseHTTPRequestHandler):
    server_version = "ssra-tts-orpheus"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        return  # no access log: requests may carry taxpayer speech text

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            log.info("client disconnected before TTS JSON status=%d", status)

    def _wav(self, wav_bytes: bytes, *, speaker_id: str, frames: int, elapsed_ms: float) -> None:
        safe_speaker = ALLOWED_CHECKPOINT_SPEAKERS.get(speaker_id, "unknown")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav_bytes)))
            self.send_header("X-SSRA-TTS-Speaker", safe_speaker)
            self.send_header("X-SSRA-TTS-Frames", str(int(frames)))
            self.send_header("X-SSRA-TTS-Latency-Ms", f"{float(elapsed_ms):.1f}")
            self.end_headers()
            self.wfile.write(wav_bytes)
        except (BrokenPipeError, ConnectionResetError):
            log.info("client disconnected before TTS WAV body was written")

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/healthz":
            self._json(404, {"error": "not_found"})
            return
        snac_ok = _state["snac"] is not None
        llama_ok = _llama_is_ready() if snac_ok else False
        if snac_ok and llama_ok:
            self._json(
                200,
                {
                    "status": "ok",
                    "model": ORPHEUS_REPO,
                    "revision": ORPHEUS_REVISION,
                    "quantization": "Q4_K_M",
                    "vocoder": "snac_24khz_onnx",
                    "cpu_threads": CPU_THREADS,
                    "max_tokens_cap": MAX_TOKENS_CAP,
                },
            )
            return
        self._json(
            503,
            {
                "status": "loading",
                "snac_ready": snac_ok,
                "llama_ready": llama_ok,
                "error": _state["error"],
            },
        )

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/v1/synthesize":
            self._json(404, {"error": "not_found"})
            return
        if _state["snac"] is None:
            self._json(503, {"error": "model_loading"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "invalid_content_length"})
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > MAX_BODY_BYTES else 400,
                {"error": "body_size_out_of_range"},
            )
            return
        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._json(400, {"error": "invalid_json"})
            return
        if not isinstance(payload, dict):
            self._json(400, {"error": "json_object_required"})
            return

        raw_text = str(payload.get("text") or "").replace("\x00", "")
        text = raw_text.encode("utf-8", errors="ignore").decode("utf-8").strip()
        if not text:
            self._json(400, {"error": "empty_text"})
            return
        if len(text) > MAX_TTS_CHARS:
            self._json(422, {"error": "text_too_long_for_orpheus"})
            return
        language = str(payload.get("language") or "en")
        voice = payload.get("voice")
        speaker_id = resolve_orpheus_speaker(language, str(voice) if voice is not None else None)
        if speaker_id is None:
            self._json(422, {"error": "unsupported_language_for_orpheus"})
            return

        if not _synth_lock.acquire(blocking=False):
            self._json(503, {"error": "busy"})
            return
        started = time.monotonic()
        try:
            wav_bytes, frames = synthesize_speech(text, speaker_id=speaker_id)
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._wav(wav_bytes, speaker_id=speaker_id, frames=frames, elapsed_ms=elapsed_ms)
        except Exception as exc:
            log.warning("orpheus synthesis failed: %s", type(exc).__name__)
            self._json(503, {"error": type(exc).__name__})
        finally:
            _synth_lock.release()


def main() -> None:
    threading.Thread(target=_load_snac_model, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log.info(
        "listening on %s:%d (llama=%s:%d, snac=%s, threads=%d, max_tokens=%d)",
        HOST,
        PORT,
        LLAMA_HOST,
        LLAMA_PORT,
        SNAC_ONNX_PATH,
        CPU_THREADS,
        MAX_TOKENS_CAP,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
