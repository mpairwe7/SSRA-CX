"""Issue #211: say when a cloud speech engine was used, and report whether playback can work."""

from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest
import ssra_runtime.main as runtime_main
from ssra_runtime.main import create_runtime_app
from ssra_testing import AsgiTestClient
from ssra_voice import (
    CF_NEURONS_PER_SPEECH_REQUEST,
    CLOUD_SPEECH_DISCLOSURE,
    LocalWhisperAsrClient,
    TtsCachedAudio,
    describe_speech_engine,
    speech_engine_availability,
)

_CF_ENV = {
    "FLAG_CLOUDFLARE_FALLBACK": "true",
    "CLOUDFLARE_ACCOUNT_ID": "acct_test",
    "CLOUDFLARE_API_TOKEN": "tok_test",
    "CF_NEURON_DAILY_BUDGET": "10000",
}
_WAV = b"RIFF\x00\x00\x00\x00WAVE" + (b"\x00" * 160)


@pytest.fixture(autouse=True)
def _no_cloud_speech(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (*_CF_ENV, "GEMINI_API_KEY", "SSRA_OQ004_CLOUD_SPEECH_APPROVED"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(
    ("backend", "tier"),
    [
        ("cf_workers_ai", "cloud"),
        ("gemini", "cloud"),
        ("gemini_tts", "cloud"),
        ("faster_whisper", "local"),
        ("orpheus_3b", "local"),
        ("error", "none"),
        ("unavailable", "none"),
        ("", "none"),
        (None, "none"),
    ],
)
def test_describe_speech_engine_tiers(backend: str | None, tier: str) -> None:
    for kind in ("stt", "tts"):
        engine = describe_speech_engine(backend, kind)  # type: ignore[arg-type]
        assert engine["tier"] == tier
        assert engine["fallback_used"] is (tier == "cloud")
        assert engine["disclosure"] == (CLOUD_SPEECH_DISCLOSURE[kind] if tier == "cloud" else None)


def test_speech_engine_availability_needs_local_or_approved_cloud() -> None:
    off = speech_engine_availability(local_asr=False, local_tts=False, env={})
    assert off["tts"] == {"local": False, "cloud_fallback": False, "available": False}
    assert off["stt"]["available"] is False

    local = speech_engine_availability(local_asr=True, local_tts=True, env={})
    assert local["tts"]["available"] and local["stt"]["available"]

    # Credentials alone are not enough in production: OQ-004 approval is still required.
    prod = speech_engine_availability(
        local_asr=False, local_tts=False, env={**_CF_ENV, "SSRA_RUNTIME_MODE": "production"}
    )
    assert prod["tts"]["cloud_fallback"] is False
    approved = speech_engine_availability(
        local_asr=False,
        local_tts=False,
        env={**_CF_ENV, "SSRA_RUNTIME_MODE": "production", "SSRA_OQ004_CLOUD_SPEECH_APPROVED": "1"},
    )
    assert approved["tts"]["available"] is True

    # Less budget than one request reserves counts as unavailable; a local engine still is.
    starved = {**_CF_ENV, "CF_NEURON_DAILY_BUDGET": str(CF_NEURONS_PER_SPEECH_REQUEST - 1)}
    low = speech_engine_availability(local_asr=False, local_tts=False, env=starved)
    assert low["tts"]["cloud_fallback"] is False and low["stt"]["available"] is False
    assert speech_engine_availability(local_asr=True, local_tts=True, env=starved)["tts"][
        "available"
    ]


def _consented_session(client: AsgiTestClient, sid: str) -> str:
    resp = client.post(
        "/v1/voice/receptionist/turn",
        json={"session_id": sid, "dtmf_digit": "1", "locale": "en", "disclosure_finished": True},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["session_token"])


def _ask(client: AsgiTestClient, sid: str, token: str) -> dict[str, Any]:
    resp = client.post(
        "/v1/voice/receptionist/turn",
        json={
            "session_id": sid,
            "session_token": token,
            "transcript": "How much is PAYE salary tax on 250000 SSP per month?",
            "locale": "en",
            "synthesize_tts": True,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_status_and_turn_report_unavailable_playback_without_calling_out() -> None:
    client = AsgiTestClient(create_runtime_app())
    status = client.get("/v1/voice/status").json()
    assert status["speech_engines"]["tts"]["available"] is False

    sid = "t211_none"
    body = _ask(client, sid, _consented_session(client, sid))
    assert body["tts_available"] is False
    assert body["tts"]["status"] == "unavailable"
    assert body["tts"]["engine"]["tier"] == "none"
    assert body["speech_disclosures"] == []


def test_local_voice_needs_no_disclosure() -> None:
    def _local(text: str, language: str, voice: str) -> TtsCachedAudio:
        return TtsCachedAudio(
            audio=_WAV, backend="orpheus_3b", voice=voice, language=language, latency_ms=1.0
        )

    client = AsgiTestClient(create_runtime_app(local_tts_synthesizer=_local))
    assert client.get("/v1/voice/status").json()["speech_engines"]["tts"]["local"] is True
    sid = "t211_local"
    body = _ask(client, sid, _consented_session(client, sid))
    assert body["tts_available"] is True
    assert body["tts"]["engine"]["tier"] == "local"
    assert body["speech_disclosures"] == []

    tts = client.post("/v1/voice/tts", json={"text": "Hello.", "locale": "en"}).json()
    assert tts["engine"] == describe_speech_engine("orpheus_3b", "tts")


def test_cloud_voice_is_disclosed_to_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _CF_ENV.items():
        monkeypatch.setenv(key, value)

    def _cloud(text: str, **_: Any) -> TtsCachedAudio:
        return TtsCachedAudio(
            audio=_WAV, backend="cf_workers_ai", voice="@cf/x", language="en", latency_ms=1.0
        )

    monkeypatch.setattr(runtime_main, "synthesize_with_cloudflare_fallback", _cloud)
    client = AsgiTestClient(create_runtime_app())
    sid = "t211_cloud"
    body = _ask(client, sid, _consented_session(client, sid))
    assert body["tts"]["engine"]["fallback_used"] is True
    assert body["speech_disclosures"] == [CLOUD_SPEECH_DISCLOSURE["tts"]]


def test_asr_response_names_the_engine() -> None:
    def server(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"languages": ["en"], "text": "What is PAYE?"})

    own = LocalWhisperAsrClient("http://127.0.0.1:8003", transport=httpx.MockTransport(server))
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=own))
    resp = client.post(
        "/v1/voice/asr",
        json={"audio_base64": base64.b64encode(_WAV).decode("ascii"), "locale": "en"},
    )
    assert resp.status_code == 200, resp.text
    engine = resp.json()["engine"]
    assert engine["kind"] == "stt" and engine["tier"] == "local" and not engine["fallback_used"]
