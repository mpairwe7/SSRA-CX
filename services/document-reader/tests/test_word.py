"""What a visitor gets of a Word file: every word that the page shows, once and in order (ADR-063)."""

from __future__ import annotations

import io
import random
import re
import time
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
# A quiet computer needs 2 seconds for the slowest file. Without the limits it was 9 seconds or more.
MOST_SECONDS = 6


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


@pytest.mark.parametrize(
    ("place", "sign"), [("8", "\u00b9"), ("4pt", "\u00b9"), ("-6", "\u2081"), ("0", "1")]
)
def test_a_digit_that_is_moved_up_or_down_is_no_part_of_the_number(place: str, sign: str) -> None:
    """LibreOffice writes raised letters like this."""
    moved = run("1", f'<w:position w:val="{place}"/>')
    assert rows(P("Fee SSP 500", moved, " a day")) == [f"Fee SSP 500{sign} a day"]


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


def test_numbers_that_an_element_turns_around_are_doubted_in_each_row_and_column() -> None:
    def turned(*runs: str, way: str = "rtl") -> str:
        return f'<w:bdo w:val="{way}">{"".join(map(run, runs))}</w:bdo>'

    two_rows = turned("100   200", "#", "300").replace(run("#"), "<w:r><w:br/></w:r>")
    body = (
        P("Total SSP ", turned("1,0", "00"), " due")
        + P("Tax ", two_rows)
        + P("Fee SSP ", turned("1,000", way="ltr"))
        + P("Fee SSP 2,000")
    )
    text = text_in(page_of(word_file(body)))
    assert [(row.text, row.is_doubted) for row in text.rows] == [
        ("Total SSP 1,000 due", True),
        ("Tax 100 | 200", True),
        ("300", True),
        ("Fee SSP 1,000", False),
        ("Fee SSP 2,000", False),
    ]
    page = page_of(word_file(P(turned("100   200"))))
    assert all("\u202e" in line["text"] for line in page["lines"])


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
    '<w:style w:type="character" w:styleId="Struck"><w:name w:val="Struck"/><w:rPr><w:strike/>'
    "</w:rPr></w:style>"
)
WHITE = '<w:color w:val="FFFFFF"/>'
DARK = '<w:tblStyle w:val="Dark"/>'
FIRST_ROW = DARK + '<w:tblLook w:val="0020"/>'


def shade(fill: str, value: str = "clear", colour: str = "auto") -> str:
    return f'<w:shd w:val="{value}" w:color="{colour}" w:fill="{fill}"/>'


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
        P("Pay SSP 9,000", run(" to my own account", WHITE + '<w:highlight w:val="white"/>')),
        P("Pay SSP 9,000", run(" to my own account", WHITE + shade("000000", "solid", "FFFFFF"))),
        P("Pay SSP 9,000", run(" to my own account", WHITE + shade("FFFFFF", "pct50", "FFFFFF"))),
        P(
            "Pay SSP 9,000",
            run(
                " to my own account",
                '<w:color w:val="000000"/><w:highlight w:val="black"/>' + shade("FFFFFF"),
            ),
        ),
        P("Pay SSP 9,000", run(" to my own account", "<w:strike/>")),
        P("Pay SSP 9,000", run(" to my own account", "<w:dstrike/>")),
        P("Pay SSP 9,000", run(" to my own account", '<w:rStyle w:val="Struck"/>')),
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
        "white-marker",
        "solid-white",
        "dots-of-white",
        "black-marker",
        "struck",
        "struck-twice",
        "struck-by-style",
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
        word_table([P(run("Tax", WHITE))], ["x"], look=FIRST_ROW),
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
        P(run("Tax", WHITE + shade("FFFFFF", "solid"))),
        P(run("Tax", '<w:color w:val="000000"/>' + shade("auto", "pct10"))),
        P(run("Tax", '<w:rStyle w:val="Struck"/><w:strike w:val="0"/>')),
    ],
    ids=[
        "run",
        "marker",
        "paragraph",
        "table-style",
        "cell",
        "text-box",
        "off",
        "arabic-size",
        "solid-black",
        "dots",
        "not-struck",
    ],
)
def test_text_that_a_person_can_see_is_not_hidden(seen: str) -> None:
    page = page_of(word_file(seen, styles=STYLES))
    assert ("Tax" in [line["text"] for line in page["lines"]], page["hidden_words"]) == (True, 0)


def styled_table(look: str, *parts: str) -> dict[str, str]:
    """Return the styles with a table style that gives each part of a table a shade of its own."""
    own = "".join(
        f'<w:tblStylePr w:type="{part}"><w:tcPr>{shade(fill)}</w:tcPr></w:tblStylePr>'
        for part, fill in (one.split("=") for one in parts)
    )
    base = f'<w:style w:type="table" w:styleId="Base"><w:name w:val="Base"/>{own}</w:style>'
    return {
        "styles": f'{base}<w:style w:type="table" w:styleId="Own"><w:name w:val="Own"/>'
        f'<w:basedOn w:val="Base"/><w:tcPr>{look}</w:tcPr></w:style>'
    }


