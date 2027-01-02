"""The document check: closed by default, scanned before it is read, and nothing is kept (ADR-058)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import ssl
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from ssra_api import create_api_app
from ssra_api.documents import api as documents_api
from ssra_api.documents.api import router as documents_router
from ssra_api.documents.application import DocumentChecks
from ssra_api.documents.application.settings import (
    MOST_SECONDS,
    ClosedBecause,
    DocumentSettings,
    read_settings,
)
from ssra_api.documents.domain import DocumentRefusedError, Refusal
from ssra_api.documents.infrastructure import clamd as clamd_module
from ssra_api.documents.infrastructure import gateway as gateway_module
from ssra_core import metrics, utc_now
from ssra_documents import MAX_DOCUMENT_BYTES, MAX_READING_BYTES, approved_model_versions
from ssra_documents.legibility import Advice, Legibility
from ssra_documents.numbers import Doubt

ROOT = Path(__file__).resolve().parents[3]
PDF = b"%PDF-1.7 synthetic"
SECRET_TEXT = "Synthetic Trading Company of Juba"
TOKEN = "synthetic-document-gateway-token-0123456789"
CHECK = "/v1/documents/check"
CAPABILITY = "/v1/documents/capability"

REFERENCE = {
    "SSRA_RUNTIME_MODE": "reference",
    "SSRA_DOCUMENT_READING": "on",
    "SSRA_DOCUMENT_GATEWAY_TOKEN": TOKEN,
}
PRODUCTION = {
    **REFERENCE,
    "SSRA_RUNTIME_MODE": "production",
    "SSRA_DOCUMENT_READING_APPROVAL": "SSRA/ICT/2027/001",
    "SSRA_DOCUMENT_SCANNER_ADDRESS": "clamd:3310",
    "SSRA_DOCUMENT_GATEWAY_URL": "https://agentgateway:8090",
    "SSRA_GATEWAY_PKI_DIR": "/run/pki",
}


def version(date: datetime) -> bytes:
    return f"ClamAV 1.5.1/27800/{date.strftime('%a %b %e %H:%M:%S %Y')}\0".encode()


class Clamd:
    """A real TCP server that speaks as much of clamd's protocol as the check uses."""

    def __init__(self, reply: bytes | None = b"stream: OK\0", *, states: bytes | None = None):
        self.reply = reply
        self.states = states if states is not None else version(utc_now() - timedelta(hours=5))
        self.scanned: list[bytes] = []
        self.chunks: list[int] = []

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            if await reader.readuntil(b"\0") == b"zVERSION\0":
                writer.write(self.states)
            else:
                document = b""
                while size := int.from_bytes(await reader.readexactly(4), "big"):
                    self.chunks.append(size)
                    document += await reader.readexactly(size)
                self.scanned.append(document)
                if self.reply is None:
                    await reader.read()  # Say nothing until the other side gives up.
                else:
                    writer.write(self.reply)
            await writer.drain()
        writer.close()

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncGenerator[str]:
        server = await asyncio.start_server(self._answer, "127.0.0.1", 0)
        async with server:
            yield f"127.0.0.1:{server.sockets[0].getsockname()[1]}"


class Gateway:
    """Stands in for agentgateway and remembers what it was asked."""

    def __init__(self, *lines: str) -> None:
        self.lines = lines or ("Receipt No: RSS/2024-00881", "Total SSP 1,250,000", SECRET_TEXT)
        self.status = 200
        self.body: bytes | None = None
        self.changes: dict[str, Any] = {}
        self.page: dict[str, Any] = {}
        self.headers: dict[str, str] = {}
        self.error: Exception | None = None
        self.release: asyncio.Event | None = None
        self.waiting = asyncio.Semaphore(0)
        self.asked: list[httpx.Request] = []

    def reading(self, document: bytes) -> dict[str, Any]:
        return {
            "reading_id": "rdg_" + "a" * 32,
            "document_sha256": hashlib.sha256(document).hexdigest(),
            "kind": "pdf",
            "page_count": 1,
            "reader_version": "1.0.0",
            "models": {k: v.model_dump() for k, v in approved_model_versions().items()},
            "pages": [
                {
                    "page": 1,
                    "width": 1654,
                    "height": 2339,
                    "origin": "scan",
                    "quarter_turns": 0,
                    "slant_degrees": 0,
                    "sharpness": 500,
                    "hidden_words": 0,
                    "tables": [],
                    "lines": [
                        {
                            "text": text,
                            "second_text": text,
                            "box": {"x1": 10, "y1": 20 * row, "x2": 400, "y2": 20 * row + 15},
                            "confidence": 0.99,
                            "source": "ocr_inset",
                            "script": "latin",
                            "row": row,
                        }
                        for row, text in enumerate(self.lines)
                    ],
                    **self.page,
                }
            ],
            **self.changes,
        }

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.release is not None:
            self.waiting.release()
            await self.release.wait()
        if self.error is not None:
            raise self.error
        if self.body is not None:
            return httpx.Response(self.status, content=self.body, headers=self.headers)
        return httpx.Response(self.status, json=self.reading(request.content))


