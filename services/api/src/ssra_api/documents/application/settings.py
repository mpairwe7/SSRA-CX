"""The settings of the document check. A bad value closes the check, it is never replaced."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from ssra_core.deployment import RuntimeMode
from ssra_documents import MAX_PAGES
from ssra_security import (
    is_allowed_sovereign_host,
    is_approval_reference,
    resolve_runtime_secret,
)

from ssra_api.documents.domain import ClosedBecause

DEFAULT_MAX_PAGES = 5
# The web server waits 150 seconds: for the scan (30), the reading, and the ways between (20).
MOST_SECONDS = 90


@dataclass(frozen=True)
class DocumentSettings:
    gateway_url: str
    gateway_token: str = field(repr=False)
    gateway_pki: Path | None
    scanner: tuple[str, int] | None
    scanner_max_age: timedelta
    max_pages: int
    timeout_seconds: int


def _whole_number(value: str | None, *, default: int, most: int) -> int:
    text = (value or "").strip()
    if not text:
        return default
    if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= most:
        raise ValueError("not a whole number in the allowed range")
    return int(text)


def _host_and_port(address: str) -> tuple[str, int]:
    parts = urlsplit(f"//{address}")
    if parts.netloc != address or "@" in address or not parts.port or not parts.hostname:
        raise ValueError("not host:port")
    if not is_allowed_sovereign_host(parts.hostname):
        raise ValueError("the scanner must be on the internal network")
    return parts.hostname, parts.port


def _gateway_url(value: str | None) -> str:
    url = (value or "").strip().rstrip("/") or "http://agentgateway:8090"
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or url != f"{parts.scheme}://{parts.netloc}":
        raise ValueError("not the address of a server")
    if "@" in parts.netloc or parts.port == 0 or not is_allowed_sovereign_host(parts.hostname):
        raise ValueError("the gateway must be on the internal network")
    return url


def _token(env: Mapping[str, str]) -> str:
    token = resolve_runtime_secret(
        env_var="SSRA_DOCUMENT_GATEWAY_TOKEN",
        file_env_var="SSRA_DOCUMENT_GATEWAY_TOKEN_FILE",
        env=env,
        force_required=True,
    )
    if not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("not a token that fits in a header")
    return token


def read_settings(env: Mapping[str, str]) -> DocumentSettings | ClosedBecause:
    """Return the settings, or why no document is checked."""
    switch = (env.get("SSRA_DOCUMENT_READING") or "").strip().lower() or "off"
    if switch == "off":
        return ClosedBecause.OFF
    mode = (env.get("SSRA_RUNTIME_MODE") or "").strip().lower()
    is_reference = mode == RuntimeMode.REFERENCE.value
    scanner = (env.get("SSRA_DOCUMENT_SCANNER_ADDRESS") or "").strip()
    if switch == "on" and not is_reference:
        if not is_approval_reference(env.get("SSRA_DOCUMENT_READING_APPROVAL") or ""):
            return ClosedBecause.NOT_APPROVED
        if not scanner:
            return ClosedBecause.SCANNER_MISSING
    try:
        if switch != "on":
            raise ValueError("neither on nor off")
        pki = (env.get("SSRA_GATEWAY_PKI_DIR") or "").strip()
        gateway_url = _gateway_url(env.get("SSRA_DOCUMENT_GATEWAY_URL"))
        if not is_reference and not (pki and gateway_url.startswith("https://")):
            raise ValueError("outside reference mode the gateway needs TLS and a certificate")
        return DocumentSettings(
            gateway_url=gateway_url,
            gateway_token=_token(env),
            gateway_pki=Path(pki) if pki else None,
            scanner=_host_and_port(scanner) if scanner else None,
            scanner_max_age=timedelta(
                days=_whole_number(
                    env.get("SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS"), default=3, most=30
                )
            ),
            max_pages=_whole_number(
                env.get("SSRA_DOCUMENT_MAX_PAGES"), default=DEFAULT_MAX_PAGES, most=MAX_PAGES
            ),
            timeout_seconds=_whole_number(
                env.get("SSRA_DOCUMENT_TIMEOUT_SECONDS"), default=MOST_SECONDS, most=MOST_SECONDS
            ),
        )
    except (ValueError, RuntimeError):
        return ClosedBecause.MISCONFIGURED