@pytest.mark.parametrize(
    ("switches", "parts", "look", "seen"),
    [
        ('w:val="0020"', ["firstRow=1F3864"], "", "abc"),
        ('w:firstRow="1"', ["firstRow=1F3864"], "", "abc"),
        ('w:val="0020" w:firstRow="0"', ["firstRow=1F3864"], "", ""),
        ('w:val="0000"', ["firstRow=1F3864"], "", ""),
        ('w:val="0040"', ["lastRow=1F3864"], "", "ghi"),
        ('w:val="0080"', ["firstCol=1F3864"], "", "adg"),
        ('w:val="0100"', ["lastCol=1F3864"], "", "cfi"),
        ('w:val="0000"', [], shade("1F3864"), "abcdefghi"),
        ('w:val="0020"', ["firstRow=FFFFFF"], shade("1F3864"), "defghi"),
        ('w:val="0020"', ["firstRow=auto"], shade("1F3864"), "defghi"),
        # Where both meet, Word shows the row. List Table 3 has such a white column.
        ('w:val="00A0"', ["firstRow=1F3864", "firstCol=FFFFFF"], "", "abc"),
        ('w:val="00A0"', ["firstRow=FFFFFF", "firstCol=1F3864"], "", "dg"),
        ('w:val="00A0"', ["firstRow=1F3864", "nwCell=FFFFFF"], "", "bc"),
        ('w:val="0000"', ["band1Horz=1F3864"], "", ""),
        ('w:val="0000"', ["band1Horz=1F3864", "band2Horz=2F5496"], shade("1F3864"), "abcdefghi"),
        ('w:val="0600"', ["band1Horz=FFFFFF"], shade("1F3864"), "abcdefghi"),
    ],
)
def test_the_shade_of_a_table_style_counts_only_where_it_is(
    switches: str, parts: list[str], look: str, seen: str
) -> None:
    table = word_table(
        *[[P(run(letter, WHITE)) for letter in row] for row in ("abc", "def", "ghi")],
        look=f'<w:tblStyle w:val="Own"/><w:tblLook {switches}/>',
    )
    page = page_of(word_file(table, **styled_table(look, *parts)))
    assert "".join(line["text"] for line in page["lines"]) == seen
    assert page["hidden_words"] == 9 - len(seen)


@pytest.mark.parametrize(
    ("part", "value", "seen"),
    [
        ("firstRow", "0620", "b"),
        ("firstRow", "0600", "ab"),
        ("band1Horz", "0600", "ab"),
        ("band1Horz", "0000", ""),
    ],
)
def test_the_letters_of_a_part_of_a_table_have_the_colour_of_its_style(
    part: str, value: str, seen: str
) -> None:
    styles = (
        '<w:style w:type="table" w:styleId="Own"><w:name w:val="Own"/>'
        f'<w:tblStylePr w:type="{part}"><w:rPr>{WHITE}</w:rPr></w:tblStylePr></w:style>'
    )
    look = f'<w:tblStyle w:val="Own"/><w:tblLook w:val="{value}"/>'
    page = page_of(word_file(word_table(["a", "a"], ["b", "b"], look=look), styles=styles))
    assert "".join(line["text"] for line in page["lines"]) == seen.replace("a", "aa").replace(
        "b", "bb"
    )


def banded(**bands: tuple[str, str]) -> dict[str, str]:
    """Return a table style whose bands have letters and a background of their own."""
    own = "".join(
        f'<w:tblStylePr w:type="{band}"><w:rPr><w:color w:val="{colour}"/></w:rPr>'
        f"<w:tcPr>{shade(fill)}</w:tcPr></w:tblStylePr>"
        for band, (colour, fill) in bands.items()
    )
    return {
        "styles": f'<w:style w:type="table" w:styleId="Own"><w:name w:val="Own"/>{own}</w:style>'
    }


@pytest.mark.parametrize(
    ("bands", "letters", "seen"),
    [
        # Its letters are seen on its own background, and never stand on that of the other band.
        ({"band1Horz": ("FFFFFF", "1F3864")}, "", "abcd"),
        ({"band1Horz": ("FFFFFF", "1F3864"), "band2Horz": ("1F3864", "FFFFFF")}, "", "abcd"),
        ({"band1Horz": ("FFFFFF", "FFFFFF"), "band2Horz": ("1F3864", "FFFFFF")}, "", ""),
        # Letters with a colour of their own can stand in each of the bands.
        ({"band1Horz": ("FFFFFF", "1F3864"), "band2Horz": ("1F3864", "FFFFFF")}, WHITE, ""),
        ({"band1Horz": ("000000", "FFFFFF"), "band2Horz": ("FFFFFF", "1F3864")}, WHITE, ""),
    ],
)
def test_the_letters_of_a_band_are_seen_on_its_own_background(
    bands: dict[str, tuple[str, str]], letters: str, seen: str
) -> None:
    cells = [[P(run(letter, letters)) for letter in row] for row in ("ab", "cd")]
    table = word_table(*cells, look='<w:tblStyle w:val="Own"/><w:tblLook w:val="0000"/>')
    page = page_of(word_file(table, **banded(**bands)))
    assert "".join(line["text"] for line in page["lines"]) == seen


def test_tables_inside_each_other_do_not_multiply_their_backgrounds() -> None:
    bands = ("band1Vert", "band2Vert", "band1Horz", "band2Horz")
    inside = P(*[run("a")] * 300)
    for _ in range(9):
        look = '<w:tblStyle w:val="Own"/><w:tblLook w:val="0000"/>'
        inside = word_table([inside + "<w:p/>"], look=look)
    clear = {band: shade("auto") for band in bands}
    styles = '<w:style w:type="table" w:styleId="Own"><w:name w:val="Own"/>{}</w:style>'.format(
        "".join(
            f'<w:tblStylePr w:type="{band}"><w:tcPr>{fill}</w:tcPr></w:tblStylePr>'
            for band, fill in clear.items()
        )
    )
    start = time.process_time()
    assert rows(inside, styles=styles) == ["a" * 300]
    assert time.process_time() - start < MOST_SECONDS