class Api:
    """The whole core API with a gateway of this test, and a scanner if the test gives one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, env: Mapping[str, str]) -> None:
        self._monkeypatch = monkeypatch
        self.gateway = Gateway()
        self.clamd: Clamd | None = None
        self.set(**env)

    def set(self, **env: str) -> None:
        for name, value in env.items():
            self._monkeypatch.setenv(name, value)

    @contextlib.asynccontextmanager
    async def client(self) -> AsyncGenerator[httpx.AsyncClient]:
        app = create_api_app(document_gateway_transport=httpx.MockTransport(self.gateway.handle))
        async with (
            self.clamd.running() if self.clamd else contextlib.nullcontext() as address,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client,
        ):
            if address:
                self.set(SSRA_DOCUMENT_SCANNER_ADDRESS=address)
            yield client

    def request(self, method: str, path: str, **given: Any) -> httpx.Response:
        async def run() -> httpx.Response:
            async with self.client() as client:
                return await client.request(method, path, **given)

        return asyncio.run(run())

    def capability(self) -> dict[str, Any]:
        response = self.request("GET", CAPABILITY)
        assert response.status_code == 200
        return response.json()

    def check(
        self, document: bytes | AsyncIterator[bytes] = PDF, *, language: str = "en", **headers: str
    ) -> httpx.Response:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        return self.request(
            "POST", CHECK, params={"language": language}, content=document, headers=named
        )


@pytest.fixture(autouse=True)
def no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        *PRODUCTION,
        "SSRA_DOCUMENT_GATEWAY_TOKEN_FILE",
        "SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS",
        "SSRA_DOCUMENT_MAX_PAGES",
        "SSRA_DOCUMENT_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def reference(monkeypatch: pytest.MonkeyPatch) -> Api:
    return Api(monkeypatch, REFERENCE)


@pytest.fixture
def production(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Api:
    _certificates(tmp_path)
    api = Api(monkeypatch, {**PRODUCTION, "SSRA_GATEWAY_PKI_DIR": str(tmp_path)})
    api.clamd = Clamd()
    return api


def refused(response: httpx.Response, status: int, reason: str) -> dict[str, Any]:
    """Check that the answer is a problem with this fixed word, and return it."""
    assert (response.status_code, response.json().get("reason")) == (status, reason)
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == status
    assert body["instance"] == CHECK
    return body


def counted(result: str) -> float:
    counters = metrics.snapshot()["counters"]
    return counters.get(f'document_checks_total{{result="{result}"}}', 0)


# Who may use it


def test_the_check_is_closed_until_an_operator_opens_it(reference: Api) -> None:
    reference.set(SSRA_DOCUMENT_READING="")
    assert reference.capability() == {
        "available": False,
        "closed_because": "off",
        "malware_scan": None,
        "max_bytes": 10_485_760,
        "max_pages": 5,
        "media_types": [
            "application/pdf",
            "image/jpeg",
            "image/png",
            "image/webp",
            "image/tiff",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "text/plain",
        ],
        "languages": ["ar", "en", "pga"],
    }
    before = counted("off")
    body = refused(reference.check(), 503, "off")
    assert body["code"] == "UPSTREAM_UNAVAILABLE"
    assert counted("off") == before + 1
    assert reference.gateway.asked == []


def test_reference_mode_without_a_scanner_says_that_nothing_was_scanned(reference: Api) -> None:
    capability = reference.capability()
    assert capability["available"] is True
    assert capability["closed_because"] is None
    assert capability["malware_scan"] == "not_performed"

    response = reference.check(content_type="application/pdf")
    assert response.status_code == 200
    assert response.headers["x-ssra-runtime-mode"] == "reference"
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    fields = body.pop("fields")
    assert isinstance(body.pop("sealed_text"), str)
    assert body == {
        "reading_id": "rdg_" + "a" * 32,
        "document_sha256": hashlib.sha256(PDF).hexdigest(),
        "kind": "pdf",
        "malware_scan": "not_performed",
        "legibility": "legible",
        "advice": [],
        "page_count": 1,
        "pages_read": 1,
        "reader_version": "1.0.0",
        "models": {k: v.model_dump() for k, v in approved_model_versions().items()},
        "kept": False,
    }
    assert [(f["name"], f["value"], f["status"]) for f in fields] == [
        ("document_reference", "RSS/2024-00881", "use_with_warning"),
        ("amount", "SSP 1,250,000", "use_with_warning"),
    ]
    assert SECRET_TEXT not in response.text


def test_a_text_file_is_checked_and_says_its_kind(reference: Api) -> None:
    lines = reference.gateway.reading(PDF)["pages"][0]["lines"]
    stated = [{**line, "source": "file_only", "second_text": None} for line in lines]
    reference.gateway.changes = {"kind": "text", "models": {}}
    reference.gateway.page = {"lines": stated, "origin": "native"}
    table = b"Item,SSP\nStall,1250000\n"
    body = reference.check(table, content_type="text/plain; charset=utf-8").json()
    assert (body["kind"], body["models"], body["page_count"]) == ("text", {}, 1)
    assert (body["legibility"], body["advice"]) == ("legible", [])
    assert reference.gateway.asked[0].headers["content-type"] == "text/plain"
    for other in ("text/csv", "text/html", "application/pdf"):
        refused(reference.check(table, content_type=other), 415, "kind_differs_from_content_type")


def test_production_with_every_setting_scans_and_reads(production: Api) -> None:
    capability = production.capability()
    assert (capability["available"], capability["malware_scan"]) == (True, "clamd")
    before = counted("ok")
    response = production.check()
    assert response.status_code == 200
    assert response.json()["malware_scan"] == "clamd"
    assert "x-ssra-runtime-mode" not in response.headers
    assert production.clamd is not None and production.clamd.scanned == [PDF]
    assert counted("ok") == before + 1


def test_the_rest_of_the_api_stays_closed_outside_reference_mode(production: Api) -> None:
    for path in ("/healthz", "/v1/consent", "/v1/documents", "/v1/identity-link/document-precheck"):
        response = production.request("GET", path)
        assert response.status_code == 503, path
        assert "x-ssra-runtime-mode" not in response.headers


@pytest.mark.parametrize("mode", ["production", "", "unknown"])
@pytest.mark.parametrize(
    ("left_out", "word"),
    [
        ("SSRA_DOCUMENT_READING", "off"),
        ("SSRA_DOCUMENT_READING_APPROVAL", "not_approved"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "scanner_missing"),
        ("SSRA_DOCUMENT_GATEWAY_TOKEN", "misconfigured"),
        # The default address is the one of the local stack, without TLS.
        ("SSRA_DOCUMENT_GATEWAY_URL", "misconfigured"),
        ("SSRA_GATEWAY_PKI_DIR", "misconfigured"),
    ],
)
def test_outside_reference_mode_every_part_is_needed(
    monkeypatch: pytest.MonkeyPatch, mode: str, left_out: str, word: str
) -> None:
    api = Api(monkeypatch, {**PRODUCTION, "SSRA_RUNTIME_MODE": mode, left_out: " "})
    capability = api.capability()
    assert (capability["available"], capability["closed_because"]) == (False, word)
    refused(api.check(), 503, word)
    assert api.gateway.asked == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SSRA_DOCUMENT_READING", "yes"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://ocr.example.com:8090"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://203.0.113.9:8090"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "ftp://agentgateway"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://agentgateway:99999"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://somebody@agentgateway:8090"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://agentgateway:8090/v1"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://agentgateway:8090?a=b"),
        ("SSRA_DOCUMENT_GATEWAY_URL", "http://[agentgateway"),
        ("SSRA_DOCUMENT_GATEWAY_TOKEN", "two words"),
        ("SSRA_DOCUMENT_GATEWAY_TOKEN", "tok\u00e9n"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "scanner.example.com:3310"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "203.0.113.9:3310"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "clamd"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "clamd:port"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "clamd:0"),
        ("SSRA_DOCUMENT_SCANNER_ADDRESS", "clamd:3310/x"),
        ("SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS", "0"),
        ("SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS", "3650"),
        ("SSRA_DOCUMENT_MAX_PAGES", "0"),
        ("SSRA_DOCUMENT_MAX_PAGES", "21"),
        ("SSRA_DOCUMENT_MAX_PAGES", "five"),
        ("SSRA_DOCUMENT_MAX_PAGES", "00000000050"),
        ("SSRA_DOCUMENT_TIMEOUT_SECONDS", "-1"),
        ("SSRA_DOCUMENT_TIMEOUT_SECONDS", "91"),
        ("SSRA_DOCUMENT_TIMEOUT_SECONDS", "1e9"),
    ],
)
def test_a_bad_value_closes_the_check_and_is_not_shown(
    reference: Api, name: str, value: str
) -> None:
    reference.set(**{name: value})
    capability = reference.capability()
    assert (capability["available"], capability["closed_because"]) == (False, "misconfigured")
    body = refused(reference.check(), 503, "misconfigured")
    del body["trace_id"]
    assert body == {
        "type": "https://ssra.gov.ss/problems/upstream_unavailable",
        "title": "Upstream Unavailable",
        "status": 503,
        "detail": "Documents are not checked here at present (OQ-017).",
        "instance": CHECK,
        "code": "UPSTREAM_UNAVAILABLE",
        "reason": "misconfigured",
    }
    assert reference.gateway.asked == []


def test_settings_have_the_documented_defaults_and_limits(tmp_path: Path) -> None:
    settings = read_settings(REFERENCE)
    assert settings == DocumentSettings(
        gateway_url="http://agentgateway:8090",
        gateway_token=TOKEN,
        gateway_pki=None,
        scanner=None,
        scanner_max_age=timedelta(days=3),
        max_pages=5,
        timeout_seconds=90,
    )
    assert TOKEN not in repr(settings)

    token_file = tmp_path / "token"
    token_file.write_text(f"{TOKEN}\n", encoding="utf-8")
    from_file = {**PRODUCTION, "SSRA_DOCUMENT_GATEWAY_TOKEN_FILE": str(token_file)}
    del from_file["SSRA_DOCUMENT_GATEWAY_TOKEN"]
    settings = read_settings({**from_file, "SSRA_DOCUMENT_MAX_PAGES": "20"})
    assert isinstance(settings, DocumentSettings)
    assert (settings.gateway_token, settings.scanner) == (TOKEN, ("clamd", 3310))
    assert settings.max_pages == 20
    from_file["SSRA_DOCUMENT_GATEWAY_TOKEN_FILE"] = str(tmp_path / "missing")
    assert read_settings(from_file) is ClosedBecause.MISCONFIGURED
    short = {**PRODUCTION, "SSRA_DOCUMENT_GATEWAY_TOKEN": "short"}
    assert read_settings(short) is ClosedBecause.MISCONFIGURED


def test_the_check_of_the_settings_has_the_limits_of_this_service() -> None:
    """`tools/configure.py` takes its limits from the list of the settings (ADR-049)."""
    listed = yaml.safe_load((ROOT / "infra" / "config" / "settings.yaml").read_text("utf-8"))
    limits = {
        name: entry["most"]
        for group in listed["groups"]
        for name, entry in group["settings"].items()
        if name.startswith("SSRA_DOCUMENT_") and "most" in entry
    }
    assert len(limits) == 3
    for name, most in limits.items():
        for value in (1, most):
            assert isinstance(read_settings({**REFERENCE, name: str(value)}), DocumentSettings)
        for value in (0, most + 1):
            assert read_settings({**REFERENCE, name: str(value)}) is ClosedBecause.MISCONFIGURED


# The scan


def test_malware_stops_the_check_before_anything_is_read(
    production: Api, caplog: pytest.LogCaptureFixture
) -> None:
    production.clamd = Clamd(b"stream: Eicar-Signature\n\x1b[31m{HEX} FOUND\0")
    before = counted("malware_found")
    with caplog.at_level(logging.DEBUG):
        response = production.check()
    body = refused(response, 422, "malware_found")
    assert body["code"] == "VALIDATION_FAILED"
    assert "eicar" not in response.text.lower()
    assert production.gateway.asked == []
    assert counted("malware_found") == before + 1
    assert "Eicar-Signature__" in caplog.text
    assert "\x1b" not in caplog.text


def test_the_scanner_gets_the_whole_document_in_chunks(production: Api) -> None:
    document = PDF + bytes(range(256)) * 3_000
    assert production.check(document).status_code == 200
    assert production.clamd is not None
    assert production.clamd.scanned == [document]
    assert len(production.clamd.chunks) > 1


NOW = utc_now()


@pytest.mark.parametrize(
    ("states", "status"),
    [
        (version(NOW - timedelta(days=2, hours=23)), 200),
        (version(NOW - timedelta(days=3, hours=1)), 503),
        (version(NOW + timedelta(hours=23)), 200),
        (version(NOW + timedelta(days=1, hours=1)), 503),
        (b"ClamAV 1.5.1\0", 503),
        (b"ClamAV 1.5.1/27800/yesterday\0", 503),
        (b"ClamAV 1.5.1/27800/\0", 503),
        (b"COMMAND UNAVAILABLE\0", 503),
        (b"\xff\xfe\0", 503),
        (b"", 503),
    ],
    ids=[
        "recent",
        "old",
        "slightly-ahead",
        "future",
        "no-signatures",
        "no-date",
        "empty-date",
        "switched-off",
        "no-text",
        "closed",
    ],
)
def test_a_scanner_with_old_or_undated_signatures_is_not_trusted(
    production: Api, states: bytes, status: int
) -> None:
    production.clamd = Clamd(states=states)
    response = production.check()
    assert response.status_code == status
    if status == 503:
        refused(response, 503, "scan_unavailable")
        assert production.clamd.scanned == []
        assert production.gateway.asked == []


@pytest.mark.parametrize(
    "reply",
    [
        b"INSTREAM size limit exceeded. ERROR\0",
        b"stream: OK",  # cut off before the end
        b"stream: OK and more\0",
        b"stream:  FOUND\0",
        b"",
        b"x" * 100_000 + b"\0",
        None,
    ],
    ids=["error", "cut", "unknown", "no-name", "closed", "endless", "silent"],
)
def test_only_a_clear_answer_of_the_scanner_lets_a_document_through(
    production: Api, monkeypatch: pytest.MonkeyPatch, reply: bytes | None
) -> None:
    monkeypatch.setattr(clamd_module, "SCAN_SECONDS", 0.3)
    production.clamd = Clamd(reply)
    refused(production.check(), 503, "scan_unavailable")
    assert production.gateway.asked == []


def test_a_scanner_that_is_not_there_closes_the_check(production: Api) -> None:
    production.clamd = None
    production.set(SSRA_DOCUMENT_SCANNER_ADDRESS="127.0.0.1:1")
    refused(production.check(), 503, "scan_unavailable")
    assert production.gateway.asked == []


# The upload


@pytest.mark.parametrize(
    ("document", "declared", "reason"),
    [
        (PDF, "image/png", "kind_differs_from_content_type"),
        (PDF, "application/octet-stream", "kind_differs_from_content_type"),
        (b"\x89PNG\r\n\x1a\n...", "application/pdf", "kind_differs_from_content_type"),
        (b"MZ\x90\x00", "application/pdf", "unsupported_kind"),
        (b"", "", "unsupported_kind"),
    ],
)
def test_the_first_bytes_decide_what_a_document_is(
    reference: Api, document: bytes, declared: str, reason: str
) -> None:
    refused(reference.check(document, content_type=declared), 415, reason)
    assert reference.gateway.asked == []


def test_a_content_type_may_be_left_out_or_have_parameters(reference: Api) -> None:
    assert reference.check().status_code == 200
    assert reference.check(content_type="Application/PDF; version=1.7").status_code == 200


def _bare_app(gateway: Gateway) -> FastAPI:
    """The routes of this context alone, without the limit that the middleware sets for all routes."""
    app = FastAPI()
    app.include_router(documents_router)
    app.state.document_checks = DocumentChecks()
    app.state.document_gateway_transport = httpx.MockTransport(gateway.handle)
    return app


def test_an_upload_ends_as_soon_as_it_is_too_large(reference: Api) -> None:
    sent: list[int] = []

    async def endless() -> AsyncGenerator[bytes]:
        yield PDF
        while True:
            sent.append(1)
            yield bytes(1024 * 1024)

    async def run(content: bytes | AsyncIterator[bytes]) -> httpx.Response:
        transport = httpx.ASGITransport(app=_bare_app(reference.gateway))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.post(CHECK, params={"language": "en"}, content=content)

    with pytest.raises(DocumentRefusedError) as refusal:
        asyncio.run(run(endless()))
    assert (refusal.value.reason, refusal.value.status_code) == (Refusal.TOO_LARGE, 413)
    assert len(sent) == 10
    assert reference.gateway.asked == []
    largest = PDF + bytes(MAX_DOCUMENT_BYTES - len(PDF))
    assert asyncio.run(run(largest)).status_code == 200


def test_the_api_refuses_an_oversized_upload_in_chunks(reference: Api) -> None:
    async def chunks() -> AsyncGenerator[bytes]:
        yield PDF
        for _ in range(11):
            yield bytes(1024 * 1024)

    assert reference.check(chunks()).status_code == 413
    assert reference.gateway.asked == []


def test_the_api_accepts_a_document_of_two_mebibytes(reference: Api) -> None:
    assert reference.check(PDF + bytes(2 * 1024 * 1024)).status_code == 200


def test_a_request_that_asks_for_its_answer_to_be_kept_is_refused(reference: Api) -> None:
    """The middleware keeps the answer to a request with this header, and this answer has values."""
    refused(reference.check(idempotency_key="k1"), 400, "idempotency_key_not_supported")
    assert reference.gateway.asked == []


def test_the_language_is_one_that_ssra_assist_has(reference: Api) -> None:
    assert reference.check(language="xx").status_code == 422
    assert reference.request("POST", CHECK, content=PDF).status_code == 422
    assert reference.gateway.asked == []

    body = reference.check(language="din").json()
    assert body["legibility"] == "partly_legible"
    assert body["advice"] == ["language_not_supported"]
    assert {f["status"] for f in body["fields"]} == {"review_required"}


# The reading


def test_the_gateway_gets_the_document_and_the_rules_for_it(reference: Api) -> None:
    reference.set(SSRA_DOCUMENT_MAX_PAGES="7", SSRA_DOCUMENT_GATEWAY_URL="http://10.0.0.5:8090/")
    trace = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
    assert reference.check(traceparent=trace).status_code == 200
    (asked,) = reference.gateway.asked
    assert str(asked.url) == "http://10.0.0.5:8090/v1/document-readings"
    assert asked.content == PDF
    wanted = {
        "authorization": f"Bearer {TOKEN}",
        "content-type": "application/pdf",
        "x-ssra-risk-tier": "T0",
        "x-ssra-document-pages": "7",
        "traceparent": trace,
    }
    assert {name: asked.headers[name] for name in wanted} == wanted


def test_a_long_document_is_reported_as_partly_read(reference: Api) -> None:
    reference.gateway.changes = {"page_count": 9}
    body = reference.check().json()
    assert (body["page_count"], body["pages_read"]) == (9, 1)
    assert body["advice"] == ["more_pages_than_read"]


UPSTREAM_TEXT = "upstream says: " + SECRET_TEXT


@pytest.mark.parametrize(
    ("status", "reason", "answer", "word"),
    [
        (401, None, 503, "reading_unavailable"),
        (403, None, 503, "reading_unavailable"),
        (404, None, 503, "reading_unavailable"),
        (413, None, 413, "too_large"),
        (415, None, 415, "unsupported_kind"),
        (422, "encrypted_or_damaged_pdf", 422, "encrypted_or_damaged_pdf"),
        (422, "image_too_large", 422, "image_too_large"),
        (422, "unreadable_word_file", 422, "unreadable_word_file"),
        (422, "malware_found", 422, "unreadable_document"),
        (422, UPSTREAM_TEXT, 422, "unreadable_document"),
        (422, None, 422, "unreadable_document"),
        (422, "time_limit_exceeded", 504, "time_limit_exceeded"),
        (429, None, 503, "daily_limit_reached"),
        (502, None, 503, "reading_unavailable"),
        (503, None, 503, "reading_unavailable"),
        (504, None, 504, "time_limit_exceeded"),
    ],
)
def test_a_refusal_of_the_gateway_becomes_one_of_our_own_words(
    reference: Api,
    caplog: pytest.LogCaptureFixture,
    status: int,
    reason: str | None,
    answer: int,
    word: str,
) -> None:
    error = {"code": "X", "message": UPSTREAM_TEXT} | ({"reason": reason} if reason else {})
    reference.gateway.status = status
    reference.gateway.body = json.dumps({"error": error}).encode()
    with caplog.at_level(logging.DEBUG):
        response = reference.check()
    refused(response, answer, word)
    assert "retry-after" not in response.headers
    assert SECRET_TEXT not in response.text + caplog.text


def test_a_busy_gateway_says_when_to_come_back(reference: Api) -> None:
    """The gateway has no word for this. Only then does its 503 have a Retry-After."""
    reference.gateway.status, reference.gateway.body = 503, b'{"error": {"code": "X"}}'
    reference.gateway.headers = {"Retry-After": "5"}
    response = reference.check()
    refused(response, 503, "busy")
    assert response.headers["retry-after"] == "10"


@pytest.mark.parametrize(
    "body",
    [b"", b"not json", b"[" * 100_000, b'{"error": 5}', b"{}"],
    ids=["empty", "text", "nested", "number", "object"],
)
@pytest.mark.parametrize("status", [200, 422])
def test_a_reply_that_makes_no_sense_is_no_reading(
    reference: Api, status: int, body: bytes
) -> None:
    reference.gateway.status, reference.gateway.body = status, body
    expected = (503, "reading_unavailable") if status == 200 else (422, "unreadable_document")
    refused(reference.check(), *expected)


def test_a_reading_of_another_document_is_refused_and_its_text_goes_nowhere(
    reference: Api, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        assert reference.check().status_code == 200
        reference.gateway.changes = {"document_sha256": "b" * 64}
        another = reference.check()
        reference.gateway.changes = {"surprise": SECRET_TEXT}
        invalid = reference.check()
    for response in (another, invalid):
        refused(response, 503, "reading_unavailable")
        assert SECRET_TEXT not in response.text
    assert "document_reading_failed" in caplog.text
    for text in (SECRET_TEXT, "RSS/2024-00881", "1,250,000", TOKEN):
        assert text not in caplog.text


def test_a_reply_ends_as_soon_as_it_is_too_large(reference: Api) -> None:
    sent: list[int] = []

    async def endless() -> AsyncGenerator[bytes]:
        while True:
            sent.append(1)
            yield bytes(1024 * 1024)

    async def reply(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, content=endless())

    reference.gateway.handle = reply
    refused(reference.check(), 503, "reading_unavailable")
    assert len(sent) == MAX_READING_BYTES // (1024 * 1024) + 1


def test_a_gateway_that_fails_or_never_answers_is_reported(
    reference: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference.gateway.error = httpx.ConnectError("connection to 10.0.0.5 refused")
    response = reference.check()
    refused(response, 503, "reading_unavailable")
    assert "10.0.0.5" not in response.text

    reference.set(SSRA_DOCUMENT_TIMEOUT_SECONDS="1")
    monkeypatch.setattr(gateway_module, "TRAVEL_SECONDS", 0)

    async def never(request: httpx.Request) -> httpx.Response:
        del request
        await asyncio.sleep(60)
        raise AssertionError("the check did not end")

    reference.gateway.handle = never
    refused(reference.check(), 504, "time_limit_exceeded")


def test_a_place_is_taken_before_the_document_arrives(
    reference: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise many slow uploads could fill the memory while no check is running."""
    app = _bare_app(reference.gateway)
    checks: DocumentChecks = app.state.document_checks
    free_while_sending: list[bool] = []

    async def slow() -> AsyncGenerator[bytes]:
        yield PDF
        places = [checks.place() for _ in range(3)]
        for place in places:
            place.__enter__()
        with pytest.raises(DocumentRefusedError):
            checks.place().__enter__()
        free_while_sending.append(False)
        for place in places:
            place.__exit__(None, None, None)
        await asyncio.sleep(5)

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await client.post(CHECK, params={"language": "en"}, content=slow())

    monkeypatch.setattr(documents_api, "UPLOAD_SECONDS", 0.2)
    with pytest.raises(DocumentRefusedError) as refusal:
        asyncio.run(run())
    assert refusal.value.reason == Refusal.TIME_LIMIT
    assert free_while_sending == [False]
    with checks.place(), checks.place(), checks.place(), checks.place():
        pass


