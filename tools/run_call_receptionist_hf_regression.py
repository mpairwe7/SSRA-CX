#!/usr/bin/env python3
"""Live Call Receptionist & Cloudflare Voice/Speech Fallback Regression Suite against Hugging Face Space."""

from __future__ import annotations

import argparse
import base64
import http.client
import io
import json
import math
import os
import re
import secrets
import ssl
import struct
import sys
import time
import urllib.parse
import uuid
import wave
from typing import Any

DEFAULT_HF_SPACE_URL = "https://landwind22-ssra-assist.hf.space"
PRIMARY_ASR_MODEL = "Sunbird/faster-whisper-51-african-languages"
PRIMARY_ASR_BACKEND = "local_faster_whisper_cpu_int8"
PRIMARY_TTS_MODEL = "mradermacher/orpheus-3b-tts-multilingual-GGUF"
PRIMARY_TTS_BACKEND = "local_orpheus_gguf_q4_k_m"
TIER2_TTS_MODEL = "Xenova/speecht5_tts"
TIER2_TTS_BACKEND = "local_speecht5_onnx"
# The speech route reads aloud only answers of the assistant and its own fixed texts (ADR-0068).
# These two are fixed texts, short enough for every recogniser. The second one holds figures.
FIXED_CACHE_PROMPT = "One moment while I check the official SSRA records."
FIXED_FIGURES_PROMPT = (
    "SSRA would like to record this call. Press 1 to allow recording, "
    "or press 2 to continue without recording."
)
MIN_AUDIBLE_WAV_RMS = 0.015


def _wav_pcm16_rms(raw: bytes) -> float | None:
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return None
    pos = 12
    is_pcm16 = False
    data: bytes | None = None
    while pos + 8 <= len(raw):
        cid = raw[pos : pos + 4]
        sz = struct.unpack_from("<I", raw, pos + 4)[0]
        start = pos + 8
        end = min(len(raw), start + sz)
        if cid == b"fmt " and end - start >= 16:
            fmt, _ch, _sr, _br, _al, bits = struct.unpack_from("<HHIIHH", raw, start)
            is_pcm16 = fmt == 1 and bits == 16
        elif cid == b"data":
            data = raw[start:end]
        pos = start + sz + (sz & 1)
    if not is_pcm16 or data is None:
        return None
    n = len(data) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack_from(f"<{n}h", data, 0)
    return round(math.sqrt(sum((s / 32768.0) ** 2 for s in samples) / n), 5)


_LOCAL_PCM_TTS_BACKENDS = frozenset(
    {
        PRIMARY_TTS_BACKEND,
        f"{PRIMARY_TTS_BACKEND}+cache",
        TIER2_TTS_BACKEND,
        f"{TIER2_TTS_BACKEND}+cache",
    }
)


def _assert_audible_tts(payload: dict[str, Any], where: str) -> float | None:
    """Require non-empty audio and measurable PCM-16 RMS for local Orpheus/SpeechT5 responses."""
    b64 = str(payload.get("audio_base64") or "")
    assert len(b64) > 1000, f"{where}: missing or empty audio_base64: {payload}"
    rms = _wav_pcm16_rms(base64.b64decode(b64))
    backend = str(payload.get("backend") or "").strip().lower()
    if backend in _LOCAL_PCM_TTS_BACKENDS:
        assert rms is not None and rms >= MIN_AUDIBLE_WAV_RMS, (
            f"{where}: local TTS response failed measurable RMS guard (rms={rms}, backend={backend})"
        )
    else:
        assert rms is None or rms >= MIN_AUDIBLE_WAV_RMS, (
            f"{where}: cloud WAV response failed RMS guard (rms={rms}, backend={backend})"
        )
    return rms


