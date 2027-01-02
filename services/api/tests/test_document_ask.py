"""Questions about a document: the client holds the sealed text, and the server keeps nothing (ADR-061)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from ssra_api import create_api_app
from ssra_api.documents import api as documents_api
from ssra_api.documents import application
from ssra_api.documents.application import (
    MAX_QUESTIONS_AT_ONCE,
    MAX_SEALED_TEXT,
    DocumentChecks,
)
from ssra_api.documents.domain import Refusal
from ssra_core import metrics, utc_now
from ssra_security import sealing
from test_documents import (
    CHECK,
    PDF,
    REFERENCE,
    SECRET_TEXT,
    Api,
    Gateway,
    no_settings,  # noqa: F401  # pyright: ignore[reportUnusedImport] (an automatic fixture)
)

ASK = "/v1/documents/ask"
MIB = 1024 * 1024


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Api:
    return Api(monkeypatch, REFERENCE)


async def read(client: httpx.AsyncClient, document: bytes = PDF) -> str:
    response = await client.post(CHECK, params={"language": "en"}, content=document)
    assert response.status_code == 200
    sealed = response.json()["sealed_text"]
    assert isinstance(sealed, str)
    return sealed


def body(question: str, *files: str, **more: Any) -> dict[str, Any]:
    return {"question": question, "language": "en", "files": list(files), **more}


def talk(api: Api, steps: Callable[[httpx.AsyncClient], Awaitable[None]]) -> None:
    """Run the steps against one process, because only the process that sealed a text opens it."""

    async def run() -> None:
        async with api.client() as client:
            await steps(client)

    asyncio.run(run())


def refused(response: httpx.Response, status: int, reason: str) -> None:
    assert (response.status_code, response.json().get("reason")) == (status, reason)
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["instance"] == ASK


def test_an_answer_quotes_the_row_that_was_read(api: Api) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        response = await client.post(ASK, json=body("How much is the total on this?", sealed))
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "kind": "found",
            "about": "paper",
            "looks_like": [
                {
                    "file": 0,
                    "document": "receipt",
                    "quote": {
                        "file": 0,
                        "page": 1,
                        "text": "Receipt No: RSS/2024-00881",
                        "is_heading": False,
                        "is_doubted": False,
                        "values": [
                            {
                                "name": "document_reference",
                                "value": "RSS/2024-00881",
                                "status": "use_with_warning",
                                "doubts": [],
                                "suggestion": None,
                            }
                        ],
                    },
                }
            ],
            "quotes": [
                {
                    "file": 0,
                    "page": 1,
                    "text": "Total SSP 1,250,000",
                    "is_heading": False,
                    "is_doubted": False,
                    "values": [
                        {
                            "name": "amount",
                            "value": "SSP 1,250,000",
                            "status": "use_with_warning",
                            "doubts": [],
                            "suggestion": None,
                        }
                    ],
                }
            ],
            "more": False,
            "warnings": [],
        }
        assert len(api.gateway.asked) == 1, "no question reads the document again"

    talk(api, steps)


def test_follow_up_questions_and_three_files(api: Api) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        first = await read(client)
        api.gateway.lines = ("TAX INVOICE", "Total SSP 9,000")
        second = await read(client, PDF + b"2")
        answer = await client.post(ASK, json=body("compare the totals", first, second, first))
        assert answer.json()["kind"] == "compared"
        assert [(q["file"], q["text"]) for q in answer.json()["quotes"]] == [
            (0, "Total SSP 1,250,000"),
            (1, "Total SSP 9,000"),
            (2, "Total SSP 1,250,000"),
        ]
        later = await client.post(ASK, json=body("كم الإجمالي؟", second, language="ar"))
        assert [q["text"] for q in later.json()["quotes"]] == ["Total SSP 9,000"]
        gap = await client.post(
            ASK, json={**body("what is the total in file 2?"), "files": [None, second]}
        )
        assert [(q["file"], q["text"]) for q in gap.json()["quotes"]] == [(1, "Total SSP 9,000")]
        general = await client.post(ASK, json=body("How do I register for a TIN?", first))
        assert (general.json()["about"], general.json()["quotes"]) == ("ssra", [])

    talk(api, steps)


@pytest.mark.parametrize("files", [[None], [None] * 3])
def test_without_a_file_that_was_read_the_answer_says_whom_the_question_was_for(
    api: Api, files: list[None]
) -> None:
    for question, about in (
        ("summarise the document", "paper"),
        ("How do I register for a TIN?", "ssra"),
    ):
        response = api.request("POST", ASK, json={**body(question), "files": files})
        assert (response.status_code, response.json()) == (
            200,
            {
                "kind": "not_found",
                "about": about,
                "looks_like": [],
                "quotes": [],
                "more": False,
                "warnings": [],
            },
        )


def test_the_answer_of_the_check_does_not_show_the_text(api: Api) -> None:
    body = api.check().json()
    assert SECRET_TEXT not in json.dumps(body)
    assert body["kept"] is False
    assert 100 < len(body["sealed_text"]) <= 300_000


def test_a_document_without_words_or_with_too_many_has_no_sealed_text(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.gateway.page = {"lines": []}
    assert api.check().json()["sealed_text"] is None
    api.gateway.page = {}
    assert api.check().json()["sealed_text"] is not None
    monkeypatch.setattr(application, "MAX_SEALED_TEXT", 100)
    response = api.check()
    assert (response.status_code, response.json()["sealed_text"]) == (200, None)


def test_a_sealed_text_of_another_process_is_unknown(api: Api) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)

        async def elsewhere(other: httpx.AsyncClient) -> None:
            refused(await other.post(ASK, json=body("total?", sealed)), 409, "sealed_text_unknown")

        async with api.client() as other:
            await elsewhere(other)

    talk(api, steps)


def test_an_altered_sealed_text_is_unknown(api: Api) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        middle = len(sealed) // 2
        other = "A" if sealed[middle] != "A" else "B"
        for changed in (
            sealed[:middle] + other + sealed[middle + 1 :],
            sealed[:-4],
            sealed + "AAAA",
            sealed + "=",
            "AAAA",
            "no sealed text",
        ):
            response = await client.post(ASK, json=body("total?", sealed, changed))
            refused(response, 409, "sealed_text_unknown")
        assert (await client.post(ASK, json=body("total?", sealed))).status_code == 200

    talk(api, steps)


def test_a_sealed_text_is_unknown_after_an_hour(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        now = utc_now()
        monkeypatch.setattr(sealing, "utc_now", lambda: now + timedelta(minutes=59))
        assert (await client.post(ASK, json=body("total?", sealed))).status_code == 200
        monkeypatch.setattr(sealing, "utc_now", lambda: now + timedelta(minutes=61))
        refused(await client.post(ASK, json=body("total?", sealed)), 409, "sealed_text_unknown")

    talk(api, steps)


@pytest.mark.parametrize(
    ("changed", "word"),
    [
        ({"SSRA_DOCUMENT_READING": "off"}, "off"),
        ({"SSRA_DOCUMENT_READING": "yes"}, "misconfigured"),
        ({"SSRA_RUNTIME_MODE": "production"}, "not_approved"),
        (
            {
                "SSRA_RUNTIME_MODE": "production",
                "SSRA_DOCUMENT_READING_APPROVAL": "SSRA/ICT/2027/001",
            },
            "scanner_missing",
        ),
    ],
)
def test_no_question_is_answered_while_the_reading_is_closed(
    api: Api, changed: dict[str, str], word: str
) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        api.set(**changed)
        refused(await client.post(ASK, json=body("total?", sealed)), 503, word)

    talk(api, steps)


@pytest.mark.parametrize(
    "wrong",
    [
        b"",
        b"no json",
        b"[" * 100_000,
        b"\xff\xfe",
        json.dumps({**body("total?", "AAAA"), "files": []}).encode(),
        json.dumps({**body("total?", "AAAA"), "files": [None] * 4}).encode(),
        json.dumps(body("total?", *["AAAA"] * 4)).encode(),
        json.dumps(body("total?", "A" * 600_001)).encode(),
        json.dumps(body("", "AAAA")).encode(),
        json.dumps(body("a" * 4_097, "AAAA")).encode(),
        json.dumps(body("total?", "AAAA", language="xx")).encode(),
        json.dumps(body("total?", "AAAA", surprise=SECRET_TEXT)).encode(),
        json.dumps({"question": "total?", "files": ["AAAA"]}).encode(),
    ],
)
def test_a_wrong_body_is_refused_and_not_repeated(
    api: Api, caplog: pytest.LogCaptureFixture, wrong: bytes
) -> None:
    with caplog.at_level(logging.DEBUG):
        response = api.request("POST", ASK, content=wrong)
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert SECRET_TEXT not in response.text + caplog.text


def test_a_question_that_asks_for_its_answer_to_be_kept_is_refused(api: Api) -> None:
    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        response = await client.post(
            ASK, json=body("total?", sealed), headers={"Idempotency-Key": "k1"}
        )
        refused(response, 400, "idempotency_key_not_supported")

    talk(api, steps)


def test_a_body_ends_as_soon_as_it_is_too_large(api: Api) -> None:
    sent: list[int] = []

    async def endless() -> AsyncGenerator[bytes]:
        while True:
            sent.append(1)
            yield b" " * (MIB // 2)

    refused(api.request("POST", ASK, content=endless()), 413, Refusal.TOO_LARGE)
    assert len(sent) == 3
    # One mebibyte is read. That it is no question is another matter.
    assert api.request("POST", ASK, content=b" " * MIB).status_code == 422


def test_the_api_takes_three_of_the_longest_texts_and_no_more(api: Api) -> None:
    longest = body("ن" * 4_096, *["A" * MAX_SEALED_TEXT] * 3)
    refused(api.request("POST", ASK, json=longest), 409, "sealed_text_unknown")
    assert api.request("POST", ASK, content=b" " * (MIB + 1)).status_code == 413


def test_nothing_of_the_file_or_of_the_question_reaches_a_log_or_a_metric(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    secret_question = "how much is the total for my shop in Kololo Lane"

    def count() -> float:
        counters = metrics.snapshot()["counters"]
        return counters.get('document_questions_total{about="paper",kind="found"}', 0)

    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        before = count()
        asked = body(secret_question, sealed, just_attached=True)
        answer = await client.post(ASK, json=asked)
        assert answer.json()["kind"] == "found"
        assert count() == before + 1
        broken = await client.post(ASK, json=body(secret_question, f"{sealed}AAAA"))
        assert broken.status_code == 409
        for text in (secret_question, "Synthetic", sealed[:40]):
            assert text not in broken.text
        for text in ("Synthetic", "1,250,000", "RSS/2024-00881", "my shop", sealed[:40]):
            assert text not in caplog.text
            assert text not in json.dumps(metrics.snapshot())
            assert text not in metrics.to_prometheus()

    with caplog.at_level(logging.DEBUG):
        talk(api, steps)


def test_a_question_does_not_hold_up_other_requests(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: Any, **more: Any) -> Any:
        time.sleep(0.5)
        return answer(*args, **more)

    answer = application.answer_question
    monkeypatch.setattr(application, "answer_question", slow)

    async def steps(client: httpx.AsyncClient) -> None:
        sealed = await read(client)
        asking = asyncio.create_task(client.post(ASK, json=body("total?", sealed)))
        await asyncio.sleep(0.1)
        assert (await client.get("/healthz")).status_code == 200
        assert not asking.done()
        assert (await asking).status_code == 200

    talk(api, steps)


def test_only_so_many_questions_are_answered_at_once(api: Api) -> None:
    app = create_api_app(document_gateway_transport=httpx.MockTransport(Gateway().handle))
    checks: DocumentChecks = app.state.document_checks
    places = [checks.place_for_question() for _ in range(MAX_QUESTIONS_AT_ONCE)]
    for place in places:
        place.__enter__()

    async def ask() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Checks have places of their own, so a long reading holds up no question.
            sealed = await read(client)
            return await client.post(ASK, json=body("total?", sealed))

    busy = asyncio.run(ask())
    refused(busy, 503, "busy")
    assert int(busy.headers["retry-after"]) > 0
    for place in places:
        place.__exit__(None, None, None)
    assert asyncio.run(ask()).status_code == 200


def test_a_slow_sender_loses_its_place(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow() -> AsyncGenerator[bytes]:
        yield b"{"
        await asyncio.sleep(5)

    monkeypatch.setattr(documents_api, "UPLOAD_SECONDS", 0.2)
    refused(api.request("POST", ASK, content=slow()), 504, Refusal.TIME_LIMIT)
