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
    assert silent.transcribe_with_outcome(_WAV, "en") == ("", "no_speech")

    # GAP-04: Verified local silence short-circuits immediately instead of calling cloud fallbacks.
    res_silence = transcribe_with_cloudflare_fallback(
        _WAV, locale=LocaleCode.EN, local_transcriber=silent, env={}
    )
    assert res_silence["status"] == "ok"
    assert res_silence["text"] == ""
    assert res_silence["silence_detected"] is True
    assert res_silence["backend"] == LOCAL_FASTER_WHISPER_BACKEND

    # Empty VAD segment list (and legacy empty text without segment_signals) short-circuits cleanly as silence.
    vad_empty = _client({"text": "", "segment_signals": []})
    res_vad = transcribe_with_cloudflare_fallback(
        _WAV, locale=LocaleCode.EN, local_transcriber=vad_empty, env={}
    )
    assert res_vad["status"] == "ok" and res_vad["silence_detected"] is True
    legacy_empty = _client({"text": "   "})
    res_legacy = transcribe_with_cloudflare_fallback(
        _WAV, locale=LocaleCode.EN, local_transcriber=legacy_empty, env={}
    )
    assert res_legacy["status"] == "ok" and res_legacy["silence_detected"] is True

    # Unreliable hallucination (high compression ratio) STILL falls through to next tier.
    unreliable = _client(
        {
            "text": "hello hello hello",
            "segment_signals": [
                {
                    "text": "hello hello hello",
                    "no_speech_prob": 0.05,
                    "avg_logprob": -0.2,
                    "compression_ratio": 3.5,
                }
            ],
        }
    )
    assert unreliable.transcribe_with_outcome(_WAV, "en") == ("", "unreliable")
    res_unrel = transcribe_with_cloudflare_fallback(
        _WAV, locale=LocaleCode.EN, local_transcriber=unreliable, env={}
    )
    assert res_unrel["status"] == "degraded"


def test_local_asr_config_and_chain() -> None:
    assert get_local_asr_transcriber({}) is None
    client = get_local_asr_transcriber(
        {"SSRA_LOCAL_ASR_URL": "http://127.0.0.1:8003", "SSRA_LOCAL_ASR_TIMEOUT_SECONDS": "bad"}
    )
    assert client is not None and client.timeout_seconds == 8.0
    tuned = get_local_asr_transcriber(
        {"SSRA_LOCAL_ASR_URL": "http://127.0.0.1:8003", "SSRA_LOCAL_ASR_TIMEOUT_SECONDS": "7"}
    )
    assert tuned is not None and tuned.timeout_seconds == 7.0
    capped = get_local_asr_transcriber(
        {"SSRA_LOCAL_ASR_URL": "http://127.0.0.1:8003", "SSRA_LOCAL_ASR_TIMEOUT_SECONDS": "20"}
    )  # an override can only shorten the local share of the 45 s BFF budget
    assert capped is not None and capped.timeout_seconds == 8.0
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

    decoded: list[int] = []

    def fake_decode(audio: bytes, max_seconds: float = 240.0) -> bytes:
        if audio == b"long":
            raise server.AudioTooLongError("too long")
        decoded.append(len(audio))
        return audio

    server.decode_audio_bounded = fake_decode  # PyAV lives only in the Space's ASR venv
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
            assert ok.json()["segment_signals"][0]["avg_logprob"] == -0.3
            assert decoded == [len(_WAV)]  # decoded (and length-checked) before the model ran
            long = http.post(f"{base}/v1/transcribe?language=en", content=b"long")
            assert long.status_code == 413 and long.json()["error"] == "audio_too_long"
            assert server._busy.acquire(blocking=False)  # simulate a transcription in progress
            try:
                busy = http.post(f"{base}/v1/transcribe?language=en", content=_WAV)
                assert busy.status_code == 503 and busy.json()["error"] == "busy"
            finally:
                server._busy.release()
            # End to end through the runtime's tier-1 client.
            client = LocalWhisperAsrClient(base)
            assert client(_WAV, "en") == "PAYE is due monthly."
    finally:
        httpd.shutdown()


