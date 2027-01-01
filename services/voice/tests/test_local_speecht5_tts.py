"""Tier-2 Local CPU Fallback TTS (ADR-0039 Amendment 2): SpeechT5 ONNX client, chain & server tests."""

from __future__ import annotations

import importlib.util
import io
import math
import re
import struct
import threading
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from ssra_core import LocaleCode
from ssra_runtime.main import create_runtime_app
from ssra_voice import (
    DEFAULT_LOCAL_TTS_TIER2_TIMEOUT_SECONDS,
    LOCAL_ORPHEUS_TTS_BACKEND,
    LOCAL_SPEECHT5_TTS_BACKEND,
    SPEECHT5_TTS_ONNX_REPO,
    SPEECHT5_TTS_ONNX_REVISION,
    LocalOrpheusTtsClient,
    LocalSpeechT5TtsClient,
    describe_speech_engine,
    fixed_voice_prompts,
    get_local_tier2_tts_synthesizer,
    has_audible_tts_audio,
    resolve_voice_fallback_chain,
    synthesize_with_cloudflare_fallback,
)


def _pcm16_wav(amplitude: float, *, n_samples: int = 800, sample_rate: int = 16000) -> bytes:
    samples = [
        int(max(-32767, min(32767, round(amplitude * 32767.0 * math.sin(2 * math.pi * i / 40.0)))))
        for i in range(n_samples)
    ]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    return (
        struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(pcm),
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            sample_rate,
            sample_rate * 2,
            2,
            16,
            b"data",
            len(pcm),
        )
        + pcm
    )


_AUDIBLE_WAV = _pcm16_wav(0.35)
_SILENT_WAV = _pcm16_wav(0.002)


