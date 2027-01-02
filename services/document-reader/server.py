"""Reads scanned and native documents on this computer's processor (ADR-058, ADR-063).

Runs in its own container without a way out of the internal network, and only the gateway calls it. It
keeps nothing: the document lives in memory until the reply is sent. Logs state sizes, times and
outcomes, never text.

Settings (environment):
    SSRA_DOCUMENT_READER_TOKEN[_FILE]  the gateway shows it. Without it the service starts only with
                                       SSRA_RUNTIME_MODE=reference
    SSRA_DOCUMENT_READER_PKI_DIR       folder with the certificates of this service. Without it the
                                       service starts only with SSRA_RUNTIME_MODE=reference
    SSRA_DOCUMENT_MODELS_DIR           folder with the model files (default /models). Each file must
                                       have the SHA-256 that models.lock.json states
    SSRA_DOCUMENT_MODELS_LOCK          that list (default: next to this file)
    SSRA_DOCUMENT_READER_THREADS       processor threads for the models (default 2)
    SSRA_DOCUMENT_READER_HOST / _PORT  127.0.0.1 / 8004

Endpoints:
    GET  /healthz   200 when the models are loaded and verified, otherwise 503
    POST /v1/read?max_pages=&timeout_seconds=
                    the raw document. 200 with a reading, 422 with a reason if the document cannot be
                    read, 503 busy if another one is being read, 504 if the time is over
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import os
import ssl
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import numpy as np
from link import Server, pki_folder, tls
from reader.assemble import UnreadablePageError, read_page
from reader.engine import Engine, ModelRefusedError
from reader.pages import MAX_PAGE_PIXELS
from reader.plain import letters_in

READER_VERSION = "1.1.0"
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_PAGES = 20
MAX_HEADER_BYTES = 16 * 1024 * 1024
LONGEST_SECONDS = 600.0
OPENING_SECONDS = 60
SHORTEST_TOKEN = 32
_KINDS = {
    b"%PDF-": "pdf",
    b"\xff\xd8\xff": "jpeg",
    b"\x89PNG\r\n\x1a\n": "png",
    b"II*\x00": "tiff",
    b"MM\x00*": "tiff",
    b"PK\x03\x04": "docx",
}
# These files state their text, and no model looks at them.
_WITHOUT_A_PICTURE = frozenset({"docx", "text"})
_HERE = Path(__file__).resolve().parent
log = logging.getLogger("ssra-document-reader")


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.datetime.fromtimestamp(record.created, tz=datetime.UTC).isoformat()
        return json.dumps(
            {
                "timestamp": stamp,
                "level": record.levelname,
                "service": "ssra-document-reader",
                "message": record.getMessage(),
            }
        )


class RefusedError(Exception):
    """The request ends with this status and this fixed word."""

    def __init__(self, status: int, word: str) -> None:
        super().__init__(word)
        self.status = status
        self.word = word


def kind_of(data: bytes) -> str:
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    for start, kind in _KINDS.items():
        if data.startswith(start):
            return kind
    if letters_in(data) is not None:
        return "text"
    raise RefusedError(422, "unreadable_document")


class Reader:
    """Reads one document at a time. A second one is refused at once, so that nobody waits blindly."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._busy = threading.Lock()

    def read(
        self, data: bytes, *, max_pages: int, seconds: float, first_page: int = 1
    ) -> dict[str, Any]:
        kind = kind_of(data)
        if not self._busy.acquire(blocking=False):
            raise RefusedError(503, "busy")
        try:
            return self._read(data, kind, first_page, max_pages, time.monotonic() + seconds)
        finally:
            self._busy.release()

    def _read(
        self, data: bytes, kind: str, first_page: int, max_pages: int, end: float
    ) -> dict[str, Any]:
        opener = subprocess.Popen(  # noqa: S603 - fixed program, no shell
            [
                sys.executable,
                "-I",
                str(_HERE / "open_pages.py"),
                kind,
                str(max_pages),
                str(OPENING_SECONDS),
                str(first_page),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "OPENBLAS_NUM_THREADS": "1"},
            close_fds=True,
        )
        # The opener may hang on a hostile file while this thread waits for its output.
        alarm = threading.Timer(max(0.0, end - time.monotonic()), opener.kill)
        alarm.daemon = True
        alarm.start()
        pages: list[dict[str, Any]] = []
        count = 0

        def keep_time() -> None:
            if time.monotonic() >= end:
                raise RefusedError(504, "time_limit_exceeded")

        try:
            assert opener.stdin is not None and opener.stdout is not None
            try:
                opener.stdin.write(data)
                opener.stdin.close()
            except BrokenPipeError:
                pass  # It ended early. Its output says why.
            while len(pages) < max_pages:
                raw = opener.stdout.readline(MAX_HEADER_BYTES)
                keep_time()
                if not raw:
                    break
                header = json.loads(raw)
                if "error" in header:
                    raise RefusedError(422, str(header["error"]))
                if kind in _WITHOUT_A_PICTURE:
                    # This is the whole page. The gateway checks it against the contract.
                    count = 1
                    pages.append(header)
                    break
                height, width = int(header["height"]), int(header["width"])
                # A hostile file may speak for the opener, so its word on the size is not trusted. A
                # page that was made smaller is rounded up to whole pixels.
                if height < 1 or width < 1 or height * width > 1.01 * MAX_PAGE_PIXELS:
                    raise RefusedError(422, "unreadable_document")
                pixels = opener.stdout.read(height * width * 3)
                if len(pixels) != height * width * 3:
                    break
                count = int(header["page_count"])
                page = np.frombuffer(pixels, np.uint8).reshape(height, width, 3)
                pages.append(read_page(self._engine, header, page, keep_time))
            keep_time()
            if not pages or len(pages) < min(count - first_page + 1, max_pages):
                # The opener was stopped by a limit or broke down in the middle.
                raise RefusedError(422, "unreadable_document")
        except UnreadablePageError as exc:
            raise RefusedError(422, "unreadable_document") from exc
        finally:
            alarm.cancel()
            opener.kill()
            opener.wait()
        return {
            "contract_version": "1",
            "reading_id": f"rdg_{uuid.uuid4().hex}",
            "document_sha256": hashlib.sha256(data).hexdigest(),
            "kind": kind,
            "page_count": count,
            "reader_version": READER_VERSION,
            "models": {} if kind in _WITHOUT_A_PICTURE else self._engine.versions,
            "pages": pages,
        }


