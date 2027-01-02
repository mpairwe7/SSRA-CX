"""What a visitor gets of a Word file: every word that the page shows, once and in order (ADR-063)."""

from __future__ import annotations

import io
import random
import re
import zipfile
from typing import Any

import pytest
import server
from reader import stated, word
from reader.pages import DocumentRefusedError
from ssra_documents import DocumentReading, DocumentText, extract_fields, text_of
from ssra_documents.text import MAX_LETTERS, MAX_QUOTE, MAX_ROWS

from conftest import paragraph, run, word_file, word_table, zipped

P = paragraph


def page_of(data: bytes) -> dict[str, Any]:
    return word.word_page(data)


def reading_of(page: dict[str, Any], kind: str = "docx") -> DocumentReading:
    """Return the reading as it crosses the gateway."""
    return DocumentReading.model_validate(
        {
            "reading_id": "rdg_" + "a" * 32,
            "document_sha256": "b" * 64,
            "kind": kind,
            "page_count": 1,
            "reader_version": server.READER_VERSION,
            "models": {},
            "pages": [page],
        }
    )


def text_in(page: dict[str, Any], kind: str = "docx") -> DocumentText:
    text = text_of(reading_of(page, kind), language="en")
    assert text is not None
    return text


def rows(body: str, **more: Any) -> list[str]:
    """Return the rows that an answer can quote."""
    return [row.text for row in text_in(page_of(word_file(body, **more))).rows]


def refused(data: bytes) -> str:
    with pytest.raises(DocumentRefusedError) as error:
        page_of(data)
    return str(error.value)


# --- the order of reading ---------------------------------------------------------------------------


def text_box(inside: str, *, shape: str = "<a:noFill/>") -> str:
    return (
        '<mc:Choice Requires="wps"><w:drawing><wps:wsp>'
        f"<wps:spPr>{shape}</wps:spPr><wps:txbx><w:txbxContent>{inside}</w:txbxContent></wps:txbx>"
        "</wps:wsp></w:drawing></mc:Choice>"
    )


def old_text_box(inside: str) -> str:
    return (
        "<mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent>"
        f"{inside}</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback>"
    )


def either(*branches: str) -> str:
    return f"<w:r><mc:AlternateContent>{''.join(branches)}</mc:AlternateContent></w:r>"


def test_the_text_comes_in_the_order_of_a_reader() -> None:
    section = (
        '<w:sectPr><w:headerReference w:type="default" r:id="header1"/>'
        '<w:footerReference w:type="default" r:id="footer1"/></w:sectPr>'
    )
    box = P("In the box")
    body = (
        P("Opening")
        + P("Beside the box", either(text_box(box), old_text_box(box)))
        + word_table(["Item", "Amount"], ["Rent", "SSP 5,000"])
        + P("A claim", '<w:r><w:footnoteReference w:id="2"/></w:r>')
        + P("Closing")
        + section
    )
    notes = (
        f'<w:footnote w:type="separator" w:id="-1">{P("")}</w:footnote>'
        f'<w:footnote w:id="2">{P("The note")}</w:footnote>'
    )
    found = rows(body, header1=P("Letterhead"), footer1=P("Page foot"), footnotes=notes)
    assert found == [
        "Letterhead",
        "Opening",
        "Beside the box",
        "In the box",
        "Item | Amount",
        "Rent | SSP 5,000",
        "A claim",
        "Closing",
        "The note",
        "Page foot",
    ]


def test_headers_of_other_pages_are_not_lost_and_not_repeated() -> None:
    first = P("x", look='<w:sectPr><w:headerReference w:type="default" r:id="header1"/></w:sectPr>')
    last = (
        '<w:sectPr><w:headerReference w:type="default" r:id="header2"/>'
        '<w:footerReference w:type="default" r:id="header3"/></w:sectPr>'
    )
    parts = {"header1": P("Ministry"), "header2": P("Annex"), "header3": P("Ministry")}
    assert rows(first + P("y") + last, **parts) == ["Ministry", "x", "y", "Annex"]


