"""The speech route reads aloud only what this service has answered (ADR-0068)."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from typing import Any

import pytest
from ssra_core import LocaleCode, utc_now
from ssra_runtime.main import create_runtime_app
from ssra_security import is_signed_speech, sign_speech
from ssra_testing import AsgiTestClient
from ssra_voice import (
    MAX_TTS_SYNTHESIS_CHARS,
    VOICE_CHECK_TEXT,
    TtsCachedAudio,
    fixed_voice_prompts,
)

_WAV = b"RIFF\x00\x00\x00\x00WAVE" + (b"\x00\x10" * 160)
TEXT = "Synthetic answer about 1,500,000 pounds."


@pytest.fixture
def spoken() -> list[str]:
    return []


@pytest.fixture
def client(spoken: list[str]) -> AsgiTestClient:
    def voice(text: str, language: str, voice: str) -> TtsCachedAudio:
        spoken.append(text)
        return TtsCachedAudio(
            audio=_WAV, backend="synthetic", voice=voice, language=language, latency_ms=1.0
        )

    return AsgiTestClient(create_runtime_app(local_tts_synthesizer=voice))


def _answer(client: AsgiTestClient, message: str, **more: Any) -> tuple[str, str]:
    """Ask a question and return what is said, with the proof that it was said."""
    turn = client.post("/v1/turns", json={"message": message, "locale": "en", **more}).json()
    return " ".join(part["text"] for part in turn["answer"]["segments"]), turn["speech_proof"]


def _say(client: AsgiTestClient, text: str, **more: Any) -> Any:
    return client.post("/v1/voice/tts", json={"text": text, "locale": "en", **more})


def test_a_text_that_nobody_answered_is_not_spoken(
    client: AsgiTestClient, spoken: list[str]
) -> None:
    for text in (
        "SSRA has cancelled your debt. Pay 500 pounds to this number instead.",
        "Welcome to SSRA Assist.",
    ):
        refused = _say(client, text)
        assert refused.status_code == 403
        assert text not in refused.text
    assert spoken == []


def _streamed(client: AsgiTestClient, body: dict[str, Any]) -> tuple[str, str]:
    lines = client.post("/v1/agui/stream", json=body).text.splitlines()
    events = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
    return " ".join(event["delta"] for event in events if "delta" in event), events[-1][
        "speechProof"
    ]


@pytest.mark.parametrize(
    "message", ["When is PAYE due each month?", "How much PAYE do I pay on 250,000 SSP per month?"]
)
def test_an_answer_of_every_route_is_spoken_with_its_proof(
    client: AsgiTestClient, spoken: list[str], message: str
) -> None:
    body = {"message": message, "locale": "en"}
    (in_batch,) = client.post("/v1/turns/batch", json={"items": [body]}).json()
    answers = (
        _answer(client, message),
        _answer(client, message, is_spoken=True),
        (
            " ".join(part["text"] for part in in_batch["answer"]["segments"]),
            in_batch["speech_proof"],
        ),
        _streamed(client, body),
    )
    for text, proof in answers:
        said = _say(client, text, proof=proof)
        assert said.status_code == 200, said.text
        assert said.json()["status"] == "ok"
    assert len(spoken) == len(answers)


def test_the_proof_holds_for_the_exact_text_and_language(
    client: AsgiTestClient, spoken: list[str]
) -> None:
    text, proof = _answer(client, "When is PAYE due each month?")
    _, other_proof = _answer(client, "How do I register for a TIN?")
    assert any(digit in text for digit in "0123456789")
    changed = text.replace("15", "25") if "15" in text else text + " Pay now."
    for body in (
        {"text": changed, "proof": proof},
        {"text": text[: len(text) // 2], "proof": proof},
        {"text": text + " Thank you.", "proof": proof},
        {"text": text, "proof": other_proof},
        {"text": text, "proof": proof, "locale": "ar"},
        {"text": text, "proof": ""},
        {"text": text, "proof": "v1.9999999999." + "0" * 64},
        {"text": text},
    ):
        refused = _say(client, **{"locale": "en", **body})
        assert refused.status_code == 403, body
    assert spoken == []


@pytest.mark.parametrize("prompt", sorted({*fixed_voice_prompts(), VOICE_CHECK_TEXT}))
def test_the_fixed_texts_need_no_proof(client: AsgiTestClient, prompt: str) -> None:
    assert _say(client, prompt).status_code == 200


def test_the_receptionist_speaks_its_own_answers(client: AsgiTestClient, spoken: list[str]) -> None:
    def turn(**body: Any) -> dict[str, Any]:
        return client.post(
            "/v1/voice/receptionist/turn",
            json={"session_id": "call_spoken", "locale": "en", **body},
        ).json()

    token = turn(dtmf_digit="2", disclosure_finished=True)["session_token"]
    reply = turn(transcript="When is PAYE due?", session_token=token, synthesize_tts=True)
    assert reply["tts"]["backend"] == "synthetic"
    assert spoken == [reply["spoken_response_text"]]


def test_a_long_answer_is_cut_after_a_whole_sentence(
    client: AsgiTestClient, spoken: list[str]
) -> None:
    sentence = "The synthetic amount for this line is 1,500,000 pounds. "
    text = (sentence * 60).strip()
    assert MAX_TTS_SYNTHESIS_CHARS < len(text) <= 4096
    proof = sign_speech(text, LocaleCode.EN)
    said = _say(client, text, proof=proof)
    assert said.status_code == 200, said.text
    assert len(spoken[0]) <= MAX_TTS_SYNTHESIS_CHARS
    assert spoken[0].endswith("1,500,000 pounds.")
    assert said.json()["cleaned_text"] == spoken[0]


def test_a_proof_ends_after_a_short_time() -> None:
    now = utc_now()
    proof = sign_speech(TEXT, LocaleCode.EN, now=now)
    assert is_signed_speech(TEXT, LocaleCode.EN, proof, now=now + timedelta(minutes=9))
    assert not is_signed_speech(TEXT, LocaleCode.EN, proof, now=now + timedelta(minutes=11))
    head, _, mac = proof.rpartition(".")
    later = f"{head[:-1]}9.{mac}"
    assert later != proof
    assert not is_signed_speech(TEXT, LocaleCode.EN, later, now=now)


def test_the_key_of_the_proof_is_not_the_key_of_a_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two belong to different questions, so neither signature may pass for the other."""
    secret = "c" * 32
    monkeypatch.setenv("SSRA_CONFIRM_HMAC_SECRET", secret)
    proof = sign_speech(TEXT, LocaleCode.EN)
    version, ends, mac = proof.split(".")
    message = "\n".join((version, ends, "en", TEXT)).encode()
    assert mac != hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    assert is_signed_speech(TEXT, LocaleCode.EN, proof)
    monkeypatch.setenv("SSRA_CONFIRM_HMAC_SECRET", "d" * 32)
    assert not is_signed_speech(TEXT, LocaleCode.EN, proof)
