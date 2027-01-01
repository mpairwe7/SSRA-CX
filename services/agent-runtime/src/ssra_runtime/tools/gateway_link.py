"""How the runtime reaches the gateway: TLS 1.3 with a certificate on both sides, and its own token.

`SSRA_GATEWAY_PKI_DIR` names a folder with `ca.crt`, `client.crt` and `client.key`. The gateway and the
runtime each have their own. A certificate lives 24 hours, so a replaced file is loaded again.
"""

from __future__ import annotations

import logging
import os
import ssl
from pathlib import Path

from ssra_security import StepGrants, read_secret_file

IDENTITY_TOKEN_HEADER = "X-SSRA-Identity-Token"  # noqa: S105
# The milliseconds that are left of the turn. A time of day would need clocks that agree.
TIME_LEFT_HEADER = "X-SSRA-Time-Left-Ms"

_logger = logging.getLogger("ssra_runtime.gateway_link")


class MutualTls:
    """A TLS context that asks the other side for a certificate, and shows its own."""

    def __init__(self, folder: Path, *, purpose: ssl.Purpose) -> None:
        """Load the files, or raise `OSError` or `ssl.SSLError` when one is missing or damaged."""
        self._ca = folder / "ca.crt"
        self._cert = folder / "client.crt"
        self._key = folder / "client.key"
        self._loaded: tuple[int, ...] | None = None
        self.context = ssl.create_default_context(purpose, cafile=str(self._ca))
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        self.context.verify_mode = ssl.CERT_REQUIRED
        self._load()

    def _load(self) -> None:
        stamp = tuple(file.stat().st_mtime_ns for file in (self._ca, self._cert, self._key))
        if stamp != self._loaded:
            # Files that do not fit would leave the context with the new certificate and the old key.
            for context in (ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), self.context):
                context.load_verify_locations(self._ca)
                context.load_cert_chain(self._cert, self._key)
            self._loaded = stamp

    def renew(self) -> None:
        """Load replaced files for the next connections.

        While the certificate and the key do not fit each other yet, the old files stay in use.
        An authority that was replaced is trusted next to the new one until the process restarts.
        """
        try:
            self._load()
        except (OSError, ssl.SSLError) as exc:
            _logger.warning("gateway_certificate_not_loaded error=%s", type(exc).__name__)


def pki_folder() -> Path | None:
    folder = (os.environ.get("SSRA_GATEWAY_PKI_DIR") or "").strip()
    return Path(folder) if folder else None


def client_tls() -> MutualTls | None:
    """Return the TLS of a client of the gateway, or None when no folder is set."""
    folder = pki_folder()
    return MutualTls(folder, purpose=ssl.Purpose.SERVER_AUTH) if folder else None


def _service_token() -> str:
    token = (os.environ.get("SSRA_GATEWAY_INTERNAL_TOKEN") or "").strip()
    token_file = (os.environ.get("SSRA_GATEWAY_INTERNAL_TOKEN_FILE") or "").strip()
    return read_secret_file(token_file) if not token and token_file else token


def service_authorization() -> dict[str, str]:
    """Return the header that proves to the gateway which service calls. Empty without a token."""
    token = _service_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def step_grants() -> StepGrants | None:
    """Return what signs and checks the grants (ADR-062). Both sides have the same token, or none."""
    token = _service_token()
    return StepGrants(token) if token else None
