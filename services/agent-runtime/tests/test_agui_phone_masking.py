"""The answer stream masks a personal phone number in every form people write one."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from ssra_core import AnswerSegment
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.streaming import scrub_agui_stream_dlp, stream_agui_events
from ssra_testing import make_conversation_event


@pytest.mark.parametrize(
    "phone",
    (
        "+211.912.345.678",
        "211.912.345.678",
        "0912.345.678",
        "+211 912.345.678",
        "+211.912345678",
        "00211.912.345.678",
        "211.91.234.5678",
        "0.912.345.678",
        "+211 912 345 678",
        "0912 345 678",
        "+211912345678",
        "+211 912345678",
        "+211-912345678",
        "211912345678",
    ),
)
def test_a_personal_phone_number_is_masked(phone: str) -> None:
    assert scrub_agui_stream_dlp(f"Call {phone}. Thank you") == "Call [REDACTED_PHONE]. Thank you"


@pytest.mark.parametrize(
    "text",
    (
        "Call +211 918 806 493",
        "Call +211-918-806-493",
        "Call +211.918.806.493",
        "Call +211 912 388 318 or 0919 382 390.",
        "Call 0918.806.493",
        "Call 211.918.806.493",
        "Call +211.٩١٨.٨٠٦.٤٩٣",
        "The score is 0.912345",
        "It took 211912.345678 s",
        "It took 211.912 345.678 ms",
        "Sent at 2026-12-31T09:12:34.912345+02:00",
        "Due on 09.12.2026 at 10:30",
        "Host 127.0.0.1",
        "Host 10.211.95.100 2026",
        "Release 2026.10.1",
        "HS code 0901.21.00",
        "The fee is 1 250 000 SSP",
        "The fee is 250,000.50 SSP",
        "Trace 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        "Scam report scam_019a1111-2222-7333-8444-0912345678ab",
    ),
)
def test_official_numbers_figures_and_ids_are_shown(text: str) -> None:
    assert scrub_agui_stream_dlp(text) == text


def test_an_official_number_does_not_hide_a_personal_one() -> None:
    text = "Call +211.918.806.493 or 0912.345.678"
    assert scrub_agui_stream_dlp(text) == "Call +211.918.806.493 or [REDACTED_PHONE]"


def test_a_verified_amount_stays_readable() -> None:
    text = "The total is 157500000 SSP"
    assert scrub_agui_stream_dlp(text, allowed_currency_values=("157500000",)) == text


def _streamed_text(*segments: str) -> list[str]:
    turn = SSRAConversationRuntime().run_turn(make_conversation_event("HELP"))
    parts = [AnswerSegment(text=text, citation_ids=[]) for text in segments]
    turn = turn.model_copy(update={"answer": turn.answer.model_copy(update={"segments": parts})})

    async def collect() -> list[str]:
        return [event async for event in stream_agui_events(turn)]

    events = [json.loads(event.split("data: ", 1)[1]) for event in asyncio.run(collect())]
    return [event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"]


def test_a_phone_number_split_over_two_parts_is_masked() -> None:
    assert _streamed_text("Call +211.912.", "345.678 today") == ["Call [REDACTED_PHONE] today"]
    assert _streamed_text("Call 0912.345.678", " today") == ["Call [REDACTED_PHONE]", " today"]


@pytest.mark.parametrize(
    "unit", ("211.9", "211.912.", "+211.", "+211.918.", "0.91.", "0912.345.", "0918.806.493 ")
)
def test_masking_time_grows_linearly_with_a_long_answer(unit: str) -> None:
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    scrub_agui_stream_dlp(text)
    assert time.perf_counter() - started < 10