def test_letters_on_more_backgrounds_than_a_table_has_count_as_hidden() -> None:
    def style(number: int) -> str:
        fill = f"{number:02X}0000"
        return (
            f'<w:style w:type="table" w:styleId="T{number}"><w:name w:val="T{number}"/>'
            f'<w:tblStylePr w:type="band1Horz"><w:tcPr>{shade(fill)}</w:tcPr></w:tblStylePr></w:style>'
        )

    def nested(depth: int) -> dict[str, Any]:
        inside = P(run("Tax", WHITE))
        for number in range(depth):
            look = f'<w:tblStyle w:val="T{number}"/><w:tblLook w:val="0000"/>'
            look += shade("1F3864") * (number == depth - 1)
            inside = word_table([inside + "<w:p/>"], look=look)
        return page_of(word_file(inside, styles="".join(map(style, range(depth)))))

    assert nested(3)["hidden_words"] == 0
    assert nested(20)["hidden_words"] == 1


def test_white_letters_below_a_dark_first_row_are_hidden() -> None:
    hidden = P("SSP 5,000", run(" to my account", WHITE))
    table = word_table([P(run("Item", WHITE)), "Amount"], ["Rent", hidden], look=FIRST_ROW)
    page = page_of(word_file(table, styles=STYLES))
    assert [line["text"] for line in page["lines"]] == ["Item", "Amount", "Rent", "SSP 5,000"]
    assert page["hidden_words"] == 3


def test_a_shade_that_was_taken_away_shows_what_lies_below() -> None:
    def cell(own: str) -> str:
        inside = P(run("Tax", WHITE), look=shade("auto"))
        return (
            f"<w:tbl><w:tblPr>{FIRST_ROW}</w:tblPr><w:tr><w:tc>{own}{inside}</w:tc></w:tr></w:tbl>"
        )

    assert rows(cell(""), styles=STYLES) == ["Tax"]
    cleared = page_of(word_file(cell(f"<w:tcPr>{shade('auto')}</w:tcPr>"), styles=STYLES))
    assert (cleared["lines"], cleared["hidden_words"]) == ([], 1)


def scheme(**colours: str) -> str:
    """Return the colours of a theme. The accent names a colour, and the others the one of the system."""
    return "<a:themeElements><a:clrScheme>{}</a:clrScheme></a:themeElements>".format(
        "".join(
            f'<a:{name}><a:srgbClr val="{colour}"/></a:{name}>'
            if name.startswith("accent")
            else f'<a:{name}><a:sysClr val="x" lastClr="{colour}"/></a:{name}>'
            for name, colour in colours.items()
        )
    )


def themed(look: str, *, theme: str = "", settings: str = "") -> bool:
    """Tell whether letters of this look are seen. Without a theme the file has the usual colours."""
    more: dict[str, Any] = {}
    relations = ""
    if theme:
        drawing = "http://schemas.openxmlformats.org/drawingml/2006/main"
        more["word/theme/theme1.xml"] = f'<a:theme xmlns:a="{drawing}">{theme}</a:theme>'
        relations = (
            '<Relationship Id="t" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/theme" Target="theme/theme1.xml"/>'
        )
    data = word_file(P(run("Tax", look)), settings=settings, relations=relations, more=more)
    page = page_of(data)
    assert len(page["lines"]) + page["hidden_words"] == 1
    return bool(page["lines"])


def test_a_colour_of_the_theme_counts_more_than_the_one_beside_it() -> None:
    def letters(name: str, more: str = "", value: str = "000000") -> str:
        return f'<w:color w:val="{value}" w:themeColor="{name}" {more}/>'

    def on(name: str, more: str = "") -> str:
        return WHITE + f'<w:shd w:val="clear" w:fill="1F3864" w:themeFill="{name}" {more}/>'

    assert not themed(letters("background1"))
    assert themed(letters("background1", 'w:themeShade="BF"'))
    assert themed(letters("text1", value="FFFFFF"))
    assert themed(letters("text1", 'w:themeTint="80"', value="FFFFFF"))
    assert not themed(letters("text1", 'w:themeTint="05"'))
    assert themed(letters("none"))
    assert not themed(on("background1"))
    assert themed(on("text1"))

    theme = scheme(lt1="202020", dk1="FDFDFD", lt2="EEECE1", accent1="FFFFFF", accent2="1F3864")
    assert themed(letters("background1"), theme=theme)
    assert not themed(letters("text1"), theme=theme)
    assert not themed(letters("accent1"), theme=theme)
    assert themed(on("accent2"), theme=theme)
    swapped = '<w:clrSchemeMapping w:bg1="dark1" w:t1="light1" w:bg2="light2"/>'
    assert not themed(letters("background1"), theme=theme, settings=swapped)
    # A colour that the theme does not explain could be that of the paper.
    assert not themed(letters("accent5"), theme=theme)
    # Without a theme, Word takes the colours that it has itself.
    assert themed(letters("hyperlink", value="FFFFFF"))
    assert themed(on("accent5"))
    of_system = '<a:{0}><a:sysClr val="{1}"/></a:{0}>'
    usual = "".join(
        of_system.format(*one) for one in (("dk1", "windowText"), ("lt1", "window"), ("lt2", "x"))
    )
    theme = f"<a:themeElements><a:clrScheme>{usual}</a:clrScheme></a:themeElements>"
    assert themed(letters("text1", value="FFFFFF"), theme=theme)
    assert not themed(letters("background1"), theme=theme)
    assert not themed(letters("background2"), theme=theme)


def test_a_text_box_in_the_colour_of_the_paper_hides_white_letters() -> None:
    def box(colour: str) -> dict[str, Any]:
        filled = f"<a:solidFill>{colour}</a:solidFill>"
        return page_of(word_file(P(either(text_box(P(run("Tax", WHITE)), shape=filled)))))

    assert box('<a:schemeClr val="lt1"/>')["hidden_words"] == 1
    assert box('<a:schemeClr val="bg1"/>')["hidden_words"] == 1
    assert box('<a:schemeClr val="tx1"/>')["hidden_words"] == 0
    assert box('<a:schemeClr val="bg1"><a:lumMod val="50000"/></a:schemeClr>')["hidden_words"] == 0


