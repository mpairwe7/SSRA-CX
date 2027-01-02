"""What may be done with a value that was read from a document."""

from __future__ import annotations

import io
import time
import zipfile
from typing import Any

import pytest
from pydantic import ValidationError
from ssra_documents import (
    DocumentReading,
    Doubt,
    ExtractedField,
    FieldName,
    FieldStatus,
    Legibility,
    approved_model_versions,
    document_legibility,
    extract_fields,
    lookalike_words,
    sniff_kind,
)


def zip_of(*names: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return out.getvalue()


def word_reading(*lines: str | dict[str, Any], kind: str = "docx", **page: Any) -> DocumentReading:
    """Build the reading of a file that only states its text. No model took part in it."""
    given = [{"text": line} if isinstance(line, str) else line for line in lines]
    stated = [{"source": "file_only", "second_text": None, "confidence": 1, **one} for one in given]
    return DocumentReading.model_validate(
        reading().model_dump()
        | {
            "kind": kind,
            "models": {},
            "pages": [page_of(*stated, **{"origin": "native", "sharpness": 0, **page})],
        }
    )


def reading(*lines: str | dict[str, Any], **page: Any) -> DocumentReading:
    """Build a reading of one page. By default the second reading agrees."""
    return DocumentReading.model_validate(
        {
            "reading_id": "rdg_" + "a" * 32,
            "document_sha256": "b" * 64,
            "kind": "pdf",
            "page_count": 1,
            "reader_version": "1",
            "models": {k: v.model_dump() for k, v in approved_model_versions().items()},
            "pages": [page_of(*lines, **page)],
        }
    )


def page_of(*lines: str | dict[str, Any], **page: Any) -> dict[str, Any]:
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
    return {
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


def fields_of(read: DocumentReading, *, language: str = "en") -> list[ExtractedField]:
    return extract_fields(read, language=language)[0]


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
    assert [(f.name, f.value) for f in fields_of(reading(line), language="en")] == [(name, value)]


def test_no_value_is_ever_used_without_a_warning() -> None:
    fields = fields_of(
        reading("TIN 100234567 SSP 20,000 at 18% on 05/12/2026", "Receipt No: 99812"),
        language="en",
    )
    assert len(fields) == 5
    assert FieldStatus.AUTO_USE not in {f.status for f in fields}


@pytest.mark.parametrize("line", ["TIN: 100234567", "Account number: 0011223344"])
def test_a_value_that_names_somebody_always_needs_a_person(line: str) -> None:
    field = fields_of(reading(line), language="en")[0]
    assert field.status is FieldStatus.REVIEW_REQUIRED
    assert Doubt.IDENTITY in field.doubts


def test_a_misread_amount_gets_a_suggestion_and_keeps_what_was_read() -> None:
    field = fields_of(reading("Total SSP 1,2O0,0o0"), language="en")[0]
    assert (field.value, field.suggestion) == ("SSP 1,2O0,0o0", "SSP 1,200,000")
    assert field.status is FieldStatus.REVIEW_REQUIRED


def test_readings_that_differ_need_a_person() -> None:
    line = {"text": "Total SSP 1,000", "second_text": "Total SSP 7,000"}
    field = fields_of(reading(line), language="en")[0]
    assert field.doubts == [Doubt.SECOND_READING_DIFFERS]
    assert field.status is FieldStatus.REVIEW_REQUIRED


@pytest.mark.parametrize(
    ("read", "second"),
    [("1,000", "11,000"), ("1,000", "1,000,000"), ("1,000", "10.00"), ("50", "500")],
)
def test_a_part_of_a_longer_number_is_no_agreement(read: str, second: str) -> None:
    line = {"text": f"SSP {read}", "second_text": f"SSP {second}"}
    assert Doubt.SECOND_READING_DIFFERS in fields_of(reading(line), language="en")[0].doubts


def test_another_number_on_the_line_does_not_cast_doubt_on_this_one() -> None:
    line = {"text": "1. Total SSP 1,000", "second_text": "Total SSP 1,000"}
    assert fields_of(reading(line), language="en")[0].doubts == []


@pytest.mark.parametrize(
    ("changed", "doubt"),
    [
        ({"confidence": 0.5}, Doubt.LOW_CONFIDENCE),
        ({"second_text": None}, Doubt.NO_SECOND_READING),
    ],
)
def test_doubts_of_the_line(changed: dict[str, Any], doubt: Doubt) -> None:
    field = fields_of(reading({"text": "SSP 1,000", **changed}), language="en")[0]
    assert field.doubts == [doubt]
    assert field.status is FieldStatus.REVIEW_REQUIRED


def test_hidden_text_casts_doubt_on_every_value_of_the_page() -> None:
    field = fields_of(reading("SSP 1,000", hidden_words=3), language="en")[0]
    assert field.doubts == [Doubt.HIDDEN_TEXT]


def test_agreement_proves_nothing_on_a_page_where_the_readings_often_differ() -> None:
    differing = [{"text": f"SSP {n}00", "second_text": f"SSP {n}60"} for n in range(1, 4)]
    read = reading("SSP 1,000", *differing)
    assert fields_of(read, language="en")[0].doubts == [Doubt.UNRELIABLE_PAGE]
    assert document_legibility(read, language="en") == (Legibility.PARTLY, ["small_print"])


@pytest.mark.parametrize("language", ["din", "nus", "bfa", "zne", "shk", "xx"])
def test_a_language_that_was_not_measured_needs_a_person(language: str) -> None:
    read = reading("SSP 1,000 for the long text on this page")
    assert Doubt.LANGUAGE in fields_of(read, language=language)[0].doubts
    assert document_legibility(read, language=language)[0] is Legibility.PARTLY
    assert document_legibility(read, language="en")[0] is Legibility.LEGIBLE


@pytest.mark.parametrize(
    "text",
    [
        "SSP " + "1," * 990,
        "SSP " + "1" * 1990,
        "1|" * 1000,
        "|." * 1000,
        "TIN " + "12 " * 660,
        "o" * 2000,
        "1o" * 1000,
        "Ref no " + "1" * 1990,
        "l,1" * 660 + "%",
    ],
)
def test_a_hostile_line_is_handled_fast(text: str) -> None:
    started = time.perf_counter()
    fields = fields_of(reading(*[text[:2000]] * 20), language="en")
    lookalike_words(text)
    assert time.perf_counter() - started < 1
    assert all(len(field.value) <= 200 for field in fields)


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


def test_what_only_the_file_states_needs_no_second_reading() -> None:
    [field] = fields_of(word_reading("Total SSP 1,250,000"))
    assert (field.status, field.doubts) == (FieldStatus.USE_WITH_WARNING, [])
    [turned] = fields_of(word_reading("Total SSP 1,250\u202e000,9"))
    assert turned.status is FieldStatus.REVIEW_REQUIRED
    [beside_hidden_text] = fields_of(word_reading("Total SSP 1,250,000", hidden_words=3))
    assert beside_hidden_text.doubts == [Doubt.HIDDEN_TEXT]


def test_pictures_in_a_word_file_are_named_because_nobody_read_them() -> None:
    read = word_reading("Rent of the stall", unread_pictures=1)
    assert document_legibility(read, language="en") == (
        Legibility.LEGIBLE,
        ["pictures_not_read"],
    )
    only = word_reading(unread_pictures=2)
    assert document_legibility(only, language="en") == (
        Legibility.NOT,
        ["no_text_found", "pictures_not_read"],
    )
    assert document_legibility(word_reading("Rent: 5", kind="text"), language="en") == (
        Legibility.LEGIBLE,
        [],
    )


@pytest.mark.parametrize(
    ("first", "kind"),
    [
        (b"%PDF-1.7", "pdf"),
        (b"\xff\xd8\xff\xe0", "jpeg"),
        (b"PK\x03\x04", None),
        (b"", None),
        (zip_of("[Content_Types].xml", "word/document.xml"), "docx"),
        (zip_of("[Content_Types].xml", "word/document2.xml"), "docx"),
        (zip_of("[Content_Types].xml", "xl/workbook.xml"), None),
        (zip_of("word/document.xml"), None),
        (b"Item,SSP\r\nRent,\t5,000\n", "text"),
        ("\ufeffنقدا".encode(), "text"),
        ("نقدا".encode("utf-16"), "text"),
        ("نقدا".encode("cp1256"), None),
        ("Rent".encode("utf-16-le"), None),
        (b"\xff\xfe\x00", None),
        (b"Rent\x1b[2J", None),
        ("Rent\x85".encode(), None),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", None),
        # What a browser could run is text here. It is shown as it was typed.
        (b"<script>alert(1)</script>", "text"),
        (b"{\\rtf1 Rent}", "text"),
    ],
)
def test_the_kind_comes_from_the_bytes(first: bytes, kind: str | None) -> None:
    assert sniff_kind(first) == kind


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("Total SSP 1 250 000", "SSP 1"),
        ("Total SSP 1’250’000", "SSP 1"),
        ("Total SSP 500 - 600", "SSP 500"),
        ("Total 1 250 000 SSP", "000 SSP"),
        ("Total 1, 250,000 SSP", "250,000 SSP"),
        ("Duty 12 1/2%", "2%"),
        ("Duty 12. 5%", "5%"),
        ("Duty 10-20%", "20%"),
        ("(5,000 SSP)", "5,000 SSP"),
        ("Loss (SSP 5,000)", "SSP 5,000"),
        ("Refund - 5,000 SSP", "5,000 SSP"),
        ("Refund -      5,000 SSP", "5,000 SSP"),
        ("Fee 5,000 SSP 3 copies", "SSP 3"),
        ("Refund FY 2024 - SSP 5,000", "SSP 5,000"),
        ("Rate - 5%", "5%"),
    ],
)
def test_a_piece_of_a_number_needs_a_person(line: str, value: str) -> None:
    field = fields_of(reading(line))[0]
    assert (field.value, field.doubts) == (value, [Doubt.PART_OF_NUMBER])


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("Total USD 2.5 million", "USD 2.5 million"),
        ("Total 3 billion SSP", "3 billion SSP"),
        ("Balance -5,000 SSP", "-5,000 SSP"),
        ("Balance SSP -5,000", "SSP -5,000"),
        ("Change −5%", "−5%"),
        ("1. SSP 500 in 2024", "SSP 500"),
        ("a fine (SSP 500)", "SSP 500"),
        ("Rates: 10% 5", "10%"),
    ],
)
def test_the_whole_number_is_the_value(line: str, value: str) -> None:
    field = fields_of(reading(line))[0]
    assert (field.value, field.doubts) == (value, [])