def test_a_header_that_no_page_shows_is_counted_as_hidden() -> None:
    references = (
        '<w:headerReference w:type="first" r:id="header1"/>'
        '<w:headerReference w:type="even" r:id="header2"/>'
    )
    parts = {"header1": P("First page"), "header2": P("Even pages")}
    hidden = page_of(word_file(P("x") + f"<w:sectPr>{references}</w:sectPr>", **parts))
    assert (len(hidden["lines"]), hidden["hidden_words"]) == (1, 4)
    shown = P("x") + f"<w:sectPr>{references}<w:titlePg/></w:sectPr>"
    settings = "<w:evenAndOddHeaders/>"
    assert rows(shown, settings=settings, **parts) == ["First page", "Even pages", "x"]


def test_a_line_break_ends_a_row_and_wrappers_hide_nothing() -> None:
    body = (
        "<w:sdt><w:sdtContent>"
        + P("One", "<w:r><w:br/></w:r>", "Two")
        + "</w:sdtContent></w:sdt>"
        + P('<w:hyperlink r:id="rId9">' + run("a link") + "</w:hyperlink>", " goes on")
    )
    assert rows(body) == ["One", "Two", "a link goes on"]


# --- letters and numbers ----------------------------------------------------------------------------


def test_a_number_that_is_split_over_runs_is_one_number() -> None:
    page = page_of(word_file(P("Total SSP ", "1,2", "50,000")))
    [field] = extract_fields(reading_of(page), language="en")[0]
    assert (field.value, field.status, field.doubts) == ("SSP 1,250,000", "use_with_warning", [])
    unkept = "<w:r><w:t>1,2 </w:t></w:r><w:r><w:t> 50</w:t></w:r>"
    assert rows(P(unkept)) == ["1,250"]


@pytest.mark.parametrize("minus", ["<w:noBreakHyphen/>", "<w:t>\u2011</w:t>"])
def test_a_hyphen_that_does_not_break_stays_because_it_can_be_a_minus(minus: str) -> None:
    page = page_of(word_file(P("Refund ", f"<w:r>{minus}</w:r>", "5,000 SSP")))
    [field] = extract_fields(reading_of(page), language="en")[0]
    assert field.value == "-5,000 SSP"


def test_numbers_in_two_columns_never_become_one() -> None:
    gap = "<w:r><w:tab/></w:r>"
    assert rows(P("Tax", gap, "100", gap, "200", gap, "300")) == ["Tax 100 | 200 | 300"]
    assert rows(P("Tax  100   200")) == ["Tax 100 | 200"]
    assert rows(word_table(["100", "200", "300"], ["4", "5", "6"])) == [
        "100 | 200 | 300",
        "4 | 5 | 6",
    ]


def test_a_raised_digit_is_no_part_of_the_number_before_it() -> None:
    raised = run("1", '<w:vertAlign w:val="superscript"/>')
    page = page_of(word_file(P("Fee SSP 500", raised, " a day")))
    assert [row.text for row in text_in(page).rows] == ["Fee SSP 500\u00b9 a day"]
    assert [f.value for f in extract_fields(reading_of(page), language="en")[0]] == ["SSP 500"]


def test_a_letter_of_a_picture_font_is_not_left_out_silently() -> None:
    minus = '<w:r><w:sym w:font="Symbol" w:char="F02D"/></w:r>'
    tick = '<w:r><w:sym w:font="Wingdings" w:char="F0FE"/></w:r>'
    assert rows(P(minus, "5,000") + P(tick, " Paid")) == ["-5,000", "\ufffd Paid"]