@pytest.mark.parametrize(
    ("fill", "hidden"),
    [
        ('<a:prstClr val="white"/>', 1),
        ('<a:sysClr val="window"/>', 1),
        ('<a:schemeClr val="bg1"><a:lumMod val="95000"/></a:schemeClr>', 1),
        ('<a:srgbClr val="002060"><a:lumMod val="2000"/><a:lumOff val="98000"/></a:srgbClr>', 1),
        ('<a:srgbClr val="002060"><a:lumMod val="75000"/></a:srgbClr>', 0),
        ('<a:srgbClr val="002060"><a:tint val="2000"/></a:srgbClr>', 1),
        ('<a:srgbClr val="FFFFFF"><a:shade val="30000"/></a:srgbClr>', 0),
        ('<a:srgbClr val="002060"><a:alpha val="0"/></a:srgbClr>', 1),
        ('<a:srgbClr val="002060"><a:alpha val="80000"/></a:srgbClr>', 0),
        ('<a:srgbClr val="002060"><a:satMod val="110000"/></a:srgbClr>', 0),
        # Nobody works these out, so the letters could stand on their own colour.
        ('<a:prstClr val="ivory"/>', 1),
        ('<a:srgbClr val="000000"><a:inv/></a:srgbClr>', 1),
        ('<a:srgbClr val="002060"><a:lumMod val="x"/></a:srgbClr>', 1),
    ],
)
def test_a_change_to_the_colour_of_a_box_counts(fill: str, hidden: int) -> None:
    shape = f"<a:solidFill>{fill}</a:solidFill>"
    page = page_of(word_file(P(either(text_box(P(run("Tax", WHITE)), shape=shape)))))
    assert page["hidden_words"] == hidden


@pytest.mark.parametrize(
    ("stops", "hidden"),
    [(("FFFFFF", "FDFDFD"), 1), (("1F3864", "4472C4"), 0), (("FFFFFF", "x"), 1)],
)
def test_a_blend_of_one_colour_is_that_colour(stops: tuple[str, str], hidden: int) -> None:
    colours = "".join(f'<a:gs pos="0"><a:srgbClr val="{one}"/></a:gs>' for one in stops)
    shape = f"<a:gradFill><a:gsLst>{colours}</a:gsLst></a:gradFill>"
    page = page_of(word_file(P(either(text_box(P(run("Tax", WHITE)), shape=shape)))))
    assert page["hidden_words"] == hidden


@pytest.mark.parametrize(
    "drawing",
    [
        '<wp:anchor><wp:docPr id="1" name="a" hidden="{}"/><wps:wsp><wps:spPr/>BOX</wps:wsp></wp:anchor>',
        '<wp:inline><wps:wsp><wps:cNvPr id="1" name="a" hidden="{}"/>BOX</wps:wsp></wp:inline>',
        '<wpg:wgp><wps:wsp><wps:cNvPr id="1" name="a" hidden="{}"/>BOX</wps:wsp></wpg:wgp>',
        '<wpg:wgp><wpg:grpSp><wpg:cNvPr id="1" name="a" hidden="{}"/><wps:wsp>BOX</wps:wsp></wpg:grpSp></wpg:wgp>',
    ],
)
@pytest.mark.parametrize(("state", "hidden"), [("1", 3), ("true", 3), ("0", 0)])
def test_a_drawing_that_is_switched_off_is_hidden(drawing: str, state: str, hidden: int) -> None:
    box = f"<wps:txbx><w:txbxContent>{P('Tax SSP 5,000')}</w:txbxContent></wps:txbx>"
    inside = drawing.format(state).replace("BOX", box)
    page = page_of(word_file(P(f"<w:r><w:drawing>{inside}</w:drawing></w:r>") + P("Fee")))
    assert page["hidden_words"] == hidden
    assert [line["text"] for line in page["lines"]] == ["Tax SSP 5,000"] * (not hidden) + ["Fee"]


@pytest.mark.parametrize("style", ["visibility:hidden", "width:9pt; Visibility: Hidden", ""])
@pytest.mark.parametrize("outer", ["v:group", "v:shape"])
def test_an_old_drawing_that_is_switched_off_is_hidden(style: str, outer: str) -> None:
    box = f"<v:textbox><w:txbxContent>{P('Tax SSP 5,000')}</w:txbxContent></v:textbox>"
    inside = f"<v:shape>{box}</v:shape>" if outer == "v:group" else box
    shape = f'<w:r><w:pict><{outer} style="{style}">{inside}</{outer}></w:pict></w:r>'
    page = page_of(word_file(P(shape) + P("Fee")))
    assert page["hidden_words"] == (3 if style else 0)
    assert len(page["lines"]) == (1 if style else 2)


@pytest.mark.parametrize("mark", ["vanish", "strike"])
@pytest.mark.parametrize(
    ("of_paragraph", "of_letters", "own", "is_seen"),
    [
        # The styles of a paragraph and of its letters are added: two of them cancel each other.
        ("1", "0", None, False),
        ("1", "1", None, True),
        ("0", "1", None, False),
        ("1", None, None, False),
        # What the letters state themselves counts alone.
        ("1", "0", "0", True),
        ("1", "1", "1", False),
    ],
)
def test_marks_of_two_styles_are_added(
    mark: str, of_paragraph: str, of_letters: str | None, own: str | None, is_seen: bool
) -> None:
    def style(kind: str, name: str, value: str) -> str:
        return (
            f'<w:style w:type="{kind}" w:styleId="{name}"><w:name w:val="{name}"/>'
            f'<w:rPr><w:{mark} w:val="{value}"/></w:rPr></w:style>'
        )

    styles = style("paragraph", "One", of_paragraph) + style("character", "Two", of_letters or "0")
    look = '<w:rStyle w:val="Two"/>' * (of_letters is not None)
    look += f'<w:{mark} w:val="{own}"/>' * (own is not None)
    page = page_of(word_file(P(run("Tax", look), style="One"), styles=styles))
    assert (len(page["lines"]), page["hidden_words"]) == ((1, 0) if is_seen else (0, 1))