@pytest.mark.parametrize("amount", ["SSP 75,000,00", "SSP 1.2.3", "SSP 12,13,14", "12,13,14%"])
def test_a_list_of_numbers_is_no_value(amount: str) -> None:
    assert all(Doubt.GROUPING in f.doubts for f in fields_of(reading(f"Total {amount}")))


@pytest.mark.parametrize(
    ("date", "exists"),
    [
        ("31/02/2026", False),
        ("12/38/2024", False),
        ("80/06/2024", False),
        ("30 June 202", False),
        ("2026-02-30", False),
        ("29/02/2024", True),
        ("2026-12-31", True),
        ("December 31st, 2026", True),
        ("1 May 26", True),
    ],
)
def test_a_date_must_be_in_the_calendar(date: str, exists: bool) -> None:
    field = fields_of(reading(f"Due on {date}"))[0]
    assert (field.value, field.doubts) == (date, [] if exists else [Doubt.NO_SUCH_DATE])


@pytest.mark.parametrize(
    ("shown", "read"),
    [
        ("USD 5,000", "SSP 5,000"),
        ("30 January 2024", "30 June 2024"),
        ("Receipt No: A8C123", "Receipt No: ABC123"),
        ("USD 5 million", "USD 5 billion"),
    ],
)
def test_the_second_reading_must_have_the_letters_of_a_value_too(shown: str, read: str) -> None:
    for source in ("vector_glyph", "ocr_inset"):
        line = {"text": read, "second_text": shown, "source": source}
        assert fields_of(reading(line))[0].doubts == [Doubt.SECOND_READING_DIFFERS]


