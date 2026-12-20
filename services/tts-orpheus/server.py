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
    SSRA_TTS_CHUNK_MAX_CHARS      180 (default; sentence-boundary chunking with cross-fade)
    SSRA_TTS_LLAMA_TIMEOUT_SECONDS 32 (default)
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
LLAMA_TIMEOUT_SECONDS = max(3.0, float(os.environ.get("SSRA_TTS_LLAMA_TIMEOUT_SECONDS", "32.0")))
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=,)\s+")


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


def _resolve_chunk_max_chars(raw: str | None, max_tokens_cap: int) -> int:
    """Bind chunk length to the token cap so 2-vCPU 700-token chunks (~8.4 s SNAC) never truncate."""
    val = (raw or "").strip().lower()
    if not val or val == "auto":
        return min(MAX_TTS_CHARS, 110 if max_tokens_cap <= 700 else 180)
    return max(48, min(MAX_TTS_CHARS, int(val)))


def _detect_available_vcpus() -> int:
    """Detect effective container/process vCPUs via CPU affinity and cgroup quotas (matching nproc)."""
    bounds: list[int] = []
    if hasattr(os, "sched_getaffinity"):
        try:
            aff = len(os.sched_getaffinity(0))
            if aff > 0:
                bounds.append(aff)
        except OSError:
            pass
    try:
        cg2 = Path("/sys/fs/cgroup/cpu.max").read_text(encoding="utf-8").strip().split()
        if len(cg2) == 2 and cg2[0] != "max":
            quota, period = int(cg2[0]), int(cg2[1])
            if quota > 0 and period > 0:
                bounds.append(max(1, quota // period))
    except (OSError, ValueError):
        pass
    try:
        q1 = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text(encoding="utf-8").strip())
        p1 = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text(encoding="utf-8").strip())
        if q1 > 0 and p1 > 0:
            bounds.append(max(1, q1 // p1))
    except (OSError, ValueError):
        pass
    host = os.cpu_count() or 2
    bounds.append(max(1, host))
    return min(bounds)


def _resolve_cpu_max_chars(raw: str | None, available_vcpus: int) -> int:
    """Optional 2-vCPU fast-handoff length cap ('auto' -> 8 chars on <=2 host vCPUs, 0/off otherwise)."""
    val = (raw or "").strip().lower()
    if not val or val in {"0", "off", "false", "none"}:
        return 0
    if val == "auto":
        return 8 if available_vcpus <= 2 else 0
    return max(0, min(MAX_TTS_CHARS, int(val)))


CPU_THREADS = _resolve_cpu_threads(os.environ.get("SSRA_TTS_CPU_THREADS"))
HOST_VCPUS = _detect_available_vcpus()
MAX_TOKENS_CAP = _resolve_max_tokens(os.environ.get("SSRA_TTS_MAX_TOKENS"), CPU_THREADS)
CHUNK_MAX_CHARS = _resolve_chunk_max_chars(
    os.environ.get("SSRA_TTS_CHUNK_MAX_CHARS"), MAX_TOKENS_CAP
)
ORPHEUS_CPU_MAX_CHARS = _resolve_cpu_max_chars(
    os.environ.get("SSRA_ORPHEUS_2VCPU_MAX_CHARS"), HOST_VCPUS
)
MIN_OUTPUT_RMS = max(0.0, float(os.environ.get("SSRA_TTS_MIN_RMS", "0.015")))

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


def _split_long_unit_on_words(unit: str, max_chars: int) -> list[str]:
    """Word-boundary fallback (with hard-limit slicing for oversized single words)."""
    words = unit.split()
    if not words:
        return []
    out: list[str] = []
    buf = ""
    for word in words:
        if len(word) > max_chars:
            if buf:
                out.append(buf)
                buf = ""
            for idx in range(0, len(word), max_chars):
                out.append(word[idx : idx + max_chars])
            continue
        if not buf:
            buf = word
        elif len(buf) + 1 + len(word) <= max_chars:
            buf = f"{buf} {word}"
        else:
            out.append(buf)
            buf = word
    if buf:
        out.append(buf)
    return out


def split_tts_chunks(text: str, *, max_chars: int = CHUNK_MAX_CHARS) -> list[str]:
    """Split speech text on sentence, clause, and word boundaries so CPU KV cache stays compact."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    raw_sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
    units: list[str] = []
    for sentence in raw_sentences:
        if len(sentence) <= max_chars:
            units.append(sentence)
            continue
        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(sentence) if c.strip()]
        buf = ""
        for clause in clauses:
            if len(clause) > max_chars:
                if buf:
                    units.append(buf)
                    buf = ""
                units.extend(_split_long_unit_on_words(clause, max_chars))
            elif not buf:
                buf = clause
            elif len(buf) + 1 + len(clause) <= max_chars:
                buf = f"{buf} {clause}"
            else:
                units.append(buf)
                buf = clause
        if buf:
            units.append(buf)

    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
        elif len(current) + 1 + len(unit) <= max_chars:
            current = f"{current} {unit}"
        else:
            chunks.append(current)
            current = unit
    if current:
        chunks.append(current)
    return chunks


def _polish_pcm_chunk(
    samples: Any,
    *,
    sample_rate: int = SNAC_SAMPLE_RATE,
    edge_fade_ms: float = 5.0,
) -> list[float]:
    """Sanitize NaN/Inf, remove subtle SNAC DC offset, clamp [-1, 1], and apply short edge fades."""
    flat = _flatten_floats(samples)
    if not flat:
        return []
    cleaned: list[float] = []
    for val in flat:
        if math.isnan(val):
            cleaned.append(0.0)
        elif math.isinf(val):
            cleaned.append(1.0 if val > 0 else -1.0)
        else:
            cleaned.append(max(-1.0, min(1.0, val)))
    dc = sum(cleaned) / len(cleaned)
    if abs(dc) > 1e-4:
        cleaned = [max(-1.0, min(1.0, v - dc)) for v in cleaned]
    fade_len = min(len(cleaned) // 4, max(0, int(sample_rate * edge_fade_ms / 1000.0)))
    if fade_len > 1:
        for i in range(fade_len):
            gain = i / float(fade_len)
            cleaned[i] *= gain
            cleaned[-1 - i] *= gain
    return cleaned


def concat_pcm_chunks_with_crossfade(
    chunks_samples: list[Any],
    *,
    sample_rate: int = SNAC_SAMPLE_RATE,
    crossfade_ms: float = 8.0,
    edge_fade_ms: float = 5.0,
) -> list[float]:
    """Join multi-chunk SNAC waveforms with raised-cosine cross-fades and DC/edge polish."""
    polished = [
        _polish_pcm_chunk(chunk, sample_rate=sample_rate, edge_fade_ms=edge_fade_ms)
        for chunk in chunks_samples
    ]
    non_empty = [c for c in polished if c]
    if not non_empty:
        return []
    if len(non_empty) == 1:
        return non_empty[0]

    xfade = max(0, int(sample_rate * crossfade_ms / 1000.0))
    out = list(non_empty[0])
    for nxt in non_empty[1:]:
        overlap = min(xfade, len(out) // 3, len(nxt) // 3)
        if overlap > 1:
            start = len(out) - overlap
            for i in range(overlap):
                phase = (i + 1) / float(overlap + 1)
                w_nxt = 0.5 * (1.0 - math.cos(math.pi * phase))
                w_prev = 1.0 - w_nxt
                out[start + i] = max(-1.0, min(1.0, out[start + i] * w_prev + nxt[i] * w_nxt))
            out.extend(nxt[overlap:])
        else:
            out.extend(nxt)
    return out


def pcm_float32_to_wav_bytes(samples: Any, *, sample_rate: int = SNAC_SAMPLE_RATE) -> bytes:
    """Encode float32 [-1.0, 1.0] mono audio samples into a 16-bit little-endian RIFF/WAVE clip."""
    try:
        import numpy as np

        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
        if arr.size > 0:
            dc = float(np.mean(arr))
            if abs(dc) > 1e-4:
                arr = arr - dc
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


def _first_key_line(raw: str) -> str:
    for line in raw.splitlines():
        cleaned = line.strip()
        if cleaned and not cleaned.startswith("#"):
            return cleaned
    return ""


def _read_llama_api_key() -> str:
    direct = (os.environ.get("SSRA_TTS_LLAMA_API_KEY") or "").strip()
    if direct:
        return _first_key_line(direct)
    key_file = (os.environ.get("SSRA_TTS_LLAMA_API_KEY_FILE") or "").strip()
    if not key_file:
        return ""
    try:
        return _first_key_line(Path(key_file).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("Unable to read SSRA_TTS_LLAMA_API_KEY_FILE: %s", type(exc).__name__)
        return ""


class _LlamaKeepAlivePool:
    """Thread-safe persistent HTTP/1.1 connection to the loopback Orpheus llama-server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None
        self._target: tuple[str, int] | None = None

    def _close_locked(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError as exc:
                log.debug("ignoring llama keep-alive close error: %s", type(exc).__name__)
            self._conn = None
            self._target = None

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        host: str = LLAMA_HOST,
        port: int = LLAMA_PORT,
        timeout: float = LLAMA_TIMEOUT_SECONDS,
    ) -> tuple[int, dict[str, Any]]:
        if not _is_loopback_host(host):
            raise ValueError("SSRA_TTS_LLAMA_HOST must be a loopback address")
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Connection": "keep-alive"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        api_key = _read_llama_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        deadline = time.monotonic() + max(0.5, timeout)
        with self._lock:
            for attempt in range(2):
                remaining = deadline - time.monotonic()
                if remaining <= 0.2:
                    self._close_locked()
                    raise TimeoutError("llama_keepalive_deadline_exceeded")
                reused = self._conn is not None and self._target == (host, port)
                try:
                    if not reused:
                        self._close_locked()
                        self._conn = http.client.HTTPConnection(host, port, timeout=remaining)
                        self._target = (host, port)
                    else:
                        assert self._conn is not None
                        self._conn.timeout = remaining
                        if self._conn.sock is not None:
                            self._conn.sock.settimeout(remaining)
                    self._conn.request(method, path, body=body, headers=headers)
                    resp = self._conn.getresponse()
                    raw = resp.read(8 * 1024 * 1024)
                    if resp.will_close or not resp.isclosed():
                        self._close_locked()
                    try:
                        parsed = json.loads(raw.decode("utf-8")) if raw else {}
                    except ValueError:
                        parsed = {}
                    return resp.status, parsed if isinstance(parsed, dict) else {}
                except (
                    http.client.RemoteDisconnected,
                    http.client.CannotSendRequest,
                    http.client.BadStatusLine,
                    http.client.ResponseNotReady,
                    BrokenPipeError,
                    ConnectionResetError,
                ):
                    self._close_locked()
                    # Only retry once when an already-pooled keep-alive socket went stale.
                    if not reused or attempt == 1:
                        raise
                except Exception:
                    self._close_locked()
                    raise
        raise RuntimeError("llama_keepalive_exhausted")


_llama_pool = _LlamaKeepAlivePool()


def _llama_request_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    host: str = LLAMA_HOST,
    port: int = LLAMA_PORT,
    timeout: float = LLAMA_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, Any]]:
    """Send a loopback-only HTTP/1.1 keep-alive request to the co-located Orpheus llama-server."""
    return _llama_pool.request_json(method, path, payload, host=host, port=port, timeout=timeout)


