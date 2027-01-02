"""Document readings through the gateway: who may ask, what is sent, and which reply is believed (ADR-058)."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import zipfile
from collections.abc import AsyncIterator, Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import pytest
from ssra_core import McpErrorCode, SSRAError, metrics
from ssra_documents import (
    MAX_DOCUMENT_BYTES,
    MAX_PAGES,
    MAX_READING_BYTES,
    DocumentReading,
    approved_model_versions,
)
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_security import InMemorySecurityReplayStore, StopKind, StopSwitches
from ssra_testing import AsgiTestClient

ROUTE = "/v1/document-readings"
DOCUMENT_TOKEN = "d" * 32
INTERNAL_TOKEN = "i" * 32
PDF = b"%PDF-1.7 synthetic"
DIGEST = hashlib.sha256(PDF).hexdigest()
SECRET_TEXT = "Synthetic Trader Ltd"
TRACEPARENT = f"00-{'a' * 32}-{'b' * 16}-01"
HEADERS = {
    "Authorization": f"Bearer {DOCUMENT_TOKEN}",
    "X-SSRA-Risk-Tier": "T0",
    "Content-Type": "application/pdf",
}

Reply = Callable[[httpx.Request], httpx.Response]


def _reading(document: bytes, *, pages: int = 1, **changes: Any) -> dict[str, Any]:
    line = {
        "text": SECRET_TEXT,
        "box": {"x1": 1, "y1": 1, "x2": 90, "y2": 20},
        "confidence": 0.97,
        "source": "ocr_inset",
        "script": "latin",
        "row": 0,
    }
    page = {
        "width": 1000,
        "height": 1400,
        "origin": "scan",
        "quarter_turns": 0,
        "slant_degrees": 0.0,
        "sharpness": 200.0,
        "hidden_words": 0,
        "lines": [line],
        "tables": [],
    }
    return {
        "contract_version": "1",
        "reading_id": "rdg_" + "0a" * 16,
        "document_sha256": hashlib.sha256(document).hexdigest(),
        "kind": "pdf",
        "page_count": 9,
        "reader_version": "1.0.0",
        "models": {
            role: model.model_dump(mode="json") for role, model in approved_model_versions().items()
        },
        "pages": [{"page": n + 1, **page} for n in range(pages)],
        **changes,
    }


def _reads(*, pages: int = 1, **changes: Any) -> Reply:
    """Answer with a reading of the document that was sent, with these changes."""

    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_reading(request.content, pages=pages, **changes))

    return reply


def _says(status: int, **answer: Any) -> Reply:
    """Give the same answer to everything."""

    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, **answer)

    return reply


def _raises(error: Exception) -> Reply:
    def reply(_request: httpx.Request) -> httpx.Response:
        raise error

    return reply


class FakeReader:
    """A document reader that answers with *reply* and keeps what it was sent."""

    def __init__(self, reply: Reply | None = None, *, pages: int = 1) -> None:
        self.reply = reply or _reads(pages=pages)
        self.requests: list[httpx.Request] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.reply(request)


_readers: list[FakeReader] = []


@cache
def _shared_gateway() -> AsgiTestClient:
    """Build one gateway for all tests that need no special one, because that takes a second."""
    relay = httpx.MockTransport(lambda request: _readers[-1].handle(request))
    return AsgiTestClient(create_agentgateway_app(document_transport=relay))


def _gateway(reader: FakeReader, **more: Any) -> AsgiTestClient:
    if not more:
        _readers[:] = [reader]
        return _shared_gateway()
    transport = httpx.MockTransport(reader.handle)
    return AsgiTestClient(create_agentgateway_app(document_transport=transport, **more))


def _ask(gateway: AsgiTestClient, content: Any = PDF, **headers: str | None) -> httpx.Response:
    """Send a document. A header that is None is left out."""
    changed = {**HEADERS, **{name.replace("_", "-"): value for name, value in headers.items()}}
    sent = {name: value for name, value in changed.items() if value is not None}
    return gateway.post(ROUTE, content=content, headers=sent)


def _counted(result: str) -> float:
    return metrics.snapshot()["counters"][f'document_readings_total{{result="{result}"}}']


@pytest.fixture(autouse=True)
def _configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_DOCUMENT_READER_URL", "http://document-reader:8004")
    monkeypatch.setenv("SSRA_DOCUMENT_GATEWAY_TOKEN", DOCUMENT_TOKEN)
    monkeypatch.setenv("SSRA_GATEWAY_INTERNAL_TOKEN", INTERNAL_TOKEN)


def test_a_document_is_read_and_the_checked_reading_comes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", "reader-token")
    reader = FakeReader(pages=2)
    gateway = _gateway(reader)
    before = _counted("ok")

    resp = _ask(gateway, X_SSRA_Document_Pages="3", traceparent=TRACEPARENT)

    assert resp.status_code == 200
    assert DocumentReading.model_validate_json(resp.content).document_sha256 == DIGEST
    (sent,) = reader.requests
    assert str(sent.url) == ("http://document-reader:8004/v1/read?max_pages=3&timeout_seconds=90")
    assert sent.content == PDF
    assert resp.content == _reads(pages=2)(sent).content
    assert sent.headers["content-type"] == "application/pdf"
    assert sent.headers["authorization"] == "Bearer reader-token"
    assert sent.headers["traceparent"] == TRACEPARENT
    assert _counted("ok") == before + 1
    assert metrics.snapshot()["histograms"]["document_reading_seconds"]["count"] >= 1


def test_five_pages_are_asked_for_when_the_caller_names_no_number() -> None:
    reader = FakeReader()
    assert _ask(_gateway(reader)).status_code == 200
    assert reader.requests[0].url.params["max_pages"] == "5"


# --- who may ask -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "authorization",
    [None, "", "Bearer", "Bearer wrong", f"Bearer {INTERNAL_TOKEN}", DOCUMENT_TOKEN],
    ids=["none", "empty", "no-token", "wrong", "internal-token", "no-scheme"],
)
def test_only_the_document_token_opens_the_route(authorization: str | None) -> None:
    reader = FakeReader()
    before = _counted("refused")
    resp = _ask(_gateway(reader), Authorization=authorization)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "NOT_AUTHORIZED"
    assert reader.requests == []
    assert _counted("refused") == before + 1


@pytest.mark.parametrize("authorization", [None, "Bearer", f"Bearer {INTERNAL_TOKEN}"])
def test_without_a_configured_token_nobody_gets_in(
    monkeypatch: pytest.MonkeyPatch, authorization: str | None
) -> None:
    monkeypatch.delenv("SSRA_DOCUMENT_GATEWAY_TOKEN")
    monkeypatch.delenv("SSRA_GATEWAY_INTERNAL_TOKEN")
    assert _ask(_gateway(FakeReader()), Authorization=authorization).status_code == 401


def test_the_token_may_come_from_a_file_and_an_unreadable_file_lets_nobody_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SSRA_DOCUMENT_GATEWAY_TOKEN")
    path = tmp_path / "token"
    monkeypatch.setenv("SSRA_DOCUMENT_GATEWAY_TOKEN_FILE", str(path))
    gateway = _gateway(FakeReader())
    assert _ask(gateway).status_code == 401
    path.write_text(f"{DOCUMENT_TOKEN}\n", encoding="utf-8")
    assert _ask(gateway).status_code == 200


def test_one_token_for_both_purposes_opens_nothing_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_GATEWAY_INTERNAL_TOKEN", DOCUMENT_TOKEN)
    assert _ask(_gateway(FakeReader())).status_code == 401


def test_a_short_token_opens_nothing_outside_reference_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _gateway(FakeReader())
    monkeypatch.setenv("SSRA_DOCUMENT_READER_URL", "https://document-reader:8004")
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", "r" * 32)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    for length, status in ((31, 401), (32, 200)):
        token = "d" * length
        monkeypatch.setenv("SSRA_DOCUMENT_GATEWAY_TOKEN", token)
        assert _ask(gateway, Authorization=f"Bearer {token}").status_code == status


@pytest.mark.parametrize("token", [DOCUMENT_TOKEN, INTERNAL_TOKEN])
def test_the_reader_never_gets_a_key_to_the_gateway(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    reader = FakeReader()
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", token)
    assert _ask(_gateway(reader)).status_code == 503
    assert reader.requests == []


@pytest.mark.parametrize(
    ("path", "body", "more"),
    [
        (
            "/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search"}},
            {"Mcp-Method": "tools/call", "Mcp-Name": "knowledge"},
        ),
        ("/v1/chat/completions", {"messages": [{"role": "user", "content": "q"}]}, {}),
        (
            "/v1/evidence-decisions",
            {"question": "q", "passages": [{"passage_id": "p", "text": "t"}]},
            {},
        ),
        ("/v1/spend/record", {"cost_usd": 0.0}, {}),
    ],
)
def test_the_document_token_opens_no_other_route(
    monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, Any], more: dict[str, str]
) -> None:
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://sunflower-llm:8001/v1")
    monkeypatch.setenv("SSRA_DECISION_UPSTREAM_URL", "http://decision-model:8020/v1")
    headers = {**HEADERS, "Content-Type": "application/json", **more}
    resp = _gateway(FakeReader()).post(path, json=body, headers=headers)
    assert resp.status_code == 401


# --- what may be sent --------------------------------------------------------------------------


@pytest.mark.parametrize("tier", ["T1", "T2", "T3", "T4", "", None])
def test_only_the_public_tier_is_accepted(tier: str | None) -> None:
    reader = FakeReader()
    assert _ask(_gateway(reader), X_SSRA_Risk_Tier=tier).status_code == 403
    assert reader.requests == []


@pytest.mark.parametrize(
    ("content", "media_type"),
    [
        (PDF, "image/png"),
        (b"\x89PNG\r\n\x1a\n synthetic", "application/pdf"),
        (b"PK\x03\x04 a zip file", "application/pdf"),
        (b"", "application/pdf"),
        (b"PK\x03\x04 a zip file", "application/zip"),
        (PDF, "application/octet-stream"),
        (PDF, None),
    ],
)
def test_the_stated_type_must_be_known_and_match_the_bytes(
    content: bytes, media_type: str | None
) -> None:
    reader = FakeReader()
    assert _ask(_gateway(reader), content, Content_Type=media_type).status_code == 415
    assert reader.requests == []


@pytest.mark.parametrize(
    "pages", ["0", str(MAX_PAGES + 1), "-1", "2.5", "two", "", "٥", "9" * 5000]
)
def test_the_number_of_pages_must_be_within_the_limit(pages: str) -> None:
    reader = FakeReader()
    resp = _gateway(reader).post(
        ROUTE,
        content=PDF,
        headers={k: v.encode() for k, v in {**HEADERS, "X-SSRA-Document-Pages": pages}.items()},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_FAILED"
    assert reader.requests == []


def test_a_body_without_a_stated_length_is_cut_off_while_it_arrives() -> None:
    megabyte = 1024 * 1024
    taken = 0

    def endless() -> Iterator[bytes]:
        nonlocal taken
        yield PDF
        for _ in range(40):
            taken += 1
            yield b"x" * megabyte

    reader = FakeReader()
    before = _counted("refused")
    resp = _ask(_gateway(reader), endless())
    assert "content-length" not in resp.request.headers
    assert resp.status_code == 413
    assert taken * megabyte <= MAX_DOCUMENT_BYTES + megabyte
    assert reader.requests == []
    assert _counted("refused") == before + 1


def test_a_document_of_exactly_the_largest_size_is_read() -> None:
    largest = PDF.ljust(MAX_DOCUMENT_BYTES, b" ")
    gateway = _gateway(FakeReader())
    assert _ask(gateway, largest).status_code == 200
    assert _ask(gateway, largest + b" ").status_code == 413


# --- where it is sent --------------------------------------------------------------------------


def test_without_a_reader_the_route_is_not_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSRA_DOCUMENT_READER_URL")
    resp = _ask(_gateway(FakeReader()))
    assert resp.status_code == 503
    assert resp.json()["error"] == {
        "code": "UPSTREAM_UNAVAILABLE",
        "message": "The document reader is not configured",
    }


@pytest.mark.parametrize("mode", ["reference", "production"])
@pytest.mark.parametrize(
    "url",
    [
        "https://ocr.example.com",
        "http://8.8.8.8:8004",
        "http://document-reader.evil.example:8004",
        "ftp://document-reader:8004",
        "document-reader:8004",
        "http://document-reader:port",
        "http://[::1",
    ],
)
def test_a_reader_outside_the_local_network_is_refused_in_every_mode(
    monkeypatch: pytest.MonkeyPatch, url: str, mode: str
) -> None:
    reader = FakeReader()
    gateway = _gateway(reader)
    monkeypatch.setenv("SSRA_DOCUMENT_READER_URL", url)
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", "reader-token")
    # What opens a hosted service on the neighbouring route has no effect on this one.
    monkeypatch.setenv("SSRA_DECISION_ALLOW_HOSTED", "1")
    monkeypatch.setenv("SSRA_RUNTIME_MODE", mode)
    assert _ask(gateway).status_code == 403
    assert reader.requests == []


def test_outside_reference_mode_a_document_travels_only_encrypted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reader = FakeReader()
    gateway = _gateway(reader)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", "r" * 32)
    resp = _ask(gateway)
    assert resp.status_code == 503
    assert "https://" in resp.json()["error"]["message"]
    monkeypatch.setenv("SSRA_DOCUMENT_READER_URL", "https://document-reader:8004")
    assert _ask(gateway).status_code == 200
    reader.requests.clear()
    monkeypatch.setenv("SSRA_GATEWAY_PKI_DIR", str(tmp_path))
    resp = _ask(gateway)
    assert resp.status_code == 503
    assert "certificate" in resp.json()["error"]["message"]
    assert reader.requests == []


def test_outside_reference_mode_the_reader_must_have_a_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reader = FakeReader()
    gateway = _gateway(reader)
    monkeypatch.setenv("SSRA_DOCUMENT_READER_URL", "https://document-reader:8004")
    assert _ask(gateway).status_code == 200
    assert "authorization" not in reader.requests.pop().headers
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    assert _ask(gateway).status_code == 503
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", "r" * 31)
    assert _ask(gateway).status_code == 503
    monkeypatch.delenv("SSRA_DOCUMENT_READER_TOKEN")
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN_FILE", str(tmp_path / "missing"))
    assert _ask(gateway).status_code == 503
    assert reader.requests == []


def test_a_redirect_is_not_followed() -> None:
    reader = FakeReader(_says(307, headers={"Location": "https://elsewhere.example/"}))
    assert _ask(_gateway(reader)).status_code == 502
    assert len(reader.requests) == 1


# --- limits ------------------------------------------------------------------------------------


def test_an_operator_stops_the_reader_or_the_service_level() -> None:
    reader = FakeReader()
    switches = StopSwitches(InMemorySecurityReplayStore())
    gateway = _gateway(reader, stop_switches=switches)
    before = _counted("stopped")
    switches.stop(StopKind.MODEL, "document-reader", reason="wrong readings", by="officer 7")
    assert _ask(gateway).status_code == 503
    switches.resume(StopKind.MODEL, "document-reader")
    switches.set_service_level(4, reason="incident", by="officer 7")
    assert _ask(gateway).status_code == 503
    assert reader.requests == []
    assert _counted("stopped") == before + 2
    switches.set_service_level(1, reason="over", by="officer 7")
    assert _ask(gateway).status_code == 200


@pytest.mark.parametrize(("setting", "most"), [(None, 2), ("1", 1)])
def test_a_document_too_many_is_refused_at_once(
    monkeypatch: pytest.MonkeyPatch, setting: str | None, most: int
) -> None:
    if setting:
        monkeypatch.setenv("SSRA_DOCUMENT_CONCURRENCY", setting)
    before = _counted("busy")

    async def run() -> None:
        release, all_arrived = asyncio.Event(), asyncio.Event()
        arrived = 0

        async def slow(request: httpx.Request) -> httpx.Response:
            nonlocal arrived
            arrived += 1
            if arrived == most:
                all_arrived.set()
            await release.wait()
            return httpx.Response(200, json=_reading(request.content))

        app = create_agentgateway_app(document_transport=httpx.MockTransport(slow))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway"
        ) as client:

            async def ask() -> httpx.Response:
                return await client.post(ROUTE, content=PDF, headers=HEADERS)

            running = [asyncio.create_task(ask()) for _ in range(most)]
            async with asyncio.timeout(10):
                await all_arrived.wait()
                refused = await ask()
            assert refused.status_code == 503
            assert refused.headers["retry-after"] == "5"
            release.set()
            assert [(await task).status_code for task in running] == [200] * most
            assert (await ask()).status_code == 200

    asyncio.run(run())
    assert _counted("busy") == before + 1


def _with_budget(monkeypatch: pytest.MonkeyPatch, pages: int) -> InMemorySecurityReplayStore:
    monkeypatch.setenv("SSRA_DOCUMENT_PAGES_PER_DAY", str(pages))
    return InMemorySecurityReplayStore()


def test_all_processes_share_the_pages_of_a_day(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _with_budget(monkeypatch, 6)
    reader = FakeReader(pages=2)
    one, two = (_gateway(reader, replay_store=store) for _ in range(2))
    before = _counted("over_budget")
    assert _ask(one, X_SSRA_Document_Pages="2").status_code == 200
    assert _ask(two, X_SSRA_Document_Pages="2").status_code == 200
    refused = _ask(one, X_SSRA_Document_Pages="3")
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "RATE_LIMITED"
    assert _counted("over_budget") == before + 1
    # The refused pages are not counted, so the last two are still there for anybody.
    assert _ask(two, X_SSRA_Document_Pages="2").status_code == 200
    assert _ask(one, X_SSRA_Document_Pages="1").status_code == 429
    assert len(reader.requests) == 3


def test_only_the_pages_that_came_back_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = _gateway(FakeReader(pages=1), replay_store=_with_budget(monkeypatch, 6))
    assert [_ask(gateway).status_code for _ in range(3)] == [200, 200, 429]


def test_an_unreadable_photo_costs_one_page_and_not_five(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise a few visitors with bad photos use up the day for everybody."""
    reader = FakeReader(_says(422, json={"error": "unreadable_image"}))
    gateway = _gateway(reader, replay_store=_with_budget(monkeypatch, 2))
    photo = b"\xff\xd8\xff synthetic"
    codes = [_ask(gateway, photo, Content_Type="image/jpeg").status_code for _ in range(3)]
    assert codes == [422, 422, 429]
    assert reader.requests[0].url.params["max_pages"] == "1"


