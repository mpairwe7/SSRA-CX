"""Tier-1 CPU ASR (ADR-0033): Sunbird faster-whisper client, chain wiring and server helpers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ssra_core import LocaleCode
from ssra_voice import (
    LOCAL_FASTER_WHISPER_BACKEND,
    SUNBIRD_FASTER_WHISPER_REPO,
    LocalWhisperAsrClient,
    get_local_asr_transcriber,
    resolve_voice_fallback_chain,
    transcribe_with_cloudflare_fallback,
)

_WAV = b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 160


def _server_module() -> Any:
    path = Path(__file__).resolve().parents[2] / "asr-whisper" / "server.py"
    spec = importlib.util.spec_from_file_location("ssra_asr_server", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _client(payload: dict[str, Any], status: int = 200, seen: list[httpx.Request] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload)

    return LocalWhisperAsrClient("http://127.0.0.1:8003", transport=httpx.MockTransport(handler))


def test_local_whisper_is_tier_one_and_reports_its_model() -> None:
    seen: list[httpx.Request] = []
    client = _client(
        {"text": "What is the PAYE deadline?", "no_speech_prob": 0.01, "avg_logprob": -0.2,
         "compression_ratio": 1.3},
        seen=seen,
    )  # fmt: skip
    result = transcribe_with_cloudflare_fallback(
        _WAV, locale=LocaleCode.EN, local_transcriber=client, env={}
    )
    assert result["status"] == "ok"
    assert result["backend"] == LOCAL_FASTER_WHISPER_BACKEND
    assert result["model"] == SUNBIRD_FASTER_WHISPER_REPO
    assert seen[0].url.path == "/v1/transcribe"
    assert seen[0].url.params["language"] == "en"
    assert seen[0].content == _WAV


def test_local_whisper_failures_fall_through_to_the_next_tier() -> None:
    for status in (422, 503, 500):
        result = transcribe_with_cloudflare_fallback(
            _WAV, local_transcriber=_client({"error": "x"}, status=status), env={}
        )
        assert (
            result["status"] == "degraded"
        )  # Cloudflare is off in this env, so nothing else answers
        assert "RuntimeError" in result["error"]


def test_local_whisper_drops_text_whisper_invents_on_silence() -> None:
    silent = _client(
        {"text": "Thank you.", "no_speech_prob": 0.9, "avg_logprob": -1.5, "compression_ratio": 1.0}
    )
    assert silent(_WAV, "en") == ""


def test_local_asr_config_and_chain() -> None:
    assert get_local_asr_transcriber({}) is None
    client = get_local_asr_transcriber(
        {"SSRA_LOCAL_ASR_URL": "http://127.0.0.1:8003", "SSRA_LOCAL_ASR_TIMEOUT_SECONDS": "bad"}
    )
    assert client is not None and client.timeout_seconds == 20.0
    tuned = get_local_asr_transcriber(
        {"SSRA_LOCAL_ASR_URL": "http://127.0.0.1:8003", "SSRA_LOCAL_ASR_TIMEOUT_SECONDS": "7"}
    )
    assert tuned is not None and tuned.timeout_seconds == 7.0
    with pytest.raises(ValueError):
        LocalWhisperAsrClient("https://asr.example.com")

    chain = resolve_voice_fallback_chain(
        LocaleCode.EN, env={"SSRA_LOCAL_ASR_URL": "http://127.0.0.1:8003"}
    )
    tier1 = chain["asr_chain"][0]
    assert tier1["model"] == SUNBIRD_FASTER_WHISPER_REPO
    assert (tier1["device"], tier1["compute_type"]) == ("cpu", "int8")
    assert chain["asr_chain"][1]["provider"] == "cloudflare_workers_ai"
    assert resolve_voice_fallback_chain(LocaleCode.EN, env={})["asr_chain"][0]["model"] != (
        SUNBIRD_FASTER_WHISPER_REPO
    )


def test_server_language_map_parsing_and_resolution() -> None:
    server = _server_module()
    assert (server.DEVICE, server.COMPUTE_TYPE, server.CPU_THREADS) == ("cpu", "int8", 4)
    flat = server._parse_language_map(json.loads('{"lug": "sd", "eng": "<|en|>", "x": 3}'))
    assert flat == {"lug": "sd", "eng": "en"}
    nested = server._parse_language_map({"zul": {"faster_whisper": "br"}, "y": {"other": 1}})
    assert nested == {"zul": "br"}
    assert server._parse_language_map(["not", "a", "map"]) == {}
    assert server.resolve_language("en", flat) == "en"  # SSRA locale -> ISO 639-3 key
    assert server.resolve_language("LUG", flat) == "sd"
    assert server.resolve_language("din", flat) is None  # unmapped: refused, caller falls back
    assert server.resolve_language("  ", flat) is None


def test_server_http_contract_with_a_stub_model() -> None:
    import threading
    from types import SimpleNamespace

    server = _server_module()

    class StubModel:
        def transcribe(self, audio: Any, **kwargs: Any) -> tuple[list[Any], Any]:
            assert kwargs["language"] == "en" and kwargs["vad_filter"] is True
            seg = SimpleNamespace(
                text=" PAYE is due monthly. ", no_speech_prob=0.02, avg_logprob=-0.3,
                compression_ratio=1.2,
            )  # fmt: skip
            return [seg], SimpleNamespace(duration=2.5)

    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            assert http.get(f"{base}/healthz").status_code == 503  # still loading
            assert http.post(f"{base}/v1/transcribe?language=en", content=_WAV).status_code == 503
            server._state["model"] = StubModel()
            server._state["language_map"] = {"eng": "en"}
            assert http.get(f"{base}/healthz").json()["status"] == "ok"
            assert http.get(f"{base}/nope").status_code == 404
            assert http.post(f"{base}/nope", content=b"x").status_code == 404
            assert http.post(f"{base}/v1/transcribe?language=din", content=_WAV).status_code == 422
            ok = http.post(f"{base}/v1/transcribe?language=en", content=_WAV)
            assert ok.status_code == 200
            assert ok.json()["text"] == "PAYE is due monthly."
            assert ok.json()["no_speech_prob"] == 0.02
            # End to end through the runtime's tier-1 client.
            client = LocalWhisperAsrClient(base)
            assert client(_WAV, "en") == "PAYE is due monthly."
    finally:
        httpd.shutdown()
