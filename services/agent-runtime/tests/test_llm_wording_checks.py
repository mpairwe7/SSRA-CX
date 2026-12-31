"""Wording checks on model-phrased answers: dropped negations, bare yes/no answers, bare domains.

Every evidence text here is synthetic test data, not a statement of South Sudan tax law.
"""

from __future__ import annotations

import time

import pytest
from ssra_core import LocaleCode
from ssra_runtime.nodes.llm_compose import check_model_reply

_EVIDENCE = (
    "Taxpayers must never pay cash or transfer funds to an individual collector's personal bank "
    "or mobile-money account. Payments go to the designated bank with a payment advice."
)
# Synthetic: "Taxpayers must not pay cash or transfer money to the collector's personal account.
# Payments are settled at the approved bank with a payment advice."
_EVIDENCE_AR = (
    "لا يجوز للمكلفين دفع النقود أو تحويل الأموال إلى الحساب الشخصي للمحصل. "
    "تُسدد المدفوعات في البنك المعتمد بموجب إشعار الدفع."
)


@pytest.mark.parametrize(
    "reply",
    [
        "Taxpayers must never pay cash or transfer funds to a collector's personal bank or "
        "mobile-money account. Payments go to the designated bank with a payment advice.",
        "Payments go to the designated bank with a payment advice.",
        "Never transfer funds to a collector's personal account.",
        _EVIDENCE,
    ],
)
def test_faithful_rephrase_passes(reply: str) -> None:
    assert check_model_reply(reply, evidence=_EVIDENCE) is None


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (
            "Yes. Taxpayers pay cash or transfer funds to an individual collector's personal bank "
            "or mobile-money account.",
            "UNSUPPORTED_ANSWER_WORD",
        ),
        (
            "Taxpayers pay cash or transfer funds to an individual collector's personal bank or "
            "mobile-money account.",
            "DROPPED_NEGATION",
        ),
        # One faithful sentence does not cover for another that lost its negation.
        (
            "Taxpayers must never pay cash. Transfer funds to a collector's personal account.",
            "DROPPED_NEGATION",
        ),
        ("Taxpayers must never pay cash\nTransfer funds to a collector.", "DROPPED_NEGATION"),
        # A single term taken from the prohibition is enough.
        (
            "Payments go to the designated bank with a payment advice or to a collector.",
            "DROPPED_NEGATION",
        ),
        # The added-negation rule compares exact words: "not" is not in this evidence.
        (
            "Taxpayers must not pay cash to a collector's personal bank account.",
            "UNSUPPORTED_NEGATION",
        ),
        ("Yes.", "UNSUPPORTED_ANSWER_WORD"),
        ("**Yes**, payments go to the designated bank.", "UNSUPPORTED_ANSWER_WORD"),
        ("No, payments go to the designated bank with a payment advice.", "UNSUPPORTED_NEGATION"),
        ("You can do it.", "NO_CONTENT_WORDS"),
    ],
)
def test_reversed_or_empty_reply_is_rejected(reply: str, reason: str) -> None:
    assert check_model_reply(reply, evidence=_EVIDENCE) == reason


def test_negation_may_use_another_negation_word_of_the_evidence() -> None:
    evidence = "Collectors do not accept cash. Taxpayers must never transfer funds to a collector."
    reply = "Taxpayers must not transfer funds to a collector."
    assert check_model_reply(reply, evidence=evidence) is None


def test_prohibition_words_count_as_negations() -> None:
    evidence = "Manual cash payments to officers are strictly prohibited. Use the bank."
    assert check_model_reply(evidence, evidence=evidence) is None
    dropped = "Manual cash payments go to officers."
    assert check_model_reply(dropped, evidence=evidence) == "DROPPED_NEGATION"
    added = "Payments to the designated bank are prohibited."
    assert check_model_reply(added, evidence=_EVIDENCE) == "UNSUPPORTED_NEGATION"


def test_yes_or_no_is_kept_only_when_the_evidence_opens_the_same_way() -> None:
    assert check_model_reply("Yes, visitors register.", evidence="Yes, visitors register.") is None
    evidence = "No visitor may register twice."
    assert check_model_reply("No visitor may register twice.", evidence=evidence) is None
    answer = "No, visitor may register twice."
    assert check_model_reply(answer, evidence=evidence) == "UNSUPPORTED_ANSWER_WORD"