def kinds_of_styles(based_on: str = "") -> str:
    """Return styles of each kind that hide their letters, and one of letters that rests on another."""
    hides = "".join(
        f'<w:style w:type="{kind}" w:styleId="{kind}"><w:name w:val="{kind}"/>'
        "<w:rPr><w:vanish/></w:rPr></w:style>"
        for kind in ("paragraph", "character", "table")
    )
    return (
        f'{hides}<w:style w:type="character" w:styleId="Rests"><w:name w:val="Rests"/>'
        f'<w:basedOn w:val="{based_on}"/></w:style>'
    )


@pytest.mark.parametrize("named", ["paragraph", "table", "nowhere"])
def test_letters_take_no_style_of_another_kind(named: str) -> None:
    look = f'<w:rStyle w:val="{named}"/>'
    hidden = P(run("Tax", look), style="paragraph")
    for body in (hidden, P(run("Tax", '<w:rStyle w:val="Rests"/>'), style="paragraph")):
        page = page_of(word_file(body, styles=kinds_of_styles(based_on=named)))
        assert (page["lines"], page["hidden_words"]) == ([], 1)
    assert rows(P(run("Tax", look)), styles=kinds_of_styles()) == ["Tax"]


@pytest.mark.parametrize("named", ["character", "table", "nowhere"])
def test_a_paragraph_with_a_style_of_another_kind_has_the_usual_one(named: str) -> None:
    assert rows(P("Tax", style=named), styles=kinds_of_styles()) == ["Tax"]
    usual = (
        '<w:style w:type="paragraph" w:default="1" w:styleId="Usual"><w:name w:val="Normal"/>'
        "<w:rPr><w:vanish/></w:rPr></w:style>"
    )
    page = page_of(word_file(P("Tax", style=named), styles=usual + kinds_of_styles()))
    assert page["hidden_words"] == 1


def test_a_mark_that_the_whole_file_has_is_not_cancelled_by_a_style() -> None:
    styles = (
        "<w:docDefaults><w:rPrDefault><w:rPr><w:vanish/></w:rPr></w:rPrDefault></w:docDefaults>"
        '<w:style w:type="paragraph" w:styleId="One"><w:name w:val="One"/>'
        "<w:rPr><w:vanish/></w:rPr></w:style>"
    )
    assert page_of(word_file(P("Tax", style="One"), styles=styles))["hidden_words"] == 1


def grouped(*shapes: tuple[str, tuple[int, int, int, int], str], turn: int = 0) -> dict[str, Any]:
    """Read a group of shapes. Each has a fill, a place with its size, and perhaps white letters."""
    inside = "".join(
        f'<wps:wsp><wps:spPr><a:xfrm rot="{turn}"><a:off x="{x}" y="{y}"/><a:ext cx="{wide}" cy="{high}"/>'
        f"</a:xfrm>{fill}</wps:spPr>"
        + (
            f"<wps:txbx><w:txbxContent>{P(run(text, WHITE))}</w:txbxContent></wps:txbx>"
            * bool(text)
        )
        + "</wps:wsp>"
        for fill, (x, y, wide, high), text in shapes
    )
    group = f"<w:r><w:drawing><wpg:wgp>{inside}</wpg:wgp></w:drawing></w:r>"
    return page_of(word_file(P(group) + P("Fee: SSP 5,000")))


@pytest.mark.parametrize(
    ("below", "hidden"),
    [
        # On a cover page, a title without a fill often stands on a dark shape.
        ([("1F3864", (0, 0, 100, 100))], 0),
        ([("FFFFFF", (0, 0, 100, 100)), ("1F3864", (0, 0, 100, 100))], 0),
        ([("1F3864", (0, 0, 100, 100)), ("FFFFFF", (0, 0, 100, 100))], 1),
        ([("1F3864", (0, 0, 100, 100)), ("FFFFFF", (20, 20, 5, 5))], 1),
        ([("1F3864", (0, 0, 100, 100)), ("FFFFFF", (80, 80, 9, 9))], 0),
        ([("1F3864", (0, 0, 15, 15))], 1),
        ([("1F3864", (200, 0, 100, 100))], 1),
        ([], 1),
    ],
)
def test_a_box_in_a_group_has_the_background_of_the_shape_below_it(
    below: list[tuple[str, tuple[int, int, int, int]]], hidden: int
) -> None:
    def filled(colour: str) -> str:
        return f'<a:solidFill><a:srgbClr val="{colour}"/></a:solidFill>'

    shapes = [(filled(colour), place, "") for colour, place in below]
    page = grouped(*shapes, ("<a:noFill/>", (10, 10, 50, 50), "Budget"))
    assert page["hidden_words"] == hidden


def test_a_shape_that_comes_later_or_is_turned_is_no_background() -> None:
    dark = '<a:solidFill><a:srgbClr val="1F3864"/></a:solidFill>'
    box = ("<a:noFill/>", (10, 10, 50, 50), "Budget")
    assert grouped(box, (dark, (0, 0, 100, 100), ""))["hidden_words"] == 1
    assert grouped((dark, (0, 0, 100, 100), ""), box)["hidden_words"] == 0
    assert grouped((dark, (0, 0, 100, 100), ""), box, turn=2_700_000)["hidden_words"] == 1


