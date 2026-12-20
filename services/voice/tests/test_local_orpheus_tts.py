"""Tier-1 CPU TTS (ADR-0039): Orpheus-3B Multilingual Q4_K_M GGUF + SNAC 24 kHz ONNX tests."""

from __future__ import annotations

import importlib.util
import io
import json
import math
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
    CLOUD_SPEECH_DISCLOSURE,
    DEFAULT_LOCAL_TTS_TIMEOUT_SECONDS,
    LOCAL_ORPHEUS_TTS_BACKEND,
    MAX_COMPRESSED_AUDIO_BYTES,
    ORPHEUS_TTS_GGUF_FILE,
    ORPHEUS_TTS_GGUF_REPO,
    ORPHEUS_TTS_GGUF_REVISION,
    SNAC_24KHZ_ONNX_REPO,
    TTS_CHAIN_DEADLINE_BUDGET_SECONDS,
    LocalOrpheusTtsClient,
    LocalSpeechCircuitBreaker,
    describe_speech_engine,
    fixed_voice_prompts,
    get_local_tts_synthesizer,
    reset_cloudflare_neuron_usage_for_tests,
    resolve_voice_fallback_chain,
    synthesize_with_cloudflare_fallback,
)

_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 160


def _server_module() -> Any:
    path = Path(__file__).resolve().parents[2] / "tts-orpheus" / "server.py"
    spec = importlib.util.spec_from_file_location("ssra_tts_orpheus_server", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _client(
    content: bytes,
    status: int = 200,
    seen: list[httpx.Request] | None = None,
) -> LocalOrpheusTtsClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=content, headers={"Content-Type": "audio/wav"})

    return LocalOrpheusTtsClient("http://127.0.0.1:8004", transport=httpx.MockTransport(handler))


def test_local_orpheus_is_tier_one_and_reports_local_engine() -> None:
    seen: list[httpx.Request] = []
    client = _client(_WAV, seen=seen)
    result = synthesize_with_cloudflare_fallback(
        "PAYE returns are due on the 15th.",
        locale=LocaleCode.EN,
        voice="ssra_eng_0001",
        local_synthesizer=client,
        env={},
    )
    assert result.error is None
    assert result.audio == _WAV
    assert result.backend == LOCAL_ORPHEUS_TTS_BACKEND
    assert result.voice == "ssra_eng_0001"
    assert result.language == "en"
    assert seen[0].url.path == "/v1/synthesize"
    body = json.loads(seen[0].content.decode("utf-8"))
    assert body["language"] == "en"
    assert body["voice"] == "ssra_eng_0001"
    assert "PAYE" in body["text"]

    engine = describe_speech_engine(result.backend, "tts")
    assert engine["tier"] == "local"
    assert engine["fallback_used"] is False
    assert engine["disclosure"] is None


def test_local_orpheus_errors_and_invalid_audio_fall_through() -> None:
    for status in (422, 503, 500):
        result = synthesize_with_cloudflare_fallback(
            "Hello taxpayer.",
            locale=LocaleCode.EN,
            local_synthesizer=_client(b'{"error":"x"}', status=status),
            env={},
        )
        assert result.backend == "error"
        assert result.error is not None and "RuntimeError" in result.error

    invalid = _client(b"not-valid-audio")
    with pytest.raises(RuntimeError, match="invalid, silent, or oversized"):
        invalid("Hello", language="en", voice="ssra_eng_0001")

    oversized = _client(b"RIFF" + b"\x00" * (MAX_COMPRESSED_AUDIO_BYTES + 16))
    with pytest.raises(RuntimeError, match="invalid, silent, or oversized"):
        oversized("Hello", language="en", voice="ssra_eng_0001")


def test_local_orpheus_config_sovereign_guard_and_chain() -> None:
    assert get_local_tts_synthesizer({}) is None
    client = get_local_tts_synthesizer(
        {"SSRA_LOCAL_TTS_URL": "http://127.0.0.1:8004", "SSRA_LOCAL_TTS_TIMEOUT_SECONDS": "bad"}
    )
    assert client is not None and client.timeout_seconds == DEFAULT_LOCAL_TTS_TIMEOUT_SECONDS

    alt = get_local_tts_synthesizer(
        {"ORPHEUS_TTS_URL": "http://127.0.0.1:8100", "SSRA_LOCAL_TTS_TIMEOUT_SECONDS": "12"}
    )
    assert alt is not None and alt.timeout_seconds == 12.0

    capped = get_local_tts_synthesizer(
        {"SSRA_LOCAL_TTS_URL": "http://127.0.0.1:8004", "SSRA_LOCAL_TTS_TIMEOUT_SECONDS": "99"}
    )
    assert capped is not None and capped.timeout_seconds == DEFAULT_LOCAL_TTS_TIMEOUT_SECONDS

    with pytest.raises(ValueError, match="local/private"):
        LocalOrpheusTtsClient("https://tts.example.com")
    with pytest.raises(ValueError, match="local/private"):
        LocalOrpheusTtsClient("ftp://127.0.0.1:8004")

    chain_on = resolve_voice_fallback_chain(
        LocaleCode.EN, env={"SSRA_LOCAL_TTS_URL": "http://127.0.0.1:8004"}
    )
    tier1 = chain_on["tts_chain"][0]
    assert tier1["backend"] == LOCAL_ORPHEUS_TTS_BACKEND
    assert tier1["model"] == ORPHEUS_TTS_GGUF_REPO
    assert tier1["revision"] == ORPHEUS_TTS_GGUF_REVISION
    assert tier1["quantization"] == "Q4_K_M"
    assert tier1["model_file"] == ORPHEUS_TTS_GGUF_FILE
    assert tier1["vocoder"] == SNAC_24KHZ_ONNX_REPO
    assert tier1["enabled"] is True

    chain_off = resolve_voice_fallback_chain(LocaleCode.EN, env={})
    assert chain_off["tts_chain"][0]["enabled"] is False

    chain_ar = resolve_voice_fallback_chain(LocaleCode.AR, env={})
    assert chain_ar["tts_chain"][0]["backend"] == "mms_tts"


