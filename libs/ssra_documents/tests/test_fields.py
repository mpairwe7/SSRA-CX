"""What may be done with a value that was read from a document."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError
from ssra_documents import (
    DocumentReading,
    Doubt,
    FieldName,
    FieldStatus,
    Legibility,
    approved_model_versions,
    document_legibility,
    extract_fields,
    sniff_kind,
)


def reading(*lines: str | dict[str, Any], **page: Any) -> DocumentReading:
    """Build a reading of one page. By default the second reading agrees."""
    built = []
    for row, line in enumerate(lines):
        given = {"text": line} if isinstance(line, str) else line
        built.append(
            {
                "box": {"x1": 10, "y1": 20 * row, "x2": 400, "y2": 20 * row + 15},
                "confidence": 0.99,
                "source": "ocr_inset",
                "script": "latin",
                "row": row,
                "second_text": given["text"],
                **given,
            }
        )
    return DocumentReading.model_validate(
        {
            "reading_id": "rdg_" + "a" * 32,
            "document_sha256": "b" * 64,
            "kind": "pdf",
            "page_count": 1,
            "reader_version": "1",
            "models": {k: v.model_dump() for k, v in approved_model_versions().items()},
            "pages": [
                {
                    "page": 1,
                    "width": 1654,
                    "height": 2339,
                    "origin": "scan",
                    "quarter_turns": 0,
                    "slant_degrees": 0,
                    "sharpness": 500,
                    "hidden_words": 0,
                    "lines": built,
                    "tables": [],
                    **page,
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("line", "name", "value"),
    [
        ("TIN: 100 234 567", FieldName.TIN, "100 234 567"),
        ("Taxpayer Identification Number: 100234567", FieldName.TIN, "100234567"),
        ("Account No. 0011223344", FieldName.ACCOUNT_NUMBER, "0011223344"),
        ("Receipt No: RSS/2024-00881", FieldName.DOCUMENT_REFERENCE, "RSS/2024-00881"),
        ("Total payable SSP 1,250,000", FieldName.AMOUNT, "SSP 1,250,000"),
        ("the rate is 18%", FieldName.RATE, "18%"),
        ("Issue Date: November 27th, 2024", FieldName.DATE, "November 27th, 2024"),
        ("3-Dec-24", FieldName.DATE, "3-Dec-24"),
        ("paid on 05/12/2026", FieldName.DATE, "05/12/2026"),
    ],
)
def test_values_are_found(line: str, name: FieldName, value: str) -> None:
    assert [(f.name, f.value) for f in extract_fields(reading(line), language="en")] == [
        (name, value)
    ]


def test_no_value_is_ever_used_without_a_warning() -> None:
    fields = extract_fields(
        reading("TIN 100234567 SSP 20,000 at 18% on 05/12/2026", "Receipt No: 99812"),
        language="en",
    )
    assert len(fields) == 5
    assert FieldStatus.AUTO_USE not in {f.status for f in fields}


@pytest.mark.parametrize("line", ["TIN: 100234567", "Account number: 0011223344"])
def test_a_value_that_names_somebody_always_needs_a_person(line: str) -> None:
    field = extract_fields(reading(line), language="en")[0]
    assert field.status is FieldStatus.REVIEW_REQUIRED
    assert Doubt.IDENTITY in field.doubts


def test_a_misread_amount_gets_a_suggestion_and_keeps_what_was_read() -> None:
    field = extract_fields(reading("Total SSP 1,2O0,0o0"), language="en")[0]
    assert (field.value, field.suggestion) == ("SSP 1,2O0,0o0", "SSP 1,200,000")
    assert field.status is FieldStatus.REVIEW_REQUIRED


def test_readings_that_differ_need_a_person() -> None:
    line = {"text": "Total SSP 1,000", "second_text": "Total SSP 7,000"}
    field = extract_fields(reading(line), language="en")[0]
    assert field.doubts == [Doubt.SECOND_READING_DIFFERS]
    assert field.status is FieldStatus.REVIEW_REQUIRED


def test_another_number_on_the_line_does_not_cast_doubt_on_this_one() -> None:
    line = {"text": "1. Total SSP 1,000", "second_text": "Total SSP 1,000"}
    assert extract_fields(reading(line), language="en")[0].doubts == []


@pytest.mark.parametrize(
    ("changed", "doubt"),
    [
        ({"confidence": 0.5}, Doubt.LOW_CONFIDENCE),
        ({"second_text": None}, Doubt.NO_SECOND_READING),
    ],
)
def test_doubts_of_the_line(changed: dict[str, Any], doubt: Doubt) -> None:
    field = extract_fields(reading({"text": "SSP 1,000", **changed}), language="en")[0]
    assert field.doubts == [doubt]
    assert field.status is FieldStatus.REVIEW_REQUIRED


def test_hidden_text_casts_doubt_on_every_value_of_the_page() -> None:
    field = extract_fields(reading("SSP 1,000", hidden_words=3), language="en")[0]
    assert field.doubts == [Doubt.HIDDEN_TEXT]


@pytest.mark.parametrize("language", ["din", "nus", "bfa", "zne", "shk", "xx"])
def test_a_language_that_was_not_measured_needs_a_person(language: str) -> None:
    read = reading("SSP 1,000 for the long text on this page")
    assert Doubt.LANGUAGE in extract_fields(read, language=language)[0].doubts
    assert document_legibility(read, language=language)[0] is Legibility.PARTLY
    assert document_legibility(read, language="en")[0] is Legibility.LEGIBLE


def test_an_empty_or_unclear_page_says_what_to_do() -> None:
    assert document_legibility(reading(), language="en") == (Legibility.NOT, ["no_text_found"])
    unclear = {"text": "a text that nobody can read well", "confidence": 0.4}
    assert document_legibility(reading(unclear, sharpness=5), language="en") == (
        Legibility.NOT,
        ["blurred"],
    )


def test_a_line_cannot_name_a_table_that_is_not_there() -> None:
    with pytest.raises(ValidationError):
        reading({"text": "x", "table": 0, "cell": 0})


@pytest.mark.parametrize(
    ("first", "kind"),
    [(b"%PDF-1.7", "pdf"), (b"\xff\xd8\xff\xe0", "jpeg"), (b"PK\x03\x04", None), (b"", None)],
)
def test_the_kind_comes_from_the_bytes(first: bytes, kind: str | None) -> None:
    assert sniff_kind(first) == kind