@pytest.mark.parametrize(("needs", "seen"), [("new", "Paid \ufffd today"), ("x", "Paid :) today")])
def test_a_sign_that_can_be_drawn_in_two_ways_is_read_once(needs: str, seen: str) -> None:
    signs = "http://schemas.microsoft.com/office/word/2015/wordml/symex"
    sign = f'<mc:Choice Requires="{needs}"><new:symEx new:char="1F642"/></mc:Choice>'
    old = "<mc:Fallback><w:t>:)</w:t></mc:Fallback>"
    both = either(sign, old).replace("<w:r>", f'<w:r xmlns:new="{signs}">')
    assert rows(P("Paid ", both, " today")) == [seen]


def test_a_letter_that_looks_like_a_digit_is_doubted_and_a_plain_number_is_not() -> None:
    text = text_in(page_of(word_file(P("Total SSP 1,2O0") + P("Fee SSP 1,200"))))
    assert [row.is_doubted for row in text.rows] == [True, False]
    assert "lookalike_letters" in text.rows[0].values[0].doubts
    assert text.rows[1].values[0].doubts == []


def test_text_that_is_turned_around_is_doubted() -> None:
    """The mark shows 000,1 where the file states 1,000."""
    text = text_in(page_of(word_file(P("Total SSP \u202e1,000\u202c"))))
    assert text.rows[0].is_doubted


# --- what the page does not show --------------------------------------------------------------------

STYLES = (
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="character" w:styleId="Gone"><w:name w:val="Gone"/><w:rPr><w:vanish/></w:rPr>'
    "</w:style>"
    '<w:style w:type="paragraph" w:styleId="Ghost"><w:name w:val="Ghost"/>'
    '<w:basedOn w:val="Pale"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Pale"><w:name w:val="Pale"/>'
    '<w:rPr><w:color w:val="FFFFFF"/></w:rPr></w:style>'
    '<w:style w:type="table" w:styleId="Dark"><w:name w:val="Dark"/><w:tblStylePr w:type="firstRow">'
    '<w:tcPr><w:shd w:val="clear" w:fill="4472C4"/></w:tcPr></w:tblStylePr></w:style>'
)
WHITE = '<w:color w:val="FFFFFF"/>'


@pytest.mark.parametrize(
    "hidden",
    [
        P("Pay SSP 9,000", run(" to my own account", "<w:vanish/>")),
        P("Pay SSP 9,000", run(" to my own account", '<w:rStyle w:val="Gone"/>')),
        P("Pay SSP 9,000", run(" to my own account", WHITE)),
        P("Pay SSP 9,000", run(" to my own account", '<w:color w:val="FEFEFE"/>')),
        P("Pay SSP 9,000", run(" to my own account", '<w:sz w:val="4"/>')),
        P("Pay SSP 9,000", run(" to my own account", '<w:sz w:val="1pt"/>')),
        P("Pay SSP 9,000") + P("to my own account", style="Ghost"),
        P("Pay SSP 9,000")
        + P(run("to my own account", WHITE + '<w:shd w:val="clear" w:fill="auto"/>')),
    ],
    ids=[
        "vanish",
        "style",
        "white",
        "nearly-white",
        "tiny",
        "tiny-in-points",
        "based-on",
        "no-shade",
    ],
)
def test_hidden_text_is_counted_and_never_passed_on(hidden: str) -> None:
    page = page_of(word_file(hidden, styles=STYLES))
    assert [line["text"] for line in page["lines"]] == ["Pay SSP 9,000"]
    assert page["hidden_words"] == 4
    assert text_in(page).rows[0].is_doubted


