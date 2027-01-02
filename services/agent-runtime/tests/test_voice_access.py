"""One check decides what voice may do, and every voice route asks it (ADR-0068)."""

from __future__ import annotations

import base64
import io
import itertools
import json
import math
import struct
import wave
from collections.abc import Callable, Iterator
from datetime import date
from functools import partial
from typing import Any

import httpx
import pytest
from ssra_core import LocaleCode, metrics
from ssra_runtime import main as runtime_main
from ssra_runtime.graphs import SSRAConversationRuntime
from ssra_runtime.main import create_runtime_app
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_security import InMemorySecurityReplayStore, StopKind, StopSwitches
from ssra_testing import AsgiTestClient
from ssra_voice import (
    LocalWhisperAsrClient,
    TtsCachedAudio,
    VoiceWerEvidence,
    reset_cloudflare_neuron_usage_for_tests,
)

CLOUD = {
    "FLAG_CLOUDFLARE_FALLBACK": "true",
    "CLOUDFLARE_ACCOUNT_ID": "acct-test",
    "CLOUDFLARE_API_TOKEN": "tok-test",
    "GEMINI_API_KEY": "key-test",
}


def _wav(pitch: float = 9.0) -> str:
    """One second of a tone. Another pitch is another recording."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(
            b"".join(struct.pack("<h", int(9000 * math.sin(i / pitch))) for i in range(16000))
        )
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _evidence(*locales: LocaleCode) -> dict[LocaleCode, VoiceWerEvidence]:
    return {
        locale: VoiceWerEvidence(
            locale=locale,
            word_error_rate=0.05,
            test_set="synthetic",
            measured_on=date(2026, 12, 1),
            utterance_count=200,
        )
        for locale in locales
    }


class SpeechServer:
    """SSRA's own speech server over HTTP, with the recordings that it was sent."""

    def __init__(self, *languages: str, health: int = 200) -> None:
        self.languages = languages
        self.health = health
        # What the server does instead of an answer: to a health check, and to every request.
        self.late: Exception | None = None
        self.dead: Exception | None = None
        self.replies: list[httpx.Response] = []
        self.heard: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.dead is not None:
            raise self.dead
        if request.url.path == "/healthz":
            if self.late is not None:
                raise self.late
            if self.health != 200:
                return httpx.Response(self.health, json={"status": "loading"})
            return httpx.Response(200, json={"status": "ok", "languages": list(self.languages)})
        self.heard.append(request.url.params["language"])
        if self.replies:
            return self.replies.pop(0)
        return httpx.Response(200, json={"text": "when is paye due"})

    def client(self) -> LocalWhisperAsrClient:
        return LocalWhisperAsrClient("http://127.0.0.1:8003", transport=httpx.MockTransport(self))


@pytest.fixture
def operator_and_runtime() -> tuple[StopSwitches, SSRAConversationRuntime]:
    store = InMemorySecurityReplayStore()
    minutes = itertools.count(0, 60)  # Every look at the switches is a minute after the last one.
    switches = StopSwitches(store, clock=lambda: float(next(minutes)))
    gateway = GovernedMcpGatewayClient(stop_switches=switches)
    return StopSwitches(store), SSRAConversationRuntime(gateway=gateway)