def test_runtime_voice_endpoints_use_local_orpheus_primary() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok", "quantization": "Q4_K_M"})
        calls += 1
        return httpx.Response(200, content=_WAV, headers={"Content-Type": "audio/wav"})

    client = LocalOrpheusTtsClient("http://127.0.0.1:8004", transport=httpx.MockTransport(handler))
    app = create_runtime_app(local_tts_synthesizer=client)
    with TestClient(app) as tc:
        status_resp = tc.get("/v1/voice/status")
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert status_body["speech_engines"]["tts"]["local"] is True
        assert status_body["speech_engines"]["tts"]["available"] is True
        assert status_body["local_health"]["tts"]["ready"] is True
        assert status_body["local_health"]["tts"]["circuit_state"] == "closed"

        # Non-fixed prompt is synthesized directly and never cached across callers.
        tts_resp = tc.post(
            "/v1/voice/tts",
            json={"text": "Welcome to SSRA.", "locale": "en", "voice": "ssra_eng_0001"},
        )
        assert tts_resp.status_code == 200
        tts_body = tts_resp.json()
        assert tts_body["status"] == "ok"
        assert tts_body["backend"] == LOCAL_ORPHEUS_TTS_BACKEND
        assert tts_body["audio_bytes_len"] == len(_WAV)
        assert tts_body["engine"] == describe_speech_engine(LOCAL_ORPHEUS_TTS_BACKEND, "tts")

        # Fixed non-personal SSRA prompt hits TtsPhraseCache on second call (0.0 ms).
        fixed_prompt = sorted(fixed_voice_prompts())[0]
        before_fixed = calls
        first = tc.post(
            "/v1/voice/tts",
            json={"text": fixed_prompt, "locale": "en", "voice": "ssra_eng_0001"},
        )
        second = tc.post(
            "/v1/voice/tts",
            json={"text": fixed_prompt, "locale": "en", "voice": "ssra_eng_0001"},
        )
        assert first.status_code == 200 and second.status_code == 200
        assert calls == before_fixed + 1
        assert second.json()["backend"] == f"{LOCAL_ORPHEUS_TTS_BACKEND}+cache"
        assert second.json()["latency_ms"] == 0.0
        assert second.json()["engine"]["tier"] == "local"
        assert second.json()["engine"]["fallback_used"] is False

        # Issue #211: cached cloud audio must retain cloud tier + caller disclosure.
        cloud_cached = describe_speech_engine("cf_workers_ai+cache", "tts")
        assert cloud_cached["tier"] == "cloud"
        assert cloud_cached["fallback_used"] is True
        assert cloud_cached["disclosure"] == CLOUD_SPEECH_DISCLOSURE["tts"]

        after_status = tc.get("/v1/voice/status").json()
        assert after_status["tts_phrase_cache"]["hits"] >= 1
    client.close()


