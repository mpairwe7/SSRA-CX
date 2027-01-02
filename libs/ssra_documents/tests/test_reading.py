"""The contract refuses what a reader cannot have measured (ADR-058)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from ssra_documents import DocumentKind, DocumentReading, approved_model_versions, models_for
from ssra_documents.reading import PageReading
from test_fields import reading, word_reading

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
        ):
            longer = {**whole, "pages": [{**page, **more}]}
            if made.kind is DocumentKind.DOCX:
                assert DocumentReading.model_validate(longer)
            else:
                with pytest.raises(ValidationError, match="more than a page shows"):
                    DocumentReading.model_validate(longer)


def test_only_a_file_without_a_picture_states_its_text_alone() -> None:
    assert word_reading("x").pages[0].lines[0].source == "file_only"
    for made in (
        word_reading("x").model_dump() | {"kind": "pdf"},
        reading("x").model_dump() | {"kind": "text"},
        word_reading("x").model_dump() | {"page_count": 2},
    ):
        with pytest.raises(ValidationError):
            DocumentReading.model_validate(made)