@pytest.mark.parametrize(
    "seen",
    [
        P(run("Tax", WHITE + '<w:shd w:val="clear" w:fill="000000"/>')),
        P(run("Tax", WHITE + '<w:highlight w:val="red"/>')),
        P(run("Tax", WHITE), look='<w:shd w:val="clear" w:fill="1F3864"/>'),
        word_table([P(run("Tax", WHITE))], ["x"], look='<w:tblStyle w:val="Dark"/>'),
        "<w:tbl><w:tr><w:tc><w:tcPr><w:shd w:val='clear' w:fill='333333'/></w:tcPr>"
        + P(run("Tax", WHITE))
        + "</w:tc></w:tr></w:tbl>",
        P(
            either(
                text_box(
                    P(run("Tax", WHITE)),
                    shape='<a:solidFill><a:srgbClr val="002060"/></a:solidFill>',
                )
            )
        ),
        P(run("Tax", '<w:vanish w:val="0"/><w:sz w:val="5"/>')),
        # Arabic print has a size of its own.
        P(run("Tax", '<w:rtl/><w:sz w:val="2"/><w:szCs w:val="24"/>')),
    ],
    ids=["run", "marker", "paragraph", "table-style", "cell", "text-box", "off", "arabic-size"],
)
def test_text_that_a_person_can_see_is_not_hidden(seen: str) -> None:
    page = page_of(word_file(seen, styles=STYLES))
    assert ("Tax" in [line["text"] for line in page["lines"]], page["hidden_words"]) == (True, 0)


def test_changes_that_were_tracked_show_the_new_text() -> None:
    body = P(
        "Pay SSP ",
        "<w:del><w:r><w:delText>90,000</w:delText></w:r></w:del>",
        "<w:ins>" + run("50,000") + "</w:ins>",
    )
    page = page_of(word_file(body))
    assert [line["text"] for line in page["lines"]] == ["Pay SSP 50,000"]
    assert page["hidden_words"] == 1


def test_the_code_of_a_field_is_not_read() -> None:
    def mark(kind: str) -> str:
        return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'

    code = "<w:r><w:instrText> HYPERLINK secret </w:instrText></w:r>"
    inner = mark("begin") + code + mark("separate") + run("inner") + mark("end")
    body = P("See ", mark("begin"), code, inner, mark("separate"), "page 4", mark("end"), " now")
    page = page_of(word_file(body))
    assert [line["text"] for line in page["lines"]] == ["See page 4 now"]
    assert page["hidden_words"] == 1, "what stands inside the code of a field is not shown"


def test_comments_are_never_read() -> None:
    body = P('<w:commentRangeStart w:id="0"/>', "Text", '<w:r><w:commentReference w:id="0"/></w:r>')
    comments = f'<w:comment w:id="0">{P("Secret")}</w:comment>'
    assert rows(body, comments=comments) == ["Text"]


def test_of_two_branches_one_is_read_and_a_difference_is_counted() -> None:
    same = P(either(text_box(P("SSP 5,000")), old_text_box(P("SSP 5,000"))))
    page = page_of(word_file(same))
    assert ([line["text"] for line in page["lines"]], page["hidden_words"]) == (["SSP 5,000"], 0)
    other = P(either(text_box(P("SSP 5,000")), old_text_box(P("SSP 90,000"))))
    page = page_of(word_file(other))
    assert ([line["text"] for line in page["lines"]], page["hidden_words"]) == (["SSP 5,000"], 1)
    unknown = text_box(P("SSP 90,000")).replace('"wps"', '"x"')
    page = page_of(word_file(P(either(unknown, old_text_box(P("SSP 5,000"))))))
    assert ([line["text"] for line in page["lines"]], page["hidden_words"]) == (["SSP 5,000"], 1)


@pytest.mark.parametrize(
    "picture",
    [
        '<w:r><w:drawing><a:blip r:embed="rId5"/></w:drawing></w:r>',
        '<w:r><w:pict><v:shape><v:imagedata r:id="rId5"/></v:shape></w:pict></w:r>',
        '<w:r><w:pict><v:shape><v:textpath string="DRAFT"/></v:shape></w:pict></w:r>',
    ],
)
def test_pictures_are_counted_because_they_are_not_read(picture: str) -> None:
    assert page_of(word_file(P("Text", picture)))["unread_pictures"] == 1
    assert page_of(word_file(P("Text")))["unread_pictures"] == 0


# --- headings and tables ----------------------------------------------------------------------------

