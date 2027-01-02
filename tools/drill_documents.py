"""Start the reading of documents with the production files and check it (ADR-058, ADR-063).

    uv run python tools/fetch_document_models.py DIR
    uv run python tools/drill_documents.py DIR

The core API, the gateway, the document reader and Valkey start from the four Compose files, with
synthetic certificates and secrets. A small program stands in for the malware scanner. PostgreSQL and
NATS are left out, because nothing on this path uses them. Afterwards nothing stays.

It shares its code with `tools/drill_production_data.py`, and works with Docker and with Podman.
"""

from __future__ import annotations

import hashlib
import io
import json
import secrets
import sys
import zipfile
from functools import partial
from pathlib import Path
from typing import Any

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from drill_production_data import (
    AGENT,
    COMPOSE,
    SECRETS_GROUP,
    Authority,
    DrillError,
    Engine,
    File,
    agent_files,
    check,
    compose_file,
    merged,
    prepared,
    production,
    remove,
    run,
    show_logs,
    wait_for,
    write_files,
)
from ssra_documents import MEDIA_TYPES, DocumentKind

PROJECT = "ssra-documents-drill"
SERVICES = ("valkey", "agentgateway", "document-reader", "api")
SCANNER = "clamd"
OVERLAYS = ("docker-compose.documents.yml", "docker-compose.documents.prod.yml")
CHECK = "/v1/documents/check?language=en"
WORDS_IN_THE_PAGE = ("TIN 100200300", "Amount paid: SSP 1,250,000.00")
EICAR = r"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"

SCANNER_PROGRAM = """
import datetime, socketserver
class Scan(socketserver.StreamRequestHandler):
    def handle(self):
        command = b""
        while not command.endswith(b"\\0"):
            letter = self.rfile.read(1)
            if not letter:
                return
            command += letter
        if command == b"zVERSION\\0":
            day = datetime.datetime.now(datetime.UTC).strftime("%a %b %e %H:%M:%S %Y")
            self.wfile.write(f"ClamAV 1.5.1/27800/{day}\\0".encode())
            return
        document = b""
        while size := int.from_bytes(self.rfile.read(4), "big"):
            document += self.rfile.read(size)
        found = b"EICAR-STANDARD" in document
        self.wfile.write(b"stream: Eicar-Signature FOUND\\0" if found else b"stream: OK\\0")
socketserver.ThreadingTCPServer(("0.0.0.0", 3310), Scan).serve_forever()
"""

# Runs in the container of the core API, which is where the web server calls it.
ASK = """
import json, sys, urllib.error, urllib.request
path, kind, document = sys.argv[1], sys.argv[2], bytes.fromhex(sys.argv[3])
request = urllib.request.Request(
    "http://127.0.0.1:8000" + path, data=document or None, headers={"Content-Type": kind}
)
try:
    answer = urllib.request.urlopen(request, timeout=100)
except urllib.error.HTTPError as error:
    answer = error
print(json.dumps([answer.status, json.loads(answer.read())]))
"""

# Asks the reader for its state, with the certificate in a folder or without one.
ASK_READER = """
import ssl, sys, urllib.request
context = ssl.create_default_context(cafile="/run/pki/ca.crt")
if sys.argv[1] == "with":
    context.load_cert_chain("/run/pki/client.crt", "/run/pki/client.key")
try:
    url = "https://document-reader:8004/healthz"
    print(urllib.request.urlopen(url, timeout=5, context=context).status)
except OSError as error:
    print("refused", type(error).__name__)
"""

REACH = """
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), 3).close()
    print("reached")
except OSError:
    print("no way")
"""


def page(*lines: str) -> bytes:
    """Return a PDF of one page with this text."""
    text = "\n".join(
        f"BT /F1 14 Tf 60 {760 - 40 * n} Td ({line}) Tj ET" for n, line in enumerate(lines)
    )
    objects = (
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
    )
    out, places = "%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        places.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    return (
        f"{out}xref\n0 5\n0000000000 65535 f \n{table}"
        f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n"
    ).encode("latin-1")


def word_file(*lines: str) -> bytes:
    """Return a Word file with one paragraph for each line."""
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006"
    main = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    text = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in lines)
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{package}/content-types"><Override '
        f'PartName="/word/document.xml" ContentType="{MEDIA_TYPES[DocumentKind.DOCX]}.main+xml"/>'
        "</Types>",
        "_rels/.rels": f'<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" '
        f'Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{main}"><w:body>{text}</w:body></w:document>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, part in parts.items():
            archive.writestr(name, part)
    return out.getvalue()


def settings(folder: Path) -> dict[str, str]:
    return {
        "POSTGRES_PASSWORD": "not-used-here",
        "KEYCLOAK_ADMIN_PASSWORD": "not-used-here",
        "SSRA_PKI_DIR": str(folder / "ssra-pki"),
    }