@pytest.mark.parametrize(
    ("evidence", "reply", "reason"),
    [
        # A sentence wholly found in a sentence without negation is not a reversal.
        (
            "Returns are filed monthly. Returns are not filed weekly.",
            "Returns are filed monthly.",
            None,
        ),
        # Terms that also occur elsewhere, recombined into the prohibited act.
        (
            "Deposit cash at the bank. Collectors issue receipts. Never hand cash to collectors.",
            "Cash goes to collectors at the bank; collectors issue receipts.",
            "DROPPED_NEGATION",
        ),
        # The negation before a list covers each item, and a wrapped line is one sentence.
        ("Never: (1) hand over cash; (2) share codes.", "Share codes.", "DROPPED_NEGATION"),
        ("Visitors must never\nshare codes.", "Visitors share codes.", "DROPPED_NEGATION"),
        # A negation in one list item does not reach the items after it.
        (
            "Rules: (1) staff never guess rates; (2) visitors register online: use the portal.",
            "Visitors register online.",
            None,
        ),
        # A reply of short words is measured on those words.
        ("The fee is SSP 5,000.", "Fee: 5000 SSP.", None),
        ("The fee is SSP 5,000.", "Tax due.", "UNSUPPORTED_CLAIM"),
        ("Visitors must never share codes.", "Never.", "NO_CONTENT_WORDS"),
        # "No." before a number is an abbreviation, not a negation.
        (
            "Under Circular No. 7 visitors register online.",
            "Under the circular visitors register online.",
            None,
        ),
    ],
)
def test_which_evidence_sentence_is_negated(evidence: str, reply: str, reason: str | None) -> None:
    assert check_model_reply(reply, evidence=evidence) == reason


@pytest.mark.parametrize(
    "address",
    [
        "www.etax-nra.net",
        "etax-nra.net",
        "ETAX-NRA.NET",
        "Etax-Nra.Net",
        "etax-nra.net/pay",
        "etax.nra.gov.ss.evil.net",
        "etax.nra.gov.ss@evil.net",
        "https://etax.nra.gov.ss:x@evil.net",
        "https://evil.net#etax.nra.gov.ss",
        "https://etax.nra.gov.ss.evil.net",
        "nra.gov.ss",
    ],
)
def test_untraced_address_is_rejected(address: str) -> None:
    reply = f"Payments go to the designated bank at {address} with a payment advice."
    assert check_model_reply(reply, evidence=_EVIDENCE) == "UNTRACED_URL"


@pytest.mark.parametrize(
    "address",
    [
        "etax.nra.gov.ss",
        "ETAX.NRA.GOV.SS",
        "etax.nra.gov.ss/pay",
        "etax.nra.gov.ss#help",
        "etax.nra.gov.ss?lang=en",
        "https://etax.nra.gov.ss#help",
        "customs.eservices.gov.ss",
    ],
)
def test_bare_official_host_passes(address: str) -> None:
    reply = f"Payments go to the designated bank with a payment advice: {address}."
    assert check_model_reply(reply, evidence=_EVIDENCE) is None


def test_bare_address_from_the_evidence_passes() -> None:
    evidence = "Check a certificate at https://tools.example.org/check or on help.example.org."
    for address in ("tools.example.org", "tools.example.org/check", "help.example.org"):
        reply = f"Check a certificate at {address}."
        assert check_model_reply(reply, evidence=evidence) is None
    other_page = "Check a certificate at tools.example.org/login."
    assert check_model_reply(other_page, evidence=evidence) == "UNTRACED_URL"


@pytest.mark.parametrize(
    "fragment",
    [
        "e.g. payment advice",
        "i.e. the bank",
        "2009.The bank",
        "advice.Payments",
        "2.5",
        "1.21-1.22",
    ],
)
def test_text_with_dots_is_not_an_address(fragment: str) -> None:
    evidence = f"{_EVIDENCE} The advice of 2009 lists 2.5 and 1.21-1.22."
    reply = f"Payments go to the designated bank with a payment advice, {fragment}."
    assert check_model_reply(reply, evidence=evidence) is None


@pytest.mark.parametrize(
    "reply",
    [
        _EVIDENCE_AR,
        "لا يجوز للمكلفين دفع النقود إلى الحساب الشخصي للمحصل.",
        "تسدد المدفوعات في البنك المعتمد بموجب إشعار الدفع.",
        "تسدد المدفوعات في البنك المعتمد بموجب إشعار الدفع etax.nra.gov.ss.",
    ],
)
def test_arabic_faithful_rephrase_passes(reply: str) -> None:
    assert check_model_reply(reply, evidence=_EVIDENCE_AR, locale=LocaleCode.AR) is None


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("يجوز للمكلفين دفع النقود إلى الحساب الشخصي للمحصل.", "DROPPED_NEGATION"),
        ("نعم.", "UNSUPPORTED_ANSWER_WORD"),
        ("نعم، تسدد المدفوعات في البنك المعتمد.", "UNSUPPORTED_ANSWER_WORD"),
        # "لا" as the answer "no", with and without a comma, is not the particle of "لا يجوز".
        ("لا، يجوز للمكلفين دفع النقود إلى المحصل.", "UNSUPPORTED_ANSWER_WORD"),
        ("لا تسدد المدفوعات في البنك المعتمد.", "UNSUPPORTED_ANSWER_WORD"),
        ("لا.", "UNSUPPORTED_ANSWER_WORD"),
        ("في من عن", "NO_CONTENT_WORDS"),
        ("ليس على المكلفين دفع النقود.", "UNSUPPORTED_NEGATION"),
        ("تسدد المدفوعات في البنك المعتمد www.etax-nra.net.", "UNTRACED_URL"),
    ],
)
def test_arabic_reversed_or_empty_reply_is_rejected(reply: str, reason: str) -> None:
    assert check_model_reply(reply, evidence=_EVIDENCE_AR, locale=LocaleCode.AR) == reason