HEADINGS = (
    '<w:style w:type="paragraph" w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Titel"><w:name w:val="Title"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Mine"><w:name w:val="Mine"/>'
    '<w:basedOn w:val="berschrift1"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Level"><w:name w:val="Level"/>'
    '<w:pPr><w:outlineLvl w:val="2"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="NoLevel"><w:name w:val="TOC Heading"/>'
    '<w:basedOn w:val="berschrift1"/><w:pPr><w:outlineLvl w:val="9"/></w:pPr></w:style>'
)


@pytest.mark.parametrize(
    ("made", "level"),
    [
        (P("x", style="berschrift1"), 1),
        (P("x", style="Titel"), 1),
        (P("x", style="Mine"), 1),
        (P("x", style="Level"), 3),
        (P("x", look='<w:outlineLvl w:val="1"/>'), 2),
        (P("x", style="NoLevel"), None),
        (P("x", style="Unknown"), None),
        (P("x"), None),
    ],
)
def test_a_heading_is_known_by_its_style_or_its_level(made: str, level: int | None) -> None:
    [row] = text_in(page_of(word_file(made, styles=HEADINGS))).rows
    assert row.heading == level


BOLD, LARGE, BODY = (
    "<w:b/><w:bCs/>",
    '<w:sz w:val="28"/><w:szCs w:val="28"/>',
    "A sentence of the paper.",
)


def headings(*paragraphs: str, **more: Any) -> list[tuple[str, int]]:
    found = text_in(page_of(word_file("".join(paragraphs), **more))).rows
    return [(row.text, row.heading) for row in found if row.heading is not None]


def test_without_styles_a_short_line_in_bold_or_large_letters_is_a_heading() -> None:
    assert headings(
        P(run("A PLAN", LARGE)),
        P(BODY),
        P(run("1. ", BOLD), run("Reasons", BOLD)),
        P(BODY),
        P(run("Costs:", BOLD)),
        word_table([P(run("Item", BOLD)), P(run("Amount", BOLD))], [P("Desk"), P("SSP 5,000")]),
        P(BODY),
    ) == [("A PLAN", 1), ("1. Reasons", 2), ("Costs:", 2)]


def test_arabic_letters_have_a_size_and_a_weight_of_their_own() -> None:
    arabic = "<w:rtl/>"
    body = P(run("هذه جملة من الورقة وفيها كلمات كثيرة", arabic))
    assert headings(
        P(run("خطة", arabic + '<w:szCs w:val="28"/>')),
        body,
        P(run("الأسباب", arabic + "<w:bCs/>")),
        body,
        P(run("التكاليف", arabic + "<w:b/>")),
        body,
    ) == [("خطة", 1), ("الأسباب", 2)]


@pytest.mark.parametrize(
    "line",
    [
        P(run("Pay before 3 March 2027.", BOLD)),
        P(run("Amount: SSP 5,000", BOLD)),
        P(run("Note", BOLD), " that the desk is closed"),
        P(run("A line " * 20, BOLD)),
        P(run("12,000", BOLD)),
        P(run("REPUBLIC OF EXAMPLES", BOLD)) + P(run("J. Sample", BOLD)),
    ],
)
def test_bold_letters_alone_make_no_heading(line: str) -> None:
    assert headings(P(BODY * 9), line) == []


def test_bold_letters_say_nothing_in_a_bold_file_or_beside_real_headings() -> None:
    bold = P(run("A short line", BOLD))
    assert headings(*[bold, P(run(BODY, BOLD))] * 3) == []
    assert headings(bold, P(BODY), P("Costs", style="Titel"), styles=HEADINGS) == [("Costs", 1)]


def test_styles_that_rest_on_each_other_come_to_an_end() -> None:
    styles = "".join(
        f'<w:style w:type="paragraph" w:styleId="{a}"><w:name w:val="{a}"/>'
        f'<w:basedOn w:val="{b}"/></w:style>'
        for a, b in (("A", "B"), ("B", "A"))
    )
    assert rows(P("x", style="A"), styles=styles) == ["x"]


