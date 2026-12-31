"""Names are masked in logs and model prompts, and kept in what an officer reads."""

from __future__ import annotations

import time

import pytest
from ssra_security import redact_for_logs_and_models, redact_pii
from ssra_security.names import mask_names


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        (
            "My name is Deng Akol, how do I pay PAYE?",
            "My name is [REDACTED_NAME], how do I pay PAYE?",
        ),
        ("اسمي دينق أكول وأريد رقم ضريبي", "اسمي [REDACTED_NAME] وأريد رقم ضريبي"),
        ("isim tayi Lado Wani, ana aju TIN", "isim tayi [REDACTED_NAME], ana aju TIN"),
        ("my    name \t  is      Deng     Akol, hello", "my name is [REDACTED_NAME], hello"),
        ("اسمي      دينق أكول", "اسمي [REDACTED_NAME]"),
        ("استفسار بمعاملة زكريا", "استفسار بمعاملة [REDACTED_NAME]"),
        ("وملف زكريا، وين وصل؟", "وملف [REDACTED_NAME]، وين وصل؟"),
    ],
)
def test_an_introduced_name_is_masked(text: str, masked: str) -> None:
    assert redact_for_logs_and_models(text) == masked


@pytest.mark.parametrize(
    "text",
    [
        "I am a trader in Juba, do I need a TIN?",
        "I am both employed and self-employed. How do I pay tax?",
        "It's sunday, is the office open?",
        "This is urgent, the portal is closed",
        "What does Section 74 of the Taxation Act say?",
        "أنا تاجر في جوبا",
        "ana tajir fi Juba",
        "What is the duty on goods imported from DR Congo?",
        "Is there a Grace Period for paying VAT?",
        "I AM OPENING A SHOP IN JUBA",
        "call me tomorrow about the penalty",
        "ana jib hajat min Uganda",
        "ما هي المعاملة الضريبية للإيجار؟",
        "كيف أقدم ملف الإقرار الشهري؟",
        "ما هي معاملة الأرباح الرأسمالية؟",
    ],
)
def test_ordinary_words_after_the_same_cues_stay(text: str) -> None:
    assert redact_for_logs_and_models(text) == text


def test_a_complaint_still_says_whom_it_is_about() -> None:
    complaint = "An officer called Deng Akol asked me for cash. My TIN is 100200123"
    for_officer = redact_pii(complaint).redacted_text
    assert "Deng Akol" in for_officer
    assert "100200123" not in for_officer
    for_logs = redact_for_logs_and_models(complaint)
    assert "Deng" not in for_logs
    assert "100200123" not in for_logs


@pytest.mark.parametrize(
    "unit", ["my name is ", "Deng Akol ", "I am ", "اسمي ", "ana ", "name: ", " "]
)
def test_the_longest_message_is_masked_quickly(unit: str) -> None:
    started = time.perf_counter()
    redact_for_logs_and_models((unit * 4096)[:4096])
    assert time.perf_counter() - started < 0.5


# Tool arguments in the audit log have no such limit.
@pytest.mark.parametrize(
    ("start", "unit"),
    [
        ("i", " "),
        ("my name", " "),
        ("name", "\t"),
        ("اسمي", " "),
        ("", "a"),
        ("", "a-"),
        ("", "معامله"),
    ],
)
def test_a_long_repeated_text_is_masked_quickly(start: str, unit: str) -> None:
    started = time.perf_counter()
    mask_names(start + unit * 100_000)
    assert time.perf_counter() - started < 1.0