@pytest.mark.parametrize(
    "reply",
    [
        _raises(httpx.ConnectError("refused")),
        _raises(httpx.ConnectTimeout("late")),
        _says(503, json={"error": "busy"}),
        _says(401, json={"error": "not_authorized"}),
    ],
    ids=["no-connection", "slow-connection", "busy", "wrong-token"],
)
def test_pages_that_nobody_read_are_given_back(
    monkeypatch: pytest.MonkeyPatch, reply: Reply
) -> None:
    reader = FakeReader(reply)
    gateway = _gateway(reader, replay_store=_with_budget(monkeypatch, 5))
    for _ in range(3):
        assert _ask(gateway).status_code in {502, 503}
    assert len(reader.requests) == 3
    reader.reply = FakeReader().reply
    assert _ask(gateway).status_code == 200


@pytest.mark.parametrize(
    "reply",
    [
        _raises(httpx.ReadTimeout("late")),
        _says(500, json={"error": "failed"}),
        _says(504, json={"error": "time_limit_exceeded"}),
        _says(200, content=b"not json"),
    ],
    ids=["late", "failed", "time-limit", "unusable"],
)
def test_work_without_a_usable_reading_counts_in_full(
    monkeypatch: pytest.MonkeyPatch, reply: Reply
) -> None:
    gateway = _gateway(FakeReader(reply), replay_store=_with_budget(monkeypatch, 5))
    assert _ask(gateway).status_code in {502, 504}
    assert _ask(gateway, X_SSRA_Document_Pages="1").status_code == 429