def test_merged_cells_keep_their_places() -> None:
    def cell(inside: str, look: str = "") -> str:
        return f"<w:tc><w:tcPr>{look}</w:tcPr>{P(inside)}</w:tc>"

    table = (
        f"<w:tbl><w:tr>{cell('Tax', '<w:vMerge w:val="restart"/>')}{cell('2025')}{cell('2026')}</w:tr>"
        f"<w:tr>{cell('', '<w:vMerge/>')}{cell('7')}{cell('8')}</w:tr>"
        f"<w:tr>{cell('All years', '<w:gridSpan w:val="3"/>')}</w:tr></w:tbl>"
    )
    [grid] = page_of(word_file(table))["tables"]
    assert (grid["rows"], grid["columns"], grid["is_regular"]) == (3, 3, True)
    assert [tuple(cell.values()) for cell in grid["cells"]] == [
        (0, 0, 2, 1),
        (0, 1, 1, 1),
        (0, 2, 1, 1),
        (1, 1, 1, 1),
        (1, 2, 1, 1),
        (2, 0, 1, 3),
    ]


def test_a_table_that_only_arranges_the_page_is_read_like_text() -> None:
    address = P("Ministry") + P("P.O. Box 1")
    assert rows(word_table([address, P("Date: 1 May 2026")])) == [
        "Ministry",
        "P.O. Box 1",
        "Date: 1 May 2026",
    ]
    inner = word_table(["Item", "SSP"], ["Rent", "5"])
    assert rows(word_table([P("Left"), inner], ["a", "b"])) == [
        "Left",
        "Item | SSP",
        "Rent | 5",
        "a",
        "b",
    ]


# --- long texts -------------------------------------------------------------------------------------


def test_a_long_paragraph_is_split_where_sentences_end() -> None:
    sentence = (
        "Dr. Achol Deng paid SSP 1,250. 50 and receipt No. 4711 of 3 Jan. 2026 to Acme Ltd. Juba. "
    )
    found = rows(P(sentence * 12))
    assert all(len(row) <= MAX_QUOTE for row in found)
    assert " ".join(found) == (sentence * 12).strip()
    assert all(row.startswith("Dr. Achol") and row.endswith("Juba.") for row in found)


def test_a_sentence_without_an_end_is_split_between_words_and_never_in_a_number() -> None:
    line = ("many words about the fee of SSP 1 250 000 for the shop in the market " * 40).strip()
    found = rows(P(line))
    assert all(len(row) <= MAX_QUOTE for row in found)
    assert " ".join(found) == line
    assert sum(row.count("SSP 1 250 000") for row in found) == 40


def test_the_limits_are_those_of_the_contract() -> None:
    assert (stated.LONGEST_ROW, stated.MAX_ROWS, stated.MAX_LETTERS) == (
        MAX_QUOTE,
        MAX_ROWS,
        MAX_LETTERS,
    )


@pytest.mark.parametrize(
    "body",
    [
        P("x") * (MAX_ROWS + 1),
        P("word " * 50_000),
        P("7" * 2_001),
        word_table(*[["1"] * 20] * 501),
        word_table(["1"] * 101, ["1"] * 101),
        word_table(["1", "2"], ["3", "4"]) * 201,
    ],
    ids=["rows", "letters", "no-place-to-cut", "cells", "columns", "tables"],
)
def test_a_file_beyond_the_limits_is_refused_and_never_cut(body: str) -> None:
    assert refused(word_file(body)) == "too_large_to_open"


def test_a_file_at_the_limits_is_read() -> None:
    assert len(page_of(word_file(P("x") * MAX_ROWS))["lines"]) == MAX_ROWS
    page = page_of(word_file(word_table(*[["1"] * 20] * 500)))
    assert len(reading_of(page).pages[0].lines) == 10_000


WORDS = "tax fee نقدا SSP 5,000 18% No. e.g. Juba, rent? 2026. a (12) I -7 x/y".split()


