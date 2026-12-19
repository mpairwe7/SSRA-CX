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
    DEFAULT_LOCAL_TTS_TIMEOUT_SECONDS,
    LOCAL_ORPHEUS_TTS_BACKEND,
    MAX_COMPRESSED_AUDIO_BYTES,
    ORPHEUS_TTS_GGUF_FILE,
    ORPHEUS_TTS_GGUF_REPO,
    ORPHEUS_TTS_GGUF_REVISION,
    SNAC_24KHZ_ONNX_REPO,
    TTS_CHAIN_DEADLINE_BUDGET_SECONDS,
    LocalOrpheusTtsClient,
    describe_speech_engine,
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
    with pytest.raises(RuntimeError, match="invalid or oversized"):
        invalid("Hello", language="en", voice="ssra_eng_0001")

    oversized = _client(b"RIFF" + b"\x00" * (MAX_COMPRESSED_AUDIO_BYTES + 16))
    with pytest.raises(RuntimeError, match="invalid or oversized"):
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
    app = create_runtime_app(local_tts_synthesizer=_client(_WAV))
    with TestClient(app) as tc:
        status_resp = tc.get("/v1/voice/status")
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert status_body["speech_engines"]["tts"]["local"] is True
        assert status_body["speech_engines"]["tts"]["available"] is True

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
    reset_cloudflare_neuron_usage_for_tests()