@pytest.mark.parametrize(("state", "hidden"), [("0", 0), ("1", 1)])
def test_a_picture_that_is_switched_off_is_no_background(state: str, hidden: int) -> None:
    def frame(size: int) -> str:
        return f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{size}" cy="{size}"/></a:xfrm>'

    picture = (
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="a" hidden="{state}"/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="rId5"/></pic:blipFill><pic:spPr>{frame(9)}</pic:spPr></pic:pic>'
    )
    box = f"<w:txbxContent>{P(run('Tax', WHITE))}</w:txbxContent>"
    shape = f"<wps:wsp><wps:spPr>{frame(5)}</wps:spPr><wps:txbx>{box}</wps:txbx></wps:wsp>"
    group = f"<w:r><w:drawing><wpg:wgp>{picture}{shape}</wpg:wgp></w:drawing></w:r>"
    assert page_of(word_file(P(group)))["hidden_words"] == hidden


def test_words_in_a_slide_that_was_pasted_count_as_a_picture() -> None:
    slide = "<a:sp><a:txSp><a:txBody><a:p><a:r><a:t>Deadline 5 May</a:t></a:r></a:p></a:txBody></a:txSp></a:sp>"
    page = page_of(word_file(P(f"<w:r><w:drawing>{slide}</w:drawing></w:r>") + P("Fee")))
    assert ([line["text"] for line in page["lines"]], page["unread_pictures"]) == (["Fee"], 1)


def test_letters_that_take_room_and_are_not_seen_leave_a_gap() -> None:
    struck = run(" 90,000 ", "<w:strike/>")
    assert rows(P("due", struck, "50,000")) == ["due 50,000"]
    assert rows(P("100", run(" x ", WHITE), "200")) == ["100 | 200"]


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


def test_a_field_whose_marks_are_hidden_still_hides_its_code() -> None:
    def mark(kind: str) -> str:
        return f'<w:r><w:rPr><w:vanish/></w:rPr><w:fldChar w:fldCharType="{kind}"/></w:r>'

    page = page_of(word_file(P("Pay", mark("begin"), " SSP 9,000", mark("end"), " now")))
    assert [line["text"] for line in page["lines"]] == ["Pay now"]
    assert page["hidden_words"] == 2


def form_field(inside: str, code: str) -> str:
    return (
        f'<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="F"/>{inside}</w:ffData>'
        f"</w:fldChar></w:r><w:r><w:instrText> {code} </w:instrText></w:r>"
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )


@pytest.mark.parametrize(
    ("chosen", "seen"),
    [
        ('<w:result w:val="1"/>', "Taxable"),
        ('<w:default w:val="1"/>', "Taxable"),
        ('<w:result w:val="0"/><w:default w:val="1"/>', "Exempt"),
        ("", "Exempt"),
        ('<w:result w:val="7"/>', "\ufffd"),
    ],
)
def test_an_old_list_to_choose_from_shows_the_chosen_entry(chosen: str, seen: str) -> None:
    entries = '<w:listEntry w:val="Exempt"/><w:listEntry w:val="Taxable"/>'
    field = form_field(f"<w:ddList>{chosen}{entries}</w:ddList>", "FORMDROPDOWN")
    assert rows(P("The trader is ", field, " for VAT")) == [f"The trader is {seen} for VAT"]


@pytest.mark.parametrize(
    ("state", "seen"),
    [
        ('<w:default w:val="1"/>', "☒"),
        ('<w:default w:val="1"/><w:checked w:val="0"/>', "☐"),
        ('<w:default w:val="0"/><w:checked/>', "☒"),
        ("", "☐"),
    ],
)
def test_an_old_box_to_tick_shows_whether_it_is_ticked(state: str, seen: str) -> None:
    field = form_field(f"<w:checkBox><w:sizeAuto/>{state}</w:checkBox>", "FORMCHECKBOX")
    assert rows(P("Paid ", field, " yes")) == [f"Paid {seen} yes"]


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


def test_only_extensions_that_word_has_are_taken() -> None:
    old = "<mc:Fallback><w:t>SSP 5,000</w:t></mc:Fallback>"
    new = '<mc:Choice xmlns:new="{}" Requires="{}"><w:t>SSP 90,000</w:t></mc:Choice>'
    office = "http://schemas.microsoft.com/office"
    for address, needs, seen in (
        (f"{office}/word/2010/wordml", "new", "SSP 90,000"),
        (f"{office}/word/2010/wordml", "new wps", "SSP 90,000"),
        (f"{office}/word/2010/wordml", "new x", "SSP 5,000"),
        (f"{office}/word/2010/wordml/other", "new", "SSP 5,000"),
        (f"{office}/none/1999/x", "new", "SSP 5,000"),
        (f"{office}/word/2010/wordml", "", "SSP 5,000"),
    ):
        page = page_of(word_file(P(either(new.format(address, needs), old))))
        found = ([line["text"] for line in page["lines"]], page["hidden_words"])
        assert found == ([seen], 1), (address, needs)


def test_a_prefix_means_what_it_means_where_it_stands() -> None:
    inner = '<w:proofErr xmlns:wps="http://example.com/unknown"/>'
    body = P(inner, either(text_box(P("SSP 5,000")), old_text_box(P("SSP 90,000"))))
    assert rows(body) == ["SSP 5,000"]


def test_the_words_of_two_branches_are_compared_in_their_order() -> None:
    shown = P("Pay account 111222333, never 444555666")
    other = P("Pay account 444555666, never 111222333")
    page = page_of(word_file(P(either(text_box(shown), old_text_box(other)))))
    assert page["hidden_words"] == 3
    assert text_in(page).rows[0].is_doubted


CHART = "http://schemas.microsoft.com/office/drawing/2015/9/8/chartex"
INK = "http://schemas.microsoft.com/office/word/2010/wordprocessingInk"
A_PICTURE = '<w:drawing><a:blip r:embed="rId5"/></w:drawing>'