def test_the_pages_start_again_on_the_next_day_in_juba(monkeypatch: pytest.MonkeyPatch) -> None:
    today = "2026-12-31"
    monkeypatch.setattr("ssra_runtime.document_route.juba_date", lambda: today)
    gateway = _gateway(FakeReader(pages=5), replay_store=_with_budget(monkeypatch, 5))
    assert [_ask(gateway).status_code for _ in range(2)] == [200, 429]
    today = "2027-01-01"
    assert _ask(gateway).status_code == 200


class _Silent(InMemorySecurityReplayStore):
    is_silent = False

    def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
        if self.is_silent:
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "silent", status_code=503)
        return super().add_until_quiet(namespace, key, amount, quiet_seconds)


def test_a_silent_store_refuses_documents_and_does_not_lose_a_reading() -> None:
    store = _Silent()
    reader = FakeReader()
    gateway = _gateway(reader, replay_store=store)
    store.is_silent = True
    assert _ask(gateway).status_code == 503
    assert reader.requests == []

    def becomes_silent(request: httpx.Request) -> httpx.Response:
        store.is_silent = True
        return httpx.Response(200, json=_reading(request.content))

    store.is_silent = False
    reader.reply = becomes_silent
    assert _ask(gateway).status_code == 200


@pytest.mark.parametrize(
    "name",
    ["SSRA_DOCUMENT_PAGES_PER_DAY", "SSRA_DOCUMENT_CONCURRENCY", "SSRA_DOCUMENT_TIMEOUT_SECONDS"],
)
@pytest.mark.parametrize("value", ["many", "-1", "2.5", "nan", "10000000"])
def test_a_limit_that_is_no_number_or_far_too_high_closes_the_route(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    reader = FakeReader()
    monkeypatch.setenv(name, value)
    resp = _ask(_gateway(reader))
    assert resp.status_code == 503
    assert name in resp.json()["error"]["message"]
    assert reader.requests == []


def test_the_gateway_waits_no_longer_than_the_reader_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_DOCUMENT_TIMEOUT_SECONDS", "91")
    assert _ask(_gateway(FakeReader())).status_code == 503


# --- what the reader answers -------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "encrypted_or_damaged_pdf",
        "no_pages",
        "empty_page",
        "image_too_large",
        "unreadable_image",
        "unreadable_word_file",
        "too_large_to_open",
        "time_limit_exceeded",
        "unreadable_document",
    ],
)
def test_the_caller_learns_why_a_document_cannot_be_read(reason: str) -> None:
    before = _counted("refused")
    resp = _ask(_gateway(FakeReader(_says(422, json={"error": reason}))))
    assert resp.status_code == 422
    assert resp.json() == {
        "error": {
            "code": "VALIDATION_FAILED",
            "message": "The document cannot be read",
            "reason": reason,
        }
    }
    assert _counted("refused") == before + 1