@pytest.mark.parametrize("seed", range(40))
def test_every_visible_word_comes_out_once_and_in_order(seed: int) -> None:
    chance = random.Random(seed)  # noqa: S311 - no secret
    wanted: list[str] = []

    def sentence(longest: int) -> str:
        """Return a paragraph whose letters are spread over runs at random, some of them hidden."""
        words = [chance.choice(WORDS) for _ in range(chance.randint(1, longest))]
        wanted.extend(words)
        text, runs = " ".join(words), []
        while text:
            size = chance.randint(1, 30)
            runs.append(run(text[:size]))
            text = text[size:]
            if chance.random() < 0.2:
                runs.append(run("hidden", chance.choice(("<w:vanish/>", WHITE))))
        return P(*runs)

    def table() -> str:
        columns = chance.randint(1, 4)
        return word_table(
            *[[sentence(6) for _ in range(columns)] for _ in range(chance.randint(1, 5))]
        )

    body = "".join(
        table() if chance.random() < 0.3 else sentence(chance.choice((8, 400))) for _ in range(12)
    )
    page = page_of(word_file(body))
    shown = " ".join(row.text for row in text_in(page).rows).replace(" | ", " ")
    assert shown.split() == wanted
    assert page["hidden_words"] == body.count("hidden")


# --- hostile files ----------------------------------------------------------------------------------


def with_document(content: str | bytes) -> bytes:
    return word_file("", more={"word/document.xml": content})


def changed(data: bytes, where: str, **values: int) -> bytes:
    """Change what the lists of the zip file say about one part: `flag_bits` or `file_size`."""
    offsets = {"flag_bits": ((6, 8), 2), "file_size": ((22, 24), 4)}
    out = bytearray(data)
    for name, value in values.items():
        (in_front, in_list), size = offsets[name]
        for signature, offset, start in (
            (b"PK\x03\x04", in_front, 30),
            (b"PK\x01\x02", in_list, 46),
        ):
            for found in re.finditer(re.escape(signature), data):
                at = found.start()
                if data[at + start :].startswith(where.encode()):
                    out[at + offset : at + offset + size] = value.to_bytes(size, "little")
    return bytes(out)


def test_a_bomb_of_few_bytes_is_stopped_while_it_unpacks() -> None:
    bomb = with_document(b"<a>" + b" " * 300_000_000)
    assert len(bomb) < 400_000
    assert refused(bomb) == "too_large_to_open"


def test_a_bomb_of_many_parts_is_refused() -> None:
    many = word_file(P("x"), more={f"word/{n}.xml": "" for n in range(word.MAX_ENTRIES)})
    assert refused(many) == "too_large_to_open"
    few = word_file(P("x"), more={f"word/{n}.xml": "" for n in range(100)})
    assert len(page_of(few)["lines"]) == 1


def test_all_parts_together_have_a_limit() -> None:
    filler = "<!--" + " " * (word.MAX_PART_BYTES - 5_000) + "-->"
    section = "".join(
        f'<w:headerReference w:type="default" r:id="header{n}"/>' for n in range(1, 4)
    )
    parts = {f"header{n}": filler for n in range(1, 4)}
    assert refused(word_file(P("x") + f"<w:sectPr>{section}</w:sectPr>", **parts)) == (
        "too_large_to_open"
    )


def test_a_size_that_lies_changes_nothing_for_the_better() -> None:
    bomb = with_document(b"<a>" + b" " * 300_000_000)
    for size in (10, 0xFFFF_FFF0):
        assert refused(changed(bomb, "word/document.xml", file_size=size)) in {
            "too_large_to_open",
            "unreadable_word_file",
        }
    honest = word_file(P("x"))
    assert refused(changed(honest, "word/document.xml", file_size=10)) == "unreadable_word_file"


LAUGHS = (
    '<!DOCTYPE d [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;">]><d>&c;</d>'
)