@pytest.mark.parametrize(
    ("first", "second", "doubted"),
    [
        ("SSP 100", "SSP 100 million", [True]),
        ("SSP 100", "SSP 100 000", [True]),
        ("SSP 100", "-SSP 100", [True]),
        ("Tax SSP 100, penalty SSP 200", "Tax SSP 200, penalty SSP 100", [True, True]),
        ("Tax SSP 100, penalty SSP 200", "Tax SSP 100 penalty SSP 200", [False, False]),
        ("Tax SSP 100, penalty SSP 200", "Tax SSP 100, penalty SSP 2O0", [False, True]),
    ],
)
def test_a_value_is_compared_with_the_one_at_its_place(
    first: str, second: str, doubted: list[bool]
) -> None:
    fields = fields_of(reading({"text": first, "second_text": second}))
    assert [Doubt.SECOND_READING_DIFFERS in f.doubts for f in fields] == doubted


def test_a_date_of_letters_only_is_shown_with_a_doubt() -> None:
    [field] = fields_of(reading("Date ll/ll/llll"))
    assert field.status is FieldStatus.REVIEW_REQUIRED


def test_a_number_in_an_arabic_document_has_no_second_reading() -> None:
    """Also on a page that has only numbers. The language of the menus says nothing about a paper."""
    arabic = reading({"text": "المبلغ المطلوب", "script": "arabic", "second_text": None}).pages[0]
    stated = {"text": "SSP 200", "source": "vector_glyph"}
    read = reading("SSP 100", stated)
    assert [f.doubts for f in fields_of(read, language="ar")] == [[], []]
    both = read.model_copy(update={"pages": [*read.pages, arabic.model_copy(update={"page": 2})]})
    assert [f.doubts for f in fields_of(both)] == [[Doubt.NO_SECOND_READING], []]


