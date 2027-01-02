"""The service around the reader, over real HTTP."""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import server
from reader.engine import Line
from ssra_documents import DocumentReading, approved_model_versions

from conftest import paragraph, pdf_with, text_at, word_file

TOKEN = "reader-token"
SECRET_TEXT = "Payment notice of Nyandeng"


class StubEngine:
    """Sees one line on every page. It can be held, to test what happens meanwhile."""

    def __init__(self) -> None:
        self.versions = {k: v.model_dump() for k, v in approved_model_versions().items()}
        self.entered = threading.Event()
        self.go_on = threading.Event()
        self.go_on.set()
        self.step_seconds = 0.0

    def quarter_turns(self, page: np.ndarray) -> int:
        return 0

    def find(self, page: np.ndarray) -> list[Any]:
        self.entered.set()
        assert self.go_on.wait(20)
        return [(100.0, 200.0, 800.0, 240.0)]

    def read(self, page: np.ndarray, boxes: list[Any], keep_time: Any) -> list[Line]:
        for _ in range(100 if self.step_seconds else 0):
            time.sleep(self.step_seconds)
            keep_time()
        return [Line(SECRET_TEXT, 0.99, boxes[0], "latin", SECRET_TEXT)]


@pytest.fixture
def engine() -> StubEngine:
    return StubEngine()


@pytest.fixture
def port(engine: StubEngine) -> Iterator[int]:
    handler = type("Handler", (server.Handler,), {"reader": server.Reader(engine), "token": TOKEN})
    running = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield running.server_address[1]
    running.shutdown()
    running.server_close()


def send(
    port: int,
    body: bytes,
    *,
    path: str = "/v1/read?max_pages=2&timeout_seconds=30",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=40)
    given = {"Authorization": f"Bearer {TOKEN}"} if headers is None else headers
    connection.request("POST", path, body, given)
    answer = connection.getresponse()
    return answer.status, json.loads(answer.read())


NOTICE = pdf_with(text_at(60, 760, SECRET_TEXT))


def test_a_reading_keeps_the_contract(port: int) -> None:
    status, body = send(port, NOTICE)
    assert status == 200
    reading = DocumentReading.model_validate(body)
    assert reading.models == approved_model_versions()
    assert reading.reader_version == server.READER_VERSION
    assert reading.pages[0].lines[0].text == SECRET_TEXT


@pytest.mark.parametrize(
    ("data", "kind"),
    [(word_file(paragraph(SECRET_TEXT)), "docx"), (SECRET_TEXT.encode(), "text")],
)
def test_a_file_without_a_picture_needs_no_model(
    port: int, engine: StubEngine, data: bytes, kind: str
) -> None:
    status, body = send(port, data, path="/v1/read?max_pages=5&timeout_seconds=30")
    assert status == 200
    reading = DocumentReading.model_validate(body)
    assert (reading.kind, reading.page_count, reading.models) == (kind, 1, {})
    assert [line.text for line in reading.pages[0].lines] == [SECRET_TEXT]
    assert not engine.entered.is_set()


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer other"}])
def test_only_the_gateway_may_call(port: int, headers: dict[str, str]) -> None:
    assert send(port, NOTICE, headers=headers) == (401, {"error": "not_authorized"})


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (b"PK\x03\x04 a zip file", "unreadable_word_file"),
        (b"\x00 no text", "unreadable_document"),
        (b"", "unreadable_document"),
        (b"%PDF-1.7 damaged", "encrypted_or_damaged_pdf"),
    ],
)
def test_what_cannot_be_read_gets_a_fixed_word(port: int, body: bytes, error: str) -> None:
    assert send(port, body) == (422, {"error": error})


@pytest.mark.parametrize(
    "query",
    ["max_pages=0", "max_pages=21", "max_pages=x", "timeout_seconds=nan", "timeout_seconds=0"],
)
def test_limits_outside_the_range_are_refused(port: int, query: str) -> None:
    assert send(port, NOTICE, path=f"/v1/read?{query}") == (400, {"error": "bad_request"})