@pytest.fixture
def sent_outside(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Switches the outside recognisers on and lists the addresses that got a recording."""
    for key, value in CLOUD.items():
        monkeypatch.setenv(key, value)
    sent: list[str] = []

    def post(url: str, **_: Any) -> httpx.Response:
        sent.append(url)
        return httpx.Response(200, json={"result": {"text": "when is paye due"}})

    monkeypatch.setattr(httpx, "post", post)
    reset_cloudflare_neuron_usage_for_tests()
    yield sent
    reset_cloudflare_neuron_usage_for_tests()


def _asr(client: AsgiTestClient, locale: str, *, pitch: float = 9.0, **more: Any) -> dict[str, Any]:
    response = client.post(
        "/v1/voice/asr",
        json={"audio_base64": _wav(pitch), "locale": locale, "duration_seconds": 1.0, **more},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _caller(
    client: AsgiTestClient, locale: str = "en", voice_id: str | None = None
) -> Callable[..., dict[str, Any]]:
    """Opens a call, refuses the recording and returns how to say something in it."""

    def turn(**body: Any) -> dict[str, Any]:
        response = client.post(
            "/v1/voice/receptionist/turn", json={"session_id": "call_access", **body}
        )
        assert response.status_code == 200, response.text
        return response.json()

    token = turn(dtmf_digit="2", disclosure_finished=True, locale=locale, voice_id=voice_id)[
        "session_token"
    ]
    return partial(turn, session_token=token)


def _voice_status(client: AsgiTestClient) -> dict[str, dict[str, Any]]:
    return {row.pop("locale"): row for row in client.get("/v1/voice/status").json()["voice"]}


# Recognition


def test_a_language_that_the_recogniser_does_not_list_is_refused_and_stays_here(
    sent_outside: list[str],
) -> None:
    server = SpeechServer("en", "eng")
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    refused = _asr(client, "ar")
    assert (refused["status"], refused["reason"]) == ("refused", "outside_not_agreed")
    assert refused["text"] == ""
    assert refused["engine"]["tier"] == "none"
    assert server.heard == [] and sent_outside == []
    assert _asr(client, "en")["text"]
    assert server.heard == ["en"]


def test_without_an_outside_recogniser_the_reason_is_the_language() -> None:
    server = SpeechServer("en")
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    for agreed in (False, True):
        refused = _asr(client, "din", outside_agreed=agreed)
        assert (refused["status"], refused["reason"]) == ("refused", "language_not_supported")
    assert server.heard == []


def test_an_outside_recogniser_needs_the_yes_of_the_speaker(sent_outside: list[str]) -> None:
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=SpeechServer("en").client()))
    agreed = _asr(client, "ar", outside_agreed=True)
    assert agreed["status"] == "ok"
    assert agreed["engine"]["tier"] == "cloud" and agreed["engine"]["disclosure"]
    assert len(sent_outside) == 1


@pytest.mark.parametrize("status", [500, 503, 504])
def test_a_failure_here_sends_nothing_outside_without_a_yes(
    status: int, sent_outside: list[str]
) -> None:
    server = SpeechServer("en")
    server.replies = [httpx.Response(status, json={"error": "failed"})] * 2
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    assert _asr(client, "en")["status"] == "degraded"
    assert sent_outside == []


def test_a_busy_recogniser_says_so_and_takes_the_same_recording_again(
    sent_outside: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = InMemorySecurityReplayStore()

    def from_env(**_: str) -> InMemorySecurityReplayStore:
        return store

    monkeypatch.setattr(runtime_main.ValkeySecurityReplayStore, "from_env", from_env)
    server = SpeechServer("en")
    server.replies = [httpx.Response(503, json={"error": "busy"})]
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    busy = _asr(client, "en")
    assert (busy["status"], busy["text"], busy["engine"]["tier"]) == ("busy", "", "none")
    assert sent_outside == []
    assert _asr(client, "en")["status"] == "ok"
    # What was recognised once is a repeated recording, as before.
    again = client.post("/v1/voice/asr", json={"audio_base64": _wav(), "locale": "en"})
    assert again.status_code == 400 and "AUDIO_REPLAY_DETECTED" in again.text


def test_a_language_without_evidence_is_refused(sent_outside: list[str]) -> None:
    server = SpeechServer("en", "ar")
    client = AsgiTestClient(
        create_runtime_app(
            local_asr_transcriber=server.client(), wer_evidence=_evidence(LocaleCode.EN)
        )
    )
    refused = _asr(client, "ar", outside_agreed=True)
    assert (refused["status"], refused["reason"]) == ("refused", "language_not_approved")
    assert server.heard == [] and sent_outside == []


def test_a_server_that_has_not_said_its_languages_hears_nothing() -> None:
    server = SpeechServer("en", health=503)
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    assert _asr(client, "en")["reason"] == "no_engine"
    assert server.heard == []


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr("ssra_voice.time.monotonic", lambda: now[0])
    return now


def test_a_recogniser_at_work_is_not_dead(clock: list[float]) -> None:
    """It can be too busy to answer a health check in time, and it still listens."""
    server = SpeechServer("en")
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    assert _asr(client, "en")["status"] == "ok"
    server.late = httpx.ReadTimeout("the processor is busy")
    clock[0] += 60.0
    assert _voice_status(client)["en"]["listens"] is True
    assert client.get("/v1/voice/status").json()["local_health"]["stt"]["ready"] is False
    assert _asr(client, "en", pitch=7.0)["status"] == "ok"


@pytest.mark.parametrize("has_outside", [False, True])
@pytest.mark.parametrize(
    "state", [httpx.ConnectError("refused"), httpx.ConnectTimeout("nobody is there"), 503]
)
def test_status_tells_within_seconds_that_the_recogniser_is_gone(
    state: Exception | int,
    has_outside: bool,
    clock: list[float],
    request: pytest.FixtureRequest,
) -> None:
    if has_outside:
        request.getfixturevalue("sent_outside")
    gone = ("outside", "outside_not_agreed") if has_outside else ("ssra", "no_engine")
    server = SpeechServer("en")
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    assert _voice_status(client)["en"]["listens"] is True
    if isinstance(state, int):
        server.health = state
    else:
        server.dead = state
    clock[0] += 5.0
    row = _voice_status(client)["en"]
    assert row == {"listens": False, "place": gone[0], "reason": gone[1]}
    assert _asr(client, "en")["reason"] == gone[1]
    assert client.get("/v1/voice/status").json()["speech_engines"]["stt"]["local"] is False
    # It is back: the next look finds it.
    server.health, server.dead = 200, None
    clock[0] += 5.0
    assert _voice_status(client)["en"] == {"listens": True, "place": "ssra", "reason": "ok"}


def test_a_failed_recording_is_known_at_once(clock: list[float]) -> None:
    server = SpeechServer("en")
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    assert _voice_status(client)["en"]["listens"] is True
    server.dead = httpx.ConnectError("refused")
    assert _asr(client, "en")["status"] == "degraded"
    assert _voice_status(client)["en"]["reason"] == "no_engine"


def test_an_open_circuit_is_not_a_recogniser_that_listens(
    clock: list[float], sent_outside: list[str]
) -> None:
    """The server answers its health check, and every recording fails."""
    server = SpeechServer("en")
    server.replies = [httpx.Response(500, json={"error": "failed"})] * 2
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    for pitch in (5.0, 6.0):
        assert _asr(client, "en", pitch=pitch)["status"] == "degraded"
    assert _voice_status(client)["en"]["reason"] == "outside_not_agreed"
    assert sent_outside == []
    # After the pause one recording may try again, but not while the server is silent.
    clock[0] += 15.0
    server.late = httpx.ReadTimeout("the server hangs")
    assert _voice_status(client)["en"]["listens"] is False
    server.late = None
    clock[0] += 5.0
    assert _voice_status(client)["en"]["listens"] is True
    assert _asr(client, "en", pitch=7.0)["status"] == "ok"


def test_without_any_recogniser_the_reason_is_the_engine() -> None:
    assert _asr(AsgiTestClient(create_runtime_app()), "en")["reason"] == "no_engine"


# The receptionist


def test_the_receptionist_checks_the_language_of_every_turn() -> None:
    client = AsgiTestClient(create_runtime_app(wer_evidence=_evidence(LocaleCode.EN)))
    say = _caller(client)
    assert say(transcript="When is PAYE due?", locale="en")["decision_action"] == "STREAM_ASR"
    for transcript in ("When is PAYE due each month?", "yes", "repeat that"):
        refused = say(transcript=transcript, locale="din")
        assert refused["decision_action"] == "WARM_TRANSFER_TO_OFFICER", transcript
        assert refused["intent"] is None
        assert refused["spoken_response_text"] == safety_reply(
            SafetyReply.OFFICER_NOTICE, LocaleCode.DIN
        )
    # The caller can go back to a language that voice may use.
    assert say(transcript="When is PAYE due?", locale="en")["decision_action"] == "STREAM_ASR"


def test_the_receptionist_refuses_a_language_that_the_recogniser_does_not_list() -> None:
    server = SpeechServer("en")
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=server.client()))
    say = _caller(client)
    assert say(transcript="When is PAYE due?", locale="en")["decision_action"] == "STREAM_ASR"
    refused = say(transcript="When is PAYE due?", locale="din")
    assert refused["decision_action"] == "WARM_TRANSFER_TO_OFFICER"


def test_the_fixed_replies_follow_the_language_of_the_caller() -> None:
    say = _caller(AsgiTestClient(create_runtime_app()))
    notices = {
        locale: say(transcript="officer please", locale=locale)["spoken_response_text"]
        for locale in ("en", "ar", "en")
    }
    for locale, text in notices.items():
        assert text == safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode(locale))
    voices = [
        say(transcript="officer please", locale=locale)["call_state"]["voice_id"]
        for locale in ("ar", "en")
    ]
    assert voices[0].startswith("ssra_ara_") and voices[1].startswith("ssra_eng_")
    # A turn that names no language goes on in the language of the call.
    say(transcript="officer please", locale="ar")
    assert say(transcript="officer please")["spoken_response_text"] == notices["ar"]


def test_a_chosen_voice_comes_back_with_its_language() -> None:
    say = _caller(AsgiTestClient(create_runtime_app()), voice_id="ssra_eng_0003")
    voices = [
        say(transcript="officer please", locale=locale)["call_state"]["voice_id"]
        for locale in ("en", "ar", "din", "en")
    ]
    assert voices[0] == voices[3] == "ssra_eng_0003"
    assert voices[1].startswith("ssra_ara_") and voices[2].startswith("ssra_din_")


# Status


def test_status_says_the_truth_for_each_language(sent_outside: list[str]) -> None:
    client = AsgiTestClient(
        create_runtime_app(
            local_asr_transcriber=SpeechServer("en", "ach").client(),
            wer_evidence=_evidence(LocaleCode.EN, LocaleCode.AR),
        )
    )
    status = _voice_status(client)
    assert set(status) == {locale.value for locale in LocaleCode}
    assert status["en"] == {"listens": True, "place": "ssra", "reason": "ok"}
    assert status["ar"] == {
        "listens": False,
        "place": "outside",
        "reason": "outside_not_agreed",
    }
    assert status["din"] == {
        "listens": False,
        "place": "outside",
        "reason": "language_not_approved",
    }


def test_status_names_the_reason_when_nothing_outside_is_set_up() -> None:
    listed = AsgiTestClient(create_runtime_app(local_asr_transcriber=SpeechServer("en").client()))
    assert _voice_status(listed)["ar"]["reason"] == "language_not_supported"
    bare = AsgiTestClient(create_runtime_app())
    assert {row["reason"] for row in _voice_status(bare).values()} == {"no_engine"}


def test_status_says_that_staff_have_stopped_voice(
    operator_and_runtime: tuple[StopSwitches, SSRAConversationRuntime], sent_outside: list[str]
) -> None:
    def voice(text: str, language: str, voice: str) -> TtsCachedAudio:
        pytest.fail("nothing is read aloud")

    operator, runtime = operator_and_runtime
    client = AsgiTestClient(
        create_runtime_app(
            runtime,
            local_asr_transcriber=SpeechServer("en").client(),
            local_tts_synthesizer=voice,
        )
    )
    assert _voice_status(client)["en"]["listens"] is True
    operator.stop(StopKind.CHANNEL, "voice", reason="drill", by="officer-7")
    assert {(row["listens"], row["reason"]) for row in _voice_status(client).values()} == {
        (False, "stopped")
    }
    engines = client.get("/v1/voice/status").json()["speech_engines"]
    assert [engines[kind]["available"] for kind in ("stt", "tts")] == [False, False]
    for path, body in (
        ("/v1/voice/asr", {"audio_base64": _wav(), "locale": "en", "outside_agreed": True}),
        ("/v1/voice/tts", {"text": "Hello.", "locale": "en"}),
        ("/v1/voice/receptionist/turn", {"session_id": "call_stop", "transcript": "Hello"}),
    ):
        assert client.post(path, json=body).status_code == 503, path
    assert sent_outside == []
    operator.resume(StopKind.CHANNEL, "voice")
    assert _voice_status(client)["en"]["listens"] is True


def test_recognition_results_are_counted_by_their_outcome(sent_outside: list[str]) -> None:
    client = AsgiTestClient(create_runtime_app(local_asr_transcriber=SpeechServer("en").client()))
    _asr(client, "ar")
    assert 'outcome="refused"' in metrics.to_prometheus()


# A question that was spoken into the page


ROUTES = ("/v1/turns", "/v1/turns/batch", "/v1/agui/stream")


def _ask(
    client: AsgiTestClient, message: str, *, is_spoken: bool = False, route: str = "/v1/turns"
) -> dict[str, Any]:
    """Ask as the web server does. Returns the answer, or the last event of a stream."""
    body: dict[str, Any] = {
        "message": message,
        "channel": "web",
        "is_spoken": is_spoken,
        "locale": "en",
        "thread_id": f"thr_web_{'a' * 32}",
    }
    response = client.post(route, json={"items": [body]} if route.endswith("batch") else body)
    assert response.status_code == 200, response.text
    if route.endswith("stream"):
        events = [line for line in response.text.splitlines() if line.startswith("data: ")]
        return json.loads(events[-1].removeprefix("data: "))
    answers = response.json()
    return answers[0] if route.endswith("batch") else answers


def _last_event(runtime: SSRAConversationRuntime) -> tuple[str, dict[str, Any]]:
    """Return the action and the payload of the newest audit event."""
    event = runtime.audit_ledger.events[-1]
    assert event.payload is not None
    return event.action, event.payload


def _without_ids(value: Any) -> Any:
    """Leave out the names that every turn makes up anew."""
    if isinstance(value, dict):
        return {
            key: _without_ids(item)
            for key, item in value.items()
            if key not in {"id", "artifact_id", "artifact_ids", "citation_ids", "as_of"}
        }
    return [_without_ids(item) for item in value] if isinstance(value, list) else value


QUESTIONS = (
    "When is PAYE due each month?",
    "How much PAYE do I pay on 250,000 SSP per month?",
    "And for 500,000 SSP?",
    "What documents do I need to register for a TIN?",
    "I want to talk to an officer",
    "hello",
)


@pytest.mark.parametrize("spoken", [(True,) * 6, (True, False) * 3], ids=["all", "every-other"])
def test_a_spoken_question_changes_nothing_in_the_conversation(spoken: tuple[bool, ...]) -> None:
    said = AsgiTestClient(create_runtime_app(SSRAConversationRuntime()))
    typed = AsgiTestClient(create_runtime_app(SSRAConversationRuntime()))
    for message, is_spoken in zip(QUESTIONS, spoken, strict=True):
        turns = (_ask(said, message, is_spoken=is_spoken), _ask(typed, message))
        for part in ("channel", "locale", "tier", "policy_decision", "intent", "answer"):
            shown = [_without_ids(turn[part]) for turn in turns]
            assert shown[0] == shown[1], (message, part)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    ("stopped", "spoken_is_answered", "typed_is_answered"),
    [("voice", False, True), ("web", False, False), ("sms", True, True)],
)
def test_a_spoken_question_needs_the_page_and_voice(
    stopped: str,
    spoken_is_answered: bool,
    typed_is_answered: bool,
    route: str,
    operator_and_runtime: tuple[StopSwitches, SSRAConversationRuntime],
) -> None:
    operator, runtime = operator_and_runtime
    client = AsgiTestClient(create_runtime_app(runtime))
    operator.stop(StopKind.CHANNEL, stopped, reason="drill", by="officer-7")
    for is_spoken, is_answered in ((True, spoken_is_answered), (False, typed_is_answered)):
        _ask(client, "When is PAYE due each month?", is_spoken=is_spoken, route=route)
        _, payload = _last_event(runtime)
        assert payload["is_spoken"] is is_spoken
        is_stopped = payload.get("reason") == "CHANNEL_PAUSED_KILL_SWITCH"
        assert is_stopped is not is_answered


def test_the_audit_says_whether_a_question_was_spoken() -> None:
    runtime = SSRAConversationRuntime()
    client = AsgiTestClient(create_runtime_app(runtime))
    events: list[tuple[str, bool]] = []
    for message, is_spoken in (
        ("When is PAYE due each month?", True),
        ("When is PAYE due each month?", False),
        ("How much PAYE do I pay on 250,000 SSP per month?", True),
    ):
        # A new conversation for each question, so that the second one gets the kept answer.
        body = {"message": message, "is_spoken": is_spoken}
        assert client.post("/v1/turns", json=body).status_code == 200
        action, payload = _last_event(runtime)
        assert payload["channel"] == "web"
        events.append((action, payload["is_spoken"]))
    assert events == [
        ("conversation.turn.egress", True),
        ("conversation.turn.cache_hit_egress", False),
        ("conversation.turn.egress", True),
    ]
    # A turn that ended with a refusal says it too. So does a call, where every question is spoken.
    client.post(
        "/v1/turns", json={"message": "hello", "is_spoken": True, "thread_id": "thr bad id"}
    )
    action, payload = _last_event(runtime)
    assert (action, payload["is_spoken"]) == ("conversation.turn.refused", True)
    _caller(client)(transcript="When is PAYE due?", locale="en")
    _, payload = _last_event(runtime)
    assert (payload["channel"], payload["is_spoken"]) == ("voice", True)