def test_more_values_than_fit_are_reported() -> None:
    lines = [f"SSP {n}00" for n in range(1, 62)]
    assert extract_fields(reading(*lines[:60]), language="en")[1] is False
    fields, has_more = extract_fields(reading(*lines), language="en")
    assert (len(fields), has_more) == (60, True)


@pytest.mark.parametrize(
    ("line", "values"),
    [
        ("from 5%-10%", [("5%", []), ("-10%", [Doubt.PART_OF_NUMBER])]),
        ("from 5% - 10%", [("5%", []), ("10%", [])]),
        ("SSP 100 - SSP 500", [("SSP 100", []), ("SSP 500", [])]),
    ],
)
def test_a_dash_between_two_values_is_no_minus(
    line: str, values: list[tuple[str, list[Doubt]]]
) -> None:
    assert [(f.value, f.doubts) for f in fields_of(reading(line))] == values


@pytest.mark.parametrize(
    ("line", "values"),
    [
        ("Tax FY 2024 SSP 5,000", ["SSP 5,000"]),
        ("Tax 100 SSP 18%", ["100 SSP", "18%"]),
        ("Fee 5,000 SSP 12/05/2024", ["5,000 SSP", "12/05/2024"]),
        ("500 SSP 2024", ["SSP 2024"]),
        ("50 SSP 100 SSP", ["50 SSP", "100 SSP"]),
        ("5,000 SSP 10,000 SSP", ["5,000 SSP", "10,000 SSP"]),
    ],
)
def test_a_currency_between_two_numbers(line: str, values: list[str]) -> None:
    fields = fields_of(reading(line))
    assert [field.value for field in fields] == values
    assert [bool(field.doubts) for field in fields] == [len(values) == 1] * len(values)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Loss (SSP 5,000)", "Loss SSP 5,000"),
        ("Loss (SSP 50)", "Loss SSP 50"),
        ("Refund 5,000 SSP", "Refund - 5,000 SSP"),
    ],
)
def test_a_sign_that_one_reading_lacks_is_doubted(first: str, second: str) -> None:
    field = fields_of(reading({"text": first, "second_text": second}))[0]
    assert Doubt.SECOND_READING_DIFFERS in field.doubts


def test_values_of_different_kinds_that_changed_places_are_doubted() -> None:
    line = {"text": "Tax 10%, penalty SSP 100", "second_text": "Tax SSP 100, penalty 10%"}
    fields, _ = extract_fields(reading(line), language="en")
    assert [field.value for field in fields] == ["10%", "SSP 100"]
    assert all(field.doubts == [Doubt.SECOND_READING_DIFFERS] for field in fields)


def test_a_line_full_of_values_takes_no_time() -> None:
    started = time.perf_counter()
    for text in ("1% " * 660, "SSP 1 " * 330, "1/1/2026 " * 220, "TIN 12 " * 280):
        extract_fields(reading(*[text] * 50), language="en")
    assert time.perf_counter() - started < 2
