"""Fair use of the voice-call store, and the content of the public voice status."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
import ssra_runtime.main as rt_main
from ssra_core import metrics
from ssra_runtime.main import create_runtime_app
from ssra_testing import AsgiTestClient
from ssra_voice import (
    LocalOrpheusTtsClient,
    LocalSpeechT5TtsClient,
    LocalWhisperAsrClient,
)


def _turn(client: AsgiTestClient, sid: str, **body: Any) -> Any:
    return client.post("/v1/voice/receptionist/turn", json={"session_id": sid, **body})


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    for key in ("SSRA_VOICE_SESSION_IDLE_TTL_SECONDS", "SSRA_VOICE_SILENT_SESSION_TTL_SECONDS"):
        monkeypatch.delenv(key, raising=False)
    clock = [1000.0]

    def monotonic() -> float:
        return clock[0]

    monkeypatch.setattr(rt_main.time, "monotonic", monotonic)
    return clock


def test_full_store_drops_the_oldest_silent_session(caplog: pytest.LogCaptureFixture) -> None:
    client = AsgiTestClient(create_runtime_app(max_voice_call_sessions=2))
    tok1 = _turn(client, "s_one").json()["session_token"]
    tok2 = _turn(client, "s_two").json()["session_token"]
    with caplog.at_level(logging.INFO, logger="ssra_runtime.voice"):
        assert _turn(client, "s_three").status_code == 200
    assert 'ssra_voice_sessions_dropped_total{reason="store_full"}' in metrics.to_prometheus()
    lines = [r.getMessage() for r in caplog.records if "voice session dropped" in r.getMessage()]
    assert lines and not any("s_one" in line for line in lines)

    # s_two was kept with its token; s_one is gone, so its id opens a new call with a new token.
    assert _turn(client, "s_two", session_token="wrong").status_code == 403
    assert _turn(client, "s_two", session_token=tok2).json()["session_token"] == tok2
    reopened = _turn(client, "s_one")
    assert reopened.status_code == 200 and reopened.json()["session_token"] != tok1


@pytest.mark.parametrize("spoken", [{"transcript": "Hello"}, {"dtmf_digit": "1"}])
def test_full_store_of_spoken_sessions_answers_429(spoken: dict[str, str]) -> None:
    client = AsgiTestClient(create_runtime_app(max_voice_call_sessions=2))
    tok1 = _turn(client, "s_one").json()["session_token"]
    assert _turn(client, "s_two", **spoken).status_code == 200
    # Speaking later protects a session that opened silent.
    assert _turn(client, "s_one", session_token=tok1, **spoken).status_code == 200
    full = _turn(client, "s_three")
    assert full.status_code == 429 and full.json()["code"] == "RATE_LIMITED"
    assert _turn(client, "s_one", session_token=tok1).json()["session_token"] == tok1


def test_full_store_drops_the_spoken_call_that_is_quiet_for_longest(now: list[float]) -> None:
    client = AsgiTestClient(create_runtime_app(max_voice_call_sessions=2))
    tok1 = _turn(client, "s_one", transcript="Hello").json()["session_token"]
    now[0] += 10.0
    _turn(client, "s_two", transcript="Hello")
    now[0] += 200.0
    assert _turn(client, "s_one", session_token=tok1, transcript="Yes").status_code == 200

    # Nobody has been quiet for five minutes yet.
    now[0] += 99.0
    assert _turn(client, "s_three").status_code == 429

    # s_two has, and s_one spoke after it.
    now[0] += 2.0
    assert _turn(client, "s_three").status_code == 200
    assert 'ssra_voice_sessions_dropped_total{reason="store_full"}' in metrics.to_prometheus()
    assert _turn(client, "s_one", session_token=tok1).json()["session_token"] == tok1


def test_blank_turn_is_not_speech() -> None:
    client = AsgiTestClient(create_runtime_app(max_voice_call_sessions=1))
    assert _turn(client, "s_one", transcript="   ", dtmf_digit=" ").status_code == 200
    assert _turn(client, "s_two").status_code == 200


def test_silent_session_ends_after_two_minutes(now: list[float]) -> None:
    client = AsgiTestClient(create_runtime_app())
    silent = _turn(client, "s_silent").json()["session_token"]
    spoken = _turn(client, "s_spoken", transcript="Hello").json()["session_token"]

    # Turns without speech do not extend the two minutes.
    now[0] += 119.0
    assert _turn(client, "s_silent", session_token=silent).json()["session_token"] == silent
    now[0] += 2.0
    assert _turn(client, "s_silent", session_token=silent).json()["session_token"] != silent
    assert 'ssra_voice_sessions_dropped_total{reason="silent"}' in metrics.to_prometheus()

    # A session with a caller turn keeps the idle limit of 30 minutes.
    now[0] = 1000.0 + 1799.0
    assert _turn(client, "s_spoken", session_token=spoken).json()["session_token"] == spoken
    now[0] += 1801.0
    reopened = _turn(client, "s_spoken", session_token=spoken).json()["session_token"]
    assert reopened != spoken

    # The id opened again without speech, so it is a silent call like any other.
    now[0] += 121.0
    assert _turn(client, "s_spoken", session_token=reopened).json()["session_token"] != reopened


def test_silent_limit_can_be_set(now: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    def lives(app: Any, seconds: float) -> bool:
        client = AsgiTestClient(app)
        token = _turn(client, "s_one").json()["session_token"]
        now[0] += seconds
        return bool(_turn(client, "s_one", session_token=token).json()["session_token"] == token)

    monkeypatch.setenv("SSRA_VOICE_SILENT_SESSION_TTL_SECONDS", "10")
    assert lives(create_runtime_app(), 9.0)
    assert not lives(create_runtime_app(), 11.0)
    monkeypatch.setenv("SSRA_VOICE_SILENT_SESSION_TTL_SECONDS", "invalid")
    assert lives(create_runtime_app(), 119.0)
    assert not lives(create_runtime_app(), 121.0)
    assert not lives(create_runtime_app(voice_call_silent_session_ttl_seconds=5.0), 6.0)
    # A silent call never outlives a spoken one.
    assert not lives(create_runtime_app(voice_call_session_ttl_seconds=3.0), 4.0)


def _health(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "status": "ok",
            "model": "some-model",
            "completed_requests": 41,
            "languages": ["en", "sna"],
        },
    )


def test_status_shows_exactly_what_its_readers_use(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_AIG_GATEWAY", "gateway-name")
    transport = httpx.MockTransport(_health)
    app = create_runtime_app(
        local_asr_transcriber=LocalWhisperAsrClient("http://127.0.0.1:8003", transport=transport),
        local_tts_synthesizer=LocalOrpheusTtsClient("http://127.0.0.1:8004", transport=transport),
        local_tier2_tts_synthesizer=LocalSpeechT5TtsClient(
            "http://127.0.0.1:8006", transport=transport
        ),
    )
    response = AsgiTestClient(app).get("/v1/voice/status")
    body = response.json()
    assert set(body) == {"speech_engines", "local_health", "voice"}
    assert set(body["speech_engines"]) == {"stt", "tts"}
    assert set(body["local_health"]) == {"stt", "tts", "tts_tier2"}
    for engine in body["speech_engines"].values():
        assert set(engine) == {"local", "cloud_fallback", "available"}
        assert engine["available"] is True
    for health in body["local_health"].values():
        assert health == {"configured": True, "ready": True, "circuit_state": "closed"}
    for row in body["voice"]:
        assert set(row) == {"locale", "listens", "place", "reason"}
    for private in ("some-model", "gateway-name", "sna"):
        assert private not in response.text

    bare = AsgiTestClient(create_runtime_app()).get("/v1/voice/status").json()
    assert set(bare) == {"speech_engines", "local_health", "voice"}
    assert all(h == {"configured": False} for h in bare["local_health"].values())