@pytest.mark.parametrize(
    "approval", ["no", "pending", "-", "<reference of the written approval>", "approved", "2027"]
)
def test_a_word_is_no_approval(
    production: Api, monkeypatch: pytest.MonkeyPatch, approval: str
) -> None:
    monkeypatch.setenv("SSRA_DOCUMENT_READING_APPROVAL", approval)
    refused(production.check(), 503, "not_approved")


def test_each_service_waits_longer_than_the_one_behind_it() -> None:
    web = (ROOT / "apps/web/server.js").read_text(encoding="utf-8")
    entrance = (ROOT / "infra/edge/nginx.conf").read_text(encoding="utf-8")
    route = entrance.split("location = /api/documents/check", 1)[1].split("}", 1)[0]
    limit_of_web = re.search(r"DOCUMENT_TIME_LIMIT_MS = ([0-9_]+);", web)
    limit_of_entrance = re.search(r"proxy_read_timeout (\d+)s;", route)
    assert limit_of_web is not None and limit_of_entrance is not None
    here = clamd_module.SCAN_SECONDS + MOST_SECONDS + gateway_module.TRAVEL_SECONDS
    assert here < int(limit_of_web[1]) / 1000 < int(limit_of_entrance[1])


def test_four_checks_run_at_the_same_time_and_the_fifth_is_told_to_wait(reference: Api) -> None:
    async def run() -> None:
        reference.gateway.release = asyncio.Event()
        async with reference.client() as client:

            async def check() -> httpx.Response:
                return await client.post(CHECK, params={"language": "en"}, content=PDF)

            running = [asyncio.create_task(check()) for _ in range(4)]
            for _ in running:
                await reference.gateway.waiting.acquire()
            fifth = await asyncio.wait_for(check(), timeout=10)
            refused(fifth, 503, "busy")
            assert int(fifth.headers["retry-after"]) > 0
            reference.gateway.release.set()
            assert [r.status_code for r in await asyncio.gather(*running)] == [200] * 4
            reference.gateway.status, reference.gateway.body = 502, b""
            assert [(await check()).json()["reason"] for _ in range(5)] == [
                "reading_unavailable"
            ] * 5
            reference.gateway.status, reference.gateway.body = 200, None
            assert (await check()).status_code == 200

    asyncio.run(run())