@pytest.mark.parametrize(
    "drawn",
    [
        f'<mc:Choice xmlns:cx1="{CHART}" Requires="cx1"><w:drawing><cx1:chart r:id="rId9"/>'
        f"</w:drawing></mc:Choice><mc:Fallback>{A_PICTURE}</mc:Fallback>",
        f'<mc:Choice xmlns:wpi="{INK}" Requires="wpi"><w:drawing><wpi:wpi/></w:drawing>'
        f"</mc:Choice><mc:Fallback>{A_PICTURE}</mc:Fallback>",
        f'<mc:Choice xmlns:cx1="{CHART}" Requires="cx1"><w:drawing><cx1:chart r:id="rId9"/>'
        "</w:drawing></mc:Choice>",
        f'<mc:Choice Requires="wps">{A_PICTURE}</mc:Choice><mc:Fallback>{A_PICTURE}</mc:Fallback>',
    ],
    ids=["new-chart", "ink", "new-chart-alone", "both"],
)
def test_a_drawing_that_only_another_branch_has_as_a_picture_is_counted(drawn: str) -> None:
    assert page_of(word_file(P("Sales", either(drawn))))["unread_pictures"] == 1


def test_a_picture_between_two_numbers_is_a_gap() -> None:
    in_line = f"<w:r>{A_PICTURE}</w:r>"
    assert rows(P("100", in_line, "200")) == ["100 | 200"]
    assert rows(P("100", "<w:r><w:pict><v:shape/></w:pict></w:r>", "200")) == ["100 | 200"]
    assert rows(P("Stall", in_line, "14")) == ["Stall 14"]


@pytest.mark.parametrize(
    "picture",
    [
        '<w:drawing><wp:anchor><a:blip r:embed="rId5"/></wp:anchor></w:drawing>',
        '<w:pict><v:shape style="position: absolute;left:0"><v:imagedata/></v:shape></w:pict>',
    ],
)
def test_a_picture_that_floats_parts_no_number(picture: str) -> None:
    """Only its anchor stands between the letters, and nobody sees that."""
    page = page_of(word_file(P("SSP 1,2", f"<w:r>{picture}</w:r>", "50,000")))
    assert [line["text"] for line in page["lines"]] == ["SSP 1,250,000"]
    assert page["unread_pictures"] == 1


@pytest.mark.parametrize(
    "body",
    [
        '{0}<y:z xmlns:y="http://example.com/y">{1}</y:z>{0}',
        '{0}<w:p><y:z xmlns:y="http://example.com/y">{2}</y:z></w:p>{0}',
        '{0}<w:p><w:r><y:z xmlns:y="http://example.com/y"><w:t>to my account</w:t></y:z></w:r></w:p>{0}',
        '{0}<w:tbl><y:z xmlns:y="http://example.com/y"><w:tr><w:tc>{1}</w:tc></w:tr></y:z></w:tbl>{0}',
        "{0}<z>{1}</z>{0}",
    ],
    ids=["paragraph", "run", "letters", "row", "no-namespace"],
)
def test_what_stands_in_an_element_that_word_does_not_know_is_left_out(body: str) -> None:
    hidden = run("to my account")
    page = page_of(word_file(body.format(P("Pay"), P(hidden), hidden)))
    assert [line["text"] for line in page["lines"]] == ["Pay", "Pay"]
    assert page["hidden_words"] == 3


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
    formula = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    alone = f'<m:oMathPara xmlns:m="{formula}"><m:oMath/></m:oMathPara>'
    assert page_of(word_file(P("Text") + alone))["unread_pictures"] == 1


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
    styled = P("Costs", style="berschrift1")
    assert headings(bold, P(BODY), styled, styles=HEADINGS) == [("Costs", 1)]


def test_beside_a_title_bold_lines_are_still_headings() -> None:
    office, title = P(run("The office", BOLD)), P("A plan", style="Titel")
    parts = [P(run("Reasons", BOLD)), P(BODY * 3), P(run("Costs", LARGE)), P(BODY * 3)]
    found = [("A plan", 1), ("Reasons", 2), ("Costs", 1)]
    assert headings(office, title, *parts, styles=HEADINGS) == found
    with_level = HEADINGS.replace(
        '<w:name w:val="Title"/>', '<w:name w:val="Title"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr>'
    )
    assert headings(office, title, *parts, styles=with_level) == found
    styled = P("More", style="berschrift1")
    assert headings(title, *parts, styled, styles=HEADINGS) == [("A plan", 1), ("More", 1)]
    assert headings(title, styles=HEADINGS) == [("A plan", 1)]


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
        word_table(*[[""] * 50] * 50) * 5,
    ],
    ids=["rows", "letters", "no-place-to-cut", "cells", "columns", "tables", "cells-of-all"],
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


def in_versions(inside: str, depth: int) -> str:
    for _ in range(depth):
        inside = (
            f'<mc:AlternateContent><mc:Choice Requires="wps">{inside}</mc:Choice>'
            "<mc:Fallback/></mc:AlternateContent>"
        )
    return f"<w:p><w:r>{inside}</w:r></w:p>"


def many_headers(last: str = "") -> bytes:
    """Return a file with 1,900 headers that differ only in their last row."""
    names = [f"header{number}" for number in range(1_900)]
    used = "".join(f'<w:headerReference w:type="default" r:id="{name}"/>' for name in names)
    same = "<w:p><w:r><w:t>a</w:t></w:r></w:p>" * 60
    parts = {name: same + P(last or name) for name in names}
    return word_file(P("x") + f"<w:sectPr>{used}</w:sectPr>", **parts)


def long_addresses(elements: int, *, letters: int) -> bytes:
    """Return a file whose elements and attributes all stand in a namespace with a long address."""
    names = " ".join(f'q:a{number}=""' for number in range(300))
    return with_document(f'<q:d xmlns:q="{"u" * letters}">{f"<q:a {names}/>" * elements}</q:d>')


