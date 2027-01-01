"""The contract refuses what a reader cannot have measured (ADR-058)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from ssra_documents.reading import PageReading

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
