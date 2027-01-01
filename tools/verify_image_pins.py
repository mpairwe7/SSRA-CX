"""Ask the registries whether every container image that this repository pins exists.

A digest is only a number: a wrong one looks as good as a right one until somebody starts the stack.
The check reads no image data. Run it with `task images:check`; CI runs it too.
"""

import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
FILES = ("Dockerfile", "*/Dockerfile", "*/*/Dockerfile", "infra/compose/*.yml")
PINNED = re.compile(r"([a-z0-9][\w./-]*(?::[\w.-]+)?)@(sha256:[0-9a-f]{64})")
DOCKER_HUB = "registry-1.docker.io"
# These registries want an anonymous token, also for public images.
TOKEN_ADDRESSES = {
    DOCKER_HUB: "https://auth.docker.io/token?service=registry.docker.io&scope=repository:{}:pull",
    "ghcr.io": "https://ghcr.io/token?service=ghcr.io&scope=repository:{}:pull",
}
MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
TRIES = 3


class Pin(NamedTuple):
    """An image as a Dockerfile or a Compose file names it."""

    name: str
    digest: str

    @property
    def location(self) -> tuple[str, str]:
        """Return the registry and the repository."""
        first, _, rest = self.name.partition("/")
        if rest and ("." in first or ":" in first or first == "localhost"):
            return first, rest.rpartition(":")[0] or rest
        path = self.name.rpartition(":")[0] or self.name
        return DOCKER_HUB, path if "/" in path else f"library/{path}"


def pins_in(texts: Iterable[str]) -> list[Pin]:
    """Return every pinned image once."""
    return sorted({Pin(*found) for text in texts for found in PINNED.findall(text)})


def missing(answers: Mapping[Pin, int]) -> list[str]:
    """Return one line for each image that its registry does not have."""
    return [
        f"{pin.name}@{pin.digest}: the registry answers {status}"
        for pin, status in answers.items()
        if status != 200
    ]


def _open(request: urllib.request.Request) -> tuple[int, bytes]:
    status = 0
    for attempt in range(1, TRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:  # noqa: S310
                return answer.status, answer.read()
        except urllib.error.HTTPError as error:
            if error.code < 500 and error.code != 429:
                return error.code, b""
            status = error.code
        except (urllib.error.URLError, TimeoutError):
            status = 0
        if attempt < TRIES:
            time.sleep(2 * attempt)
    return status, b""


def ask_registry(pin: Pin) -> int:
    """Return the HTTP status for the manifest of the image, or 0 if the registry cannot be reached."""
    registry, repository = pin.location
    headers = {"Accept": MANIFEST_TYPES}
    if registry in TOKEN_ADDRESSES:
        address = TOKEN_ADDRESSES[registry].format(repository)
        status, body = _open(urllib.request.Request(address))  # noqa: S310
        if status != 200:
            return status
        headers["Authorization"] = f"Bearer {json.loads(body)['token']}"
    url = f"https://{registry}/v2/{repository}/manifests/{pin.digest}"
    return _open(urllib.request.Request(url, method="HEAD", headers=headers))[0]


def main() -> int:
    files = sorted({path for pattern in FILES for path in ROOT.glob(pattern)})
    pins = pins_in(path.read_text(encoding="utf-8") for path in files)
    if not pins:
        print("No pinned image found, so the search pattern is wrong.")
        return 1
    problems = missing({pin: ask_registry(pin) for pin in pins})
    print("\n".join(problems) or f"All {len(pins)} pinned images exist.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
