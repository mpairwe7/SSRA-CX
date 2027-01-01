"""Reads a whole PDF of any length for the knowledge base, page range by page range (ADR-058).

    python read_file.py Act.pdf --models /models --out readings.json [--pages 1-165]

For an operator, on a file of SSRA's own. It uses the same reader as the service, without its limit on
pages. The result is a list of readings. `tools/draft_from_readings.py` makes a draft of them.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from reader.engine import Engine
from server import MAX_PAGES, Reader, RefusedError

_HERE = Path(__file__).resolve().parent
_LOCKS = (
    _HERE / "models.lock.json",
    _HERE.parents[1] / "libs/ssra_documents/src/ssra_documents/models.lock.json",
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Read a PDF for the knowledge base")
    parser.add_argument("file", type=Path)
    parser.add_argument("--models", type=Path, default=Path("/models"))
    parser.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--pages", default="1-100000", help="for example 40-45")
    parser.add_argument("--out", type=Path, required=True)
    given = parser.parse_args()
    first, last = (int(v) for v in given.pages.split("-"))
    lock = next(path for path in _LOCKS if path.exists())
    reader = Reader(Engine(given.models, lock, threads=given.threads))
    data = given.file.read_bytes()
    readings = []
    while first <= last:
        size = min(MAX_PAGES, last - first + 1)
        try:
            reading = reader.read(data, max_pages=size, seconds=size * 60, first_page=first)
        except RefusedError as exc:
            raise SystemExit(f"pages from {first}: {exc.word}") from exc
        readings.append(reading)
        last = min(last, reading["page_count"])
        first += size
        print(f"read up to page {min(first - 1, last)} of {reading['page_count']}", flush=True)
    given.out.write_text(json.dumps(readings, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