def _request_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Unsupported URL scheme or host: {url!r}")
    origin_host = parsed.hostname
    if parsed.port is not None:
        origin_host = f"{origin_host}:{parsed.port}"
    req_headers: dict[str, str] = {
        "Accept": "application/json",
        "Origin": f"{parsed.scheme}://{origin_host}",
    }
    body: bytes | None = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    for attempt in range(1, 4):
        conn: http.client.HTTPConnection
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(
                parsed.hostname,
                parsed.port or 443,
                timeout=timeout,
                context=ssl.create_default_context(),
            )
        else:
            conn = http.client.HTTPConnection(
                parsed.hostname,
                parsed.port or 80,
                timeout=timeout,
            )
        try:
            conn.request(method, path, body=body, headers=req_headers)
            resp = conn.getresponse()
            status = int(resp.status)
            raw_text = resp.read().decode("utf-8", errors="replace")
        finally:
            conn.close()
        if status in (502, 503, 504) and attempt < 3:
            time.sleep(3.0)
            continue
        try:
            parsed_json = json.loads(raw_text)
            data = parsed_json if isinstance(parsed_json, dict) else {"raw_json": parsed_json}
        except Exception:
            data = {"raw_text": raw_text[:500]}
        return status, data
    raise RuntimeError(f"Exhausted retries for {method} {url}")


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    return _request_json("POST", url, payload=payload, headers=headers, timeout=timeout)


def _get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict[str, Any]]:
    return _request_json("GET", url, headers=headers, timeout=timeout)


# Issue #211: backends that run outside SSRA and must be disclosed to the caller.
CLOUD_SPEECH_BACKENDS = frozenset({"cf_workers_ai", "gemini", "gemini_tts"})


def _assert_engine_disclosed(payload: dict[str, Any], where: str) -> dict[str, Any]:
    """Require engine metadata; a cloud backend must be classed cloud and carry a disclosure."""
    engine = payload.get("engine")
    assert isinstance(engine, dict), f"{where}: missing engine metadata: {payload}"
    backend = str(payload.get("backend") or "").strip().lower()
    if backend in CLOUD_SPEECH_BACKENDS or engine.get("fallback_used"):
        assert engine.get("tier") == "cloud" and engine.get("fallback_used") is True, (
            f"{where}: cloud backend {backend!r} not classed as cloud: {engine}"
        )
        assert engine.get("disclosure"), (
            f"{where}: cloud speech used without a disclosure: {engine}"
        )
    return engine


def _recording_of_this_run(audio_base64: str) -> str:
    """Return the same sound with a silence of random length, 0.1 to 1.1 seconds, at its end.

    The fixed texts come from the cache with the same bytes in every run, and the guard against
    replayed recordings refuses the same bytes for 300 seconds. Only local voices are cached, and
    they answer with PCM-16 WAV, so any other sound stays as it is.
    """
    raw = base64.b64decode(audio_base64)
    if _wav_pcm16_rms(raw) is None:
        return audio_base64
    with wave.open(io.BytesIO(raw), "rb") as sound:
        params, frames = sound.getparams(), sound.readframes(sound.getnframes())
    silence = params.framerate // 10 + secrets.randbelow(params.framerate)
    longer = io.BytesIO()
    with wave.open(longer, "wb") as sound:
        sound.setparams(params)
        sound.writeframes(frames + bytes(silence * params.nchannels * params.sampwidth))
    return base64.b64encode(longer.getvalue()).decode("ascii")


def _recognise(
    base: str, audio_base64: str, where: str, *, require_primary: bool
) -> tuple[dict[str, Any], float]:
    """Let the service listen to a recording. Returns its answer and the time that it took in ms."""
    recording = _recording_of_this_run(audio_base64)
    tries = 0
    while True:
        tries += 1
        started = time.perf_counter()
        code, body = _post_json(
            f"{base}/api/voice/asr",
            {
                "audio_base64": recording,
                "locale": "en",
                "duration_seconds": 10.0,
                # The recording is made by a machine, so the fallback check may send it outside SSRA.
                "outside_agreed": not require_primary,
            },
            timeout=50.0,
        )
        wall_ms = round((time.perf_counter() - started) * 1000.0, 1)
        if body.get("status") != "busy" or tries == 3:
            break
        time.sleep(5.0)
    assert code == 200, f"{where} returned {code}: {body}"
    assert body.get("status") == "ok", f"{where}: recognition failed: {body}"
    _assert_engine_disclosed(body, where)
    if require_primary:
        assert body.get("backend") == PRIMARY_ASR_BACKEND, (
            f"{where} was not answered by the primary CPU model ({PRIMARY_ASR_BACKEND}): {body}"
        )
        assert body.get("model") == PRIMARY_ASR_MODEL, f"{where}: unexpected ASR model: {body}"
    return body, wall_ms


