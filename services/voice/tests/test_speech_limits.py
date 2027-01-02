"""Limits on local speech recognition time and on the cloud speech budget."""

from __future__ import annotations

import base64
import importlib.util
import io
import threading
import time
import wave
from collections.abc import Callable, Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from ssra_core import LocaleCode, metrics
from ssra_security import InMemorySecurityReplayStore
from ssra_voice import (
    CF_NEURONS_PER_SPEECH_REQUEST,
    CLOUD_ASR_SECONDS_PER_CHARGE,
    CLOUD_TTS_CHARS_PER_CHARGE,
    LocalWhisperAsrClient,
    cloud_asr_units,
    cloud_tts_units,
    estimate_audio_seconds,
    get_cloudflare_neurons_used_today,
    inspect_audio_for_acoustic_threats,
    reset_cloudflare_neuron_usage_for_tests,
    synthesize_with_cloudflare_fallback,
    transcribe_with_cloudflare_fallback,
)

_OGG = b"OggS" + b"\x00" * 160
_CF_ENV = {
    "FLAG_CLOUDFLARE_FALLBACK": "true",
    "CLOUDFLARE_ACCOUNT_ID": "acct-test",
    "CLOUDFLARE_API_TOKEN": "tok-test",
}


def _wav(seconds: float, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x00\x10" * int(seconds * rate))
    return buf.getvalue()


def _server_module() -> Any:
    path = Path(__file__).resolve().parents[2] / "asr-whisper" / "server.py"
    spec = importlib.util.spec_from_file_location("ssra_asr_server_limits", path)
    assert spec is not None and spec.loader is not None
    module: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def undecoded(audio: bytes) -> bytes:
        return audio

    module.decode_audio_bounded = undecoded  # PyAV lives only in the ASR venv
    return module


class _SegmentModel:
    """Yields segments lazily, as faster-whisper does; `on_segment` stands for the decode time."""

    def __init__(self, count: int, on_segment: Callable[[], None]) -> None:
        self.count = count
        self.on_segment = on_segment
        self.produced = 0

    def transcribe(self, audio: Any, **kwargs: Any) -> tuple[Generator[Any], Any]:
        def segments() -> Generator[Any]:
            for _ in range(self.count):
                self.on_segment()
                self.produced += 1
                yield SimpleNamespace(
                    text="word", no_speech_prob=0.01, avg_logprob=-0.2, compression_ratio=1.1
                )

        return segments(), SimpleNamespace(duration=2.0)


@pytest.fixture(autouse=True)
def fresh_budget() -> Generator[None]:
    reset_cloudflare_neuron_usage_for_tests()
    yield
    reset_cloudflare_neuron_usage_for_tests()


def test_server_stops_between_segments_at_the_limit() -> None:
    server = _server_module()
    now = [100.0]

    def clock() -> float:
        return now[0]

    server.time = SimpleNamespace(monotonic=clock)

    def one_second() -> None:
        now[0] += 1.0

    model = _SegmentModel(10, one_second)
    server._state["model"] = model
    with pytest.raises(server.TimeLimitError):
        server.transcribe(b"speech", "en", 2.5)
    assert model.produced == 3  # the segment in progress is finished, no further one starts
    assert server._state["time_limit_stops"] == 1
    assert server._state["completed_requests"] == 0

    # Without a passed limit the server's own default applies.
    endless = _SegmentModel(1000, one_second)
    server._state["model"] = endless
    with pytest.raises(server.TimeLimitError):
        server.transcribe(b"speech", "en")
    assert endless.produced == int(server.MAX_DECODE_SECONDS)

    # Time used up while decoding the audio: the model is not started at all.
    def slow_decode(audio: bytes) -> bytes:
        now[0] += 5.0
        return audio

    server.decode_audio_bounded = slow_decode
    never = _SegmentModel(1, one_second)
    server._state["model"] = never
    with pytest.raises(server.TimeLimitError):
        server.transcribe(b"speech", "en", 2.5)
    assert never.produced == 0


def test_server_limit_parsing_and_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("SSRA_ASR_MAX_AUDIO_SECONDS", "SSRA_ASR_MAX_DECODE_SECONDS"):
        monkeypatch.delenv(key, raising=False)
    server = _server_module()
    assert server.MAX_AUDIO_SECONDS == 20.0
    assert server.MAX_DECODE_SECONDS == 18.0
    assert server.resolve_time_limit("2.5") == 2.5
    assert server.resolve_time_limit("999") == 18.0  # a caller can only shorten the limit
    for raw in ("", "abc", "nan", "inf", "0", "-1"):
        assert server.resolve_time_limit(raw) == 18.0
    monkeypatch.setenv("SSRA_ASR_MAX_DECODE_SECONDS", "7")
    assert _server_module().resolve_time_limit("") == 7.0


def test_stopped_request_frees_the_slot_and_reads_as_a_client_timeout() -> None:
    server = _server_module()

    def short_decode() -> None:
        time.sleep(0.05)

    slow = _SegmentModel(100, short_decode)
    server._state["model"] = slow
    server._state["language_map"] = {"eng": "en"}
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    client = LocalWhisperAsrClient(base, timeout_seconds=1.0, failure_threshold=2)
    try:
        with httpx.Client(trust_env=False, timeout=5) as http:
            stopped = http.post(
                f"{base}/v1/transcribe?language=en&timeout_seconds=0.12", content=b"speech"
            )
            assert stopped.status_code == 504
            assert stopped.json() == {"error": "time_limit_exceeded"}
            assert server._busy.acquire(blocking=False)  # the slot is free again
            server._busy.release()

            with pytest.raises(httpx.ReadTimeout, match="time limit"):
                client(b"speech", "en")
            assert "ssra_voice_asr_time_limit_stops_total" in metrics.to_prometheus()
            assert client.circuit_state == "closed"
            # Same breaker treatment as the client's own timeout: the second one opens it.
            result = transcribe_with_cloudflare_fallback(_OGG, local_transcriber=client, env={})
            assert result["status"] == "degraded" and "ReadTimeout" in result["error"]
            assert client.circuit_state == "open"
            assert slow.produced < 100

            # The next caller is served, not told "busy".
            server._state["model"] = _SegmentModel(1, short_decode)
            served = http.post(f"{base}/v1/transcribe?language=en", content=b"speech")
            assert served.status_code == 200 and served.json()["text"] == "word"
            assert http.get(f"{base}/healthz").json()["time_limit_stops"] == 3
    finally:
        client.close()
        httpd.shutdown()


def test_client_passes_the_remaining_time_with_each_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "PAYE", "no_speech_prob": 0.01})

    client = LocalWhisperAsrClient("http://127.0.0.1:8003", transport=httpx.MockTransport(handler))
    client.transcribe_with_outcome(_OGG, "en")
    client.transcribe_with_outcome(_OGG, "en", timeout_seconds=6.0)
    client.transcribe_with_outcome(_OGG, "en", timeout_seconds=0.1)
    # The server gets slightly less than the client waits, which leaves time for its answer.
    assert [r.url.params["timeout_seconds"] for r in seen] == ["17.5", "5.5", "0.5"]
    client.close()