@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"error": SECRET_TEXT}),
        json.dumps({"error": ["no_pages"]}),
        json.dumps([SECRET_TEXT]),
        "[" * 100_000,
        SECRET_TEXT,
    ],
    ids=["other-word", "list-of-words", "list", "deeply-nested", "text"],
)
def test_an_unknown_reason_is_not_passed_on(body: str) -> None:
    resp = _ask(_gateway(FakeReader(_says(422, text=body))))
    assert resp.status_code == 422
    assert resp.json()["error"]["reason"] == "unreadable_document"
    assert SECRET_TEXT not in resp.text


@pytest.mark.parametrize(
    ("upstream", "word", "status", "result", "retry_after"),
    [
        (503, "busy", 503, "busy", "5"),
        (503, SECRET_TEXT, 502, "failed", None),
        (504, "time_limit_exceeded", 504, "failed", None),
        (401, "not_authorized", 502, "failed", None),
        (413, "too_large", 502, "failed", None),
        (500, SECRET_TEXT, 502, "failed", None),
        (204, SECRET_TEXT, 502, "failed", None),
    ],
)
def test_other_replies_have_a_fixed_translation(
    upstream: int, word: str, status: int, result: str, retry_after: str | None
) -> None:
    before = _counted(result)
    resp = _ask(_gateway(FakeReader(_says(upstream, json={"error": word}))))
    assert resp.status_code == status
    assert resp.json()["error"]["code"] == "UPSTREAM_UNAVAILABLE"
    assert resp.headers.get("retry-after") == retry_after
    assert SECRET_TEXT not in resp.text
    assert _counted(result) == before + 1