def test_an_arabic_no_is_kept_only_when_the_evidence_opens_the_same_way() -> None:
    """Synthetic: "No, visitors register through the portal."."""
    evidence = "لا، يسجل الزوار عبر البوابة."
    assert check_model_reply(evidence, evidence=evidence, locale=LocaleCode.AR) is None
    particle = "لا يسجل الزوار عبر البوابة."
    assert (
        check_model_reply(evidence, evidence=particle, locale=LocaleCode.AR)
        == "UNSUPPORTED_ANSWER_WORD"
    )


@pytest.mark.parametrize(
    ("evidence", "faithful", "reversed_reply"),
    [
        (
            "No, you must not pay cash to the collector.",
            "No, you must not pay cash to the collector.",
            "No, you must pay cash to the collector.",
        ),
        (
            "Use the bank. No, you must not pay cash to the collector.",
            "Use the bank. No, you must not pay cash to the collector.",
            "Use the bank. No, you must pay cash to the collector.",
        ),
        (
            "No, visitors register through the portal.",
            "No, visitors register through the portal.",
            "No, no visitors register through the portal.",
        ),
        (
            "لا، لا يجوز دفع النقود للمحصل.",
            "لا، لا يجوز دفع النقود للمحصل.",
            "لا، يجوز دفع النقود للمحصل.",
        ),
        ("لا، لا يجوز دفع النقود للمحصل.", "لا يجوز دفع النقود للمحصل.", "يجوز دفع النقود للمحصل."),
        (
            "لا، يسجل الزوار عبر البوابة.",
            "لا، يسجل الزوار عبر البوابة.",
            "لا يسجل الزوار عبر البوابة.",
        ),
        (
            "لا، يسجل الزوار عبر البوابة.",
            "لا، يسجل الزوار عبر البوابة.",
            "لا، لا يسجل الزوار عبر البوابة.",
        ),
        (
            "لا، يسجل الزوار عبر البوابة. لا يجوز دفع النقود للمحصل.",
            "لا يجوز دفع النقود للمحصل.",
            "لا يسجل الزوار عبر البوابة.",
        ),
    ],
)
def test_the_answer_no_does_not_count_as_the_negation_of_the_sentence(
    evidence: str, faithful: str, reversed_reply: str
) -> None:
    locale = LocaleCode.EN if evidence.isascii() else LocaleCode.AR
    assert check_model_reply(faithful, evidence=evidence, locale=locale) is None
    assert check_model_reply(reversed_reply, evidence=evidence, locale=locale) in {
        "DROPPED_NEGATION",
        "UNSUPPORTED_NEGATION",
        "UNSUPPORTED_ANSWER_WORD",
    }


@pytest.mark.parametrize(
    "evidence",
    (
        "No, visitors register online. You must not pay cash.",
        "You must not pay cash. No, visitors register online.",
        "لا، يسجل الزوار عبر البوابة. لا يجوز دفع النقود للمحصل.",
    ),
)
def test_a_prohibition_in_the_next_sentence_does_not_reject_a_faithful_reply(evidence: str) -> None:
    locale = LocaleCode.EN if evidence.isascii() else LocaleCode.AR
    assert check_model_reply(evidence, evidence=evidence, locale=locale) is None


def test_a_reply_that_leaves_out_the_answer_no_is_rejected() -> None:
    """ "No, cash to officers." loses its meaning without the first word, so this side stays strict."""
    evidence = "No, visitors register through the portal."
    reply = "Visitors register through the portal."
    assert check_model_reply(reply, evidence=evidence) == "DROPPED_NEGATION"


def test_arabic_negation_joined_to_a_conjunction() -> None:
    """Synthetic: "The number is issued free and it is not permitted to share it with others."."""
    evidence = "يصدر الرقم مجانا ولا يجوز مشاركة الرقم مع الآخرين."
    kept = "لا يجوز مشاركة الرقم مع الآخرين."
    assert check_model_reply(kept, evidence=evidence, locale=LocaleCode.AR) is None
    dropped = "يجوز مشاركة الرقم مع الآخرين."
    assert check_model_reply(dropped, evidence=evidence, locale=LocaleCode.AR) == "DROPPED_NEGATION"


@pytest.mark.parametrize("unit", ("1.", "a.", "a-.", "_."))
def test_the_check_of_a_hostile_reply_is_quick(unit: str) -> None:
    started = time.perf_counter()
    check_model_reply(unit * 5_000, evidence=_EVIDENCE)
    assert time.perf_counter() - started < 1


def test_an_address_with_many_labels_is_still_refused() -> None:
    reply = f"{_EVIDENCE} See {'a.' * 12}example.com for more."
    assert check_model_reply(reply, evidence=_EVIDENCE) == "UNTRACED_URL"