@pytest.mark.parametrize(
    "data",
    [
        with_document("<!DOCTYPE d><d/>"),
        with_document(LAUGHS),
        with_document('<!DOCTYPE d [<!ENTITY a SYSTEM "file:///etc/hostname">]><d>&a;</d>'),
        word_file(P("x"), more={"word/_rels/document.xml.rels": "<!DOCTYPE d><d/>"}),
        with_document("<d>"),
        with_document("\x00"),
        with_document('<?xml version="1.0" encoding="cp1252"?><d/>'),
        word_file("<w:altChunk/>"),
        word_file(P("x") + '<w:sectPr><w:headerReference r:id="missing"/></w:sectPr>'),
        word_file(P("x"), content_type="application/vnd.ms-word.document.macroEnabled.main+xml"),
        word_file(P("x"), more={"word/vbaProject.bin": b"macro"}),
        changed(word_file(P("x")), "word/document.xml", flag_bits=1),
        word_file(P("x"))[:-40],
        b"PK\x03\x04 a zip file",
        zipped({"xl/workbook.xml": "<x/>"}),
    ],
    ids=[
        "doctype",
        "laughs",
        "entity-from-a-file",
        "doctype-in-a-relation",
        "broken",
        "no-xml",
        "other-encoding",
        "part-of-another-format",
        "missing-header",
        "macro-type",
        "macro-part",
        "encrypted",
        "cut-off",
        "no-zip",
        "other-office-file",
    ],
)
def test_what_is_no_plain_word_file_is_refused_with_a_fixed_word(data: bytes) -> None:
    assert refused(data) == "unreadable_word_file"


def test_two_parts_with_one_name_are_refused() -> None:
    """Each program could show another one."""
    out = io.BytesIO(word_file(P("SSP 5,000")))
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr("WORD/document.xml", "<x/>")
    assert refused(out.getvalue()) == "unreadable_word_file"


def test_elements_inside_elements_have_a_limit() -> None:
    deep = word.MAX_DEPTH + 1
    assert refused(with_document("<a>" * deep + "</a>" * deep)) == "too_large_to_open"
    assert refused(with_document("<a>" * 3_000_000)) == "too_large_to_open"
    assert (
        refused(with_document(f"<d>{'<a/>' * (word.MAX_ELEMENTS + 1)}</d>")) == "too_large_to_open"
    )
    nested = P("x")
    for _ in range(20):
        nested = word_table([nested], ["y"])
    assert rows(nested).count("x") == 1


@pytest.mark.parametrize(
    "target", ["../../../../etc/hostname", "file:///etc/hostname", "http://example.com/header.xml"]
)
@pytest.mark.parametrize("mode", ["", 'TargetMode="External"'])
def test_a_relation_that_leads_out_of_the_file_is_not_followed(target: str, mode: str) -> None:
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    link = f'<Relationship Id="out" Type="{kind}/header" Target="{target}" {mode}/>'
    # Nobody refers to it, as to a link or the template of the writer.
    assert rows(P("x"), relations=link) == ["x"]
    used = P("x") + '<w:sectPr><w:headerReference w:type="default" r:id="out"/></w:sectPr>'
    assert refused(word_file(used, relations=link)) == "unreadable_word_file"


def test_a_part_with_a_path_is_only_a_name() -> None:
    assert rows(P("x"), more={"../../evil.xml": "<x/>", "/etc/passwd": "x"}) == ["x"]


def test_a_damaged_file_never_gets_past_the_fixed_words() -> None:
    whole = word_file(
        P("Total", run("SSP 5,000", WHITE), style="Ghost") + word_table(["a", "b"], ["c", "d"]),
        styles=STYLES,
    )
    chance = random.Random(7)  # noqa: S311 - no secret
    for _ in range(1_500):
        broken = bytearray(whole)
        for _ in range(chance.randint(1, 4)):
            broken[chance.randrange(len(broken))] = chance.randrange(256)
        try:
            reading_of(page_of(bytes(broken)))
        except DocumentRefusedError as exc:
            assert str(exc) in {"unreadable_word_file", "too_large_to_open"}