def test_a_document_that_is_too_large_is_refused_before_it_is_read(port: int) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.putrequest("POST", "/v1/read")
    connection.putheader("Authorization", f"Bearer {TOKEN}")
    connection.putheader("Content-Length", str(server.MAX_DOCUMENT_BYTES + 1))
    connection.endheaders()
    assert connection.getresponse().status == 413


def test_a_second_document_is_refused_while_one_is_read(port: int, engine: StubEngine) -> None:
    engine.go_on.clear()
    first: list[int] = []
    waiting = threading.Thread(target=lambda: first.append(send(port, NOTICE)[0]))
    waiting.start()
    assert engine.entered.wait(20)
    assert send(port, NOTICE) == (503, {"error": "busy"})
    engine.go_on.set()
    waiting.join(20)
    assert first == [200]
    assert send(port, NOTICE)[0] == 200


def test_the_time_limit_ends_a_reading(port: int) -> None:
    path = "/v1/read?max_pages=1&timeout_seconds=0.01"
    assert send(port, NOTICE, path=path) == (504, {"error": "time_limit_exceeded"})


def test_the_time_limit_holds_inside_a_page(port: int, engine: StubEngine) -> None:
    engine.step_seconds = 0.1
    started = time.monotonic()
    path = "/v1/read?max_pages=1&timeout_seconds=2"
    assert send(port, NOTICE, path=path) == (504, {"error": "time_limit_exceeded"})
    assert time.monotonic() - started < 8
    engine.step_seconds = 0.0
    assert send(port, NOTICE)[0] == 200


def test_a_page_that_cannot_be_read_in_full_is_refused(
    port: int, engine: StubEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "find", lambda page: [(0.0, 0.0, 9.0, 9.0)] * 3001)
    assert send(port, NOTICE) == (422, {"error": "unreadable_document"})


@pytest.mark.parametrize(("height", "width"), [(30_000, 30_000), (-1, 1)])
def test_an_opener_that_is_taken_over_cannot_fill_the_memory(
    port: int, height: int, width: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    header = {"page": 1, "page_count": 1, "height": height, "width": width, "native_lines": []}
    (tmp_path / "open_pages.py").write_text(
        f"import time\nprint({json.dumps(header)!r}, flush=True)\ntime.sleep(20)", encoding="utf-8"
    )
    monkeypatch.setattr(server, "_HERE", tmp_path)
    # Who waits for the page that was stated gets 504 instead.
    path = "/v1/read?max_pages=1&timeout_seconds=5"
    assert send(port, NOTICE, path=path) == (422, {"error": "unreadable_document"})


def test_logs_hold_no_text_of_the_document(port: int, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        send(port, NOTICE)
        send(port, NOTICE)
    assert "outcome=ok" in caplog.text
    assert "Nyandeng" not in caplog.text


def test_a_fault_says_nothing_about_the_document(
    port: int, engine: StubEngine, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks(page: np.ndarray, boxes: list[Any], keep_time: Any) -> list[Line]:
        raise ValueError(SECRET_TEXT)

    monkeypatch.setattr(engine, "read", breaks)
    with caplog.at_level(logging.DEBUG):
        assert send(port, NOTICE) == (500, {"error": "failed"})
        send(port, b"PK")
    assert "failed:ValueError" in caplog.text
    assert "Nyandeng" not in caplog.text


@pytest.mark.parametrize("token", ["", "x", "x" * 31])
def test_without_a_long_token_it_starts_in_reference_mode_only(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "SSRA_DOCUMENT_READER_TOKEN",
        "SSRA_DOCUMENT_READER_TOKEN_FILE",
        "SSRA_RUNTIME_MODE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", token)
    with pytest.raises(SystemExit, match="SSRA_DOCUMENT_READER_TOKEN"):
        server.main()