def _understated_wav(seconds: float) -> bytes:
    """Return a WAV whose header states one second of audio."""
    wav = _wav(seconds)
    one_second = 16_000
    return b"".join(
        (
            wav[:4],
            (one_second + 36).to_bytes(4, "little"),
            wav[8:40],
            one_second.to_bytes(4, "little"),
            wav[44:],
        )
    )


def test_units_grow_with_length() -> None:
    base = CF_NEURONS_PER_SPEECH_REQUEST
    step = CLOUD_ASR_SECONDS_PER_CHARGE
    assert cloud_asr_units(0.1) == cloud_asr_units(step) == base
    assert cloud_asr_units(step + 0.1) == 2 * base
    assert cloud_asr_units(10 * step) == 10 * base
    chars = CLOUD_TTS_CHARS_PER_CHARGE
    assert cloud_tts_units("a") == cloud_tts_units("a" * chars) == base
    assert cloud_tts_units("a" * (chars + 1)) == 2 * base


def test_audio_length_does_not_rest_on_the_callers_statement() -> None:
    assert estimate_audio_seconds(_wav(12.0), 0.5) == pytest.approx(12.0, abs=0.1)
    assert estimate_audio_seconds(_wav(1.0), 9.0) == 9.0
    # The header is not speech, and what it says about the length does not count.
    assert estimate_audio_seconds(_wav(5.0), 0.5) == 5.0
    assert estimate_audio_seconds(_understated_wav(21.0), 0.5) == pytest.approx(21.0, abs=0.01)
    # Compressed audio and an unreadable WAV header: judged by their size.
    assert estimate_audio_seconds(b"OggS" + b"\x00" * 160_000, 0.5) == pytest.approx(20.0, abs=0.1)
    assert estimate_audio_seconds(b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 160_000, 0.5) > 19.0


