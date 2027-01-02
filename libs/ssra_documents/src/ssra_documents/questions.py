"""Answers a question about attached files with the rows that are printed in them (ADR-061, ADR-063).

The rules compare words. No model takes part, so nothing in a file can act as an instruction, and the
answer says nothing of its own: it has quotes, closed words and the doubts of the reading. A question
that no row answers gets "not found", because a wrong quote looks like a right one.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from enum import StrEnum
from itertools import takewhile
from typing import Annotated, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from ssra_documents.asking import (
    AN_AUTHORITY,
    COMPARES,
    EVERY_VALUE,
    MAYBE_GENUINE,
    OF_A_SENDER,
    OVERVIEW,
    SAYS_NOTHING_SHARED,
    SUBJECT,
    SURELY_GENUINE,
    TAX_NAMES,
    WHETHER_TO_PAY,
    WHICH_IS_GENUINE,
    Ask,
    PaperName,
    Question,
    Term,
    understand,
    word_set,
)
from ssra_documents.fields import SUPPORTED_LANGUAGES
from ssra_documents.papers import Paper, Row, is_label_of
from ssra_documents.text import MAX_QUOTE, DocumentText, QuotedValue
from ssra_documents.words import stem

MAX_FILES = 3
MAX_QUOTES = 12
_QUOTES_OF_AN_OVERVIEW = 8
_LEAST_HEADINGS_OF_AN_OUTLINE = 3
_MOST_ROWS_OF_A_FORM = 40

# How much of the question a row must have, and how near it must come to the best row.
_LEAST_SCORE = 0.45
_LEAST_SCORE_OF_OTHERS = 0.6
_LEAST_OF_BEST = 0.75


class AnswerKind(StrEnum):
    OVERVIEW = "overview"
    FOUND = "found"
    COMPARED = "compared"
    GENUINE = "genuine"
    """It never says yes or no. The quotes are what a person can check."""
    NOT_FOUND = "not_found"


class About(StrEnum):
    """Whom the question is for: the file alone, the file and SSRA, or SSRA alone."""

    PAPER = "paper"
    BOTH = "both"
    SSRA = "ssra"


class PaperWarning(StrEnum):
    DO_NOT_PAY = "do_not_pay"
    ASKS_FOR_CASH = "asks_for_cash"
    NAMES_A_PHONE = "names_a_phone"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Quote(_Strict):
    """A printed row of one file, unchanged."""

    file: Annotated[int, Field(ge=0, lt=MAX_FILES)]
    page: int
    text: Annotated[str, Field(min_length=1, max_length=MAX_QUOTE)]
    is_heading: bool
    """Whether it names a part of the file, by the style of a Word file or by large print."""
    is_doubted: bool
    values: list[QuotedValue]


class NamedPaper(_Strict):
    """What a file calls itself at its top, with the row that says so."""

    file: Annotated[int, Field(ge=0, lt=MAX_FILES)]
    document: PaperName
    quote: Quote


class DocumentAnswer(_Strict):
    kind: AnswerKind
    about: About
    looks_like: Annotated[list[NamedPaper], Field(max_length=MAX_FILES)]
    quotes: Annotated[list[Quote], Field(max_length=MAX_QUOTES)]
    more: bool
    """Whether the files have more rows that fit the question."""
    warnings: list[PaperWarning]


_VALUES = frozenset({Ask.AMOUNT, Ask.COUNT, Ask.DATE, Ask.RATE})
_IDENTITIES = frozenset({Ask.TIN, Ask.ACCOUNT, Ask.PHONE, Ask.REFERENCE})
_ACTIONS = word_set(
    "please must kindly required requested shall should send submit bring provide يرجى الرجاء يجب عليك "
    "أرسل ادفع حول أحضر lazim rasul adfa jib"
)
_CLOSINGS = word_set("faithfully sincerely regards")
_OF_A_SENDER = {stem(word) for word in OF_A_SENDER}


class _Found(NamedTuple):
    score: float
    rows: tuple[Row, ...]
    """The row that answers, with the next one if the value stands there."""


def _match(term: Term, row: Row) -> float:
    if not term.meanings.isdisjoint(row.meanings):
        return 1
    return 0.7 if not term.nearly.isdisjoint(row.meanings) else 0


def _weights(terms: Sequence[Term], rows: Sequence[Row]) -> dict[Term, float]:
    """Give each term its weight: a word that few rows have says more about the row that is meant."""
    has_rare = any(not term.is_common for term in terms)
    weights: dict[Term, float] = {}
    missing: list[Term] = []
    for term in terms:
        having = sum(_match(term, row) > 0 for row in rows)
        weight = math.log(1 + len(rows) / (1 + having))
        weights[term] = weight * (0.25 if has_rare and term.is_common else 1)
        if not having:
            missing.append(term)
    # People also write words that no paper has, such as "my friend told me". However many they are,
    # together they weigh little more than one word that the paper has.
    most = 1.2 * max((w for term, w in weights.items() if term not in missing), default=0)
    lost = sum(weights[term] for term in missing)
    return {
        term: weight * min(0.4, most / lost) if term in missing else weight
        for term, weight in weights.items()
    }


def _share(row: Row, header: Row | None, weights: dict[Term, float]) -> float:
    """Return how much of the question the row has. Common words alone are no match.

    In a table the names of the columns help: "the unit price of the books".
    """
    matches = {term: _match(term, row) for term in weights}
    rare = [match for term, match in matches.items() if not term.is_common]
    if rare and not any(rare):
        return 0
    if header is not None:
        matches = {term: match or 0.7 * _match(term, header) for term, match in matches.items()}
    return sum(weights[term] * match for term, match in matches.items()) / sum(weights.values())


def _with_value(paper: Paper, row: Row, asks: frozenset[Ask]) -> tuple[float, tuple[Row, ...]]:
    """Say how well a row, or a label with the short row below it, answers what is asked for."""
    after = paper.after(row)
    is_label = is_label_of(row, after)
    if not asks:
        if is_label and after is not None and row.printed.text.endswith(":"):
            return 1, (row, after)
        return 1, (row,)
    if fit := row.fits_any(asks):
        return fit, (row,)
    if is_label and after is not None:
        return 0.9 * after.fits_any(asks), (row, after)
    return 0, (row,)


def _rows_by_words(
    question: Question, papers: Sequence[Paper], *, is_about_file: bool
) -> list[_Found]:
    weights = _weights(question.terms, [row for paper in papers for row in paper.rows])
    if not any(weights.values()):
        return []
    asks = question.asks & _VALUES
    # A question that does not name the file has to fit better, and so has "how much tax did I pay?",
    # where a row with one of two common words has the amount of something else.
    is_strict = not is_about_file or (bool(asks) and not question.rare_terms)
    least = _LEAST_SCORE_OF_OTHERS if is_strict else _LEAST_SCORE
    found: list[_Found] = []
    for paper in papers:
        title = paper.title
        for row in paper.rows:
            share = _share(row, paper.header_of(row), weights)
            if not share:
                continue
            fit, rows = _with_value(paper, row, asks)
            # A title has the words of many questions and answers few.
            score = share * fit * (0.5 if row is title else 1)
            if score >= least:
                found.append(_Found(score, rows))
    best = max((one.score for one in found), default=0)
    return [one for one in found if one.score >= _LEAST_OF_BEST * best]


def _rows_by_identity(question: Question, papers: Sequence[Paper]) -> list[_Found]:
    """Return the rows with a number such as that of an account, if the question asks for one."""
    if question.speaks_of_ssra and not question.names_paper:
        # An account in a file of a visitor must never look like the one of SSRA.
        return []
    asks = question.asks & _IDENTITIES
    names = {f"={ask}" for ask in asks} | {"=number"}
    rare = [term for term in question.rare_terms if term.meanings.isdisjoint(names)]
    fitting: list[tuple[Paper, _Found]] = []
    for paper in papers:
        for row in paper.rows:
            fit, rows = _with_value(paper, row, asks)
            if fit and (row.fits_any(asks) or not row.meanings.isdisjoint(names)):
                fitting.append((paper, _Found(fit, rows)))
    with_rare = [
        found
        for _, found in fitting
        if any(not t.meanings.isdisjoint(row.meanings) for t in rare for row in found.rows)
    ]
    if with_rare:
        return with_rare
    if rare and question.asks_rule and not question.names_paper:
        # "How do I register for a TIN?" wants no TIN.
        return []
    if asks == frozenset({Ask.REFERENCE}) and question.papers:
        # The number of a receipt is no answer to a question for the number of an invoice.
        return [
            found
            for paper, found in fitting
            if paper.name is not None and paper.name[0] in question.papers
        ]
    return [found for _, found in fitting]


def _rows_of_a_bare_question(
    question: Question, papers: Sequence[Paper]
) -> tuple[list[_Found], bool]:
    """Return the rows for "how much?" and "when?", and whether others have such a value too.

    For "how much?" these are the totals, if the files have any. "Which amounts?" wants them all.
    """
    asks = question.asks & _VALUES
    fitting = [(row.fits_any(asks), row) for paper in papers for row in paper.rows]
    best = max((fit for fit, _ in fitting), default=0)
    # "Which month is it for?" can be answered by "March 2026", which is no whole date.
    least = 0.8 if Ask.DATE in asks else best
    rows = [row for fit, row in fitting if fit and fit >= least]
    if Ask.AMOUNT in asks and not question.has(EVERY_VALUE):
        totals = [row for row in rows if "=total" in row.meanings]
        return [_Found(1, (row,)) for row in totals or rows], 0 < len(totals) < len(rows)
    return [_Found(1, (row,)) for row in rows], False


def _rows_about_the_sender(paper: Paper) -> list[Row]:
    top = [row for row in paper.rows[:3] if row is not paper.title and not row.has_digit][:1]
    signed: list[Row] = []
    for row in paper.rows:
        if "=signature" in row.meanings or not _CLOSINGS.isdisjoint(row.words):
            after = paper.after(row)
            signed += [row, after] if after is not None else [row]
    return [*top, *signed]


def _rows_with_actions(paper: Paper) -> list[Row]:
    return [
        row
        for row in paper.rows
        if not _ACTIONS.isdisjoint(row.words) or (row.words and row.words[0] in {"pay", "ادفع"})
    ]


def _search(
    question: Question, papers: Sequence[Paper], *, is_about_file: bool
) -> tuple[list[_Found], bool]:
    """Return the rows that answer the question, and whether the files have more that fits."""
    asks = question.asks
    if asks & _IDENTITIES and not asks & _VALUES:
        return _rows_by_identity(question, papers), False
    if Ask.ISSUER in asks:
        rows = [row for paper in papers for row in _rows_about_the_sender(paper)]
        return [_Found(1, (row,)) for row in rows], False
    means_total = question.terms and all(term.meanings <= {"=amount"} for term in question.terms)
    if means_total or (question.is_bare and question.has(EVERY_VALUE)):
        # "Is the amount right?" means the total, and not the row with the word "amount".
        return _rows_of_a_bare_question(question, papers)
    if Ask.PAYMENT in asks and not question.rare_terms:
        rows = [
            row
            for paper in papers
            for row in paper.rows
            if row in paper.rows_that_ask_for_cash
            or row.has_account
            or (row is not paper.title and not row.meanings.isdisjoint({"=pay", "=bank"}))
        ]
        return [_Found(1, (row,)) for row in rows], False
    if Ask.ACTION in asks and not question.rare_terms:
        rows = [row for paper in papers for row in _rows_with_actions(paper)]
        return [_Found(1, (row,)) for row in rows], False
    found = _rows_by_words(question, papers, is_about_file=is_about_file) if question.terms else []
    if not found and question.is_bare and asks & _VALUES:
        return _rows_of_a_bare_question(question, papers)
    return found, False


def _headings_of(paper: Paper) -> list[Row]:
    """Return the headings, the main parts first, if the paper has an outline of its own.

    A receipt or a notice has everything in known places, and those are shown. A long contract is a
    known paper too, but its headings say more. Large print above the first text is a letterhead.
    """
    headings = [row for row in paper.rows if row.printed.heading is not None]
    above = sum(1 for _ in takewhile(lambda row: row.printed.heading is not None, paper.rows))
    is_form = paper.name is not None and len(paper.rows) <= _MOST_ROWS_OF_A_FORM
    if is_form or len(headings) - max(above - 1, 0) < _LEAST_HEADINGS_OF_AN_OUTLINE:
        return []
    return sorted(headings, key=lambda row: (row.printed.heading or 0, row.place))


def _key_rows(paper: Paper, *, most: int, to_check: bool = False) -> list[Row]:
    """Return the rows that say most about a paper, the most important first.

    With `to_check` these are the rows that show whether it may be real: who wrote it, its numbers, and
    where the money should go.
    """
    rows = paper.rows
    title = [paper.name[1]] if paper.name else []
    amounts = [row for row in rows if row.fits(Ask.AMOUNT) == 1]
    totals = [row for row in amounts if "=total" in row.meanings]
    dated = [row for row in rows if row.fits(Ask.DATE) == 1]
    last_days = [row for row in dated if not row.meanings.isdisjoint({"=deadline", "=pay"})]
    warned = paper.rows_that_ask_for_cash
    accounts = [row for row in rows if row.has_account]
    phones = [row for row in rows if row.has_phone]
    numbers = [row for row in rows if row.fits(Ask.REFERENCE)]
    if to_check:
        sender = _rows_about_the_sender(paper)[:2]
        tins = [row for row in rows if row.fits(Ask.TIN)]
        unnamed = [row for row in rows if row.has_unnamed_number]
        where_to_pay = [*accounts, *unnamed][:2]
        groups = [title, warned[:3], where_to_pay, phones[:2], numbers[:1], sender, tins[:1]]
    elif len(rows) <= most:
        return rows
    else:
        headings = _headings_of(paper)
        below = [row for row in map(paper.after, headings) if row and row.printed.heading is None]
        outline = [
            rows[:1],
            title,
            warned[:2],
            # The answer warns about these, so they have to be seen.
            accounts[:1],
            phones[:1],
            headings[: most // 2],
            totals[-2:] or amounts[:2],
            last_days[:1] or dated[:1],
            headings,
            below,
        ]
        subject = [row for row in rows if row.words[:1] == ["subject"] or row.words[:1] == ["re"]]
        groups = [
            *(outline if headings else ()),
            title,
            subject[:1],
            totals[-2:] or amounts[:2],
            last_days[:1],
            warned[:2],
            _rows_with_actions(paper)[:2],
            numbers[:1],
            dated[:1],
            accounts[:1],
            phones[:1],
            rows[:5],
        ]
    return list(dict.fromkeys(row for group in groups for row in group))


def _quote(row: Row) -> Quote:
    printed = row.printed
    return Quote(
        file=row.file,
        page=printed.page,
        text=printed.text,
        is_heading=printed.heading is not None,
        is_doubted=printed.is_doubted,
        values=printed.values,
    )


def _chosen(
    found: Iterable[_Found], papers: Sequence[Paper], *, most: int
) -> tuple[list[Row], bool]:
    """Return the best rows, as many as an answer may have, and whether some were left out.

    A row of a table with several numbers comes with the names of its columns.
    """
    by_file = {paper.file: paper for paper in papers}
    chosen: dict[tuple[int, int], Row] = {}
    for one in sorted(found, key=lambda one: -one.score):
        rows = {(row.file, row.place): row for row in one.rows}
        for row in one.rows:
            if (header := by_file[row.file].header_of(row)) is not None:
                rows[header.file, header.place] = header
        if len(chosen.keys() | rows.keys()) > most:
            return [chosen[place] for place in sorted(chosen)], True
        chosen |= rows
    return [chosen[place] for place in sorted(chosen)], False


def _wanted_papers(question: Question, papers: Sequence[Paper], *, count: int) -> Sequence[Paper]:
    """Return the files that the question names, such as "the second file" or "on the invoice".

    *count* includes the files without a text. For "the third file" of two this is none, and also if
    the third one has no text.
    """
    if question.file is not None:
        place = question.file - 1 if question.file > 0 else count - 1
        return [paper for paper in papers if paper.file == place]
    named = [paper for paper in papers if paper.name and paper.name[0] in question.papers]
    return named or papers


def _asks_for_the_sender(question: Question) -> bool:
    """Tell whether a yes or no question asks if SSRA or the state made the paper, and nothing else."""
    return question.has(AN_AUTHORITY) and all(
        "=issue" in term.meanings
        or "=signature" in term.meanings
        or not term.meanings.isdisjoint(_OF_A_SENDER | {"=office", "=tax", "=customs", "=number"})
        for term in question.terms
    )


def _asks_whether_genuine(question: Question, *, just_attached: bool) -> bool:
    identities = question.asks & _IDENTITIES
    if not (question.names_paper or just_attached or identities):
        return False
    if question.has(SURELY_GENUINE) or question.has(WHICH_IS_GENUINE):
        return True
    if question.is_open:
        return False
    if Ask.ISSUER in question.asks or _asks_for_the_sender(question):
        return True
    if (
        question.has(WHETHER_TO_PAY)
        and all(t.is_common or "=total" in t.meanings for t in question.terms)
        and not question.asks & _VALUES
    ):
        return True
    if identities and question.names_paper and question.speaks_of_ssra:
        # "Is this the account of SSRA?"
        return True
    # "Is this rate right?" asks for a rule. Only the paper or the number of an account can be fake.
    names = {f"={ask}" for ask in identities} | {"=number"}
    return (
        question.has(MAYBE_GENUINE)
        and not question.asks & _VALUES
        and all(
            not term.meanings.isdisjoint(names | {"=signature"} | _OF_A_SENDER)
            for term in question.rare_terms
        )
    )


def _about(
    kind: AnswerKind, question: Question, papers: Sequence[Paper], *, just_attached: bool
) -> About:
    if kind is AnswerKind.GENUINE:
        return About.BOTH
    if question.names_paper:
        return About.BOTH if question.asks_rule else About.PAPER
    printed = frozenset[str]().union(*(row.meanings for paper in papers for row in paper.rows))
    if kind is not AnswerKind.NOT_FOUND:
        # A forged paper must not be the only one that answers a question about tax, or where to pay it.
        is_general = (
            question.asks_rule
            or question.speaks_of_ssra
            # "When is PAYE due?" is general. "How much PAYE was taken?" wants the amount of the paper.
            or (question.names_tax and not question.asks & {Ask.AMOUNT, Ask.COUNT})
            or (question.speaks_of_tax and (Ask.RATE in question.asks or not just_attached))
            or (bool(question.asks & {Ask.ACCOUNT, Ask.PHONE}) and not just_attached)
            # "When is the annual report due?" finds the deadline of a file that has no such report.
            or (
                (question.speaks_of_report or question.has(OVERVIEW))
                and any(term.meanings.isdisjoint(printed) for term in question.rare_terms)
            )
        )
        return About.BOTH if is_general else About.PAPER
    shared = [term for term in question.terms if term.meanings.isdisjoint(SAYS_NOTHING_SHARED)]
    shares = any(not term.meanings.isdisjoint(printed) for term in shared)
    # Whatever is asked with a paper that asks for cash, its warning has to be seen.
    is_warned = just_attached and any(paper.rows_that_ask_for_cash for paper in papers)
    is_for_both = shares or is_warned or (just_attached and not question.asks_rule)
    return About.BOTH if is_for_both else About.SSRA


def _names_a_tax_that_is_in_no_file(question: Question, papers: Sequence[Paper]) -> bool:
    """Tell whether it asks for a rule of a tax that no file names, as in "when is PAYE due?"."""
    taxes = frozenset[str]().union(*(term.meanings for term in question.terms)) & TAX_NAMES
    if not taxes or question.names_paper or question.asks & {Ask.AMOUNT, Ask.COUNT}:
        return False
    return all(taxes.isdisjoint(row.meanings) for paper in papers for row in paper.rows)


def _warnings(
    kind: AnswerKind, quoted: Sequence[Row], papers: Sequence[Paper]
) -> list[PaperWarning]:
    is_about_all = kind in {AnswerKind.OVERVIEW, AnswerKind.GENUINE}
    rows = [row for paper in papers for row in paper.rows] if is_about_all else quoted
    found = {
        PaperWarning.DO_NOT_PAY: any(
            row.has_account or (kind is AnswerKind.GENUINE and row.has_unnamed_number)
            for row in rows
        ),
        PaperWarning.ASKS_FOR_CASH: any(paper.rows_that_ask_for_cash for paper in papers),
        PaperWarning.NAMES_A_PHONE: any(row.has_phone for row in rows),
    }
    return [warning for warning, is_there in found.items() if is_there]


def _most_important(
    papers: Sequence[Paper], *, most: int, to_check: bool = False
) -> tuple[list[Row], bool]:
    """Return the most important rows of each file in printed order, and whether there are others."""
    for_each = most // len(papers)
    chosen = [
        row
        for paper in papers
        for row in sorted(
            _key_rows(paper, most=for_each, to_check=to_check)[:for_each], key=lambda row: row.place
        )
    ]
    return chosen, len(chosen) < sum(len(paper.rows) for paper in papers)


def _side_by_side(question: Question, papers: Sequence[Paper]) -> tuple[list[Row], bool]:
    """Return what each file has for the question, or else its most important rows."""
    most = MAX_QUOTES // len(papers)
    chosen: list[Row] = []
    more = False
    for paper in papers:
        found, has_more = _search(question, [paper], is_about_file=True)
        rows, is_cut = _chosen(found, [paper], most=most)
        if not rows:
            rows, is_cut = _most_important([paper], most=most)
        chosen += rows
        more = more or has_more or is_cut
    return chosen, more


def _answered(
    question: Question, papers: Sequence[Paper], *, just_attached: bool
) -> tuple[AnswerKind, list[Row], bool]:
    """Return the kind of answer, its rows, and whether the files have more that fits."""
    if _asks_whether_genuine(question, just_attached=just_attached):
        most = _QUOTES_OF_AN_OVERVIEW if len(papers) == 1 else MAX_QUOTES
        return AnswerKind.GENUINE, *_most_important(papers, most=most, to_check=True)
    if len(papers) > 1 and question.has(COMPARES):
        return AnswerKind.COMPARED, *_side_by_side(question, papers)
    is_about_file = question.names_paper or just_attached
    if question.page is not None:
        last = max(paper.rows[-1].page for paper in papers)
        page = question.page if question.page > 0 else last
        papers = [same for paper in papers if (same := paper.on_page(page)).rows]
        if not papers:
            return AnswerKind.NOT_FOUND, [], False
    if question.page is not None and question.wants_all:
        found, more = [_Found(1, (row,)) for paper in papers for row in paper.rows], False
    else:
        found, more = _search(question, papers, is_about_file=is_about_file)
    if found:
        rows, is_cut = _chosen(found, papers, most=MAX_QUOTES)
        return AnswerKind.FOUND, rows, more or is_cut
    wants_overview = question.names_paper or (just_attached and not question.asks_rule)
    # "Outline the steps to register" means no file, and an outline of this one would be in the way.
    is_about_else = not question.names_paper and bool(question.rare_terms)
    wants_whole = question.wants_all or (question.has(OVERVIEW | SUBJECT) and not is_about_else)
    # "What should I do with this letter?", and the letter asks for nothing in words that are known.
    wants_whole = wants_whole or (Ask.ACTION in question.asks and not question.rare_terms)
    if question.page is None and wants_overview and wants_whole:
        is_short = len(papers) == 1 and not _headings_of(papers[0])
        most = _QUOTES_OF_AN_OVERVIEW if is_short else MAX_QUOTES
        return AnswerKind.OVERVIEW, *_most_important(papers, most=most)
    return AnswerKind.NOT_FOUND, [], False


def answer_question(
    text: str, *, language: str, just_attached: bool, texts: Sequence[DocumentText | None]
) -> DocumentAnswer:
    """Answer a question about one to three files with rows that are printed in them.

    A file that could not be read has None in its place, so that "the second file" stays the second. If
    none could be read, the answer only says whom the question was for.
    """
    question = understand(text, language=language, just_attached=just_attached)
    every = [Paper(file, text) for file, text in enumerate(texts) if text is not None]
    papers = _wanted_papers(question, every, count=len(texts))
    if not papers:
        # Files that were read and do not fit were named, such as "the third file" of two.
        about = About.PAPER if every or question.names_paper else About.SSRA
        kind, rows, more = AnswerKind.NOT_FOUND, [], False
    elif not just_attached and _names_a_tax_that_is_in_no_file(question, papers):
        kind, about, rows, more = AnswerKind.NOT_FOUND, About.SSRA, [], False
    elif question.is_known or language in SUPPORTED_LANGUAGES:
        kind, rows, more = _answered(question, papers, just_attached=just_attached)
        about = _about(kind, question, papers, just_attached=just_attached)
    elif just_attached:
        # The rules know no word of this language, so "not found" would claim too much.
        kind, about = AnswerKind.OVERVIEW, About.BOTH
        rows, more = _most_important(papers, most=_QUOTES_OF_AN_OVERVIEW)
    else:
        kind, about, rows, more = AnswerKind.NOT_FOUND, About.SSRA, [], False
    if about is About.SSRA:
        papers = []
    if just_attached:
        # The question may name one file, and nobody has read yet that another one asks for cash.
        unread = [p for p in every if p not in papers and p.rows_that_ask_for_cash]
        seen = [row for paper in unread for row in paper.rows_that_ask_for_cash[:3]]
        room = MAX_QUOTES - len(seen)
        more = more or len(rows) > room or any(len(p.rows_that_ask_for_cash) > 3 for p in unread)
        together = {(row.file, row.place): row for row in [*rows[:room], *seen]}
        rows = [together[place] for place in sorted(together)]
        papers = [paper for paper in every if paper in papers or paper in unread]
        if unread and about is About.SSRA:
            about = About.BOTH  # Otherwise nobody would see these rows.
    return DocumentAnswer(
        kind=kind,
        about=about,
        looks_like=[
            NamedPaper(file=paper.file, document=paper.name[0], quote=_quote(paper.name[1]))
            for paper in papers
            if paper.name is not None
        ],
        quotes=[_quote(row) for row in rows],
        more=more,
        # The row with the name of a paper is shown too, and may have an account.
        warnings=_warnings(kind, [*rows, *(p.name[1] for p in papers if p.name)], papers),
    )
