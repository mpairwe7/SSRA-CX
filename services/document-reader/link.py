"""The link between the gateway and the reader: TLS 1.3 with a certificate on both sides (ADR-051).

    python link.py health   exit with 0 when the reader of this container answers

`SSRA_DOCUMENT_READER_PKI_DIR` names a folder with `ca.crt`, `client.crt` and `client.key`. A
certificate lives 24 hours, so the files are loaded for each connection.
"""

from __future__ import annotations

import logging
import os
import socket
import ssl
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The name in the certificate of the reader, and its name in the network.
_NAME = "document-reader"
log = logging.getLogger("ssra-document-reader")


def pki_folder() -> Path | None:
    folder = (os.environ.get("SSRA_DOCUMENT_READER_PKI_DIR") or "").strip()
    return Path(folder) if folder else None


def tls(folder: Path, purpose: ssl.Purpose) -> ssl.SSLContext:
    """Return a context that asks the other side for a certificate, and shows its own."""
    context = ssl.create_default_context(purpose, cafile=str(folder / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(folder / "client.crt", folder / "client.key")
    return context


class Server(ThreadingHTTPServer):
    def __init__(
        self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler], pki: Path | None
    ) -> None:
        super().__init__(address, handler)
        self._pki = pki

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        connection, address = super().get_request()
        if self._pki is None:
            return connection, address
        try:
            # The handshake comes with the first read, in the thread of this connection.
            secured = tls(self._pki, ssl.Purpose.CLIENT_AUTH).wrap_socket(
                connection, server_side=True, do_handshake_on_connect=False
            )
        except OSError as exc:
            log.warning("certificate_not_loaded error=%s", type(exc).__name__)
            connection.close()
            raise
        return secured, address

    def handle_error(self, request: object, client_address: object) -> None:
        """Log a connection that broke, such as one without a certificate, in one line."""
        log.warning("connection_failed error=%s", type(sys.exception()).__name__)


def _is_healthy() -> bool:
    folder = pki_folder()
    port = os.environ.get("SSRA_DOCUMENT_READER_PORT") or "8004"
    try:
        context = tls(folder, ssl.Purpose.SERVER_AUTH) if folder else None
        url = f"https://{_NAME}:{port}" if folder else f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{url}/healthz", timeout=4, context=context) as answer:  # noqa: S310
            return answer.status == 200
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(0 if sys.argv[1:] == ["health"] and _is_healthy() else 1)
