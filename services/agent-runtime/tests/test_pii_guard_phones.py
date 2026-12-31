"""An answer that contains a personal phone number is stopped, in every form people write one."""

from __future__ import annotations

import time

import pytest
from ssra_runtime.guardrails.pii import verify_no_cross_subject_or_unmasked_pii

_PHONE_REASON = "Output contains an unmasked personal +211 South Sudan phone number"
_ARABIC_INDIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


@pytest.mark.parametrize(
    "phone",
    [
        "+211.912.345.678",
        "+211.912345678",
        "00211.912.345.678",
        "211.912.345.678",
        "211 912.345.678",
        "211.91.234.5678",
        "0912.345.678",
        "0.912.345.678",
        "091.234.5678",
        "0912.34.56.78",
        "091.23.45.678",
        "+211912345678",
        "+211 912 345 678",
        "+211 (0)912 345 678",
        "+211\u2013912\u2013345\u2013678",
        "00211912345678",
        "211912345678",
        "211 912 345 678",
        "211-91-234-5678",
        "0912345678",
        "0912\t345\t678",
        "091 23 45 678",
    ],
)
def test_personal_phone_number_stops_the_answer(phone: str) -> None:
    for written in (phone, phone.translate(_ARABIC_INDIC_DIGITS)):
        for text in (f"Call {written}", f"Call {written}. Thank you", f"اتصل على {written} شكرا"):
            res = verify_no_cross_subject_or_unmasked_pii(text)
            assert (res.passed, res.reason) == (False, _PHONE_REASON), text


@pytest.mark.parametrize(
    "text",
    [
        "Call +211 918806493",
        "Call +211-918-806-493",
        "Call +211.918.806.493",
        "Call +211.918806493",
        "Call +211 912.388.318 or +211.919.382.390.",
        "Call +211.917.803.637, +211.921.058.043",
        "Call 00211 918 806 493",
        "Call 00211.918806493",
        "Call 211.918.806.493",
        "Call 211918806493",
        "Call 0918 806 493",
        "Call 0918.806.493",
        "Call 0918806493",
        "اتصل على ٠٩١٨.٨٠٦.٤٩٣",
        "The fee is 1 250 000 SSP",
        "The fee is 250,000.50 SSP",
        "Due on 09.12.2026 at 10:30",
        "See section 1.50 of release 2026.10.1",
        "HS 2710.19.45 and HS 0901.21.00",
        "Host 192.168.100.200",
        "The rate is 0.912 and the total 211912.3456",
    ],
)
def test_official_numbers_and_figures_pass(text: str) -> None:
    assert verify_no_cross_subject_or_unmasked_pii(text).passed is True


@pytest.mark.parametrize(
    "text",
    [
        "Call +211.918.806.493 or 0912.345.678",
        "Call 0912.345.678 or +211.918.806.493",
        "0912 345 211 918 806 493",
        "0918.806.494",
    ],
)
def test_official_number_does_not_hide_a_personal_one(text: str) -> None:
    res = verify_no_cross_subject_or_unmasked_pii(text)
    assert (res.passed, res.reason) == (False, _PHONE_REASON)


@pytest.mark.parametrize(
    "text",
    [
        "TIN 918806493",
        "TIN 100-200-0918 806 493",
        "TIN 0918806493",
        "TIN 211918806493",
        "Your TIN is 0918 806 493",
        "0918806493 is your TIN",
    ],
)
def test_official_number_does_not_hide_a_tin(text: str) -> None:
    assert verify_no_cross_subject_or_unmasked_pii(text).passed is False


def test_only_a_verified_amount_may_look_like_a_phone_number() -> None:
    def passes(text: str, *verified: str) -> bool:
        return verify_no_cross_subject_or_unmasked_pii(
            text, allowed_currency_values=verified
        ).passed

    assert passes("The total is 211912345678 SSP", "211912345678")
    assert not passes("The total is 211912345678 SSP", "5000")
    assert not passes("Call +211912345678 SSP", "211912345678")
    assert not passes("Call +211.912345678 SSP", "912345678")
    assert not passes("Call 0903456789 SSP", "903456789")


@pytest.mark.parametrize(
    "unit",
    ["211.9", "211.91.234.", "+211.", "+211.918.", "0.91.", "0912.345.", "0918.806.493 ", "211 "],
)
def test_guard_time_grows_linearly_with_hostile_output(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    verify_no_cross_subject_or_unmasked_pii(text)
    assert time.perf_counter() - started < 10
