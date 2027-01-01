"""Local CPU Tier-2 Fallback TTS Server — SpeechT5 ONNX (MIT) with Zero New Dependencies (ADR-039).

Serves SHA-256-pinned `Xenova/speecht5_tts` (base `microsoft/speecht5_tts`, MIT):
- `encoder_model_int8.onnx` (87.8 MB)
- `decoder_model_merged_blockwise_int8.onnx` (83.5 MB, made from the FP32 decoder by
  `quantize_decoder.py` while the image is built; the 4-bit one slurs words, ADR-056)
- `decoder_postnet_and_vocoder.onnx` (55.4 MB FP32 HiFi-GAN vocoder)
- `tokenizer.json` (81-token pure character vocabulary — zero GPL `espeak-ng`)
- `speaker_embeddings.bin` (2 KB CMU Arctic float32 x-vector)

Runs inside `/opt/asr-venv` (`onnxruntime`, `numpy`, zero PyTorch/CUDA) on loopback
(`127.0.0.1:8006`) whenever Tier-1 Orpheus-3B GGUF is saturated, exceeds the 2-vCPU budget,
fails the minimum-RMS audio guard, or trips its circuit breaker.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import signal
import struct
import sys
import threading
import time
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


class _JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "service": "ssra-tts-speecht5",
                "message": record.getMessage(),
            },
            ensure_ascii=True,
        )


def _configure_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonLogFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return logging.getLogger("ssra-tts-speecht5")


log = logging.getLogger("ssra-tts-speecht5")

SPEECHT5_REPO = os.environ.get("SPEECHT5_REPO", "Xenova/speecht5_tts")
SPEECHT5_REVISION = os.environ.get("SPEECHT5_REVISION", "1723781b8ce2d02f0400c8337be04ae8ee3d6d56")
SPEECHT5_SPEAKER_ID = "speecht5_cmu_arctic_slt"
MODEL_DIR = Path(os.environ.get("SSRA_SPEECHT5_MODEL_DIR", "/opt/models/speecht5"))
HOST = os.environ.get("SSRA_SPEECHT5_HOST", "127.0.0.1")
PORT = int(os.environ.get("SSRA_SPEECHT5_PORT", "8006"))
MAX_BODY_BYTES = max(1024, int(os.environ.get("SSRA_SPEECHT5_MAX_BODY_BYTES", "65536")))
MAX_TTS_CHARS = max(32, int(os.environ.get("SSRA_SPEECHT5_MAX_CHARS", "480")))
TIMEOUT_SECONDS = max(3.0, float(os.environ.get("SSRA_SPEECHT5_TIMEOUT_SECONDS", "34.0")))
CHUNK_MAX_CHARS = max(40, min(240, int(os.environ.get("SSRA_SPEECHT5_CHUNK_MAX_CHARS", "110"))))
MIN_RAW_RMS = max(0.0, float(os.environ.get("SSRA_SPEECHT5_MIN_RAW_RMS", "0.008")))
MIN_OUTPUT_RMS = max(0.0, float(os.environ.get("SSRA_SPEECHT5_MIN_RMS", "0.015")))
SAMPLE_RATE = 16000
NUM_DECODER_LAYERS = 6
NUM_HEADS = 12
HEAD_DIM = 64
NUM_MEL_BINS = 80
STOP_THRESHOLD = 0.5
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=,)\s+")
_SUPPORTED_LOCALES = frozenset({"en", "en-us", "en-gb", "en-ss", "eng"})
_MAX_CHUNKS_PER_REQUEST = 8

# Map typographic punctuation outside/rare in SpeechT5's 81-char LibriTTS vocab to clean ASCII.
_CHAR_TRANS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": ", ",
        "\u2026": "...",
    }
)

_ONES = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_TENS = (
    "",
    "",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)
_SCALES = ("", "thousand", "million", "billion", "trillion")
_ORDINAL_IRREGULAR = {
    "one": "first",
    "two": "second",
    "three": "third",
    "five": "fifth",
    "eight": "eighth",
    "nine": "ninth",
    "twelve": "twelfth",
}
_ORDINAL_RE = re.compile(r"\b(\d+(?:,\d{3})*)(st|nd|rd|th)\b", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*%")
_PLUS_DIGITS_RE = re.compile(r"\+(\d+)")
_CURRENCY_AMOUNT_RE = re.compile(r"\b(\d+(?:,\d{3})*(?:\.\d+)?)(SSP|USD|EUR|GBP|KES|UGX)\b")
_NUMBER_RE = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?\b")
_STRAY_DIGITS_RE = re.compile(r"\d+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,!?;:\)\]])")
_SPACE_AFTER_OPEN_PUNCT_RE = re.compile(r"([(\[])\s+")

# Expand uppercase SSRA/statutory acronyms into plain English words because SpeechT5's
# LibriTTS-trained character decoder mispronounces all-caps abbreviations and single letters.
_ACRONYM_WORD_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bSSP\b"), "South Sudanese pounds"),
    (re.compile(r"\bUSD\b"), "United States dollars"),
    (re.compile(r"\bPAYE\b"), "pay as you earn"),
    (re.compile(r"\bSSRA\b"), "South Sudan Revenue Authority"),
    (re.compile(r"\bNRA\b"), "National Revenue Authority"),
    (re.compile(r"\bTIN\b"), "tax identification number"),
    (re.compile(r"\bTCC\b"), "tax compliance certificate"),
    (re.compile(r"\bWHT\b"), "withholding tax"),
    (re.compile(r"\bCIF\b"), "cost insurance and freight"),
    (re.compile(r"\bBoSS\b"), "Bank of South Sudan"),
    (re.compile(r"\be-tax\b", re.IGNORECASE), "e tax"),
    (re.compile(r"\bAfrica/Juba\b"), "Africa Juba"),
    (re.compile(r"\bdot gov dot s s\b", re.IGNORECASE), "dot gov dot south sudan"),
)


class _InputValidationError(ValueError):
    """Client-side text validation error mapped to HTTP 422 without tripping circuit breakers."""


_SYMBOL_REPLACEMENTS = (
    ("&", " and "),
    ("%", " percent "),
    ("@", " at "),
    ("#", " number "),
    ("+", " plus "),
    ("=", " equals "),
    ("$", " dollars "),
)


def _int_to_words(n: int) -> str:
    if n < 0:
        return f"minus {_int_to_words(-n)}"
    if n < 20:
        return _ONES[n]
    if n < 100:
        q, r = divmod(n, 10)
        return _TENS[q] if r == 0 else f"{_TENS[q]} {_ONES[r]}"
    if n < 1000:
        q, r = divmod(n, 100)
        return f"{_ONES[q]} hundred" if r == 0 else f"{_ONES[q]} hundred {_int_to_words(r)}"
    parts: list[str] = []
    scale_idx = 0
    rem = n
    while rem > 0 and scale_idx < len(_SCALES):
        rem, chunk = divmod(rem, 1000)
        if chunk:
            words = _int_to_words(chunk)
            scale = _SCALES[scale_idx]
            parts.append(f"{words} {scale}".strip())
        scale_idx += 1
    if rem > 0:
        return " ".join(_ONES[int(ch)] for ch in str(n))
    return " ".join(reversed(parts))


def _digits_to_words(digits: str) -> str:
    return " ".join(_ONES[int(ch)] for ch in digits)


def _ordinal_to_words(n: int) -> str:
    cardinal = _int_to_words(n)
    words = cardinal.split()
    last = words[-1]
    if last in _ORDINAL_IRREGULAR:
        words[-1] = _ORDINAL_IRREGULAR[last]
    elif last.endswith("y"):
        words[-1] = f"{last[:-1]}ieth"
    else:
        words[-1] = f"{last}th"
    return " ".join(words)


def _expand_numeric_token(raw: str) -> str:
    plain = raw.replace(",", "")
    if "." in plain:
        whole, frac = plain.split(".", 1)
        whole_words = (
            _digits_to_words(whole)
            if (len(whole) > 1 and whole.startswith("0")) or len(whole) > 12
            else _int_to_words(int(whole))
        )
        return f"{whole_words} point {_digits_to_words(frac)}"
    if (len(plain) > 1 and plain.startswith("0")) or len(plain) > 12:
        return _digits_to_words(plain)
    return _int_to_words(int(plain))


def normalize_speecht5_text(text: str) -> str:
    """Normalize numbers, symbols, and SSRA acronyms into words SpeechT5 pronounces cleanly."""
    cleaned = _strip_surrogates(text).translate(_CHAR_TRANS)
    cleaned = _PLUS_DIGITS_RE.sub(lambda m: f" plus {_digits_to_words(m.group(1))} ", cleaned)
    cleaned = _PERCENT_RE.sub(lambda m: f" {_expand_numeric_token(m.group(1))} percent ", cleaned)
    cleaned = _ORDINAL_RE.sub(
        lambda m: (
            _ordinal_to_words(int(m.group(1).replace(",", "")))
            if len(m.group(1).replace(",", "")) <= 9
            else _digits_to_words(m.group(1).replace(",", ""))
        ),
        cleaned,
    )
    cleaned = _CURRENCY_AMOUNT_RE.sub(
        lambda m: f"{_expand_numeric_token(m.group(1))} {m.group(2)}", cleaned
    )
    cleaned = _NUMBER_RE.sub(lambda m: _expand_numeric_token(m.group(0)), cleaned)
    for rx, repl in _ACRONYM_WORD_RULES:
        cleaned = rx.sub(repl, cleaned)
    for sym, repl in _SYMBOL_REPLACEMENTS:
        if sym in cleaned:
            cleaned = cleaned.replace(sym, repl)
    cleaned = _STRAY_DIGITS_RE.sub(lambda m: f" {_digits_to_words(m.group(0))} ", cleaned)
    cleaned = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", " ".join(cleaned.split()))
    return _SPACE_AFTER_OPEN_PUNCT_RE.sub(r"\1", cleaned)


def _resolve_cpu_threads(raw: str | None) -> int:
    val = (raw or "").strip().lower()
    if not val or val == "auto":
        cpus = os.cpu_count() or 2
        return max(1, min(4, cpus))
    return max(1, int(val))


CPU_THREADS = _resolve_cpu_threads(os.environ.get("SSRA_SPEECHT5_CPU_THREADS"))

_state: dict[str, Any] = {
    "encoder": None,
    "decoder": None,
    "vocoder": None,
    "vocab": None,
    "speaker": None,
    "error": None,
    "warmup_ms": None,
    "completed_requests": 0,
    "failed_requests": 0,
    "total_latency_ms": 0.0,
}
_lock = threading.Lock()
_synth_lock = threading.Lock()


def is_supported_locale(language: str) -> bool:
    norm = (language or "en").strip().lower().replace("_", "-")
    return norm in _SUPPORTED_LOCALES


def _strip_surrogates(text: str) -> str:
    return "".join(ch for ch in text if not (0xD800 <= ord(ch) <= 0xDFFF))


def _split_long_unit_on_words(unit: str, max_chars: int) -> list[str]:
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
    """Split normalized speech text on sentence, clause, and word boundaries."""
    cleaned = normalize_speecht5_text(text)
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    units: list[str] = []
    for sentence in (s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()):
        if len(sentence) <= max_chars:
            units.append(sentence)
            continue
        for clause in (c.strip() for c in _CLAUSE_SPLIT_RE.split(sentence) if c.strip()):
            if len(clause) <= max_chars:
                units.append(clause)
            else:
                # A piece that stops within a clause needs a comma: without one the model often
                # repeats its last words or does not end (ADR-056).
                *cut, rest = _split_long_unit_on_words(clause, max_chars - 1)
                units.extend([*(f"{piece.rstrip(':')}," for piece in cut), rest])

    chunks: list[str] = []
    buf = ""
    for unit in units:
        if not buf:
            buf = unit
        elif len(buf) + 1 + len(unit) <= max_chars:
            buf = f"{buf} {unit}"
        else:
            chunks.append(buf)
            buf = unit
    if buf:
        chunks.append(buf)
    return chunks


def tokenize_speecht5(text: str, vocab: dict[str, int]) -> list[int]:
    """Encode normalized text using SpeechT5's SentencePiece character vocabulary."""
    cleaned = normalize_speecht5_text(text)
    if not cleaned:
        raise ValueError("empty_text")
    sp_text = "\u2581" + cleaned.replace(" ", "\u2581")
    unk_id = int(vocab.get("<unk>", 3))
    eos_id = int(vocab.get("</s>", 2))
    ids = [int(vocab[ch]) if ch in vocab else unk_id for ch in sp_text]
    ids.append(eos_id)
    return ids