def fields_in_fields() -> bytes:
    mark = '<w:fldChar w:fldCharType="{}"/>'
    opened = mark.format("begin") + mark.format("separate")
    return word_file(f"<w:p><w:r>{opened * 100_000}{'<w:t>a</w:t>' * 250_000}</w:r></w:p>")


def styles_in_styles() -> bytes:
    styles = '<w:tblStylePr w:type="firstRow"><w:shd/></w:tblStylePr>' * 200_000
    for _ in range(95):
        styles = f"<w:style>{styles}</w:style>"
    return word_file(P("a" * 200_001), styles=styles)


def cells_in_a_style() -> bytes:
    """Return a file with a huge table in a style that rests on twenty others."""
    styles = "".join(
        f'<w:style w:type="table" w:styleId="s{number}"><w:basedOn w:val="s{number + 1}"/>'
        '<w:rPr><w:b/></w:rPr><w:tblStylePr w:type="firstRow"><w:rPr><w:b/></w:rPr></w:tblStylePr>'
        "</w:style>"
        for number in range(21)
    )
    look = '<w:tblPr><w:tblStyle w:val="s0"/><w:tblLook w:val="01E0"/></w:tblPr>'
    cells = f"<w:tr>{'<w:tc/>' * 100}</w:tr>" * 4_800
    return word_file(f"<w:tbl>{look}{cells}</w:tbl>", styles=styles)


@pytest.mark.parametrize(
    "make",
    [
        lambda: word_file(in_versions(f"<w:t>{'ab ' * 5_000_000}</w:t>", 40)),
        lambda: word_file(in_versions(f"<w:t>{'ab ' * 5_000_000}</w:t>", 3)),
        lambda: with_document(f'<d xmlns="{"u" * 10_000_000}">{"<a/>" * 400_000}</d>'),
        lambda: long_addresses(5_000, letters=1_000),
        many_headers,
        fields_in_fields,
        styles_in_styles,
        cells_in_a_style,
    ],
    ids=[
        "versions-in-versions",
        "three-versions",
        "long-address",
        "many-long-names",
        "headers",
        "fields",
        "styles",
        "cells",
    ],
)
def test_a_small_file_cannot_hold_the_reader(make: Any) -> None:
    data = make()
    assert len(data) < 1024 * 1024
    start = time.process_time()
    assert refused(data) == "too_large_to_open"
    assert time.process_time() - start < MOST_SECONDS


def test_what_is_just_within_the_limits_is_still_read() -> None:
    assert rows(in_versions("<w:t>Tax</w:t>", 3)) == ["Tax"]
    assert refused(word_file(in_versions("<w:t>Tax</w:t>", 4))) == "too_large_to_open"
    start = time.process_time()
    assert [line["text"] for line in page_of(many_headers("b"))["lines"]] == ["a"] * 60 + ["b", "x"]
    assert time.process_time() - start < MOST_SECONDS
    address = "http://example.com/" + "a" * 900
    assert rows(f'<w:p xmlns:long="{address}">{run("Tax")}</w:p>') == ["Tax"]


KIND = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def relation(name: str, kind: str, target: str) -> str:
    return f'<Relationship Id="{name}" Type="{kind}" Target="{target}"/>'


def test_a_relation_is_known_by_its_whole_address() -> None:
    word_space = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    styles = f'<w:styles xmlns:w="{word_space}">{HEADINGS}</w:styles>'
    strict = "http://purl.oclc.org/ooxml/officeDocument/relationships"
    for base, level in ((KIND, 1), (strict, 1), ("http://example.com/relationships", None)):
        data = word_file(
            P("Costs", style="berschrift1"),
            relations=relation("s", f"{base}/styles", "mine.xml"),
            more={"word/mine.xml": styles},
        )
        [row] = text_in(page_of(data)).rows
        assert row.heading == level, base


@pytest.mark.parametrize(
    "relations",
    [
        relation("a", f"{KIND}/styles", "styles.xml"),
        relation("a", f"{KIND}/settings", "x.xml") + relation("b", f"{KIND}/settings", "y.xml"),
        relation("a", f"{KIND}/theme", "x.xml") + relation("b", f"{KIND}/theme", "y.xml"),
        relation("a", f"{KIND}/footnotes", "x.xml") + relation("b", f"{KIND}/footnotes", "y.xml"),
        relation("a", f"{KIND}/endnotes", "x.xml") + relation("b", f"{KIND}/endnotes", "y.xml"),
        relation("a", f"{KIND}/image", "x.png") + relation("a", f"{KIND}/image", "y.png"),
    ],
    ids=["styles", "settings", "theme", "footnotes", "endnotes", "same-name"],
)
def test_two_parts_that_claim_the_same_place_are_refused(relations: str) -> None:
    """Each program could show another one."""
    more: dict[str, str | bytes] = {"word/x.xml": "<x/>", "word/y.xml": "<x/>"}
    data = word_file(P("SSP 5,000"), relations=relations, more=more, styles=STYLES)
    assert refused(data) == "unreadable_word_file"


def test_a_file_with_two_documents_is_refused() -> None:
    document = f"{KIND}/officeDocument"
    package = "http://schemas.openxmlformats.org/package/2006/relationships"
    both = relation("a", document, "word/document.xml") + relation("b", document, "word/b.xml")
    data = word_file(
        P("x"),
        more={"_rels/.rels": f'<Relationships xmlns="{package}">{both}</Relationships>'},
    )
    assert refused(data) == "unreadable_word_file"


def test_a_header_has_to_be_a_header() -> None:
    section = '<w:sectPr><w:headerReference w:type="default" r:id="h"/></w:sectPr>'
    data = word_file(
        P("x") + section,
        relations=relation("h", f"{KIND}/customXml", "mine.xml"),
        more={"word/mine.xml": "<x/>"},
    )
    assert refused(data) == "unreadable_word_file"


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