def test_orpheus_server_token_prompt_and_snac_math() -> None:
    server = _server_module()

    assert server._resolve_cpu_threads("auto") >= 1
    assert server._resolve_cpu_threads("3") == 3
    assert server._resolve_max_tokens("auto", 2) == 700
    assert server._resolve_max_tokens("auto", 4) == 1200
    assert server._resolve_max_tokens("500", 2) == 500
    assert server.compute_max_predict_tokens("Hi", max_tokens_cap=700) % 7 == 0
    assert server.compute_max_predict_tokens("Hi", max_tokens_cap=140) == 140
    assert server._completion_hit_token_limit({"stopped_limit": True, "tokens": [128266]}) is True
    assert (
        server._completion_hit_token_limit(
            {"stopped_limit": True, "tokens": [128266, server.END_OF_SPEECH]}
        )
        is False
    )
    assert server._completion_hit_token_limit({"stopped_limit": True, "stopped_eos": True}) is False
    assert server._completion_hit_token_limit({"stop_type": "eos"}) is False

    assert server.resolve_orpheus_speaker("en") == "salt_eng_0001"
    assert server.resolve_orpheus_speaker("en-US", "ssra_eng_0002") == "salt_eng_0002"
    assert server.resolve_orpheus_speaker("en", "salt_eng_0003") == "salt_eng_0003"
    assert server.resolve_orpheus_speaker("ach") == "salt_ach_0001"
    assert server.resolve_orpheus_speaker("sw") == "waxal_swa_0006"
    assert server.resolve_orpheus_speaker("ar") is None
    assert server.resolve_orpheus_speaker("pga") is None
    assert server.resolve_orpheus_speaker("din") is None

    assert server.build_prompt_token_ids([server.BOS_TOKEN, 42, 99, True]) == [
        server.START_OF_HUMAN,
        server.BOS_TOKEN,
        42,
        99,
        server.END_OF_TEXT,
        server.END_OF_HUMAN,
    ]
    assert server.build_prompt_token_ids([42]) == [
        server.START_OF_HUMAN,
        server.BOS_TOKEN,
        42,
        server.END_OF_TEXT,
        server.END_OF_HUMAN,
    ]

    # One exact 7-token SNAC frame preceded by START_OF_SPEECH and followed by END_OF_SPEECH.
    frame_codes = [
        10,
        4096 + 20,
        2 * 4096 + 30,
        3 * 4096 + 40,
        4 * 4096 + 50,
        5 * 4096 + 60,
        6 * 4096 + 70,
    ]
    raw_tokens = [
        server.START_OF_AI,
        server.START_OF_SPEECH,
        server.AUDIO_TOKEN_LO + 999,  # ignored because a later START_OF_SPEECH exists
        server.START_OF_SPEECH,
        *[server.AUDIO_TOKEN_LO + c for c in frame_codes],
        server.END_OF_SPEECH,
        server.AUDIO_TOKEN_LO + 123,  # ignored after END_OF_SPEECH
    ]
    extracted = server.extract_audio_tokens({"tokens": raw_tokens})
    assert extracted == frame_codes

    # Text fallback parser when llama-server omits integer `tokens`.
    text_fallback = "".join(f"<custom_token_{10 + c}>" for c in frame_codes)
    assert (
        server.extract_audio_tokens({"content": f"<custom_token_1>{text_fallback}<custom_token_6>"})
        == frame_codes
    )
    assert server.extract_audio_tokens({}) == []

    l1, l2, l3 = server.redistribute_snac_codes([*frame_codes, 5, 6])  # partial tail dropped
    assert l1 == [10]
    assert l2 == [20, 50]
    assert l3 == [30, 40, 60, 70]
    assert server.redistribute_snac_codes([1, 2, 3]) == ([], [], [])

    # WAV encoding: NaN/+Inf/-Inf/clamping & 24 kHz mono 16-bit header.
    wav = server.pcm_float32_to_wav_bytes([[[0.0, 0.5, -0.5, math.nan, math.inf, -math.inf, 2.0]]])
    with wave.open(io.BytesIO(wav), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 24000
        assert wf.getnframes() == 7

    with pytest.raises(ValueError, match="loopback"):
        server._llama_request_json("GET", "/health", host="example.com")


def test_orpheus_server_http_contract_with_stubs() -> None:
    server = _server_module()

    frame_codes = [
        10,
        4096 + 20,
        2 * 4096 + 30,
        3 * 4096 + 40,
        4 * 4096 + 50,
        5 * 4096 + 60,
        6 * 4096 + 70,
    ]
    llama_calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_llama(
        method: str, path: str, payload: dict[str, Any] | None = None, **_: Any
    ) -> tuple[int, dict[str, Any]]:
        llama_calls.append((method, path, payload))
        if path == "/health":
            return 200, {"status": "ok"}
        if path == "/tokenize":
            return 200, {"tokens": [101, 202, 303]}
        if path == "/completion":
            return 200, {
                "tokens": [
                    server.START_OF_SPEECH,
                    *[server.AUDIO_TOKEN_LO + c for c in frame_codes],
                    server.END_OF_SPEECH,
                ]
            }
        return 404, {}

    class StubSnac:
        def run(self, output_names: list[str], feeds: dict[str, Any]) -> list[Any]:
            assert output_names == ["audio_values"]
            assert set(feeds.keys()) == {"audio_codes.0", "audio_codes.1", "audio_codes.2"}
            return [[[[0.0, 0.25, -0.25, 0.1] * 16]]]

    # Exercise direct error paths before spinning up HTTP.
    server._state["snac"] = None
    with pytest.raises(RuntimeError, match="snac_decoder_not_loaded"):
        server.synthesize_speech("Hello", speaker_id="salt_eng_0001")
    with pytest.raises(ValueError, match="no_audio_frames_generated"):
        server.decode_snac_codes_to_wav([1, 2], snac_session=StubSnac())

    def fail_tokenize(
        _method: str, _path: str, _payload: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        return 503, {}

    def fail_completion(
        _method: str, path: str, _payload: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        return (200, {"tokens": [1]}) if path == "/tokenize" else (500, {})

    with pytest.raises(RuntimeError, match="orpheus_tokenize_failed"):
        server.synthesize_speech(
            "Hello",
            speaker_id="salt_eng_0001",
            snac_session=StubSnac(),
            llama_requester=fail_tokenize,
        )
    with pytest.raises(RuntimeError, match="orpheus_completion_failed"):
        server.synthesize_speech(
            "Hello",
            speaker_id="salt_eng_0001",
            snac_session=StubSnac(),
            llama_requester=fail_completion,
        )

    def fail_truncated(
        _method: str, path: str, _payload: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        if path == "/tokenize":
            return 200, {"tokens": [1]}
        return 200, {
            "stopped_limit": True,
            "stopped_eos": False,
            "stopped_word": False,
            "tokens": [server.START_OF_SPEECH, *[server.AUDIO_TOKEN_LO + c for c in frame_codes]],
        }

    with pytest.raises(RuntimeError, match="orpheus_completion_truncated"):
        server.synthesize_speech(
            "Hello",
            speaker_id="salt_eng_0001",
            snac_session=StubSnac(),
            llama_requester=fail_truncated,
        )

    server._llama_request_json = fake_llama
    server._llama_is_ready = lambda: True
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            assert http.get(f"{base}/healthz").status_code == 503  # SNAC not loaded yet
            assert (
                http.post(
                    f"{base}/v1/synthesize", json={"text": "Hi", "language": "en"}
                ).status_code
                == 503
            )

            server._state["snac"] = StubSnac()
            health = http.get(f"{base}/healthz")
            assert health.status_code == 200
            assert health.json()["model"] == ORPHEUS_TTS_GGUF_REPO
            assert health.json()["quantization"] == "Q4_K_M"
            assert http.get(f"{base}/nope").status_code == 404
            assert http.post(f"{base}/nope", json={}).status_code == 404
            assert http.post(f"{base}/v1/synthesize", content=b"{").status_code == 400
            assert http.post(f"{base}/v1/synthesize", json=["list"]).status_code == 400
            assert http.post(f"{base}/v1/synthesize", json={"text": "   "}).status_code == 400
            assert (
                http.post(
                    f"{base}/v1/synthesize",
                    content=b"a" * (server.MAX_BODY_BYTES + 10),
                ).status_code
                == 413
            )
            assert (
                http.post(
                    f"{base}/v1/synthesize",
                    json={"text": "Marhaba", "language": "ar"},
                ).status_code
                == 422
            )
            overlong = http.post(
                f"{base}/v1/synthesize",
                json={"text": "A" * (server.MAX_TTS_CHARS + 5), "language": "en"},
            )
            assert overlong.status_code == 422
            assert overlong.json()["error"] == "text_too_long_for_orpheus"

            # Single-flight lock busy path -> 503.
            assert server._synth_lock.acquire(blocking=False)
            try:
                busy = http.post(
                    f"{base}/v1/synthesize",
                    json={"text": "PAYE due date.", "language": "en"},
                )
                assert busy.status_code == 503 and busy.json()["error"] == "busy"
            finally:
                server._synth_lock.release()

            # Happy path via raw HTTP + end-to-end via LocalOrpheusTtsClient.
            ok = http.post(
                f"{base}/v1/synthesize",
                json={
                    "text": "PAYE is due on the 15th.",
                    "language": "en",
                    "voice": "ssra_eng_0002",
                },
            )
            assert ok.status_code == 200
            assert ok.headers["content-type"] == "audio/wav"
            assert ok.headers["x-ssra-tts-speaker"] == "salt_eng_0002"
            assert ok.headers["x-ssra-tts-frames"] == "1"
            assert ok.content.startswith(b"RIFF")

            client = LocalOrpheusTtsClient(base)
            cached = client("Welcome to SSRA.", language="en", voice="ssra_eng_0001")
            assert cached.backend == LOCAL_ORPHEUS_TTS_BACKEND
            assert cached.audio.startswith(b"RIFF")
    finally:
        httpd.shutdown()


def test_tts_chain_shares_deadline_budget_across_local_and_cloud(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ssra_voice

    reset_cloudflare_neuron_usage_for_tests()
    seen_timeouts: list[float] = []
    fake_now = [1000.0]

    def fake_monotonic() -> float:
        return fake_now[0]

    def failing_local(request: httpx.Request) -> httpx.Response:
        fake_now[0] += 36.0  # local burns 36 s of the 40 s chain budget
        return httpx.Response(503, json={"error": "timeout"})

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        timeout = float(kwargs.get("timeout", 0.0))
        seen_timeouts.append(timeout)
        fake_now[0] += 3.5  # exhaust remaining budget before next target
        return httpx.Response(502, content=b"bad gateway")

    monkeypatch.setattr(ssra_voice.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(httpx, "post", fake_post)
    local_client = LocalOrpheusTtsClient(
        "http://127.0.0.1:8004", transport=httpx.MockTransport(failing_local)
    )
    res = synthesize_with_cloudflare_fallback(
        "PAYE is due monthly.",
        locale=LocaleCode.EN,
        local_synthesizer=local_client,
        env={
            "FLAG_CLOUDFLARE_FALLBACK": "true",
            "CLOUDFLARE_ACCOUNT_ID": "acct-test",
            "CLOUDFLARE_API_TOKEN": "tok-test",
            "CF_AIG_GATEWAY": "gw-test",
            "CF_AIG_TOKEN": "aig-test",
            "CF_ALLOW_DIRECT_REST_FALLBACK": "true",
            "GEMINI_API_KEY": "gem-test",
        },
    )
    assert TTS_CHAIN_DEADLINE_BUDGET_SECONDS == 40.0
    assert res.backend == "error"
    assert len(seen_timeouts) == 1
    assert 0.0 < seen_timeouts[0] <= 4.0  # capped to remaining chain deadline, skipping Gemini
    local_client.close()
    reset_cloudflare_neuron_usage_for_tests()


def test_orpheus_chunking_crossfade_warmup_and_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ssra_voice

    server = _server_module()

    # Sentence chunking keeps short inputs single-chunk and splits long multi-sentence inputs cleanly.
    assert server.split_tts_chunks("   ") == []
    assert server.split_tts_chunks("PAYE is due monthly.", max_chars=80) == ["PAYE is due monthly."]
    chunk_cap = 65
    chunks = server.split_tts_chunks(
        "PAYE monthly returns are due on the 15th. Business Profit Tax is due annually; "
        "contact SSRA Juba office, or visit the e-Tax portal for assistance.",
        max_chars=chunk_cap,
    )
    assert len(chunks) >= 3
    assert all(len(c) <= chunk_cap for c in chunks)
    # Oversized single words (> max_chars) are split at the hard limit rather than bypassing it.
    long_word_chunks = server.split_tts_chunks("a" * 181, max_chars=110)
    assert len(long_word_chunks) == 2 and all(len(c) <= 110 for c in long_word_chunks)

    # Audio polish removes DC offset and cross-fades multi-chunk waveforms cleanly.
    dc_chunk = [0.5] * 400
    polished = server._polish_pcm_chunk(dc_chunk, sample_rate=24000, edge_fade_ms=5.0)
    assert abs(sum(polished) / len(polished)) < 0.02
    assert abs(polished[0]) < 1e-6 and abs(polished[-1]) < 1e-6
    joined = server.concat_pcm_chunks_with_crossfade(
        [[0.2] * 600, [-0.2] * 600], sample_rate=24000, crossfade_ms=8.0
    )
    assert 600 < len(joined) < 1200
    assert server.concat_pcm_chunks_with_crossfade([]) == []

    # SNAC startup warm-up runs 1-frame decode and never raises on error.
    class StubSnac:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, output_names: list[str], feeds: dict[str, Any]) -> list[Any]:
            self.calls += 1
            return [[[[0.0, 0.1, -0.1, 0.05] * 64]]]

    snac = StubSnac()
    assert server._warm_up_snac(snac) is not None and snac.calls == 1

    class BrokenSnac:
        def run(self, output_names: list[str], feeds: dict[str, Any]) -> list[Any]:
            raise RuntimeError("ort_boom")

    assert server._warm_up_snac(BrokenSnac()) is None

    # Multi-chunk synthesis verifies cache_prompt=True, min_p=0.05, repeat_last_n=64, and deadline guard.
    frame_codes = [
        10,
        4096 + 20,
        2 * 4096 + 30,
        3 * 4096 + 40,
        4 * 4096 + 50,
        5 * 4096 + 60,
        6 * 4096 + 70,
    ]
    seen_completions: list[dict[str, Any]] = []

    def multi_llama(
        _method: str, path: str, payload: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        if path == "/tokenize":
            return 200, {"tokens": [10, 20, 30]}
        assert payload is not None
        seen_completions.append(payload)
        return 200, {
            "tokens": [
                server.START_OF_SPEECH,
                *[server.AUDIO_TOKEN_LO + c for c in frame_codes],
                server.END_OF_SPEECH,
            ]
        }

    wav_multi, frames_multi, chunk_count, vocoder_ms = server.synthesize_speech_with_metrics(
        "First sentence for SSRA. Second sentence for PAYE filing deadlines.",
        speaker_id="salt_eng_0001",
        snac_session=snac,
        llama_requester=multi_llama,
        chunk_max_chars=48,
    )
    assert wav_multi.startswith(b"RIFF")
    assert chunk_count == 2 and frames_multi == 2 and vocoder_ms >= 0.0
    assert seen_completions[0]["cache_prompt"] is True
    assert seen_completions[0]["min_p"] == 0.05
    assert seen_completions[0]["repeat_last_n"] == 64

    # Circuit breaker opens on 2 transient failures, admits single half-open probe, and recovers.
    fake_now = [3000.0]
    monkeypatch.setattr(ssra_voice.time, "monotonic", lambda: fake_now[0])
    breaker = LocalSpeechCircuitBreaker(failure_threshold=2, cooldown_seconds=10.0)
    assert breaker.state() == "closed"
    tok_a = breaker.acquire()
    tok_b = breaker.acquire()
    tok_c = breaker.acquire()
    assert tok_a is not None and tok_b is not None and tok_c is not None
    breaker.record_transient_failure(tok_b)
    assert breaker.state() == "closed"
    breaker.record_transient_failure(tok_c)
    assert breaker.state() == "open" and breaker.acquire() is None
    fake_now[0] += 11.0
    assert breaker.state() == "half_open"
    tok_d = breaker.acquire()
    assert tok_d is not None
    assert breaker.acquire() is None  # single probe in flight
    # Late stale response from closed epoch (A) and wrong probe id must NOT settle D's active probe.
    breaker.release_probe_without_failure(tok_a)
    breaker.record_success(tok_a)
    breaker.record_transient_failure(tok_a)
    breaker.record_success((tok_d[0], 999))
    breaker.record_transient_failure((tok_d[0], 999))
    assert breaker.allow_request() is False
    # Active probe D returning HTTP 422 releases only its own slot without resetting the breaker.
    breaker.release_probe_without_failure(tok_d)
    assert breaker.state() == "half_open"
    tok_e = breaker.acquire()
    assert tok_e is not None
    breaker.record_success(tok_e)
    assert breaker.state() == "closed"
    assert breaker.allow_request() is True

    # Risk 2 regression: TtsPhraseCache must NEVER pin cloud fallback audio across cold boot.
    from ssra_voice import TtsCachedAudio, TtsPhraseCache

    boot_cache = TtsPhraseCache(max_entries=2)
    fixed_phrase = sorted(fixed_voice_prompts())[0]
    boot_calls = 0

    def boot_synth(_text: str, *, language: str, voice: str) -> TtsCachedAudio:
        nonlocal boot_calls
        boot_calls += 1
        backend = "cf_workers_ai" if boot_calls == 1 else LOCAL_ORPHEUS_TTS_BACKEND
        return TtsCachedAudio(
            audio=_WAV, backend=backend, voice=voice, language=language, latency_ms=10.0
        )

    b1 = boot_cache.get_or_synthesize(
        fixed_phrase, language="en", voice="ssra_eng_0001", synthesizer=boot_synth
    )
    b2 = boot_cache.get_or_synthesize(
        fixed_phrase, language="en", voice="ssra_eng_0001", synthesizer=boot_synth
    )
    b3 = boot_cache.get_or_synthesize(
        fixed_phrase, language="en", voice="ssra_eng_0001", synthesizer=boot_synth
    )
    assert b1.backend == "cf_workers_ai"
    assert b2.backend == LOCAL_ORPHEUS_TTS_BACKEND
    assert b3.backend == f"{LOCAL_ORPHEUS_TTS_BACKEND}+cache"
    assert boot_calls == 2

    # Risk 3 regression: adaptive 2-vCPU chunk bound & word-boundary split on unpunctuated text.
    assert server._resolve_chunk_max_chars("auto", 700) == 110
    assert server._resolve_chunk_max_chars("auto", 1200) == 180
    unpunctuated = " ".join(["taxpayer"] * 35)
    word_chunks = server.split_tts_chunks(unpunctuated, max_chars=110)
    assert len(word_chunks) >= 3 and all(len(c) <= 110 for c in word_chunks)

    # LocalOrpheusTtsClient ignores 503 busy for breaker state, opens on unhealthy 503, + health.
    hit_count = 0

    def tts_flaky(request: httpx.Request) -> httpx.Response:
        nonlocal hit_count
        if request.url.path == "/healthz":
            return httpx.Response(200, content=b"ok-plain")
        hit_count += 1
        if hit_count <= 2:
            return httpx.Response(503, json={"error": "busy"})  # slot contention must NOT trip
        if hit_count == 3:
            return httpx.Response(503, content=b"plain-unavailable")
        if hit_count == 4:
            return httpx.Response(503, json={"error": "llama_unavailable"})
        return httpx.Response(200, content=_WAV, headers={"Content-Type": "audio/wav"})

    tts_cli = LocalOrpheusTtsClient(
        "http://127.0.0.1:8004",
        transport=httpx.MockTransport(tts_flaky),
        failure_threshold=2,
        cooldown_seconds=10.0,
    )
    assert tts_cli.health_status()["ready"] is True
    for _ in range(2):
        with pytest.raises(RuntimeError, match="HTTP 503"):
            tts_cli("Hello", language="en", voice="ssra_eng_0001")
    assert tts_cli.circuit_state == "closed"
    for _ in range(2):
        with pytest.raises(RuntimeError, match="HTTP 503"):
            tts_cli("Hello", language="en", voice="ssra_eng_0001")
    assert tts_cli.circuit_state == "open"
    before_open = hit_count
    with pytest.raises(RuntimeError, match="local_speech_circuit_open"):
        tts_cli("Hello", language="en", voice="ssra_eng_0001")
    assert hit_count == before_open
    fake_now[0] += 11.0
    ok_audio = tts_cli("Hello", language="en", voice="ssra_eng_0001")
    assert ok_audio.backend == LOCAL_ORPHEUS_TTS_BACKEND
    assert tts_cli.circuit_state == "closed"
    tts_cli.close()

    # Transport exceptions on /healthz and /synthesize fail safely and trip the circuit breaker.
    def tts_boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    err_tts = LocalOrpheusTtsClient(
        "http://127.0.0.1:8004",
        transport=httpx.MockTransport(tts_boom),
        failure_threshold=2,
        cooldown_seconds=10.0,
    )
    assert err_tts.health_status()["ready"] is False
    for _ in range(2):
        with pytest.raises(httpx.ConnectError):
            err_tts("Hello", language="en", voice="ssra_eng_0001")
    assert err_tts.circuit_state == "open"
    err_tts.close()


def test_orpheus_min_rms_guard_2vcpu_budget_handoff_and_wav_audibility() -> None:
    import struct

    from ssra_voice import TtsCachedAudio, TtsPhraseCache, has_audible_tts_audio

    server = _server_module()

    # 2-vCPU length budget resolver stays disabled (0) on >2 threads and defaults off unless configured.
    assert server._resolve_cpu_max_chars("", 2) == 0
    assert server._resolve_cpu_max_chars("0", 2) == 0
    assert server._resolve_cpu_max_chars("auto", 2) == 8
    assert server._resolve_cpu_max_chars("auto", 4) == 0
    assert server._resolve_cpu_max_chars("32", 2) == 32

    frame_codes = [
        10,
        4096 + 20,
        2 * 4096 + 30,
        3 * 4096 + 40,
        4 * 4096 + 50,
        5 * 4096 + 60,
        6 * 4096 + 70,
    ]

    def fake_llama(
        _method: str, path: str, _payload: dict[str, Any] | None = None, **_: Any
    ) -> tuple[int, dict[str, Any]]:
        if path == "/tokenize":
            return 200, {"tokens": [1, 2, 3]}
        return 200, {
            "tokens": [
                server.START_OF_SPEECH,
                *[server.AUDIO_TOKEN_LO + c for c in frame_codes],
                server.END_OF_SPEECH,
            ]
        }

    class SilentSnac:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, _out: list[str], _feeds: dict[str, Any]) -> list[Any]:
            self.calls += 1
            return [[[[0.001, -0.001, 0.0005, -0.0005] * 32]]]

    with pytest.raises(RuntimeError, match="orpheus_silent_audio_output"):
        server.synthesize_speech_with_metrics(
            "Hello.",
            speaker_id="salt_eng_0001",
            snac_session=SilentSnac(),
            llama_requester=fake_llama,
            min_output_rms=0.015,
        )

    # P2 regression: audible chunk 1 must NOT mask a silent chunk 2 on multi-chunk hosts.
    class MixedSnac:
        def __init__(self) -> None:
            self.n = 0

        def run(self, _out: list[str], _feeds: dict[str, Any]) -> list[Any]:
            self.n += 1
            if self.n == 1:
                return [[[[0.3, -0.3, 0.25, -0.25] * 32]]]
            return [[[[0.001, -0.001, 0.0005, -0.0005] * 32]]]

    with pytest.raises(RuntimeError, match="orpheus_silent_audio_output:chunk_rms"):
        server.synthesize_speech_with_metrics(
            "First sentence for SSRA. Second sentence for PAYE filing deadlines.",
            speaker_id="salt_eng_0001",
            snac_session=MixedSnac(),
            llama_requester=fake_llama,
            chunk_max_chars=48,
            min_output_rms=0.015,
        )

    # HTTP handler returns non-breaker-tripping 503 on ORPHEUS_CPU_MAX_CHARS exceedance and on silent audio.
    silent_snac = SilentSnac()
    server._state["snac"] = silent_snac
    server._llama_request_json = fake_llama
    server._llama_is_ready = lambda: True
    orig_cap = server.ORPHEUS_CPU_MAX_CHARS
    server.ORPHEUS_CPU_MAX_CHARS = 24
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            health = http.get(f"{base}/healthz").json()
            assert health["cpu_max_chars"] == 24
            assert health["min_output_rms"] == server.MIN_OUTPUT_RMS

            over_budget = http.post(
                f"{base}/v1/synthesize",
                json={
                    "text": "PAYE monthly returns are due on the fifteenth.",
                    "language": "en",
                },
            )
            assert over_budget.status_code == 503
            assert over_budget.json()["error"] == "orpheus_cpu_budget_exceeded"
            assert over_budget.json()["max_chars"] == 24

            # Short text passes budget check; SNAC runs and RMS guard triggers HTTP 503 RuntimeError.
            silent_resp = http.post(
                f"{base}/v1/synthesize", json={"text": "Hello.", "language": "en"}
            )
            assert silent_resp.status_code == 503
            assert silent_resp.json()["error"] == "RuntimeError"
            assert silent_snac.calls >= 1
    finally:
        server.ORPHEUS_CPU_MAX_CHARS = orig_cap
        httpd.shutdown()

    # Client-side WAV PCM-16 RMS validator & TtsPhraseCache poisoning guard.
    def _make_wav(amp: float) -> bytes:
        vals = [int(amp * 32767.0 * math.sin(2 * math.pi * i / 32.0)) for i in range(400)]
        pcm = struct.pack(f"<{len(vals)}h", *vals)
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
                24000,
                48000,
                2,
                16,
                b"data",
                len(pcm),
            )
            + pcm
        )

    loud_wav = _make_wav(0.3)
    silent_wav = _make_wav(0.002)
    short_silent_pcm = b"\x00\x00" * 15  # 30 bytes (< 32 bytes): must still be rejected as silent
    short_silent_wav = (
        struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(short_silent_pcm),
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            24000,
            48000,
            2,
            16,
            b"data",
            len(short_silent_pcm),
        )
        + short_silent_pcm
    )
    empty_pcm_wav = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        24000,
        48000,
        2,
        16,
        b"data",
        0,
    )
    assert has_audible_tts_audio(loud_wav) is True
    assert has_audible_tts_audio(silent_wav) is False
    assert has_audible_tts_audio(short_silent_wav) is False
    assert has_audible_tts_audio(empty_pcm_wav) is False
    assert has_audible_tts_audio(_WAV) is True  # header-only synthetic test stub stays allowed
    assert has_audible_tts_audio(b"ID3" + b"\x00" * 64) is True  # non-WAV audio stays allowed

    cache = TtsPhraseCache(max_entries=4)
    phrase = sorted(fixed_voice_prompts())[0]
    synth_calls = 0

    def flaky_silent_then_loud(_t: str, *, language: str, voice: str) -> TtsCachedAudio:
        nonlocal synth_calls
        synth_calls += 1
        return TtsCachedAudio(
            audio=silent_wav if synth_calls == 1 else loud_wav,
            backend=LOCAL_ORPHEUS_TTS_BACKEND,
            voice=voice,
            language=language,
            latency_ms=10.0,
        )

    first = cache.get_or_synthesize(
        phrase, language="en", voice="ssra_eng_0001", synthesizer=flaky_silent_then_loud
    )
    second = cache.get_or_synthesize(
        phrase, language="en", voice="ssra_eng_0001", synthesizer=flaky_silent_then_loud
    )
    third = cache.get_or_synthesize(
        phrase, language="en", voice="ssra_eng_0001", synthesizer=flaky_silent_then_loud
    )
    assert first.audio == silent_wav
    assert second.audio == loud_wav and second.backend == LOCAL_ORPHEUS_TTS_BACKEND
    assert third.audio == loud_wav and third.backend == f"{LOCAL_ORPHEUS_TTS_BACKEND}+cache"
    assert synth_calls == 2


def test_orpheus_server_honors_request_timeout_seconds() -> None:
    server = _server_module()
    captured: list[float] = []

    def fake_synth(
        text: str,
        *,
        speaker_id: str,
        request_timeout_seconds: float = 32.0,
    ) -> tuple[bytes, int, int, float]:
        captured.append(request_timeout_seconds)
        return _WAV, 7, 1, 12.5

    orig_synth = server.synthesize_speech_with_metrics
    orig_snac = server._state["snac"]
    orig_cap = server.ORPHEUS_CPU_MAX_CHARS
    server.synthesize_speech_with_metrics = fake_synth
    server._state["snac"] = object()
    server.ORPHEUS_CPU_MAX_CHARS = 0
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            for raw_timeout in (0.2, 7.5, 999.0, 10**401):
                resp = http.post(
                    f"{base}/v1/synthesize",
                    json={"text": "Hello.", "language": "en", "timeout_seconds": raw_timeout},
                )
                assert resp.status_code == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
        server.synthesize_speech_with_metrics = orig_synth
        server._state["snac"] = orig_snac
        server.ORPHEUS_CPU_MAX_CHARS = orig_cap

    assert captured == [1.0, 7.5, server.LLAMA_TIMEOUT_SECONDS, server.LLAMA_TIMEOUT_SECONDS]


def test_orpheus_llama_api_key_auth_and_shell_entrypoint_hardening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from http.server import BaseHTTPRequestHandler

    server = _server_module()
    seen_auth: list[str | None] = []

    class FakeLlama(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen_auth.append(self.headers.get("Authorization"))
            _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.dumps({"tokens": [1, 2]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            _ = (format, args)
            return

    key_file = tmp_path / "orpheus.key"
    key_file.write_text(
        "# comment\norpheus_ephemeral_key_0123456789\nsecond_key\n", encoding="utf-8"
    )
    monkeypatch.delenv("SSRA_TTS_LLAMA_API_KEY", raising=False)
    monkeypatch.setenv("SSRA_TTS_LLAMA_API_KEY_FILE", str(key_file))
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    pool = server._LlamaKeepAlivePool()
    try:
        status, parsed = pool.request_json(
            "POST", "/tokenize", {"content": "hi"}, host="127.0.0.1", port=httpd.server_address[1]
        )
        assert status == 200 and parsed == {"tokens": [1, 2]}
        assert seen_auth == ["Bearer orpheus_ephemeral_key_0123456789"]

        monkeypatch.setenv("SSRA_TTS_LLAMA_API_KEY", "orpheus_env_key_0123456789")
        status2, _ = pool.request_json(
            "POST", "/tokenize", {"content": "hi"}, host="127.0.0.1", port=httpd.server_address[1]
        )
        assert status2 == 200
        assert seen_auth[-1] == "Bearer orpheus_env_key_0123456789"
    finally:
        httpd.shutdown()
        httpd.server_close()

    monkeypatch.delenv("SSRA_TTS_LLAMA_API_KEY", raising=False)
    monkeypatch.setenv("SSRA_TTS_LLAMA_API_KEY_FILE", str(tmp_path / "missing.key"))
    assert server._read_llama_api_key() == ""

    repo_root = Path(__file__).resolve().parents[3]
    for rel in (
        "services/llm-sunflower/entrypoint.sh",
        "services/tts-orpheus/entrypoint.sh",
        "infra/space/start.sh",
    ):
        text = (repo_root / rel).read_text(encoding="utf-8")
        if rel.endswith("entrypoint.sh"):
            assert "--cors-origins" in text
            assert "--no-cors-credentials" in text
            assert "--api-key-file" in text
        else:
            assert "ORPHEUS_API_KEY_FILE" in text and "SUNFLOWER_API_KEY_FILE" in text
