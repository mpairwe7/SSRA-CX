"""The measure itself: it must not call a right value wrong, nor a cut number right."""

import measure
import pytest

FEES = "FINANCIAL_Act_FY_2023_2024_MAIL_97b32cab38.pdf"


def test_the_key_keeps_the_columns_of_a_table_apart() -> None:
    """Page 145 has `SSP 25` in one column and `100` in another, with one space in the PDF's text."""
    stated = measure.render(measure.CORPUS / FEES, 145)[1]
    assert "SSP 25\t100" in stated
    assert measure.stands_in("SSP 25", stated)


def test_the_key_has_no_text_from_outside_the_page() -> None:
    """The running head of this page stands a second time where no reader can see it."""
    act = "TAXATION_ACT_2021_R_E_CONSOLIDATED_f4f9ed8876.pdf"
    assert measure.render(measure.CORPUS / act, 36)[1].count("2009 R.E. 2021") == 1


@pytest.mark.parametrize(
    ("value", "stated"),
    [
        ("SSP 1", "pay SSP 1 250 000 now"),
        ("SSP 1", "pay SSP 1,250"),
        ("2%", "a rate of 12%"),
        ("2%", "a rate of 1.2%"),
        ("SSP 25", "SSP\t100"),
    ],
)
def test_a_piece_of_a_number_is_not_the_value(value: str, stated: str) -> None:
    assert not measure.stands_in(value, stated)