def _with_other_model(role: str) -> dict[str, Any]:
    models = _reading(PDF)["models"]
    return {**models, role: {**models.get(role, models["latin"]), "sha256": "0" * 64}}


def _word_file() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", "x")
        archive.writestr("word/document.xml", "x")
    return out.getvalue()


WORD = _word_file()
STATED = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ("docx", WORD),
    "text/plain": ("text", b"Item,SSP\nRent,5000\n"),
}


def _states(kind: str, **changes: Any) -> Reply:
    """Answer with the reading of a file that only states its text, with these changes."""

    def reply(request: httpx.Request) -> httpx.Response:
        reading = _reading(request.content, kind=kind, page_count=1, models={})
        reading["pages"][0]["origin"] = "native"
        reading["pages"][0]["lines"] = [{**reading["pages"][0]["lines"][0], "source": "file_only"}]
        return httpx.Response(200, json=reading | changes)

    return reply


@pytest.mark.parametrize("media_type", STATED)
def test_a_file_without_a_picture_comes_back_without_a_model_and_costs_one_page(
    monkeypatch: pytest.MonkeyPatch, media_type: str
) -> None:
    kind, document = STATED[media_type]
    reader = FakeReader(_states(kind))
    gateway = _gateway(reader, replay_store=_with_budget(monkeypatch, 2))
    answers = [_ask(gateway, document, Content_Type=media_type) for _ in range(3)]
    assert [answer.status_code for answer in answers] == [200, 200, 429]
    assert answers[0].json()["models"] == {}
    assert reader.requests[0].url.params["max_pages"] == "1"
    assert _ask(gateway, PDF, Content_Type=media_type).status_code == 415