def _assert_heard(transcript: str, where: str, *patterns: str) -> None:
    lost = [p for p in patterns if not re.search(rf"\b(?:{p})\b", transcript.lower())]
    assert not lost, f"{where} lost {lost}: {transcript!r}"


def run_regression_suite(
    base_url: str,
    *,
    require_primary_asr: bool = True,
    require_primary_tts: bool = True,
) -> dict[str, Any]:
    """Run the suite. By default English ASR is answered by primary CPU faster-whisper (ADR-033),
    short English TTS by primary CPU Orpheus-3B Q4_K_M GGUF, and full sentences by local sovereign
    TTS (Orpheus Tier-1 or SpeechT5 ONNX Tier-2 on 2-vCPU free tier, ADR-039)."""
    base = base_url.rstrip("/")
    results: list[dict[str, Any]] = []
    started_at = time.perf_counter()

    # 1. Check that /api/voice/status reports working speech engines. The status names no model;
    # checks 2 and 3 read the backend and model from the answers themselves.
    status_code, status_body = _get_json(f"{base}/api/voice/status", timeout=20.0)
    assert status_code == 200, f"/api/voice/status returned {status_code}: {status_body}"
    local_health = status_body.get("local_health") or {}
    engines = status_body.get("speech_engines") or {}
    for kind, require_primary in (("stt", require_primary_asr), ("tts", require_primary_tts)):
        engine = engines.get(kind) or {}
        assert engine.get("available") is True, (
            f"Expected {kind} to be available on target {base}: {status_body}"
        )
        if require_primary and engine.get("local"):
            assert (local_health.get(kind) or {}).get("ready") is True, (
                f"Expected the primary local {kind} engine to be ready on {base}: {local_health}"
            )
        else:
            assert engine.get("cloud_fallback") is True, (
                f"Expected an active cloud fallback for {kind} on target {base}: {engines}"
            )
    english: dict[str, Any] = next(
        (row for row in status_body.get("voice") or [] if row.get("locale") == "en"), {}
    )
    assert english.get("reason") in (
        {"ok"} if require_primary_asr else {"ok", "outside_not_agreed"}
    ), f"Voice may not be used in English on target {base}: {english}"
    results.append(
        {
            "check": "1_voice_status_and_engine_readiness",
            "status": "PASS",
            "english": english,
            "stt_ready": (local_health.get("stt") or {}).get("ready"),
            "tts_tier1_ready": (local_health.get("tts") or {}).get("ready"),
            "tts_tier2_ready": (local_health.get("tts_tier2") or {}).get("ready"),
        }
    )

    # 2a. Short English TTS (exercises primary local Orpheus-3B Q4_K_M GGUF even on 2-vCPU tier)
    short_code, short_body = _post_json(
        f"{base}/api/voice/tts",
        {"text": "Hello.", "locale": "en"},
        timeout=50.0,
    )
    assert short_code == 200, f"/api/voice/tts (short) returned {short_code}: {short_body}"
    assert short_body.get("status") == "ok", f"Short TTS synthesis failed: {short_body}"
    assert int(short_body.get("audio_bytes_len") or 0) > 1000, (
        f"Short TTS audio too short: {short_body}"
    )
    short_rms = _assert_audible_tts(short_body, "/api/voice/tts (short)")
    short_engine = _assert_engine_disclosed(short_body, "/api/voice/tts (short)")
    if require_primary_tts:
        assert short_body.get("backend") in (
            PRIMARY_TTS_BACKEND,
            f"{PRIMARY_TTS_BACKEND}+cache",
        ), (
            f"Short TTS was not answered by primary local Orpheus GGUF ({PRIMARY_TTS_BACKEND}): "
            f"{short_body}"
        )
        assert short_engine.get("tier") == "local" and short_engine.get("fallback_used") is False, (
            f"Expected local primary TTS engine metadata: {short_engine}"
        )
    results.append(
        {
            "check": "2a_primary_orpheus_short_tts",
            "status": "PASS",
            "backend": short_body.get("backend"),
            "engine_tier": short_engine.get("tier"),
            "audio_bytes_len": short_body.get("audio_bytes_len"),
            "rms": short_rms,
            "latency_ms": short_body.get("latency_ms"),
        }
    )

    # 2b. An answer of the assistant, by local sovereign TTS (Tier-1 Orpheus or Tier-2 SpeechT5 ONNX on
    # the 2-vCPU tier). The same words without the proof of the answer are refused.
    turn_code, turn_body = _post_json(
        f"{base}/api/turns",
        {
            "message": "Thank you.",
            "thread_id": f"thr_web_{uuid.uuid4().hex}",
            "locale": "en",
            "channel": "web",
        },
        timeout=50.0,
    )
    assert turn_code == 200, f"/api/turns returned {turn_code}: {turn_body}"
    answer = {
        "text": " ".join(s["text"] for s in turn_body["answer"]["segments"]),
        "locale": turn_body["locale"],
    }
    refused_code, refused_body = _post_json(f"{base}/api/voice/tts", answer, timeout=20.0)
    assert refused_code == 403, (
        f"Words without a proof were spoken ({refused_code}): {refused_body}"
    )
    tts_code, tts_body = _post_json(
        f"{base}/api/voice/tts",
        {**answer, "proof": turn_body.get("speech_proof")},
        timeout=50.0,
    )
    assert tts_code == 200, f"/api/voice/tts returned {tts_code}: {tts_body}"
    assert tts_body.get("status") == "ok", f"TTS synthesis failed: {tts_body}"
    assert int(tts_body.get("audio_bytes_len") or 0) > 1000, f"TTS audio too short: {tts_body}"
    sent_rms = _assert_audible_tts(tts_body, "/api/voice/tts (sentence)")
    tts_engine = _assert_engine_disclosed(tts_body, "/api/voice/tts")
    if require_primary_tts:
        local_tts_backends = (
            PRIMARY_TTS_BACKEND,
            f"{PRIMARY_TTS_BACKEND}+cache",
            TIER2_TTS_BACKEND,
            f"{TIER2_TTS_BACKEND}+cache",
        )
        assert tts_body.get("backend") in local_tts_backends, (
            f"Sentence TTS was not answered by local sovereign TTS ({local_tts_backends}): "
            f"{tts_body}"
        )
        assert tts_engine.get("tier") == "local" and tts_engine.get("fallback_used") is False, (
            f"Expected local sovereign TTS engine metadata: {tts_engine}"
        )
    results.append(
        {
            "check": "2b_sovereign_answer_tts_synthesis",
            "status": "PASS",
            "refused_without_proof": True,
            "backend": tts_body.get("backend"),
            "engine_tier": tts_engine.get("tier"),
            "voice": tts_body.get("voice"),
            "audio_bytes_len": tts_body.get("audio_bytes_len"),
            "rms": sent_rms,
            "latency_ms": tts_body.get("latency_ms"),
        }
    )

    # 2c. Fixed non-personal prompt TtsPhraseCache hit check
    c_first_code, c_first = _post_json(
        f"{base}/api/voice/tts",
        {"text": FIXED_CACHE_PROMPT, "locale": "en", "voice": "ssra_eng_0001"},
        timeout=50.0,
    )
    c_second_code, c_second = _post_json(
        f"{base}/api/voice/tts",
        {"text": FIXED_CACHE_PROMPT, "locale": "en", "voice": "ssra_eng_0001"},
        timeout=50.0,
    )
    assert c_first_code == 200 and c_first.get("status") == "ok", f"Cache fill failed: {c_first}"
    assert c_second_code == 200 and c_second.get("status") == "ok", f"Cache hit failed: {c_second}"
    c_first_engine = _assert_engine_disclosed(c_first, "/api/voice/tts (cache fill)")
    c_second_engine = _assert_engine_disclosed(c_second, "/api/voice/tts (cache hit)")
    _assert_audible_tts(c_first, "/api/voice/tts (cache fill)")
    cache_rms = _assert_audible_tts(c_second, "/api/voice/tts (cache hit)")
    if require_primary_tts:
        assert c_first_engine.get("tier") == "local" and c_second_engine.get("tier") == "local", (
            f"Expected local sovereign TTS for fixed prompt cache: {c_first_engine}, {c_second_engine}"
        )
        assert str(c_second.get("backend") or "").endswith("+cache"), (
            f"Expected second fixed-prompt call to hit TtsPhraseCache (+cache): {c_second}"
        )
        assert float(c_second.get("latency_ms") or 0.0) == 0.0, (
            f"Expected 0.0 ms server latency on TtsPhraseCache hit: {c_second}"
        )
    results.append(
        {
            "check": "2c_tts_phrase_cache_hit",
            "status": "PASS",
            "first_backend": c_first.get("backend"),
            "second_backend": c_second.get("backend"),
            "first_latency_ms": c_first.get("latency_ms"),
            "second_latency_ms": c_second.get("latency_ms"),
            "rms": cache_rms,
        }
    )

    # 3. ASR round trip (/api/voice/asr): primary CPU STT unless fallback is allowed
    asr_body, asr_wall_ms = _recognise(
        base,
        str(c_first.get("audio_base64") or ""),
        "/api/voice/asr (3)",
        require_primary=require_primary_asr,
    )
    tx_text = str(asr_body.get("text") or "").strip()
    _assert_heard(tx_text, "Check 3", "moment", "official", "records?")
    results.append(
        {
            "check": "3_asr_roundtrip",
            "status": "PASS",
            "backend": asr_body.get("backend"),
            "model": asr_body.get("model"),
            "asr_wall_ms": asr_wall_ms,
            "transcript": tx_text,
        }
    )

    # 3b. Figures must survive speaking and listening.
    fig_tts_code, fig_tts_body = _post_json(
        f"{base}/api/voice/tts",
        {"text": FIXED_FIGURES_PROMPT, "locale": "en"},
        timeout=50.0,
    )
    assert fig_tts_code == 200 and fig_tts_body.get("status") == "ok", (
        f"Check 3b TTS failed: {fig_tts_body}"
    )
    fig_rms = _assert_audible_tts(fig_tts_body, "/api/voice/tts (3b figures)")
    fig_tts_engine = _assert_engine_disclosed(fig_tts_body, "/api/voice/tts (3b figures)")
    if require_primary_tts:
        assert (
            fig_tts_engine.get("tier") == "local" and fig_tts_engine.get("fallback_used") is False
        ), f"Expected local sovereign TTS on Check 3b: {fig_tts_engine}"
    fig_asr_body, fig_asr_wall_ms = _recognise(
        base,
        str(fig_tts_body.get("audio_base64") or ""),
        "/api/voice/asr (3b figures)",
        require_primary=require_primary_asr,
    )
    fig_tx = str(fig_asr_body.get("text") or "").strip()
    _assert_heard(fig_tx, "Check 3b", "1|one", "2|two", "recording")
    results.append(
        {
            "check": "3b_figures_tts_asr_roundtrip",
            "status": "PASS",
            "tts_backend": fig_tts_body.get("backend"),
            "tts_engine_tier": fig_tts_engine.get("tier"),
            "tts_latency_ms": fig_tts_body.get("latency_ms"),
            "tts_rms": fig_rms,
            "asr_backend": fig_asr_body.get("backend"),
            "asr_wall_ms": fig_asr_wall_ms,
            "transcript": fig_tx,
        }
    )

    # 4. Call Receptionist multi-turn regression suite (/api/voice/receptionist/turn)
    call_sid = f"hf_reg_{uuid.uuid4().hex[:10]}"

    # 4a. Consent via DTMF 1
    c1_code, c1 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "dtmf_digit": "1",
            "locale": "en",
            "disclosure_finished": True,
        },
        timeout=20.0,
    )
    assert c1_code == 200 and c1.get("phase") == "active_ai", f"Consent turn failed: {c1}"
    assert c1.get("recording_consent_granted") is True, f"Consent not granted: {c1}"
    sess_tok = str(c1.get("session_token") or "")
    assert sess_tok, f"Missing session_token on created session: {c1}"
    assert c1.get("opening_prompts"), f"Missing opening_prompts on created session: {c1}"
    results.append(
        {
            "check": "4a_receptionist_dtmf_consent",
            "status": "PASS",
            "phase": c1.get("phase"),
            "recording_consent_granted": c1.get("recording_consent_granted"),
        }
    )

    # 4b. Grounded Tax Q&A (PAYE salary tax calculation + deadline) + TTS synthesis
    c2_started = time.perf_counter()
    c2_code, c2 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "How much is PAYE salary tax on 250000 SSP per month?",
            "locale": "en",
            "synthesize_tts": True,
        },
        timeout=50.0,
    )
    c2_wall_ms = round((time.perf_counter() - c2_started) * 1000.0, 1)
    assert c2_code == 200, f"Tax Q&A turn failed ({c2_code}): {c2}"
    assert c2.get("decision_action") == "STREAM_ASR", f"Unexpected decision_action: {c2}"
    spoken_qna = str(c2.get("spoken_response_text") or "")
    assert "25000 SSP" in spoken_qna and "day 15" in spoken_qna, (
        f"Expected PAYE 25000 SSP and day 15 deadline in spoken reply: {spoken_qna}"
    )
    tts_turn = c2.get("tts") or {}
    turn_engine = _assert_engine_disclosed(tts_turn, "receptionist turn TTS")
    if turn_engine["fallback_used"]:
        assert turn_engine["disclosure"] in (c2.get("speech_disclosures") or []), (
            f"Cloud TTS disclosure missing from speech_disclosures: {c2}"
        )
    assert int(tts_turn.get("audio_bytes_len") or 0) > 1000, f"Missing turn TTS audio: {tts_turn}"
    turn_rms = _assert_audible_tts(tts_turn, "receptionist turn TTS")
    if require_primary_tts:
        assert turn_engine.get("tier") == "local" and turn_engine.get("fallback_used") is False, (
            f"Expected local sovereign TTS on receptionist turn: {turn_engine}"
        )
    results.append(
        {
            "check": "4b_receptionist_grounded_paye_qna_with_tts",
            "status": "PASS",
            "intent": c2.get("intent"),
            "spoken_response_text": spoken_qna,
            "tts_backend": tts_turn.get("backend"),
            "tts_voice": tts_turn.get("voice"),
            "tts_latency_ms": tts_turn.get("latency_ms"),
            "wall_ms": c2_wall_ms,
            "tts_audio_bytes": tts_turn.get("audio_bytes_len"),
            "tts_rms": turn_rms,
        }
    )

    # 4c. Self-monitor / echo suppression guard
    c3_code, c3 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": spoken_qna,
            "elapsed_since_tts_end_ms": 250.0,
            "locale": "en",
        },
        timeout=20.0,
    )
    assert c3_code == 200 and c3.get("ignored_as_echo") is True, f"Echo guard failed: {c3}"
    results.append(
        {
            "check": "4c_receptionist_echo_guard",
            "status": "PASS",
            "ignored_as_echo": c3.get("ignored_as_echo"),
        }
    )

    # 4d. Backchannel suppression while assistant is speaking
    c4_code, c4 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "uh huh",
            "assistant_speaking": True,
            "locale": "en",
        },
        timeout=20.0,
    )
    assert c4_code == 200 and c4.get("ignored_as_backchannel") is True, (
        f"Backchannel guard failed: {c4}"
    )
    results.append(
        {
            "check": "4d_receptionist_backchannel_guard",
            "status": "PASS",
            "ignored_as_backchannel": c4.get("ignored_as_backchannel"),
        }
    )

    # 4e. Spoken pace control ("speak slower")
    c5_code, c5 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "please speak slower",
            "locale": "en",
        },
        timeout=20.0,
    )
    assert c5_code == 200 and c5.get("control_action_applied") == "slower", (
        f"Slower pace control failed: {c5}"
    )
    assert c5.get("speech_rate_slow") is True
    results.append(
        {
            "check": "4e_receptionist_pace_control_slower",
            "status": "PASS",
            "control_action_applied": c5.get("control_action_applied"),
            "speech_rate_slow": c5.get("speech_rate_slow"),
        }
    )

    # 4f. Spoken repeat control ("repeat that")
    c6_code, c6 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "can you repeat that",
            "locale": "en",
        },
        timeout=20.0,
    )
    assert c6_code == 200 and c6.get("control_action_applied") == "repeat", (
        f"Repeat control failed: {c6}"
    )
    assert "25000 SSP" in str(c6.get("spoken_response_text") or "")
    results.append(
        {
            "check": "4f_receptionist_repeat_last_answer",
            "status": "PASS",
            "control_action_applied": c6.get("control_action_applied"),
            "spoken_response_text": c6.get("spoken_response_text"),
        }
    )

    # 4g. Warm transfer to human tax officer
    c7_code, c7 = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "please transfer me to a human tax officer",
            "locale": "en",
            "synthesize_tts": True,
        },
        timeout=50.0,
    )
    assert c7_code == 200 and c7.get("phase") == "transferred", f"Officer transfer failed: {c7}"
    assert c7.get("decision_action") == "WARM_TRANSFER_TO_OFFICER"
    results.append(
        {
            "check": "4g_receptionist_warm_officer_transfer",
            "status": "PASS",
            "phase": c7.get("phase"),
            "decision_action": c7.get("decision_action"),
            "spoken_response_text": c7.get("spoken_response_text"),
        }
    )

    # 4h. Callback request while waiting for officer + clean hangup
    _, s2_cb = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "I want a callback",
            "locale": "en",
        },
        timeout=20.0,
    )
    assert s2_cb.get("control_action_applied") == "callback_requested", f"Callback failed: {s2_cb}"
    assert s2_cb.get("needs_callback") is True

    _, s2_end = _post_json(
        f"{base}/api/voice/receptionist/turn",
        {
            "session_id": call_sid,
            "session_token": sess_tok,
            "transcript": "goodbye thank you",
            "locale": "en",
        },
        timeout=20.0,
    )
    assert s2_end.get("phase") == "ended", f"Hangup failed: {s2_end}"
    assert s2_end.get("control_action_applied") in ("caller_voice_hangup", "hangup")
    results.append(
        {
            "check": "4h_receptionist_callback_and_hangup",
            "status": "PASS",
            "needs_callback": s2_cb.get("needs_callback"),
            "final_phase": s2_end.get("phase"),
        }
    )

    elapsed_s = round(time.perf_counter() - started_at, 2)
    return {
        "target_url": base,
        "total_checks": len(results),
        "passed_checks": sum(1 for r in results if r["status"] == "PASS"),
        "elapsed_seconds": elapsed_s,
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        default=os.environ.get("SSRA_HF_SPACE_URL", DEFAULT_HF_SPACE_URL),
        help="Base URL of the deployed SSRA Assist Hugging Face Space or local BFF.",
    )
    parser.add_argument(
        "--allow-asr-fallback",
        action="store_true",
        help="Accept an ASR answer from any tier (fallback-chain check) instead of requiring "
        f"the primary CPU STT model {PRIMARY_ASR_MODEL}.",
    )
    parser.add_argument(
        "--allow-tts-fallback",
        action="store_true",
        help="Accept a TTS answer from any tier (fallback-chain check) instead of requiring "
        f"the primary CPU TTS model {PRIMARY_TTS_MODEL}.",
    )
    args = parser.parse_args()
    summary = run_regression_suite(
        args.url,
        require_primary_asr=not args.allow_asr_fallback,
        require_primary_tts=not args.allow_tts_fallback,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