def _record_posts(monkeypatch: pytest.MonkeyPatch, reply: httpx.Response) -> list[str]:
    sent: list[str] = []

    def fake_post(url: str, **_: Any) -> httpx.Response:
        sent.append(url)
        return reply

    monkeypatch.setattr(httpx, "post", fake_post)
    return sent


def test_cloud_recognition_is_charged_by_length_and_refused_at_the_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _record_posts(monkeypatch, httpx.Response(200, json={"result": {"text": "PAYE"}}))
    env = {**_CF_ENV, "CF_NEURON_DAILY_BUDGET": "20"}

    def ask(seconds: float) -> dict[str, Any]:
        return transcribe_with_cloudflare_fallback(
            _OGG, duration_seconds=seconds, outside_allowed=True, env=env
        )

    assert ask(3.0)["status"] == "ok"
    assert get_cloudflare_neurons_used_today() == 5
    refused = ask(16.0)  # 20 units, 15 left
    assert refused["status"] == "degraded" and "budget exhausted" in refused["error"]
    assert len(sent) == 1 and get_cloudflare_neurons_used_today() == 5
    assert ask(15.0)["status"] == "ok"  # exactly what is left
    assert get_cloudflare_neurons_used_today() == 20


@pytest.mark.parametrize("reason", ["audio_too_long", "bad_audio_length"])
def test_recording_refused_as_too_long_ends_the_request(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    sent = _record_posts(monkeypatch, httpx.Response(200, json={"result": {"text": "PAYE"}}))
    env = {**_CF_ENV, "GEMINI_API_KEY": "key-test"}
    replies = [httpx.Response(500)] + [httpx.Response(413, json={"error": reason})] * 3
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return replies[len(asked) - 1]

    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    client = LocalWhisperAsrClient(
        "http://127.0.0.1:8003",
        transport=httpx.MockTransport(handler),
        failure_threshold=1,
        cooldown_seconds=15.0,
    )
    with pytest.raises(RuntimeError, match="HTTP 500"):
        client(_OGG, "en")
    assert client.circuit_state == "open"
    now[0] += 16.0  # the cooldown is over
    # Each refusal gives the half-open probe back, so the next request reaches the server too.
    for count in (2, 3, 4):
        result = transcribe_with_cloudflare_fallback(
            _OGG, local_transcriber=client, outside_allowed=True, env=env
        )
        assert result["status"] == "degraded" and result["text"] == ""
        assert result["backend"] == "unavailable"
        assert "longer or larger" in result["error"]
        assert len(asked) == count
        assert client.circuit_state == "half_open"
    assert sent == [] and get_cloudflare_neurons_used_today() == 0
    client.close()


@pytest.mark.parametrize("status", [400, 422, 500, 503, 504])
def test_other_local_failures_still_use_the_cloud(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    sent = _record_posts(monkeypatch, httpx.Response(200, json={"result": {"text": "PAYE"}}))

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "busy"})

    client = LocalWhisperAsrClient("http://127.0.0.1:8003", transport=httpx.MockTransport(handler))
    result = transcribe_with_cloudflare_fallback(
        _OGG, local_transcriber=client, outside_allowed=True, env=_CF_ENV
    )
    assert result["status"] == "ok" and result["backend"] == "cf_workers_ai"
    assert len(sent) == 1 and get_cloudflare_neurons_used_today() > 0
    client.close()