def _certificates(folder: Path) -> None:
    """Write an authority that exists only in this test, and one certificate for both sides."""
    now = utc_now()

    def sign(name: str, key: ec.EllipticCurvePrivateKey, *, is_ca: bool) -> x509.Certificate:
        usages = ("content_commitment", "key_encipherment", "data_encipherment", "key_agreement")
        nothing = dict.fromkeys((*usages, "encipher_only", "decipher_only"), False)
        usage = x509.KeyUsage(
            digital_signature=not is_ca, key_cert_sign=is_ca, crl_sign=is_ca, **nothing
        )
        issuer = x509.AuthorityKeyIdentifier.from_issuer_public_key(authority.public_key())
        return (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "authority")]))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
            .add_extension(usage, critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(issuer, critical=False)
            .sign(authority, hashes.SHA256())
        )

    authority = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    root = sign("authority", authority, is_ca=True)
    (folder / "ca.crt").write_bytes(root.public_bytes(Encoding.PEM))
    (folder / "client.crt").write_bytes(sign("client", key, is_ca=False).public_bytes(Encoding.PEM))
    (folder / "client.key").write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )


def test_the_gateway_of_production_gets_a_certificate(reference: Api, tmp_path: Path) -> None:
    """Outside reference mode the gateway talks only to clients with a certificate (ADR-051)."""
    _certificates(tmp_path)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(tmp_path / "ca.crt"))
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(tmp_path / "client.crt", tmp_path / "client.key")

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError, ssl.SSLError):
            await reader.readuntil(b"\r\n\r\n")
            await reader.readexactly(len(PDF))
            body = json.dumps(reference.gateway.reading(PDF)).encode()
            head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            writer.write(head.encode() + body)
            await writer.drain()
        writer.close()

    async def run() -> tuple[httpx.Response, httpx.Response]:
        server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=context)
        port = server.sockets[0].getsockname()[1]
        reference.set(SSRA_DOCUMENT_GATEWAY_URL=f"https://localhost:{port}")
        transport = httpx.ASGITransport(app=create_api_app())
        async with (
            server,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
        ):
            without = await client.post(CHECK, params={"language": "en"}, content=PDF)
            reference.set(SSRA_GATEWAY_PKI_DIR=str(tmp_path))
            return without, await client.post(CHECK, params={"language": "en"}, content=PDF)

    without, with_certificate = asyncio.run(run())
    refused(without, 503, "reading_unavailable")
    assert with_certificate.status_code == 200