_lock = threading.Lock()
_synth_lock = threading.Lock()
_state: dict[str, Any] = {
    "snac": None,
    "error": None,
    "snac_warmup_ms": None,
    "completed_requests": 0,
    "failed_requests": 0,
    "total_latency_ms": 0.0,
}


def _warm_up_snac(session: Any) -> float | None:
    """Run one 1-frame dummy SNAC decode at startup so the first real caller avoids ORT cold-start."""
    try:
        started = time.monotonic()
        decode_snac_codes_to_pcm(
            [0, 4096, 2 * 4096, 3 * 4096, 4 * 4096, 5 * 4096, 6 * 4096], snac_session=session
        )
        warmup_ms = round((time.monotonic() - started) * 1000.0, 1)
        log.info("SNAC 24kHz ONNX warm-up complete in %.1fms", warmup_ms)
        return warmup_ms
    except Exception as exc:
        log.warning("SNAC warm-up skipped: %s", type(exc).__name__)
        return None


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
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.enable_cpu_mem_arena = True
        opts.enable_mem_pattern = True
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # December 2026 co-located CPU inference standard: disable active thread-pool spinning so
        # ONNX Runtime yields cores cleanly to co-located llama-server and CTranslate2 ASR.
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
        session = ort.InferenceSession(
            str(model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        warmup_ms = _warm_up_snac(session)
        with _lock:
            _state["snac"] = session
            _state["error"] = None
            _state["snac_warmup_ms"] = warmup_ms
        log.info(
            "SNAC 24kHz ONNX decoder loaded path=%s threads=%d warmup_ms=%s in %.2fs",
            model_path,
            CPU_THREADS,
            warmup_ms,
            time.monotonic() - started,
        )
    except Exception as exc:
        with _lock:
            _state["error"] = type(exc).__name__
        log.error("SNAC ONNX decoder unavailable: %s", type(exc).__name__)


def decode_snac_codes_to_pcm(
    audio_codes: list[int],
    *,
    snac_session: Any,
) -> tuple[Any, int]:
    """Decode SNAC audio codes into float32 PCM samples via the CPU ONNX Runtime session."""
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
    return outputs[0], len(l1)


def decode_snac_codes_to_wav(
    audio_codes: list[int],
    *,
    snac_session: Any,
) -> tuple[bytes, int]:
    """Decode SNAC audio codes into 24 kHz WAV bytes via the CPU ONNX Runtime session."""
    samples, frame_count = decode_snac_codes_to_pcm(audio_codes, snac_session=snac_session)
    wav_bytes = pcm_float32_to_wav_bytes(samples, sample_rate=SNAC_SAMPLE_RATE)
    return wav_bytes, frame_count


def _call_llama_with_timeout(
    requester: Any,
    method: str,
    path: str,
    payload: dict[str, Any],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    if requester is _llama_request_json:
        return requester(method, path, payload, timeout=timeout)
    return requester(method, path, payload)


def _compute_pcm_rms(samples: Any) -> float:
    """Compute float32 PCM RMS energy (0.0..1.0) to reject near-silent Orpheus generations."""
    if hasattr(samples, "size"):
        if int(samples.size) == 0:
            return 0.0
        import numpy as np

        arr = np.asarray(samples, dtype=np.float64).reshape(-1)
        return float(np.sqrt(np.mean(arr * arr)))
    vals = _flatten_floats(samples)
    if not vals:
        return 0.0
    return math.sqrt(sum(v * v for v in vals) / len(vals))


def synthesize_speech_with_metrics(
    text: str,
    *,
    speaker_id: str,
    snac_session: Any | None = None,
    llama_requester: Any | None = None,
    max_tokens_cap: int = MAX_TOKENS_CAP,
    chunk_max_chars: int = CHUNK_MAX_CHARS,
    request_timeout_seconds: float = LLAMA_TIMEOUT_SECONDS,
    min_output_rms: float = MIN_OUTPUT_RMS,
) -> tuple[bytes, int, int, float]:
    """Run punctuation-chunked Orpheus-3B GGUF + SNAC 24 kHz ONNX synthesis with shared deadline."""
    session = snac_session if snac_session is not None else _state["snac"]
    if session is None:
        raise RuntimeError("snac_decoder_not_loaded")
    requester = _llama_request_json if llama_requester is None else llama_requester

    chunks = split_tts_chunks(text, max_chars=chunk_max_chars)
    if not chunks:
        raise ValueError("empty_text")

    deadline = time.monotonic() + max(1.0, request_timeout_seconds)
    pcm_chunks: list[Any] = []
    total_frames = 0
    vocoder_ms = 0.0

    for idx, chunk in enumerate(chunks):
        remaining = deadline - time.monotonic()
        min_budget = 0.5 if idx == 0 else 2.0
        if remaining < min_budget:
            raise TimeoutError("orpheus_chunk_deadline_exceeded")

        tagged = f"{speaker_id}: {chunk}"
        tok_status, tok_body = _call_llama_with_timeout(
            requester,
            "POST",
            "/tokenize",
            {"content": tagged, "add_special": False, "parse_special": False},
            timeout=min(5.0, remaining),
        )
        if tok_status != 200 or not isinstance(tok_body.get("tokens"), list):
            raise RuntimeError(f"orpheus_tokenize_failed:{tok_status}")

        remaining = deadline - time.monotonic()
        if remaining < min_budget:
            raise TimeoutError("orpheus_chunk_deadline_exceeded")

        prompt_ids = build_prompt_token_ids(tok_body["tokens"])
        n_predict = compute_max_predict_tokens(chunk, max_tokens_cap=max_tokens_cap)
        # Reserve 1.5 s headroom for SNAC ONNX decode & WAV encoding inside the request budget.
        completion_timeout = max(0.5, remaining - 1.5)
        comp_status, comp_body = _call_llama_with_timeout(
            requester,
            "POST",
            "/completion",
            {
                "prompt": prompt_ids,
                "n_predict": n_predict,
                "temperature": 0.6,
                "top_p": 0.95,
                "min_p": 0.05,
                "repeat_penalty": 1.1,
                "repeat_last_n": 64,
                "return_tokens": True,
                "cache_prompt": True,
                "stop": ["<custom_token_2>", "<custom_token_6>"],
            },
            timeout=completion_timeout,
        )
        if comp_status != 200:
            raise RuntimeError(f"orpheus_completion_failed:{comp_status}")
        if _completion_hit_token_limit(comp_body):
            raise RuntimeError("orpheus_completion_truncated")
        if time.monotonic() >= deadline:
            raise TimeoutError("orpheus_chunk_deadline_exceeded")

        audio_codes = extract_audio_tokens(comp_body)
        t_voc = time.monotonic()
        chunk_pcm, frame_count = decode_snac_codes_to_pcm(audio_codes, snac_session=session)
        vocoder_ms += (time.monotonic() - t_voc) * 1000.0
        polished_chunk = _polish_pcm_chunk(chunk_pcm, sample_rate=SNAC_SAMPLE_RATE)
        chunk_rms = _compute_pcm_rms(polished_chunk)
        if not math.isfinite(chunk_rms) or chunk_rms < min_output_rms:
            raise RuntimeError(f"orpheus_silent_audio_output:chunk_rms={chunk_rms:.5f}")
        pcm_chunks.append(polished_chunk)
        total_frames += frame_count

    if len(pcm_chunks) == 1:
        final_pcm = pcm_chunks[0]
    else:
        final_pcm = concat_pcm_chunks_with_crossfade(pcm_chunks, sample_rate=SNAC_SAMPLE_RATE)
    rms = _compute_pcm_rms(final_pcm)
    if not math.isfinite(rms) or rms < min_output_rms:
        raise RuntimeError(f"orpheus_silent_audio_output:rms={rms:.5f}")
    wav_bytes = pcm_float32_to_wav_bytes(final_pcm, sample_rate=SNAC_SAMPLE_RATE)
    return wav_bytes, total_frames, len(pcm_chunks), round(vocoder_ms, 1)


def synthesize_speech(
    text: str,
    *,
    speaker_id: str,
    snac_session: Any | None = None,
    llama_requester: Any | None = None,
    max_tokens_cap: int = MAX_TOKENS_CAP,
) -> tuple[bytes, int]:
    """Run full Orpheus-3B GGUF tokenization, token generation, and SNAC 24 kHz ONNX decoding."""
    wav_bytes, frames, _, _ = synthesize_speech_with_metrics(
        text,
        speaker_id=speaker_id,
        snac_session=snac_session,
        llama_requester=llama_requester,
        max_tokens_cap=max_tokens_cap,
    )
    return wav_bytes, frames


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
    """Probe llama-server /health on a dedicated short connection so /healthz never blocks on synthesis."""
    if not _is_loopback_host(LLAMA_HOST):
        return False
    conn = http.client.HTTPConnection(LLAMA_HOST, LLAMA_PORT, timeout=2.0)
    try:
        conn.request("GET", "/health")
        resp = conn.getresponse()
        resp.read(4096)
        return resp.status == 200
    except Exception:
        return False
    finally:
        conn.close()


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

    def _wav(
        self,
        wav_bytes: bytes,
        *,
        speaker_id: str,
        frames: int,
        chunks: int,
        vocoder_ms: float,
        elapsed_ms: float,
    ) -> None:
        safe_speaker = ALLOWED_CHECKPOINT_SPEAKERS.get(speaker_id, "unknown")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav_bytes)))
            self.send_header("X-SSRA-TTS-Speaker", safe_speaker)
            self.send_header("X-SSRA-TTS-Frames", str(int(frames)))
            self.send_header("X-SSRA-TTS-Chunks", str(int(chunks)))
            self.send_header("X-SSRA-TTS-Vocoder-Ms", f"{float(vocoder_ms):.1f}")
            self.send_header("X-SSRA-TTS-Latency-Ms", f"{float(elapsed_ms):.1f}")
            self.end_headers()
            self.wfile.write(wav_bytes)
        except (BrokenPipeError, ConnectionResetError):
            log.info("client disconnected before TTS WAV body was written")

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/healthz":
            self._json(404, {"error": "not_found"})
            return
        with _lock:
            snac_ok = _state["snac"] is not None
            completed = int(_state["completed_requests"])
            total_ms = float(_state["total_latency_ms"])
            failed = int(_state["failed_requests"])
            snac_warmup_ms = _state["snac_warmup_ms"]
        llama_ok = _llama_is_ready() if snac_ok else False
        avg_ms = round(total_ms / completed, 1) if completed > 0 else 0.0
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
                    "chunk_max_chars": CHUNK_MAX_CHARS,
                    "cpu_max_chars": ORPHEUS_CPU_MAX_CHARS,
                    "min_output_rms": MIN_OUTPUT_RMS,
                    "snac_warmup_ms": snac_warmup_ms,
                    "completed_requests": completed,
                    "failed_requests": failed,
                    "avg_latency_ms": avg_ms,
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
        if ORPHEUS_CPU_MAX_CHARS > 0 and len(text) > ORPHEUS_CPU_MAX_CHARS:
            self._json(
                503,
                {"error": "orpheus_cpu_budget_exceeded", "max_chars": ORPHEUS_CPU_MAX_CHARS},
            )
            return

        req_timeout = LLAMA_TIMEOUT_SECONDS
        raw_req_timeout = payload.get("timeout_seconds")
        if isinstance(raw_req_timeout, (int, float)) and not isinstance(raw_req_timeout, bool):
            try:
                val = float(raw_req_timeout)
            except OverflowError:
                val = LLAMA_TIMEOUT_SECONDS if raw_req_timeout > 0 else 0.0
            if math.isfinite(val) and val > 0.0:
                req_timeout = max(1.0, min(LLAMA_TIMEOUT_SECONDS, val))

        if not _synth_lock.acquire(blocking=False):
            self._json(503, {"error": "busy"})
            return
        started = time.monotonic()
        result_wav: tuple[bytes, int, int, float, float] | None = None
        err_name: str | None = None
        # Release _synth_lock before writing the HTTP response so slow socket writes never stall callers.
        try:
            wav_bytes, frames, chunks, vocoder_ms = synthesize_speech_with_metrics(
                text, speaker_id=speaker_id, request_timeout_seconds=req_timeout
            )
            elapsed_ms = (time.monotonic() - started) * 1000.0
            with _lock:
                _state["completed_requests"] = int(_state["completed_requests"]) + 1
                _state["total_latency_ms"] = float(_state["total_latency_ms"]) + elapsed_ms
            result_wav = (wav_bytes, frames, chunks, vocoder_ms, elapsed_ms)
        except Exception as exc:
            with _lock:
                _state["failed_requests"] = int(_state["failed_requests"]) + 1
            err_name = type(exc).__name__
            log.warning("orpheus synthesis failed: %s", err_name)
        finally:
            _synth_lock.release()

        if result_wav is not None:
            wav_bytes, frames, chunks, vocoder_ms, elapsed_ms = result_wav
            self._wav(
                wav_bytes,
                speaker_id=speaker_id,
                frames=frames,
                chunks=chunks,
                vocoder_ms=vocoder_ms,
                elapsed_ms=elapsed_ms,
            )
        else:
            self._json(503, {"error": err_name or "synthesis_failed"})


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