@pytest.mark.parametrize("media_type", STATED)
def test_a_file_without_a_picture_gets_no_other_kind_of_reading(
    media_type: str, caplog: pytest.LogCaptureFixture
) -> None:
    kind, document = STATED[media_type]
    models = _reading(PDF)["models"]
    for reply, failure in (
        (_states(kind, models=models), "other_models"),
        (_states(kind, page_count=2), "not_a_reading"),
        (_reads(), "other_kind"),
        (_reads(models={}), "other_kind"),
        (_states("text" if kind == "docx" else "docx"), "other_kind"),
    ):
        caplog.clear()
        answer = _ask(_gateway(FakeReader(reply)), document, Content_Type=media_type)
        assert (answer.status_code, f"failure={failure}" in caplog.text) == (502, True)
    caplog.clear()
    assert _ask(_gateway(FakeReader(_states(kind)))).status_code == 502
    assert "failure=other_kind" in caplog.text


UNUSABLE: dict[str, tuple[Reply, str]] = {
    "another-model-file": (
        _reads(models=_with_other_model("latin")),
        "other_models",
    ),
    "one-model-more": (
        _reads(models=_with_other_model("new")),
        "other_models",
    ),
    "no-models": (
        _reads(models={}),
        "other_models",
    ),
    "another-document": (
        _says(200, json=_reading(b"%PDF-1.7 of another visitor")),
        "other_document",
    ),
    "more-pages-than-asked": (
        _reads(pages=6),
        "too_many_pages",
    ),
    "a-field-too-many": (
        _reads(note=SECRET_TEXT),
        "not_a_reading",
    ),
    "not-json": (_says(200, text=SECRET_TEXT), "not_a_reading"),
    "deeply-nested": (_says(200, content=b"[" * 100_000), "not_a_reading"),
    "too-long": (
        _says(200, content=json.dumps(_reading(PDF)).encode().ljust(MAX_READING_BYTES + 1)),
        "too_long",
    ),
    "packed": (
        _says(
            200,
            content=gzip.compress(json.dumps(_reading(PDF)).encode()),
            headers={"Content-Encoding": "gzip"},
        ),
        "packed",
    ),
    "broken-off": (_raises(httpx.ReadError(SECRET_TEXT)), "ReadError"),
}


