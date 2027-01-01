"""Download the model files of the document reader and check each one (ADR-058).

    uv run python tools/fetch_document_models.py /srv/ssra/document-models

Only the files in `models.lock.json` are fetched, each from its pinned revision, and a file whose SHA-256
differs is not kept. For a computer without internet, run this elsewhere and carry the folder over: the
reader checks the same digests when it starts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

LOCK = (
    Path(__file__).resolve().parents[1] / "libs/ssra_documents/src/ssra_documents/models.lock.json"
)
SOURCE = "https://huggingface.co/{repository}/resolve/{revision}/{file}"
LARGEST_FILE = 200 * 1024 * 1024


def has_digest(path: Path, sha256: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() == sha256


def fetch(client: httpx.Client, url: str, target: Path, sha256: str) -> None:
    """Write the file only after its digest was checked."""
    partial = target.with_suffix(target.suffix + ".part")
    digest, size = hashlib.sha256(), 0
    try:
        with client.stream("GET", url) as response, partial.open("wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > LARGEST_FILE:
                    raise ValueError(f"{target.name} is larger than any model of the list")
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != sha256:
            raise ValueError(f"{target} has another SHA-256 than models.lock.json states")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the models of the document reader")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check-only", action="store_true", help="download nothing")
    given = parser.parse_args(arguments)
    models: dict[str, dict[str, Any]] = json.loads(LOCK.read_text(encoding="utf-8"))["models"]
    missing = 0
    with httpx.Client(follow_redirects=True, timeout=60) as client:
        for model in models.values():
            folder: Path = given.folder / model["name"]
            for file, sha256 in model["files"].items():
                target = folder / file
                if has_digest(target, sha256):
                    print(f"ok       {model['name']}/{file}")
                    continue
                if given.check_only:
                    print(f"missing  {model['name']}/{file}")
                    missing += 1
                    continue
                folder.mkdir(parents=True, exist_ok=True)
                url = SOURCE.format(
                    repository=model["repository"], revision=model["revision"], file=file
                )
                fetch(client, url, target, sha256)
                print(f"fetched  {model['name']}/{file}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