# The two older routes


def test_the_older_routes_stay_closed_and_name_their_successor(reference: Api) -> None:
    paths = create_api_app().openapi()["paths"]
    for path, body in (
        (
            "/v1/identity-link/document-precheck",
            {"mime_type": "application/pdf", "size_bytes": 1, "sha256_hex": "a" * 64},
        ),
        (
            "/v1/identity-link/documents/analyze",
            {"filename": "a.pdf", "text_content": "x", "size_bytes": 1},
        ),
    ):
        assert paths[path]["post"]["deprecated"] is True
        response = reference.request("POST", path, json=body)
        assert response.status_code == 503
        assert CHECK in response.json()["detail"]
    assert "deprecated" not in paths[CHECK]["post"]


def test_the_runbook_explains_every_word_of_an_answer_and_its_status() -> None:
    runbook = Path(__file__).resolve().parents[3] / "docs/runbooks/document-reading.md"
    _, _, text = runbook.read_text(encoding="utf-8").partition("## Words in an answer\n")
    refusals, _, others = text.partition("**Why a value is doubted")
    doubts, _, advice = others.partition("**Whether the page is clear")
    advice, _, _ = advice.partition("\n## ")
    rows = re.findall(r"^\| (`.+?) \| (\d{3}) \|", refusals, re.M)
    explained = {
        word: int(status) for words, status in rows for word in re.findall(r"`(\w+)`", words)
    }
    assert explained == {
        refusal.value: DocumentRefusedError(refusal).status_code for refusal in Refusal
    }
    first_cells = re.findall(r"^\| (`.+?) \|", doubts, re.M)
    assert set(re.findall(r"`(\w+)`", " ".join(first_cells))) == set(Doubt)
    assert set(re.findall(r"`(\w+)`", advice)) - {"legibility", "advice"} == {*Legibility, *Advice}
