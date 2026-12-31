"""Starts the gateway for production: TLS 1.3, and only for clients with a certificate (ADR-051).

    python -m ssra_runtime.gateway_tls          serve on port 8090
    python -m ssra_runtime.gateway_tls health   exit with 0 when the gateway of this host answers

Both read `SSRA_GATEWAY_PKI_DIR`. See `ssra_runtime.tools.gateway_link` for its files.
"""

from __future__ import annotations

import ssl
import sys
from typing import Any

import httpx
import uvicorn

from ssra_runtime.tools.gateway_link import MutualTls, client_tls, pki_folder

_PORT = 8090
_HEALTH_URL = f"https://agentgateway:{_PORT}/healthz"


def server_context() -> ssl.SSLContext:
    """Return the gateway's TLS context. Each new connection looks for a replaced certificate."""
    folder = pki_folder()
    if folder is None:
        raise RuntimeError("SSRA_GATEWAY_PKI_DIR must name the folder with the certificates")
    tls = MutualTls(folder, purpose=ssl.Purpose.CLIENT_AUTH)

    def renew(_connection: object, _name: str | None, _context: ssl.SSLContext) -> None:
        tls.renew()

    tls.context.sni_callback = renew
    return tls.context


def server_config(app: Any, *, host: str, port: int) -> uvicorn.Config:
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        access_log=False,
        ssl_context_factory=lambda _config, _default: server_context(),
    )


def _is_healthy() -> bool:
    tls = client_tls()
    try:
        answer = httpx.get(
            _HEALTH_URL, verify=tls.context if tls else True, timeout=4, trust_env=False
        )
    except httpx.HTTPError:
        return False
    return answer.status_code == 200


def main(arguments: list[str]) -> int:
    if arguments == ["health"]:
        return 0 if _is_healthy() else 1
    config = server_config("ssra_runtime.gateway_server:gateway_app", host="0.0.0.0", port=_PORT)  # noqa: S104
    uvicorn.Server(config).run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