def test_a_clean_segment_never_hides_an_unreliable_one() -> None:
    good = {"text": "PAYE is due.", "no_speech_prob": 0.1, "avg_logprob": -0.25,
            "compression_ratio": 1.0}  # fmt: skip
    bad = {"text": "invented words", "no_speech_prob": 0.1, "avg_logprob": -1.5,
           "compression_ratio": 1.0}  # fmt: skip
    silent = {"text": "Thank you.", "no_speech_prob": 0.9, "avg_logprob": -1.5,
              "compression_ratio": 1.0}  # fmt: skip
    # Averaging -0.25 and -1.5 would pass the guard; judging each segment must not.
    mixed = _client({"text": "PAYE is due. invented words", "segment_signals": [good, bad],
                     "no_speech_prob": 0.1, "avg_logprob": -0.875, "compression_ratio": 1.0})  # fmt: skip
    assert mixed(_WAV, "en") == ""
    # A segment flagged as silence is dropped; the clean speech is kept.
    trailing = _client({"segment_signals": [good, silent, {"text": "", "avg_logprob": -9}]})
    assert trailing(_WAV, "en") == "PAYE is due."
    assert _client({"segment_signals": ["not-a-dict"]})(_WAV, "en") == ""
    assert _client({"segment_signals": [{"text": "x", "avg_logprob": "nan?"}]})(_WAV, "en") == ""


def test_server_warms_up_before_reporting_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSRA_ASR_BEAM_SIZE", raising=False)
    server = _server_module()
    calls: list[dict[str, Any]] = []

    class Model:
        def transcribe(self, audio: Any, **kwargs: Any) -> tuple[list[Any], Any]:
            calls.append({"samples": len(audio), **kwargs})
            return [], None

    server._state["language_map"] = {"eng": "en"}
    server._one_second_of_silence = lambda: [0.0] * 16000  # numpy lives only in the ASR venv
    server._warm_up(Model())
    assert calls == [{"samples": 16000, "language": "en", "beam_size": 1, "vad_filter": False}]
    assert server.BEAM_SIZE == 5

    class Broken:
        def transcribe(self, audio: Any, **kwargs: Any) -> Any:
            raise RuntimeError("boom")

    server._warm_up(Broken())  # a failed warm-up is logged, never raised


def test_server_load_model_warms_up_before_publishing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Drive _load_model itself: the model must be warmed up before readiness can see it."""
    import sys
    import types

    server = _server_module()
    (tmp_path / "language_map.json").write_text(json.dumps({"eng": "en"}), encoding="utf-8")
    events: list[str] = []

    class Model:
        def __init__(self, path: str, **kwargs: Any) -> None:
            assert path == str(tmp_path)
            assert kwargs == {
                "device": server.DEVICE,
                "compute_type": server.COMPUTE_TYPE,
                "cpu_threads": server.CPU_THREADS,
            }

        def transcribe(self, audio: Any, **kwargs: Any) -> tuple[list[Any], Any]:
            # Readiness must still report "loading" while the warm-up decode runs.
            events.append("warm-up" if server._state["model"] is None else "too-late")
            return [], None

    def snapshot_download(repo_id: str, **kwargs: Any) -> str:
        assert repo_id == server.MODEL_ID
        assert kwargs == {"revision": server.REVISION, "local_files_only": True}
        return str(tmp_path)

    # faster_whisper and huggingface_hub exist only in the Space's isolated ASR virtualenv.
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    monkeypatch.setitem(
        sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=snapshot_download)
    )
    server._one_second_of_silence = lambda: [0.0] * 16000
    server._state["model"] = None
    server._state["error"] = None

    server._load_model()

    assert events == ["warm-up"]
    assert isinstance(server._state["model"], Model)
    assert server._state["error"] is None
    assert server._state["language_map"] == {"eng": "en"}


def test_server_beam_size_override_and_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_ASR_BEAM_SIZE", "1")
    assert _server_module().BEAM_SIZE == 1
    monkeypatch.setenv("SSRA_ASR_BEAM_SIZE", "0")
    assert _server_module().BEAM_SIZE == 1  # never below greedy
    monkeypatch.setenv("SSRA_ASR_BEAM_SIZE", "auto")
    monkeypatch.setenv("SSRA_ASR_CPU_THREADS", "2")
    assert _server_module().BEAM_SIZE == 1
    monkeypatch.setenv("SSRA_ASR_CPU_THREADS", "4")
    assert _server_module().BEAM_SIZE == 2
    monkeypatch.setenv("SSRA_ASR_CPU_THREADS", "8")
    assert _server_module().BEAM_SIZE == 3
