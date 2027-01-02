"""Says whether a page can be read, and what the sender can do about it."""

from __future__ import annotations

from enum import StrEnum

from ssra_documents.fields import LOWEST_CONFIDENCE, SUPPORTED_LANGUAGES
from ssra_documents.reading import DocumentReading, PageReading, TextSource


class Legibility(StrEnum):
    LEGIBLE = "legible"
    PARTLY = "partly_legible"
    NOT = "not_legible"


class Advice(StrEnum):
    NO_TEXT = "no_text_found"
    BLURRED = "blurred"
    FAINT = "faint_or_dark"
    SMALL_PRINT = "small_print"
    LANGUAGE = "language_not_supported"
    HIDDEN_TEXT = "hidden_text"
    MORE_PAGES = "more_pages_than_read"
    MORE_VALUES = "more_values_than_shown"
    PICTURES = "pictures_not_read"


# Variance of the second derivative of the grey page at a width of 1,000 pixels.
_BLURRED_BELOW = 60.0


def page_legibility(page: PageReading) -> tuple[Legibility, set[Advice]]:
    letters = sum(len(line.text) for line in page.lines)
    is_stated = any(line.source is TextSource.FILE_ONLY for line in page.lines)
    advice: set[Advice] = {Advice.PICTURES} if page.unread_pictures else set()
    if letters < 10 and not is_stated:  # A picture with so little is no page that was read.
        return Legibility.NOT, advice | {Advice.NO_TEXT}
    clear = sum(len(line.text) for line in page.lines if line.confidence >= LOWEST_CONFIDENCE)
    share = clear / letters
    if page.hidden_words:
        advice.add(Advice.HIDDEN_TEXT)
    if page.has_unreliable_numbers:
        advice.add(Advice.SMALL_PRINT)
    if share >= 0.9:
        return (Legibility.PARTLY if page.has_unreliable_numbers else Legibility.LEGIBLE), advice
    advice.add(Advice.BLURRED if page.sharpness < _BLURRED_BELOW else Advice.FAINT)
    return (Legibility.PARTLY if share >= 0.5 else Legibility.NOT), advice


def document_legibility(
    reading: DocumentReading, *, language: str
) -> tuple[Legibility, list[Advice]]:
    """Return the worst page's result, with all advice."""
    order = [Legibility.LEGIBLE, Legibility.PARTLY, Legibility.NOT]
    worst = Legibility.LEGIBLE
    advice: set[Advice] = set()
    for page in reading.pages:
        result, page_advice = page_legibility(page)
        worst = max(worst, result, key=order.index)
        advice |= page_advice
    if language not in SUPPORTED_LANGUAGES:
        advice.add(Advice.LANGUAGE)
        worst = max(worst, Legibility.PARTLY, key=order.index)
    if reading.page_count > len(reading.pages):
        advice.add(Advice.MORE_PAGES)
    return worst, sorted(advice)