def _server_module() -> Any:
    path = Path(__file__).resolve().parents[2] / "tts-speecht5" / "server.py"
    spec = importlib.util.spec_from_file_location("ssra_tts_speecht5_server", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_local_speecht5_config_guard_and_fallback_chain() -> None:
    assert get_local_tier2_tts_synthesizer({}) is None
    default_cli = get_local_tier2_tts_synthesizer(
        {
            "SSRA_LOCAL_TTS_TIER2_URL": "http://127.0.0.1:8006",
            "SSRA_LOCAL_TTS_TIER2_TIMEOUT_SECONDS": "not-a-number",
        }
    )
    assert default_cli is not None
    assert default_cli.timeout_seconds == DEFAULT_LOCAL_TTS_TIER2_TIMEOUT_SECONDS

    tuned = get_local_tier2_tts_synthesizer(
        {
            "SSRA_LOCAL_TTS_TIER2_URL": "http://127.0.0.1:8006",
            "SSRA_LOCAL_TTS_TIER2_TIMEOUT_SECONDS": "12",
        }
    )
    assert tuned is not None and tuned.timeout_seconds == 12.0

    capped = get_local_tier2_tts_synthesizer(
        {
            "SSRA_LOCAL_TTS_TIER2_URL": "http://127.0.0.1:8006",
            "SSRA_LOCAL_TTS_TIER2_TIMEOUT_SECONDS": "99",
        }
    )
    assert capped is not None and capped.timeout_seconds == DEFAULT_LOCAL_TTS_TIER2_TIMEOUT_SECONDS

    with pytest.raises(ValueError, match="SSRA_LOCAL_TTS_TIER2_URL"):
        LocalSpeechT5TtsClient("https://tts.example.com")

    chain_on = resolve_voice_fallback_chain(
        LocaleCode.EN,
        env={
            "SSRA_LOCAL_TTS_URL": "http://127.0.0.1:8004",
            "SSRA_LOCAL_TTS_TIER2_URL": "http://127.0.0.1:8006",
        },
    )
    assert chain_on["tts_chain"][0]["backend"] == LOCAL_ORPHEUS_TTS_BACKEND
    tier2 = chain_on["tts_chain"][1]
    assert tier2["backend"] == LOCAL_SPEECHT5_TTS_BACKEND
    assert tier2["model"] == SPEECHT5_TTS_ONNX_REPO
    assert tier2["revision"] == SPEECHT5_TTS_ONNX_REVISION
    assert tier2["enabled"] is True
    assert chain_on["tts_chain"][2]["provider"] == "cloudflare_workers_ai"

    chain_off = resolve_voice_fallback_chain(LocaleCode.EN, env={})
    assert chain_off["tts_chain"][1]["backend"] == "mms_tts"


def test_tier1_budget_and_silent_audio_hand_off_cleanly_to_local_tier2() -> None:
    orpheus_calls = 0
    speecht5_calls = 0

    def orpheus_budget(request: httpx.Request) -> httpx.Response:
        nonlocal orpheus_calls
        orpheus_calls += 1
        return httpx.Response(503, json={"error": "orpheus_cpu_budget_exceeded", "max_chars": 24})

    def speecht5_ok(request: httpx.Request) -> httpx.Response:
        nonlocal speecht5_calls
        speecht5_calls += 1
        return httpx.Response(200, content=_AUDIBLE_WAV, headers={"Content-Type": "audio/wav"})

    t1 = LocalOrpheusTtsClient(
        "http://127.0.0.1:8004",
        transport=httpx.MockTransport(orpheus_budget),
        failure_threshold=2,
    )
    t2 = LocalSpeechT5TtsClient(
        "http://127.0.0.1:8006",
        transport=httpx.MockTransport(speecht5_ok),
        failure_threshold=2,
    )
    for _ in range(3):
        res = synthesize_with_cloudflare_fallback(
            "PAYE monthly returns are due on the fifteenth.",
            locale=LocaleCode.EN,
            local_synthesizer=t1,
            local_tier2_synthesizer=t2,
            env={},
        )
        assert res.error is None
        assert res.backend == LOCAL_SPEECHT5_TTS_BACKEND
        assert has_audible_tts_audio(res.audio) is True
        eng = describe_speech_engine(res.backend, "tts")
        assert eng["tier"] == "local"
        assert eng["fallback_used"] is False
        assert eng["disclosure"] is None
    # 2-vCPU length handoff MUST NOT trip Tier-1 Orpheus's circuit breaker.
    assert orpheus_calls == 3 and speecht5_calls == 3
    assert t1.circuit_state == "closed"
    t1.close()
    t2.close()

    # Near-silent PCM-16 WAV from Tier-1 IS rejected, trips Tier-1 breaker after threshold, and hands off to Tier-2.
    t1_silent = LocalOrpheusTtsClient(
        "http://127.0.0.1:8004",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200, content=_SILENT_WAV, headers={"Content-Type": "audio/wav"}
            )
        ),
        failure_threshold=2,
    )
    t2_ok = LocalSpeechT5TtsClient(
        "http://127.0.0.1:8006",
        transport=httpx.MockTransport(speecht5_ok),
    )
    res_silent_fallback = synthesize_with_cloudflare_fallback(
        "Hello.",
        locale=LocaleCode.EN,
        local_synthesizer=t1_silent,
        local_tier2_synthesizer=t2_ok,
        env={},
    )
    assert res_silent_fallback.backend == LOCAL_SPEECHT5_TTS_BACKEND
    # Direct Tier-2 silent output raises descriptive error naming SpeechT5, not Orpheus.
    t2_silent = LocalSpeechT5TtsClient(
        "http://127.0.0.1:8006",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200, content=_SILENT_WAV, headers={"Content-Type": "audio/wav"}
            )
        ),
    )
    with pytest.raises(RuntimeError, match="local SpeechT5 ONNX TTS returned invalid, silent"):
        t2_silent("Hello.", language="en", voice="ssra_eng_0001")
    t1_silent.close()
    t2_ok.close()
    t2_silent.close()