def drill_stack(folder: Path, models: Path) -> dict[str, Any]:
    """Return the services of this path as the four Compose files have them."""
    env = {
        **settings(folder),
        "SSRA_DOCUMENT_READING": "on",
        "SSRA_DOCUMENT_READING_APPROVAL": "DRILL/SYNTHETIC/1",
        "SSRA_DOCUMENT_SCANNER_ADDRESS": f"{SCANNER}:3310",
        "SSRA_DOCUMENT_GATEWAY_URL": "https://agentgateway:8090",
        "SSRA_DOCUMENT_MODELS_HOST_DIR": str(models.resolve()),
    }
    stack = production()
    for overlay in OVERLAYS:
        stack = merged(stack, yaml.safe_load((COMPOSE / overlay).read_text(encoding="utf-8")))
    wanted = list(SERVICES)
    left_out = {"postgres", "nats"}
    for name in wanted:
        needs = stack["services"][name].get("depends_on", {})
        for other in left_out & set(needs):
            del needs[other]
        wanted += [other for other in needs if other not in wanted]
    services = {name: prepared(stack, name, env, PROJECT) for name in wanted}
    # `/healthz` of the core API says 503 in production until OQ-015 is settled. This route is open.
    services["api"]["healthcheck"]["test"] = [
        "CMD-SHELL",
        "python3 -c 'import urllib.request as u; "
        'u.urlopen("http://127.0.0.1:8000/v1/documents/capability")\'',
    ]
    services[SCANNER] = {
        "image": services["api"]["image"],
        "container_name": f"{PROJECT}-{SCANNER}",
        "command": ["python3", "-c", SCANNER_PROGRAM.replace("$", "$$")],
        # Docker Compose waits for a health check of every service that it starts here.
        "healthcheck": {
            "test": [
                "CMD-SHELL",
                "python3 -c 'import socket; socket.create_connection((\"127.0.0.1\", 3310), 2)'",
            ],
            "interval": "2s",
            "timeout": "3s",
            "retries": 15,
        },
        "networks": ["documents_net"],
        "depends_on": {"api": {"condition": "service_healthy"}},
    }
    drilled = compose_file(stack, services, env, PROJECT)
    for secret in drilled["secrets"].values():
        secret["file"] = secret["file"].replace("/run/", f"{folder}/")
    return drilled


def confirm_that_nothing_is_stopped(engine: Engine, folder: Path, env: dict[str, str]) -> None:
    """Run the operator's command of the production stack once, as the runbook says."""
    service = prepared(production(), "switches", env, PROJECT)
    options = [f"--env={name}={value}" for name, value in service["environment"].items()]
    options += [f"--volume={volume}" for volume in service["volumes"]]
    key = "valkey_operator_password"
    engine.must(
        "run", "--rm", f"--name={PROJECT}-first", f"--network={PROJECT}_data_net", "--read-only",
        f"--user={service['user']}", f"--volume={folder}/ssra-secrets/{key}:/run/secrets/{key}:ro",
        *options, f"--entrypoint={service['entrypoint'][0]}", f"localhost/{PROJECT}-agentgateway",
        *service["entrypoint"][1:], "confirm", "--by", "drill",
    )  # fmt: skip