def _compute_pcm_rms(samples: Any) -> float:
    if hasattr(samples, "size"):
        if int(samples.size) == 0:
            return 0.0
        import numpy as np

        arr = np.asarray(samples, dtype=np.float64).reshape(-1)
        return float(np.sqrt(np.mean(arr * arr)))
    vals = list(samples)
    if not vals:
        return 0.0
    return math.sqrt(sum(float(v) * float(v) for v in vals) / len(vals))


def _polish_and_normalize_pcm(
    samples: Any,
    *,
    sample_rate: int = SAMPLE_RATE,
    target_peak: float = 0.8,
    edge_fade_ms: float = 5.0,
    min_raw_rms: float = MIN_RAW_RMS,
) -> tuple[Any, float]:
    """Verify finiteness and raw RMS energy, remove DC offset, peak-normalize, and fade boundaries."""
    fade = max(0, int(sample_rate * edge_fade_ms / 1000.0))
    if hasattr(samples, "shape"):
        import numpy as np

        arr = np.asarray(samples, dtype=np.float32).reshape(-1).copy()
        if arr.size == 0:
            raise RuntimeError("speecht5_empty_audio")
        if not bool(np.all(np.isfinite(arr))):
            raise RuntimeError("speecht5_nonfinite_audio_output")
        arr -= float(np.mean(arr))
        centered_rms = _compute_pcm_rms(arr)
        if not math.isfinite(centered_rms) or centered_rms < min_raw_rms:
            raise RuntimeError(f"speecht5_silent_audio_output:raw_rms={centered_rms:.5f}")
        peak = float(np.max(np.abs(arr)))
        if not math.isfinite(peak) or peak <= 1e-4:
            raise RuntimeError("speecht5_silent_audio_output:zero_peak")
        arr *= target_peak / peak
        n_fade = min(fade, arr.size // 4)
        if n_fade > 1:
            ramp = np.linspace(0.0, 1.0, n_fade, dtype=np.float32)
            arr[:n_fade] *= ramp
            arr[-n_fade:] *= ramp[::-1]
        out_rms = _compute_pcm_rms(arr)
        if not math.isfinite(out_rms):
            raise RuntimeError("speecht5_nonfinite_audio_output")
        return arr, out_rms
    vals = [float(x) for x in samples]
    if not vals:
        raise RuntimeError("speecht5_empty_audio")
    if not all(math.isfinite(v) for v in vals):
        raise RuntimeError("speecht5_nonfinite_audio_output")
    mean = sum(vals) / len(vals)
    vals = [v - mean for v in vals]
    centered_rms = _compute_pcm_rms(vals)
    if not math.isfinite(centered_rms) or centered_rms < min_raw_rms:
        raise RuntimeError(f"speecht5_silent_audio_output:raw_rms={centered_rms:.5f}")
    peak = max(abs(v) for v in vals)
    if not math.isfinite(peak) or peak <= 1e-4:
        raise RuntimeError("speecht5_silent_audio_output:zero_peak")
    scale = target_peak / peak
    vals = [v * scale for v in vals]
    n_fade = min(fade, len(vals) // 4)
    if n_fade > 1:
        denom = float(n_fade - 1)
        for idx in range(n_fade):
            gain = idx / denom
            vals[idx] *= gain
            vals[-(idx + 1)] *= gain
    out_rms = _compute_pcm_rms(vals)
    if not math.isfinite(out_rms):
        raise RuntimeError("speecht5_nonfinite_audio_output")
    return vals, out_rms


def concat_pcm_chunks_with_crossfade(
    chunks: list[Any],
    *,
    sample_rate: int = SAMPLE_RATE,
    crossfade_ms: float = 8.0,
) -> Any:
    if not chunks:
        return []
    if len(chunks) == 1:
        return chunks[0]
    xfade = max(0, int(sample_rate * crossfade_ms / 1000.0))
    if all(hasattr(c, "shape") for c in chunks):
        import numpy as np

        out = np.asarray(chunks[0], dtype=np.float32).reshape(-1)
        for nxt in chunks[1:]:
            arr = np.asarray(nxt, dtype=np.float32).reshape(-1)
            ov = min(xfade, out.size // 4, arr.size // 4)
            if ov > 1:
                t = np.linspace(0.0, math.pi, ov, dtype=np.float32)
                fade_in = 0.5 * (1.0 - np.cos(t))
                fade_out = 1.0 - fade_in
                blended = out[-ov:] * fade_out + arr[:ov] * fade_in
                out = np.concatenate([out[:-ov], blended, arr[ov:]])
            else:
                out = np.concatenate([out, arr])
        return out
    out_list = [float(x) for x in chunks[0]]
    for nxt in chunks[1:]:
        arr_list = [float(x) for x in nxt]
        ov = min(xfade, len(out_list) // 4, len(arr_list) // 4)
        if ov > 1:
            denom = float(ov - 1)
            blended_list: list[float] = []
            for idx in range(ov):
                fade_in = 0.5 * (1.0 - math.cos(math.pi * idx / denom))
                blended_list.append(
                    out_list[len(out_list) - ov + idx] * (1.0 - fade_in) + arr_list[idx] * fade_in
                )
            out_list = out_list[:-ov] + blended_list + arr_list[ov:]
        else:
            out_list.extend(arr_list)
    return out_list


def pcm_float32_to_wav_bytes(samples: Any, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    if hasattr(samples, "shape"):
        import numpy as np

        finite = np.nan_to_num(
            np.asarray(samples, dtype=np.float32).reshape(-1), nan=0.0, posinf=1.0, neginf=-1.0
        )
        clipped = np.clip(finite, -1.0, 1.0)
        pcm_bytes = (clipped * 32767.0).astype("<i2").tobytes()
    else:
        pcm_int16 = [
            max(
                -32768,
                min(
                    32767,
                    round(
                        max(-1.0, min(1.0, float(v) if math.isfinite(float(v)) else 0.0)) * 32767.0
                    ),
                ),
            )
            for v in samples
        ]
        pcm_bytes = struct.pack(f"<{len(pcm_int16)}h", *pcm_int16)
    byte_rate = sample_rate * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm_bytes),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        byte_rate,
        2,
        16,
        b"data",
        len(pcm_bytes),
    )
    return header + pcm_bytes


class RunOnSpeechError(RuntimeError):
    """The model did not end this piece of text within its step limit."""

    def __init__(self) -> None:
        super().__init__("speecht5_max_steps_exceeded")


def _synthesize_single_chunk(
    chunk: str,
    *,
    encoder: Any,
    decoder: Any,
    vocoder: Any,
    vocab: dict[str, int],
    speaker: Any,
    deadline: float,
    max_steps_override: int | None = None,
) -> Any:
    import numpy as np

    if time.monotonic() >= deadline:
        raise TimeoutError("speecht5_deadline_exceeded")

    ids = tokenize_speecht5(chunk, vocab)
    input_ids = np.array([ids], dtype=np.int64)
    enc_out = encoder.run(None, {"input_ids": input_ids})
    enc_hidden = np.asarray(enc_out[0], dtype=np.float32)
    enc_mask = np.asarray(enc_out[1], dtype=np.int64)

    output_seq = np.zeros((1, 1, NUM_MEL_BINS), dtype=np.float32)
    past: dict[str, Any] = {
        f"past_key_values.{layer}.{part}.{kv}": np.zeros(
            (1, NUM_HEADS, 0, HEAD_DIM), dtype=np.float32
        )
        for layer in range(NUM_DECODER_LAYERS)
        for part in ("decoder", "encoder")
        for kv in ("key", "value")
    }
    max_steps = (
        max_steps_override
        if max_steps_override is not None
        else max(45, min(320, len(chunk) * 3 + 55))
    )
    mels: list[Any] = []
    use_cache = False
    stopped = False
    for step in range(max_steps):
        if step % 10 == 0 and time.monotonic() >= deadline:
            raise TimeoutError("speecht5_deadline_exceeded")
        outs = decoder.run(
            None,
            {
                "output_sequence": output_seq,
                "encoder_hidden_states": enc_hidden,
                "encoder_attention_mask": enc_mask,
                "speaker_embeddings": speaker,
                "use_cache_branch": np.array([use_cache], dtype=bool),
                **past,
            },
        )
        next_out, spec, prob = outs[0], outs[1], outs[2]
        mels.append(np.asarray(spec, dtype=np.float32))
        present = outs[3:]
        for layer in range(NUM_DECODER_LAYERS):
            past[f"past_key_values.{layer}.decoder.key"] = present[4 * layer]
            past[f"past_key_values.{layer}.decoder.value"] = present[4 * layer + 1]
            if not use_cache:
                past[f"past_key_values.{layer}.encoder.key"] = present[4 * layer + 2]
                past[f"past_key_values.{layer}.encoder.value"] = present[4 * layer + 3]
        output_seq = next_out
        use_cache = True
        if step >= 5 and float(np.sum(np.asarray(prob, dtype=np.float32) >= STOP_THRESHOLD)) > 0:
            stopped = True
            break

    if max_steps_override is None and not stopped:
        raise RunOnSpeechError
    if time.monotonic() >= deadline:
        raise TimeoutError("speecht5_deadline_exceeded")
    mel_cat = np.concatenate(mels, axis=0).astype(np.float32)
    wav = np.asarray(vocoder.run(None, {"spectrogram": mel_cat})[0], dtype=np.float32).reshape(-1)
    return wav


def synthesize_speech_with_metrics(
    text: str,
    *,
    encoder: Any | None = None,
    decoder: Any | None = None,
    vocoder: Any | None = None,
    vocab: dict[str, int] | None = None,
    speaker: Any | None = None,
    chunk_max_chars: int = CHUNK_MAX_CHARS,
    timeout_seconds: float = TIMEOUT_SECONDS,
    min_raw_rms: float = MIN_RAW_RMS,
    min_output_rms: float = MIN_OUTPUT_RMS,
) -> tuple[bytes, int, float]:
    """Synthesize chunked English speech via SpeechT5 ONNX with RMS guard and shared deadline."""
    enc_s = _state["encoder"] if encoder is None else encoder
    dec_s = _state["decoder"] if decoder is None else decoder
    voc_s = _state["vocoder"] if vocoder is None else vocoder
    voc_map = _state["vocab"] if vocab is None else vocab
    spk = _state["speaker"] if speaker is None else speaker
    if enc_s is None or dec_s is None or voc_s is None or voc_map is None or spk is None:
        raise RuntimeError("speecht5_not_loaded")

    chunks = split_tts_chunks(text, max_chars=chunk_max_chars)
    if not chunks:
        raise _InputValidationError("empty_text")
    if len(chunks) > _MAX_CHUNKS_PER_REQUEST:
        raise _InputValidationError("text_too_long_after_normalization")

    deadline = time.monotonic() + max(1.0, timeout_seconds)
    pcm_chunks: list[Any] = []
    speak = partial(
        _synthesize_single_chunk,
        encoder=enc_s,
        decoder=dec_s,
        vocoder=voc_s,
        vocab=voc_map,
        speaker=spk,
        deadline=deadline,
    )
    for chunk in chunks:
        try:
            raw_wav = speak(chunk)
        except RunOnSpeechError:
            # The model draws random numbers, so the same piece usually ends on the next draw.
            log.warning("speecht5 piece did not end, speaking it once more")
            raw_wav = speak(chunk)
        polished, chunk_rms = _polish_and_normalize_pcm(
            raw_wav,
            sample_rate=SAMPLE_RATE,
            min_raw_rms=min_raw_rms,
        )
        if not math.isfinite(chunk_rms) or chunk_rms < min_output_rms:
            raise RuntimeError(f"speecht5_silent_audio_output:rms={chunk_rms:.5f}")
        pcm_chunks.append(polished)

    combined = (
        pcm_chunks[0]
        if len(pcm_chunks) == 1
        else concat_pcm_chunks_with_crossfade(pcm_chunks, sample_rate=SAMPLE_RATE)
    )
    final_rms = _compute_pcm_rms(combined)
    if not math.isfinite(final_rms) or final_rms < min_output_rms:
        raise RuntimeError(f"speecht5_silent_audio_output:rms={final_rms:.5f}")
    if time.monotonic() >= deadline:
        raise TimeoutError("speecht5_deadline_exceeded")
    wav_bytes = pcm_float32_to_wav_bytes(combined, sample_rate=SAMPLE_RATE)
    return wav_bytes, len(chunks), round(final_rms, 5)


def _create_ort_session(onnx_path: Path) -> Any:
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = CPU_THREADS
    opts.inter_op_num_threads = 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.enable_cpu_mem_arena = True
    opts.enable_mem_pattern = True
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    for key in ("session.intra_op.allow_spinning", "session.inter_op.allow_spinning"):
        try:
            opts.add_session_config_entry(key, "0")
        except Exception:
            log.debug("ORT session config entry unsupported: %s", key)
    return ort.InferenceSession(
        str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"]
    )


def _load_models() -> None:
    started = time.monotonic()
    try:
        import numpy as np

        enc_path = MODEL_DIR / "encoder_model_int8.onnx"
        dec_path = MODEL_DIR / "decoder_model_merged_blockwise_int8.onnx"
        voc_path = MODEL_DIR / "decoder_postnet_and_vocoder.onnx"
        tok_path = MODEL_DIR / "tokenizer.json"
        spk_path = MODEL_DIR / "speaker_embeddings.bin"
        for required in (enc_path, dec_path, voc_path, tok_path, spk_path):
            if not required.is_file() or required.stat().st_size == 0:
                raise FileNotFoundError(f"missing SpeechT5 asset: {required}")

        tok_data = json.loads(tok_path.read_text(encoding="utf-8"))
        vocab = {str(k): int(v) for k, v in (tok_data.get("model") or {}).get("vocab", {}).items()}
        if not vocab:
            raise ValueError("SpeechT5 tokenizer.json has empty vocab")
        raw_spk = spk_path.read_bytes()
        if len(raw_spk) != 512 * 4:
            raise ValueError(f"Expected 2048-byte speaker_embeddings.bin, got {len(raw_spk)}")
        speaker = np.frombuffer(raw_spk, dtype="<f4").reshape(1, 512).copy()

        enc = _create_ort_session(enc_path)
        dec = _create_ort_session(dec_path)
        voc = _create_ort_session(voc_path)

        # Short warm-up pass before reporting ready so first caller avoids ORT graph JIT cold penalty.
        t_warm = time.monotonic()
        warmup_ms: float | None = None
        try:
            _synthesize_single_chunk(
                "Hi.",
                encoder=enc,
                decoder=dec,
                vocoder=voc,
                vocab=vocab,
                speaker=speaker,
                deadline=time.monotonic() + max(20.0, TIMEOUT_SECONDS),
                max_steps_override=12,
            )
            warmup_ms = round((time.monotonic() - t_warm) * 1000.0, 1)
        except Exception as exc:
            log.warning("SpeechT5 warm-up failed (continuing): %s", type(exc).__name__)

        with _lock:
            _state["encoder"] = enc
            _state["decoder"] = dec
            _state["vocoder"] = voc
            _state["vocab"] = vocab
            _state["speaker"] = speaker
            _state["warmup_ms"] = warmup_ms
        log.info(
            "SpeechT5 ONNX Tier-2 TTS loaded dir=%s threads=%d warmup_ms=%s in %.2fs",
            MODEL_DIR,
            CPU_THREADS,
            warmup_ms,
            time.monotonic() - started,
        )
    except Exception as exc:
        with _lock:
            _state["error"] = type(exc).__name__
        log.exception("SpeechT5 ONNX Tier-2 TTS failed to load")


class Handler(BaseHTTPRequestHandler):
    server_version = "ssra-tts-speecht5"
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
            log.info("client disconnected before SpeechT5 response status=%d was written", status)

    def _wav(self, wav_bytes: bytes, *, chunks: int, rms: float, elapsed_ms: float) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav_bytes)))
            self.send_header("X-SSRA-TTS-Engine", "speecht5_onnx")
            self.send_header("X-SSRA-TTS-Speaker", SPEECHT5_SPEAKER_ID)
            self.send_header("X-SSRA-TTS-Chunks", str(int(chunks)))
            self.send_header("X-SSRA-TTS-Rms", f"{float(rms):.5f}")
            self.send_header("X-SSRA-TTS-Latency-Ms", f"{float(elapsed_ms):.1f}")
            self.end_headers()
            self.wfile.write(wav_bytes)
        except (BrokenPipeError, ConnectionResetError):
            log.info("client disconnected before SpeechT5 WAV body was written")

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/healthz":
            self._json(404, {"error": "not_found"})
            return
        with _lock:
            ready = (
                _state["encoder"] is not None
                and _state["decoder"] is not None
                and _state["vocoder"] is not None
            )
            err = _state["error"]
            completed = int(_state["completed_requests"])
            failed = int(_state["failed_requests"])
            total_ms = float(_state["total_latency_ms"])
            warmup_ms = _state["warmup_ms"]
        avg_ms = round(total_ms / completed, 1) if completed > 0 else 0.0
        if ready:
            self._json(
                200,
                {
                    "status": "ok",
                    "model": SPEECHT5_REPO,
                    "revision": SPEECHT5_REVISION,
                    "engine": "onnxruntime-cpu",
                    "sample_rate": SAMPLE_RATE,
                    "cpu_threads": CPU_THREADS,
                    "chunk_max_chars": CHUNK_MAX_CHARS,
                    "min_output_rms": MIN_OUTPUT_RMS,
                    "warmup_ms": warmup_ms,
                    "completed_requests": completed,
                    "failed_requests": failed,
                    "avg_latency_ms": avg_ms,
                },
            )
            return
        if err:
            self._json(503, {"status": "error", "error": err})
            return
        self._json(503, {"status": "loading"})

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/v1/synthesize":
            self._json(404, {"error": "not_found"})
            return
        with _lock:
            ready = (
                _state["encoder"] is not None
                and _state["decoder"] is not None
                and _state["vocoder"] is not None
            )
            load_err = _state["error"]
        if not ready:
            self._json(503, {"error": "load_failed" if load_err else "loading"})
            return

        length_hdr = self.headers.get("Content-Length")
        if not length_hdr or not (length_hdr.isascii() and length_hdr.isdigit()):
            self._json(400, {"error": "content_length_required"})
            return
        length = int(length_hdr)
        if length <= 0:
            self._json(400, {"error": "empty_body"})
            return
        if length > MAX_BODY_BYTES:
            self._json(413, {"error": "payload_too_large", "max_bytes": MAX_BODY_BYTES})
            return
        raw_body = self.rfile.read(length)
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._json(400, {"error": "invalid_json"})
            return
        if not isinstance(data, dict):
            self._json(400, {"error": "invalid_json"})
            return

        text = " ".join(_strip_surrogates(str(data.get("text") or "")).split())
        if not text:
            self._json(400, {"error": "empty_text"})
            return
        if len(text) > MAX_TTS_CHARS:
            self._json(422, {"error": "text_too_long", "max_chars": MAX_TTS_CHARS})
            return
        language = str(data.get("language") or "en")
        if not is_supported_locale(language):
            self._json(422, {"error": "unsupported_language", "language": language[:16]})
            return

        req_timeout = TIMEOUT_SECONDS
        raw_req_timeout = data.get("timeout_seconds")
        if isinstance(raw_req_timeout, (int, float)) and not isinstance(raw_req_timeout, bool):
            try:
                val = float(raw_req_timeout)
            except OverflowError:
                val = TIMEOUT_SECONDS if raw_req_timeout > 0 else 0.0
            if math.isfinite(val) and val > 0.0:
                req_timeout = max(1.0, min(TIMEOUT_SECONDS, val))

        if not _synth_lock.acquire(blocking=False):
            self._json(503, {"error": "busy"})
            return

        started = time.monotonic()
        err_response: tuple[int, dict[str, Any]] | None = None
        wav_bytes = b""
        chunks = 0
        rms = 0.0
        elapsed_ms = 0.0
        try:
            wav_bytes, chunks, rms = synthesize_speech_with_metrics(
                text, timeout_seconds=req_timeout
            )
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
            with _lock:
                _state["completed_requests"] = int(_state["completed_requests"]) + 1
                _state["total_latency_ms"] = float(_state["total_latency_ms"]) + elapsed_ms
        except _InputValidationError as exc:
            log.warning("speecht5 invalid input rejected: %s", exc)
            err_response = (422, {"error": str(exc)})
        except Exception as exc:
            with _lock:
                _state["failed_requests"] = int(_state["failed_requests"]) + 1
            log.warning("speecht5 synthesis failed: %s", type(exc).__name__)
            err_response = (503, {"error": "synthesis_failed"})
        finally:
            _synth_lock.release()
        if err_response is not None:
            self._json(err_response[0], err_response[1])
            return
        self._wav(wav_bytes, chunks=chunks, rms=rms, elapsed_ms=elapsed_ms)


def main() -> None:
    _configure_logging()
    threading.Thread(target=_load_models, name="speecht5-loader", daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info(
        "listening on %s:%d (dir=%s, threads=%d, chunk_max_chars=%d)",
        HOST,
        PORT,
        MODEL_DIR,
        CPU_THREADS,
        CHUNK_MAX_CHARS,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
