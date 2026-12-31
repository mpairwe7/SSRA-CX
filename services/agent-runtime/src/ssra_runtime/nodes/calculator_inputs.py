"""Pick the stated amount a calculator may use, or name what the person still has to give.

The tax tools take PAYE and withholding amounts in SSP, PAYE pay per month, and customs values in
USD. Nothing here converts or divides a figure: a wrong currency or period is asked about.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ssra_runtime.nodes.amounts import AmountReading, StatedAmount

type AmountNeeded = Literal["AMOUNT", "SSP", "USD", "MONTHLY"]
type CalculatorType = Literal["PAYE", "WHT", "CUSTOMS_DUTY"]


@dataclass(frozen=True)
class CalculatorInput:
    """Either a usable `value`, or what is `needed` before the calculator may run."""

    value: str | None = None
    needed: AmountNeeded | None = None


def ssp_input(
    amounts: Sequence[StatedAmount], *, unreadable: bool, monthly: bool
) -> CalculatorInput:
    """Pick the SSP amount for PAYE (`monthly`) or withholding tax."""
    if unreadable or len(amounts) != 1:
        return CalculatorInput(needed="AMOUNT")
    amount = amounts[0]
    if amount.currency not in (None, "SSP"):
        return CalculatorInput(needed="SSP")
    if monthly and amount.period == "OTHER":
        return CalculatorInput(needed="MONTHLY")
    return CalculatorInput(value=amount.value)


def split_customs_amounts(
    reading: AmountReading, *, has_hs_code: bool
) -> tuple[tuple[StatedAmount, ...], tuple[StatedAmount, ...]]:
    """Separate the customs value from the salary or payment amounts in the same message."""
    customs = tuple(a for a in reading.amounts if a.is_cif) or tuple(
        a for a in reading.amounts if has_hs_code and a.currency == "USD"
    )
    return customs, tuple(a for a in reading.amounts if a not in customs)


def customs_input(
    reading: AmountReading, *, shares_message_with_tax: bool, answers_usd_request: bool = False
) -> CalculatorInput | None:
    """Pick the CIF value in USD. `None` means no value was stated, so only the rate is looked up."""
    customs, others = split_customs_amounts(reading, has_hs_code=True)
    if not customs and not shares_message_with_tax:
        customs = tuple(a for a in others if a.currency is not None or answers_usd_request)
    if reading.unreadable or len(customs) > 1:
        return CalculatorInput(needed="AMOUNT")
    if not customs:
        return None
    if customs[0].currency == "USD" or (customs[0].currency is None and answers_usd_request):
        return CalculatorInput(value=customs[0].value)
    return CalculatorInput(needed="USD")