def secret_files() -> list[File]:
    """Return what the OpenBao agent writes, and the two tokens of the runbook."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    operator = secrets.token_urlsafe(24)
    names = (
        "gateway_internal_token", "confirm_hmac_secret", "flag_hmac_secret",
        "token_exchange_secret", "channel_webhook_secret", "metrics_token",
    )  # fmt: skip
    values = {f"runtime.{name}": secrets.token_urlsafe(48) for name in names}
    values |= {
        "runtime.oidc_signing_private_key_pem": key.decode(),
        "valkey": secrets.token_urlsafe(24),
        "transit": secrets.token_urlsafe(48),
        "valkey.operator_password_sha256": hashlib.sha256(operator.encode()).hexdigest(),
    }
    tokens = [
        File(
            f"/run/ssra-secrets/document_{who}_token",
            secrets.token_hex(32),
            0,
            SECRETS_GROUP,
            "0440",
        )
        for who in ("gateway", "reader")
    ]
    others = [
        File(f"/run/ssra-secrets/{name}", text, 0, SECRETS_GROUP, "0440")
        for name, text in (("openbao_token", "not-used"), ("valkey_operator_password", operator))
    ]
    return [*agent_files(AGENT.read_text(encoding="utf-8"), Authority(), values), *tokens, *others]


def ask(
    engine: Engine, path: str, document: bytes = b"", kind: str = "application/pdf"
) -> tuple[int, Any]:
    shown = engine.must("exec", f"{PROJECT}-api", "python3", "-c", ASK, path, kind, document.hex())
    status, body = json.loads(shown.splitlines()[-1])
    return status, body


def check_reading(engine: Engine) -> None:
    status, body = ask(engine, "/v1/documents/capability")
    is_open = status == 200 and body["available"] and body["malware_scan"] == "clamd"
    check("The reading is open in production mode, with a scanner", is_open, str(body))
    status, _ = ask(engine, "/v1/conversations", b"{}", "application/json")
    check("Another route of the core API stays closed", status == 503, str(status))
    status, body = ask(engine, CHECK, page(*WORDS_IN_THE_PAGE))
    found = {field["name"]: (field["value"], field["status"]) for field in body.get("fields", [])}
    check(
        "A page goes through scanner, gateway and reader",
        status == 200
        and found.get("tin") == ("100200300", "review_required")
        and "1,250,000.00" in found.get("amount", ("",))[0],
        str(body),
    )
    for kind, document in (
        (DocumentKind.DOCX, word_file(*WORDS_IN_THE_PAGE)),
        (DocumentKind.TEXT, "\n".join(WORDS_IN_THE_PAGE).encode()),
    ):
        status, body = ask(engine, CHECK, document, MEDIA_TYPES[kind])
        values = [field["value"] for field in body.get("fields", [])]
        is_read = (status, body.get("kind"), body.get("models")) == (200, kind, {})
        check(
            f"A file of the kind {kind} is read too", is_read and "100200300" in values, str(body)
        )
    status, body = ask(engine, CHECK, page(EICAR.replace("(", r"\(").replace(")", r"\)")))
    check("Malware is refused", (status, body["reason"]) == (422, "malware_found"), str(body))
    engine.must("stop", "--time", "2", f"{PROJECT}-{SCANNER}")
    status, body = ask(engine, CHECK, page(*WORDS_IN_THE_PAGE))
    check("Without the scanner nothing is read", body["reason"] == "scan_unavailable", str(body))
    shown = "".join(
        engine("logs", f"{PROJECT}-{name}").stdout
        for name in ("api", "agentgateway", "document-reader")
    )
    check("The logs know the reading", shown.count("document_read ") >= 2, shown)
    hidden = not any(word in shown for word in ("100200300", "1,250,000", "TIN"))
    check("The logs hold no word of the page", hidden)


def check_ways(engine: Engine) -> None:
    def way(who: str, host: str, port: int) -> bool:
        python = "/opt/venv/bin/python" if who == "document-reader" else "python3"
        shown = engine.must("exec", f"{PROJECT}-{who}", python, "-c", REACH, host, str(port))
        if shown not in {"reached", "no way"}:
            raise DrillError(f"the probe in {who} gave no answer: {shown}")
        return shown == "reached"

    check("The gateway reaches the reader", way("agentgateway", "document-reader", 8004))
    for certificate, answer in (("with", "200"), ("without", "refused")):
        shown = engine.must(
            "exec", f"{PROJECT}-agentgateway", "python3", "-c", ASK_READER, certificate
        )
        check(
            f"A connection {certificate} a certificate: {answer}", shown.startswith(answer), shown
        )
    check("The core API cannot reach the reader", not way("api", "document-reader", 8004))
    check("The reader cannot reach Valkey", not way("document-reader", "valkey", 6379))
    check("The reader has no way out", not way("document-reader", "1.1.1.1", 443))


def drill(folder: Path, models: Path) -> None:
    stack = drill_stack(folder, models)
    file = folder / "compose.yml"
    file.write_text(yaml.safe_dump(stack, sort_keys=False, width=1000), encoding="utf-8")
    engine = Engine(file, PROJECT)
    print(f"drill with {engine.name}", flush=True)
    remove(engine, stack)
    try:
        write_files(engine, folder, secret_files(), stack["services"]["valkey"]["image"])
        engine.compose("build", "api", "agentgateway", "document-reader", seconds=900)
        engine.start(stack["services"])
        check_ways(engine)
        status, body = ask(engine, CHECK, page(*WORDS_IN_THE_PAGE))
        is_closed = (status, body.get("reason")) == (503, "reading_unavailable")
        check(
            "Nothing is read before the operator says that nothing is stopped", is_closed, str(body)
        )
        confirm_that_nothing_is_stopped(engine, folder, settings(folder))
        answers = partial(ask, engine, CHECK, page("Synthetic"))
        wait_for("the gateway hears of it", lambda: answers()[0] == 200, 20)
        check_reading(engine)
    except BaseException:
        show_logs(engine, list(stack["services"]))
        raise
    finally:
        remove(engine, stack)


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print(__doc__)
        return 2
    return run(PROJECT, lambda folder: drill(folder, Path(sys.argv[1])))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DrillError as error:
        sys.exit(f"FAILED {error}")