def test_runtime_wires_tier2_status_cache_and_receptionist_turn() -> None:
    t2_calls = 0

    def t1_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok", "cpu_max_chars": 24})
        return httpx.Response(503, json={"error": "orpheus_cpu_budget_exceeded", "max_chars": 24})

    def t2_handler(request: httpx.Request) -> httpx.Response:
        nonlocal t2_calls
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok", "engine": "onnxruntime-cpu"})
        t2_calls += 1
        return httpx.Response(200, content=_AUDIBLE_WAV, headers={"Content-Type": "audio/wav"})

    t1 = LocalOrpheusTtsClient("http://127.0.0.1:8004", transport=httpx.MockTransport(t1_handler))
    t2 = LocalSpeechT5TtsClient("http://127.0.0.1:8006", transport=httpx.MockTransport(t2_handler))
    app = create_runtime_app(local_tts_synthesizer=t1, local_tier2_tts_synthesizer=t2)
    with TestClient(app) as tc:
        st = tc.get("/v1/voice/status").json()
        assert st["local_health"]["tts"]["ready"] is True
        assert st["local_health"]["tts_tier2"]["ready"] is True
        assert st["speech_engines"]["tts"]["local"] is True

        fixed_prompt = sorted(fixed_voice_prompts())[0]
        r1 = tc.post(
            "/v1/voice/tts",
            json={"text": fixed_prompt, "locale": "en", "voice": "ssra_eng_0001"},
        )
        r2 = tc.post(
            "/v1/voice/tts",
            json={"text": fixed_prompt, "locale": "en", "voice": "ssra_eng_0001"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json()["backend"] == LOCAL_SPEECHT5_TTS_BACKEND
        assert r2.json()["backend"] == f"{LOCAL_SPEECHT5_TTS_BACKEND}+cache"
        assert r2.json()["latency_ms"] == 0.0
        assert r2.json()["engine"]["tier"] == "local"
        assert r2.json()["engine"]["fallback_used"] is False
        assert t2_calls == 1
    t1.close()
    t2.close()


def test_speecht5_server_normalization_chunking_and_audio_math() -> None:
    server = _server_module()

    assert server.is_supported_locale("en") is True
    assert server.is_supported_locale("en-US") is True
    assert server.is_supported_locale("eng") is True
    assert server.is_supported_locale("ar") is False
    assert server.is_supported_locale("din") is False

    assert server._resolve_cpu_threads("auto") >= 1
    assert server._resolve_cpu_threads("2") == 2

    assert (
        server.normalize_speecht5_text("PAYE tax is 25,000 SSP due on the 15th (10%).")
        == "pay as you earn tax is twenty five thousand South Sudanese pounds due on the fifteenth (ten percent)."
    )
    assert server.normalize_speecht5_text("Rate 12.5% & $100") == (
        "Rate twelve point five percent and dollars one hundred"
    )
    assert server.normalize_speecht5_text("1st 2nd 3rd 5th 20th 21st 25,000th") == (
        "first second third fifth twentieth twenty first twenty five thousandth"
    )
    assert server.normalize_speecht5_text("Call +211912 or code 007") == (
        "Call plus two one one nine one two or code zero zero seven"
    )
    assert server.normalize_speecht5_text("1000000000000000") == ("one " + " ".join(["zero"] * 15))
    assert (
        server.normalize_speecht5_text("25,000SSP") == "twenty five thousand South Sudanese pounds"
    )
    assert (
        server.normalize_speecht5_text("25000SSP") == "twenty five thousand South Sudanese pounds"
    )
    assert server.normalize_speecht5_text("500USD") == "five hundred United States dollars"
    assert (
        server.normalize_speecht5_text("Visit customs dot eservices dot gov dot s s")
        == "Visit customs dot eservices dot gov dot south sudan"
    )
    assert server.normalize_speecht5_text("HS8703") == "HS eight seven zero three"
    for attached in ("25000SSP", "25,000SSP", "T4", "2G", "3G", "HS8703", "2+2=4"):
        normalized = server.normalize_speecht5_text(attached)
        assert not any(ch.isdigit() for ch in normalized), (
            f"digits leaked: {attached} -> {normalized}"
        )
    assert server.normalize_speecht5_text("2+2=4") == "two plus two equals four"
    assert (
        server.normalize_speecht5_text("“Hello”—SSRA’s e-Tax portal (Africa/Juba)…")
        == '"Hello", South Sudan Revenue Authority\'s e tax portal (Africa Juba)...'
    )

    assert server.split_tts_chunks("   ") == []
    assert server.split_tts_chunks("Short text.", max_chars=80) == ["Short text."]
    chunks = server.split_tts_chunks(
        "PAYE monthly returns are due on the fifteenth. Business Profit Tax is due annually; "
        "please contact SSRA Juba office, or visit the e-Tax portal for assistance.",
        max_chars=60,
    )
    assert len(chunks) >= 3 and all(len(c) <= 60 for c in chunks)
    assert len(server.split_tts_chunks("x" * 190, max_chars=80)) == 3
    # Without a comma the model often repeats the last words of such a piece, or does not end it.
    assert server.split_tts_chunks("one two three four five.", max_chars=12) == [
        "one two,",
        "three four,",
        "five.",
    ]

    vocab = {"<unk>": 3, "</s>": 2, "\u2581": 4, "H": 35, "i": 10, ".": 26}
    assert server.tokenize_speecht5("Hi.", vocab) == [4, 35, 10, 26, 2]
    assert server.tokenize_speecht5("Hi!", vocab) == [4, 35, 10, 3, 2]
    with pytest.raises(ValueError, match="empty_text"):
        server.tokenize_speecht5("   ", vocab)

    # RMS, DC-offset-masked silence, non-finite FP16 NaN/Inf, & normalization guards.
    assert server._compute_pcm_rms([]) == 0.0
    with pytest.raises(RuntimeError, match="speecht5_silent_audio_output"):
        server._polish_and_normalize_pcm([0.001] * 200, min_raw_rms=0.008)
    with pytest.raises(RuntimeError, match="speecht5_silent_audio_output"):
        server._polish_and_normalize_pcm(
            [0.1 + 0.001 * math.sin(2 * math.pi * i / 20.0) for i in range(400)],
            min_raw_rms=0.008,
        )
    with pytest.raises(RuntimeError, match="speecht5_nonfinite_audio_output"):
        server._polish_and_normalize_pcm([float("nan")] * 400)
    with pytest.raises(RuntimeError, match="speecht5_nonfinite_audio_output"):
        server._polish_and_normalize_pcm([0.2, float("inf"), -0.2] * 200)
    polished, rms = server._polish_and_normalize_pcm(
        [0.4 + 0.2 * math.sin(2 * math.pi * i / 20.0) for i in range(400)]
    )
    assert rms >= 0.015
    assert abs(polished[0]) < 1e-6 and abs(polished[-1]) < 1e-6

    joined = server.concat_pcm_chunks_with_crossfade([[0.2] * 500, [-0.2] * 500])
    assert 500 < len(joined) < 1000
    assert server.concat_pcm_chunks_with_crossfade([]) == []

    wav = server.pcm_float32_to_wav_bytes([0.0, 0.5, -0.5, float("nan"), float("inf"), 2.0, -2.0])
    with wave.open(io.BytesIO(wav), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 7


def test_a_piece_that_does_not_end_is_spoken_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model draws random numbers. One unlucky draw must not cost the caller the whole reply."""
    server = _server_module()
    loud_wave = [0.25 * math.sin(2 * math.pi * i / 32.0) for i in range(640)]
    spoken: list[str] = []
    draws_without_end = 1

    def draw(chunk: str, **_kwargs: Any) -> list[float]:
        spoken.append(chunk)
        if spoken.count(chunk) <= draws_without_end:
            raise server.RunOnSpeechError
        return loud_wave

    monkeypatch.setattr(server, "_synthesize_single_chunk", draw)
    models: dict[str, Any] = {
        "encoder": object(),
        "decoder": object(),
        "vocoder": object(),
        "vocab": {"<unk>": 3},
        "speaker": [0.0] * 512,
    }
    _wav, pieces, rms = server.synthesize_speech_with_metrics("Pay on time.", **models)
    assert (pieces, len(spoken)) == (1, 2)
    assert rms >= server.MIN_OUTPUT_RMS

    spoken.clear()
    draws_without_end = 2
    with pytest.raises(server.RunOnSpeechError, match="speecht5_max_steps_exceeded"):
        server.synthesize_speech_with_metrics("Pay on time.", **models)
    assert len(spoken) == 2


def test_speecht5_server_http_contract_with_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _server_module()

    server._state["encoder"] = None
    server._state["decoder"] = None
    server._state["vocoder"] = None
    server._state["vocab"] = None
    server._state["speaker"] = None
    server._state["error"] = None

    with pytest.raises(RuntimeError, match="speecht5_not_loaded"):
        server.synthesize_speech_with_metrics("Hello.")

    loud_wave = [0.25 * math.sin(2 * math.pi * i / 32.0) for i in range(640)]
    silent_wave = [0.0005 for _ in range(640)]
    mode = {"kind": "ok"}

    def fake_single_chunk(*_args: Any, **_kwargs: Any) -> list[float]:
        if mode["kind"] == "boom":
            raise RuntimeError("ort_boom")
        if mode["kind"] == "internal_value_error":
            raise ValueError("internal_shape_mismatch")
        if mode["kind"] == "nan":
            return [float("nan")] * 640
        if mode["kind"] == "inf":
            return [0.2, float("inf"), -0.2] * 200
        if mode["kind"] == "silent":
            return silent_wave
        return loud_wave

    monkeypatch.setattr(server, "_synthesize_single_chunk", fake_single_chunk)

    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            assert http.get(f"{base}/healthz").status_code == 503
            # Normal startup loading returns error="loading" (non-breaker-counting on Tier-2),
            # whereas terminal load failure returns error="load_failed" (counts against breaker).
            loading_resp = http.post(
                f"{base}/v1/synthesize", json={"text": "Hi.", "language": "en"}
            )
            assert loading_resp.status_code == 503 and loading_resp.json()["error"] == "loading"
            load_cli = LocalSpeechT5TtsClient(base, failure_threshold=2)
            for _ in range(3):
                with pytest.raises(RuntimeError, match="HTTP 503"):
                    load_cli("Hi.", language="en", voice="ssra_eng_0001")
            assert load_cli.circuit_state == "closed"

            server._state["error"] = "FileNotFoundError"
            assert http.get(f"{base}/healthz").json()["status"] == "error"
            failed_resp = http.post(f"{base}/v1/synthesize", json={"text": "Hi.", "language": "en"})
            assert failed_resp.status_code == 503 and failed_resp.json()["error"] == "load_failed"
            for _ in range(2):
                with pytest.raises(RuntimeError, match="HTTP 503"):
                    load_cli("Hi.", language="en", voice="ssra_eng_0001")
            assert load_cli.circuit_state == "open"
            load_cli.close()

            # Mark loaded with sentinel stubs.
            server._state["error"] = None
            server._state["encoder"] = object()
            server._state["decoder"] = object()
            server._state["vocoder"] = object()
            server._state["vocab"] = {"<unk>": 3, "</s>": 2, "\u2581": 4}
            server._state["speaker"] = [0.0] * 512

            health = http.get(f"{base}/healthz")
            assert health.status_code == 200
            assert health.json()["model"] == SPEECHT5_TTS_ONNX_REPO
            assert health.json()["min_output_rms"] == server.MIN_OUTPUT_RMS

            assert http.get(f"{base}/nope").status_code == 404
            assert http.post(f"{base}/nope", json={}).status_code == 404
            assert http.post(f"{base}/v1/synthesize", content=b"").status_code == 400
            assert http.post(f"{base}/v1/synthesize", content=b"{").status_code == 400
            assert http.post(f"{base}/v1/synthesize", json=["bad"]).status_code == 400
            assert http.post(f"{base}/v1/synthesize", json={"text": "   "}).status_code == 400
            assert (
                http.post(
                    f"{base}/v1/synthesize",
                    content=b"a" * (server.MAX_BODY_BYTES + 10),
                ).status_code
                == 413
            )
            # Overlong language tag is truncated in 422 response (P2).
            bad_lang = http.post(
                f"{base}/v1/synthesize",
                json={"text": "Marhaba", "language": "ar_" + "x" * 100},
            )
            assert bad_lang.status_code == 422
            assert len(bad_lang.json()["language"]) <= 16
            # Non-ASCII superscript Content-Length returns 400 cleanly (P2).
            import socket

            with socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=2) as sk:
                sk.sendall(
                    b"POST /v1/synthesize HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Content-Length: \xb2\r\nConnection: close\r\n\r\n"
                )
                status_line = sk.makefile("rb").readline().decode("ascii", errors="replace").strip()
                parts = status_line.split()
                assert len(parts) >= 2 and int(parts[1]) == 400
            assert (
                http.post(
                    f"{base}/v1/synthesize",
                    json={"text": "A" * (server.MAX_TTS_CHARS + 5), "language": "en"},
                ).status_code
                == 422
            )
            # Adversarial digit string expands beyond max chunk cap -> 422 (does NOT trip breaker).
            assert (
                http.post(
                    f"{base}/v1/synthesize",
                    json={"text": " ".join(["999999999999"] * 25), "language": "en"},
                ).status_code
                == 422
            )

            # Single-flight busy lock -> 503.
            assert server._synth_lock.acquire(blocking=False)
            try:
                busy = http.post(
                    f"{base}/v1/synthesize", json={"text": "PAYE due date.", "language": "en"}
                )
                assert busy.status_code == 503 and busy.json()["error"] == "busy"
            finally:
                server._synth_lock.release()

            # Silent audio, NaN/Inf FP16 outputs, internal ValueError, & ORT error -> 503 (never 200/422).
            for kind in ("silent", "nan", "inf", "internal_value_error", "boom"):
                mode["kind"] = kind
                err_r = http.post(
                    f"{base}/v1/synthesize", json={"text": "Hello.", "language": "en"}
                )
                assert err_r.status_code == 503, f"expected 503 for {kind}, got {err_r.status_code}"
            mode["kind"] = "ok"

            # Happy path + end-to-end via LocalSpeechT5TtsClient.
            ok = http.post(
                f"{base}/v1/synthesize",
                json={"text": "PAYE tax is 25000 SSP due on day 15.", "language": "en"},
            )
            assert ok.status_code == 200
            assert ok.headers["content-type"] == "audio/wav"
            assert ok.headers["x-ssra-tts-engine"] == "speecht5_onnx"
            assert ok.headers["x-ssra-tts-speaker"] == server.SPEECHT5_SPEAKER_ID
            assert float(ok.headers["x-ssra-tts-rms"]) >= server.MIN_OUTPUT_RMS
            assert has_audible_tts_audio(ok.content) is True

            cli = LocalSpeechT5TtsClient(base)
            synth = cli(
                "PAYE monthly returns are due on the 15th.", language="en", voice="ssra_eng_0002"
            )
            assert synth.backend == LOCAL_SPEECHT5_TTS_BACKEND
            assert synth.voice == server.SPEECHT5_SPEAKER_ID
            assert has_audible_tts_audio(synth.audio) is True
            assert cli.health_status(cache_ttl_seconds=0.0)["details"]["completed_requests"] >= 2
            cli.close()
    finally:
        httpd.shutdown()


def test_speecht5_single_chunk_kv_cache_stop_token_and_load_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """P2 regression: exercise real _synthesize_single_chunk KV loop and _load_models with stub numpy/ORT."""
    import json
    import sys
    import types

    server = _server_module()

    class _FakeArray:
        def __init__(self, data: Any, shape: tuple[int, ...] | None = None) -> None:
            self.data = data
            self.shape = shape if shape is not None else (len(data),)
            self.size = len(data) if isinstance(data, list) else 1

        def astype(self, _dtype: Any) -> _FakeArray:
            return self

        def reshape(self, *shape: int) -> _FakeArray:
            return _FakeArray(self.data, shape=shape)

        def copy(self) -> _FakeArray:
            return _FakeArray(
                list(self.data) if isinstance(self.data, list) else self.data, self.shape
            )

        def __ge__(self, thr: float) -> list[bool]:
            vals = self.data if isinstance(self.data, list) else [self.data]
            return [float(v) >= thr for v in vals]

    def _np_array(obj: Any, dtype: Any = None) -> _FakeArray:
        return _FakeArray(obj)

    def _np_asarray(obj: Any, dtype: Any = None) -> _FakeArray:
        return obj if isinstance(obj, _FakeArray) else _FakeArray(obj)

    def _np_zeros(shape: tuple[int, ...], dtype: Any = None) -> _FakeArray:
        return _FakeArray([0.0], shape=shape)

    def _np_frombuffer(buf: bytes, dtype: Any = None) -> _FakeArray:
        return _FakeArray([0.0] * (len(buf) // 4))

    def _np_concatenate(items: list[_FakeArray], axis: int = 0) -> _FakeArray:
        return _FakeArray([item.data for item in items], shape=(len(items), 80))

    def _np_sum(flags: list[bool]) -> int:
        return sum(1 for x in flags if x)

    fake_np = types.SimpleNamespace(
        int64="int64",
        float32="float32",
        float64="float64",
        array=_np_array,
        asarray=_np_asarray,
        zeros=_np_zeros,
        frombuffer=_np_frombuffer,
        concatenate=_np_concatenate,
        sum=_np_sum,
    )
    monkeypatch.setitem(sys.modules, "numpy", fake_np)

    class StubEncoder:
        def run(self, _out: Any, feeds: dict[str, Any]) -> list[Any]:
            assert "input_ids" in feeds
            return [_FakeArray([1.0]), _FakeArray([1])]

    class StubDecoder:
        def __init__(self, *, stop_at: int | None) -> None:
            self.stop_at = stop_at
            self.steps = 0
            self.seen_cache_flags: list[bool] = []
            self.seen_enc_keys: list[Any] = []

        def run(self, _out: Any, feeds: dict[str, Any]) -> list[Any]:
            self.seen_cache_flags.append(bool(feeds["use_cache_branch"].data[0]))
            self.seen_enc_keys.append(feeds["past_key_values.0.encoder.key"].data)
            step = self.steps
            self.steps += 1
            prob = [0.0, 0.9] if (self.stop_at is not None and step >= self.stop_at) else [0.0, 0.0]
            present: list[Any] = []
            for layer in range(server.NUM_DECODER_LAYERS):
                present.extend(
                    [
                        _FakeArray([f"dk_{step}_{layer}"]),
                        _FakeArray([f"dv_{step}_{layer}"]),
                        _FakeArray([f"ek_{step}_{layer}"]),
                        _FakeArray([f"ev_{step}_{layer}"]),
                    ]
                )
            return [_FakeArray([f"out_{step}"]), _FakeArray([0.1, 0.2]), _FakeArray(prob), *present]

    class StubVocoder:
        def run(self, _out: Any, feeds: dict[str, Any]) -> list[Any]:
            assert "spectrogram" in feeds
            return [_FakeArray([0.2, -0.2] * 32)]

    vocab = {"<unk>": 3, "</s>": 2, "\u2581": 4, "H": 35, "i": 10, ".": 26}
    speaker = _FakeArray([0.0] * 512, shape=(1, 512))

    dec_ok = StubDecoder(stop_at=6)
    out = server._synthesize_single_chunk(
        "Hi.",
        encoder=StubEncoder(),
        decoder=dec_ok,
        vocoder=StubVocoder(),
        vocab=vocab,
        speaker=speaker,
        deadline=server.time.monotonic() + 10.0,
    )
    assert out.size == 64
    assert dec_ok.steps == 7
    assert dec_ok.seen_cache_flags == [False, True, True, True, True, True, True]
    assert dec_ok.seen_enc_keys[1] == ["ek_0_0"]
    assert dec_ok.seen_enc_keys[-1] == ["ek_0_0"]

    with pytest.raises(server.RunOnSpeechError, match="speecht5_max_steps_exceeded"):
        server._synthesize_single_chunk(
            "Hi.",
            encoder=StubEncoder(),
            decoder=StubDecoder(stop_at=None),
            vocoder=StubVocoder(),
            vocab=vocab,
            speaker=speaker,
            deadline=server.time.monotonic() + 10.0,
        )

    with pytest.raises(TimeoutError, match="speecht5_deadline_exceeded"):
        server._synthesize_single_chunk(
            "Hi.",
            encoder=StubEncoder(),
            decoder=StubDecoder(stop_at=6),
            vocoder=StubVocoder(),
            vocab=vocab,
            speaker=speaker,
            deadline=server.time.monotonic() - 1.0,
        )

    monkeypatch.setattr(server, "MODEL_DIR", tmp_path)
    server._state["error"] = None
    server._state["encoder"] = None
    server._load_models()
    assert server._state["error"] == "FileNotFoundError"

    for fname in (
        "encoder_model_int8.onnx",
        "decoder_model_merged_blockwise_int8.onnx",
        "decoder_postnet_and_vocoder.onnx",
    ):
        (tmp_path / fname).write_bytes(b"onnx-stub")
    (tmp_path / "tokenizer.json").write_text(
        json.dumps({"model": {"vocab": vocab}}), encoding="utf-8"
    )
    (tmp_path / "speaker_embeddings.bin").write_bytes(b"\x00" * (512 * 4))

    sessions = iter([StubEncoder(), StubDecoder(stop_at=6), StubVocoder()])

    def _next_session(_path: Path) -> Any:
        return next(sessions)

    monkeypatch.setattr(server, "_create_ort_session", _next_session)
    server._state["error"] = None
    server._load_models()
    assert server._state["error"] is None
    assert server._state["encoder"] is not None
    assert server._state["decoder"] is not None
    assert server._state["vocoder"] is not None
    assert server._state["warmup_ms"] is not None


def test_tts_chain_budget_exhaustion_skips_and_forwards_timeout_seconds() -> None:
    import json

    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, content=_AUDIBLE_WAV, headers={"Content-Type": "audio/wav"})

    t2 = LocalSpeechT5TtsClient(
        "http://127.0.0.1:8006", timeout_seconds=34.0, transport=httpx.MockTransport(handler)
    )
    # Exhausted turn budget (<= 1.0 s) skips synthesis immediately without calling server.
    skipped = synthesize_with_cloudflare_fallback(
        "PAYE monthly returns.",
        locale=LocaleCode.EN,
        local_tier2_synthesizer=t2,
        chain_budget_seconds=0.5,
        env={},
    )
    assert skipped.backend == "error" and "exhausted" in (skipped.error or "")
    assert seen_bodies == []

    # Shorter remaining turn budget forwards bounded timeout_seconds in JSON payload.
    ok = synthesize_with_cloudflare_fallback(
        "PAYE monthly returns.",
        locale=LocaleCode.EN,
        local_tier2_synthesizer=t2,
        chain_budget_seconds=12.0,
        env={},
    )
    assert ok.backend == LOCAL_SPEECHT5_TTS_BACKEND
    assert len(seen_bodies) == 1
    assert 1.0 <= float(seen_bodies[0]["timeout_seconds"]) <= 12.0
    t2.close()


def test_the_image_the_start_script_and_the_server_name_the_same_model_files() -> None:
    """A name that differs would leave the demo without this voice, and only a log line would say so."""
    root = Path(__file__).resolve().parents[3]
    needed = set(
        re.findall(
            r'MODEL_DIR / "([^"]+)"',
            (root / "services/tts-speecht5/server.py").read_text(encoding="utf-8"),
        )
    )
    stage = (root / "Dockerfile").read_text(encoding="utf-8").split("AS speecht5_model\n")[1]
    packed = set(re.findall(r"^    /(\S+)$", stage.split("\nFROM ")[0], flags=re.MULTILINE))
    start = (root / "infra/space/start.sh").read_text(encoding="utf-8")
    checked = set(re.findall(r'\$\{SPEECHT5_DIR\}/([^"]+)"', start))
    assert len(needed) == 5
    assert needed == packed == checked
