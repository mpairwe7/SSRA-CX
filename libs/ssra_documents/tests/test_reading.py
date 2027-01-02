"""The contract refuses what a reader cannot have measured (ADR-058)."""

from __future__ import annotations

import time

import pytest
from pydantic import ValidationError
from ssra_documents import DocumentKind, DocumentReading, approved_model_versions, models_for
from ssra_documents.reading import PageReading, sniff_kind
from test_fields import page_of, reading, word_reading

PAGE_BOX = {"x1": 0, "y1": 0, "x2": 10, "y2": 10}
PAGE = {
    "page": 1,
    "width": 1000,
    "height": 1400,
    "origin": "scan",
    "quarter_turns": 0,
    "slant_degrees": 0.0,
    "sharpness": 200.0,
    "hidden_words": 0,
    "lines": [],
    "tables": [],
}


def test_a_page_has_finite_numbers() -> None:
    assert PageReading.model_validate(PAGE).sharpness == 200.0
    for value in (float("inf"), float("nan")):
        with pytest.raises(ValidationError):
            PageReading.model_validate({**PAGE, "sharpness": value})


def test_a_page_has_no_fields_that_nobody_knows() -> None:
    with pytest.raises(ValidationError):
        PageReading.model_validate({**PAGE, "instructions": "x"})


def test_a_file_without_a_picture_names_no_model_and_any_other_file_all() -> None:
    assert models_for(DocumentKind.DOCX) == models_for(DocumentKind.TEXT) == {}
    assert models_for(DocumentKind.PDF) == approved_model_versions() != {}


def test_a_page_with_a_picture_has_fewer_lines_and_smaller_tables() -> None:
    table = {"box": PAGE_BOX, "columns": 2, "is_regular": True, "cells": []}
    for made in (word_reading("x"), reading("x")):
        whole = made.model_dump()
        [page] = whole["pages"]
        for more in (
            {"lines": page["lines"] * 3_001},
            {"tables": [{**table, "rows": 501}]},
            {"tables": [{**table, "rows": 1}] * 51},
            {"tables": [{**table, "rows": 1, "cells": [{"row": 501, "column": 0}]}]},
            {"tables": [{**table, "rows": 1, "cells": [{"row": 0, "column": 0, "row_span": 501}]}]},
        ):
            longer = {**whole, "pages": [{**page, **more}]}
            if made.kind is DocumentKind.DOCX:
                assert DocumentReading.model_validate(longer)
            else:
                with pytest.raises(ValidationError, match="more than a page shows"):
                    DocumentReading.model_validate(longer)


def test_the_kind_of_a_long_text_is_known_from_its_beginning() -> None:
    long = ("نقد " * 400_000).encode()
    assert sniff_kind(long) is DocumentKind.TEXT
    assert sniff_kind(b"\xff\xfe" + ("نقد " * 400_000).encode("utf-16-le")) is DocumentKind.TEXT
    assert sniff_kind(b"\x00" + long) is None
    # A short one is looked at to its end, and a letter cut in half is no text.
    assert sniff_kind("نقد".encode()[:-1]) is None
    started = time.perf_counter()
    assert sniff_kind(b"a" * 10_000_000) is DocumentKind.TEXT
    assert time.perf_counter() - started < 0.05


def test_only_a_file_without_a_picture_states_its_text_alone() -> None:
    assert word_reading("x").pages[0].lines[0].source == "file_only"
    for made in (
        word_reading("x").model_dump() | {"kind": "pdf"},
        reading("x").model_dump() | {"kind": "text"},
        word_reading("x").model_dump() | {"page_count": 2},
        reading("x").model_dump() | {"pages": [page_of({"text": "x", "heading": 1})]},
    ):
        with pytest.raises(ValidationError):
            DocumentReading.model_validate(made)