@pytest.mark.parametrize("local_status", [None, 503, 413])
@pytest.mark.parametrize(
    ("audio", "stated"),
    [(_wav(21.0), 5.0), (_understated_wav(21.0), 5.0), (_OGG, 21.0)],
    ids=["wav", "wav with an understated header", "stated length"],
)
def test_a_long_recording_never_reaches_the_cloud(
    monkeypatch: pytest.MonkeyPatch, local_status: int | None, audio: bytes, stated: float
) -> None:
    sent = _record_posts(monkeypatch, httpx.Response(200, json={"result": {"text": "PAYE"}}))

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(local_status or 500, json={"error": "busy"})

    client = LocalWhisperAsrClient("http://127.0.0.1:8003", transport=httpx.MockTransport(handler))
    result = transcribe_with_cloudflare_fallback(
        audio,
        duration_seconds=stated,
        local_transcriber=None if local_status is None else client,
        outside_allowed=True,
        env={**_CF_ENV, "GEMINI_API_KEY": "key-test"},
    )
    assert result["status"] == "degraded" and "longer or larger" in result["error"]
    assert sent == [] and get_cloudflare_neurons_used_today() == 0
    client.close()


def test_a_recording_of_exactly_the_limit_may_use_the_cloud(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _record_posts(monkeypatch, httpx.Response(200, json={"result": {"text": "PAYE"}}))
    result = transcribe_with_cloudflare_fallback(
        _wav(20.0), duration_seconds=20.0, outside_allowed=True, env=_CF_ENV
    )
    assert result["status"] == "ok" and len(sent) == 1


def test_cloud_synthesis_is_charged_by_length_and_refused_at_the_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _record_posts(
        monkeypatch,
        httpx.Response(200, content=_wav(0.5), headers={"content-type": "audio/wav"}),
    )
    env = {**_CF_ENV, "CF_NEURON_DAILY_BUDGET": "20"}

    def say(text: str) -> str | None:
        return synthesize_with_cloudflare_fallback(text, locale=LocaleCode.EN, env=env).error

    assert say("Hello") is None
    assert get_cloudflare_neurons_used_today() == 5
    assert "budget exhausted" in str(say("tax " * 80))  # 20 units, 15 left
    assert len(sent) == 1 and get_cloudflare_neurons_used_today() == 5
    assert say("tax " * 60) is None  # exactly what is left
    assert get_cloudflare_neurons_used_today() == 20


def test_each_run_of_the_regression_tool_sends_a_recording_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fixed texts come from the cache with the same bytes, and the guard refuses those again."""
    path = Path(__file__).resolve().parents[3] / "tools" / "run_call_receptionist_hf_regression.py"
    spec = importlib.util.spec_from_file_location("ssra_call_regression", path)
    assert spec is not None and spec.loader is not None
    tool: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    store = InMemorySecurityReplayStore()
    sent: list[bytes] = []

    def heard(_audio: bytes, _locale: str) -> str:
        return "synthetic words"

    def service(_url: str, payload: dict[str, Any], **_: Any) -> tuple[int, dict[str, Any]]:
        sent.append(base64.b64decode(payload["audio_base64"]))
        answer = transcribe_with_cloudflare_fallback(
            sent[-1], local_transcriber=heard, replay_store=store, env={}
        )
        return 200, {**answer, "engine": {"tier": "local"}}

    monkeypatch.setattr(tool, "_post_json", service)
    cached = _wav(2.0, rate=24_000)
    for _run in range(3):
        tool._recognise(
            "http://test", base64.b64encode(cached).decode("ascii"), "test", require_primary=False
        )
    for recording in sent:
        with wave.open(io.BytesIO(recording), "rb") as sound:
            assert 2.0 < sound.getnframes() / 24_000 <= 3.1
            assert sound.readframes(48_000) == cached[44:]
            assert not any(sound.readframes(sound.getnframes()))
        # The guard is as strict as before: the same recording is refused.
        again = inspect_audio_for_acoustic_threats(recording, replay_store=store)
        assert again.reason == "AUDIO_REPLAY_DETECTED"