@pytest.mark.parametrize("case", UNUSABLE)
def test_a_reply_that_cannot_be_trusted_is_not_passed_on(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    reply, failure = UNUSABLE[case]
    before = _counted("failed")
    resp = _ask(_gateway(FakeReader(reply)))
    assert resp.status_code == 502
    assert resp.json()["error"] == {
        "code": "UPSTREAM_UNAVAILABLE",
        "message": "The document reader gave no usable reading",
    }
    assert f"document_reader_failed failure={failure}" in caplog.text
    assert SECRET_TEXT not in caplog.text
    assert _counted("failed") == before + 1


def test_a_reply_of_exactly_the_largest_size_is_passed_on() -> None:
    largest = json.dumps(_reading(PDF)).encode().ljust(MAX_READING_BYTES)
    resp = _ask(_gateway(FakeReader(_says(200, content=largest))))
    assert resp.status_code == 200
    assert resp.content == largest


def test_a_long_reply_is_cut_off_while_it_arrives() -> None:
    megabyte = 1024 * 1024
    taken = 0

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            nonlocal taken
            for _ in range(40):
                taken += 1
                yield b" " * megabyte

    resp = _ask(_gateway(FakeReader(_says(200, stream=Endless()))))
    assert resp.status_code == 502
    assert taken * megabyte <= MAX_READING_BYTES + megabyte


def test_a_reader_that_never_answers_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_DOCUMENT_TIMEOUT_SECONDS", "1")
    monkeypatch.setattr("ssra_runtime.document_route.TRAVEL_SECONDS", 0)

    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the gateway waited for the reader")

    gateway = AsgiTestClient(create_agentgateway_app(document_transport=httpx.MockTransport(hang)))
    assert _ask(gateway).status_code == 504


def test_the_log_names_the_reading_and_nothing_from_the_document(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    assert _ask(_gateway(FakeReader(pages=2))).status_code == 200
    (line,) = [r.getMessage() for r in caplog.records if "document_read " in r.getMessage()]
    assert "reading_id=rdg_" + "0a" * 16 in line
    assert "kind=pdf pages=2 seconds=" in line
    assert "reader_version='1.0.0'" in line
    assert SECRET_TEXT not in caplog.text
    assert DIGEST not in caplog.text
