"""Make a draft for the knowledge base from the readings of one document (ADR-058).

    uv run python tools/draft_from_readings.py readings.json --title "Financial Act 2024/2025" --out drafts/act

Writes `<out>.draft.md` for the person who compares it with the pages, and `<out>.draft.json` with the
place, the doubts and the model versions of every passage. It publishes nothing: no part of the system
reads these files, and only checked text goes into an approved snapshot.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import TypeAdapter
from ssra_documents import DocumentReading, approved_model_versions, draft_as_markdown, make_draft


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make a draft from readings")
    parser.add_argument("readings", type=Path)
    parser.add_argument("--title", required=True)
    parser.add_argument("--out", type=Path, required=True)
    given = parser.parse_args(arguments)
    readings = TypeAdapter(list[DocumentReading]).validate_json(given.readings.read_bytes())
    if any(reading.models != approved_model_versions() for reading in readings):
        print("These readings come from models that models.lock.json does not list.")
        return 1
    draft = make_draft(readings, title=given.title)
    given.out.parent.mkdir(parents=True, exist_ok=True)
    for suffix, text in (
        (".draft.md", draft_as_markdown(draft)),
        (".draft.json", draft.model_dump_json(indent=1) + "\n"),
    ):
        given.out.with_name(given.out.name + suffix).write_text(text, encoding="utf-8")
    doubtful = sum(bool(passage.doubts) for passage in draft.passages)
    print(f"{len(draft.pages_read)} pages, {len(draft.passages)} passages, {doubtful} with doubts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