def read_token() -> str:
    direct = (os.environ.get("SSRA_DOCUMENT_READER_TOKEN") or "").strip()
    path = (os.environ.get("SSRA_DOCUMENT_READER_TOKEN_FILE") or "").strip()
    return direct or (Path(path).read_text(encoding="utf-8").strip() if path else "")


class Handler(BaseHTTPRequestHandler):
    reader: Reader
    token: str
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        """Say nothing per request: `_answer` logs one line of its own."""

    def _answer(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if status >= 400:
            # A refused body may still be on its way, and it must not be taken for a new request.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/healthz":
            self._answer(404, {"error": "not_found"})
            return
        self._answer(200, {"status": "ok", "reader_version": READER_VERSION})

    def do_POST(self) -> None:
        started = time.monotonic()
        size = 0
        try:
            target = urlparse(self.path)
            if target.path != "/v1/read":
                raise RefusedError(404, "not_found")
            shown = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if self.token and not hmac.compare_digest(shown.encode(), self.token.encode()):
                raise RefusedError(401, "not_authorized")
            length = self.headers.get("Content-Length") or ""
            if not length.isdigit():
                raise RefusedError(411, "length_required")
            size = int(length)
            if size > MAX_DOCUMENT_BYTES:
                raise RefusedError(413, "too_large")
            wanted = parse_qs(target.query)
            try:
                max_pages = int(wanted.get("max_pages", ["5"])[0])
                seconds = float(wanted.get("timeout_seconds", ["90"])[0])
            except ValueError as exc:
                raise RefusedError(400, "bad_request") from exc
            if not 1 <= max_pages <= MAX_PAGES or not 0 < seconds <= LONGEST_SECONDS:
                raise RefusedError(400, "bad_request")
            data = self.rfile.read(size)
            if len(data) != size:
                raise RefusedError(400, "bad_request")
            reading = self.reader.read(data, max_pages=max_pages, seconds=seconds)
        except RefusedError as exc:
            outcome, pages = exc.word, 0
            self._answer(exc.status, {"error": exc.word})
        except Exception as exc:
            # The type is enough to find the fault. The message could repeat the document.
            outcome, pages = f"failed:{type(exc).__name__}", 0
            self._answer(500, {"error": "failed"})
        else:
            outcome, pages = "ok", len(reading["pages"])
            self._answer(200, reading)
        log.info(
            "read outcome=%s bytes=%d pages=%d seconds=%.1f",
            outcome,
            size,
            pages,
            time.monotonic() - started,
        )


def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    token = read_token()
    is_reference = (os.environ.get("SSRA_RUNTIME_MODE") or "").strip() == "reference"
    if len(token) < SHORTEST_TOKEN and not is_reference:
        raise SystemExit(
            f"SSRA_DOCUMENT_READER_TOKEN needs at least {SHORTEST_TOKEN} characters outside "
            "reference mode"
        )
    pki = pki_folder()
    if pki is None and not is_reference:
        raise SystemExit("SSRA_DOCUMENT_READER_PKI_DIR is needed outside reference mode")
    locked = subprocess.run(  # noqa: S603 - fixed program, no shell
        [sys.executable, "-I", str(_HERE / "open_pages.py"), "check"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if locked.returncode != 0:
        raise SystemExit(
            f"The process that opens documents cannot be locked: {locked.stderr.strip()[-200:]}"
        )
    if pki is not None:
        try:
            tls(pki, ssl.Purpose.CLIENT_AUTH)
        except OSError as exc:
            raise SystemExit(
                f"The certificates of the document reader cannot be loaded: {type(exc).__name__}"
            ) from exc
    try:
        engine = Engine(
            Path(os.environ.get("SSRA_DOCUMENT_MODELS_DIR") or "/models"),
            Path(os.environ.get("SSRA_DOCUMENT_MODELS_LOCK") or _HERE / "models.lock.json"),
            threads=max(1, min(16, int(os.environ.get("SSRA_DOCUMENT_READER_THREADS") or "2"))),
        )
    except ModelRefusedError as exc:
        raise SystemExit(f"The document reader does not start: {exc}") from exc
    Handler.reader = Reader(engine)
    Handler.token = token
    host = os.environ.get("SSRA_DOCUMENT_READER_HOST") or "127.0.0.1"
    port = int(os.environ.get("SSRA_DOCUMENT_READER_PORT") or "8004")
    log.info("ready on port %d, version %s", port, READER_VERSION)
    Server((host, port), Handler, pki).serve_forever()


if __name__ == "__main__":
    main()
