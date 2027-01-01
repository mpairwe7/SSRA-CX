"""Turns one page into the form that crosses the gateway (`ssra_documents.reading.PageReading`).

What a person sees on the page decides. The text that a PDF states for itself is used only where the
page shows the same, because both can differ on purpose: white text, text under a picture, or a font
whose letters look like other letters. Text that the page does not show is counted and dropped.
"""

from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Any

import numpy as np

from reader import layout
from reader.engine import Engine, KeepTime, Line, no_limit

_LOOKALIKES = str.maketrans("oOlIiızZsSB|", "001111225581")
_ROUND = 1
_MOST_TABLES = 50
_MOST_LINES = 3_000
_ALIKE = 0.8
_WORD_RE = re.compile(r"[^\W_]+")
# A number with its percent sign, after each letter that looks like a digit became one.
_FIGURE_RE = re.compile(r"((?<![^\W_])\d[^\W_]*(?:[.,]\d[^\W_]*)*)\s?(%?)")
# The minus of a number, also before its currency, and in "2024 -5,000". In "2023 - 2024" it joins two.
# The second reading of a line whose numbers the file and the second model both contradict. Each may do
# so at another number, so neither may confirm one. The line still counts as read differently.
_NOTHING_AGREES = ""
_MINUS_RE = re.compile(
    r"(?:(?<!\d)(?<!\d\s)[\-–−—]\s?|(?<=\s)[\-–−—])(?:(?:SSP|USD|US\$|\$|£)\s?)?\Z",
    re.IGNORECASE,
)


class UnreadablePageError(Exception):
    """The page cannot be read in full, and a part of it must not pass for the whole."""


def _plain(text: str) -> str:
    """Return letters and digits only, with letters that look like digits as digits."""
    return re.sub(r"[\W_]+", "", text.lower()).translate(_LOOKALIKES)


def _is_alike(first: str, second: str) -> bool:
    a, b = _plain(first), _plain(second)
    if not a or not b:
        return a == b
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    # The first test needs only the lengths. The file may state a book at the place of one word.
    return matcher.real_quick_ratio() >= _ALIKE and matcher.ratio() >= _ALIKE


def _figures(text: str) -> list[str]:
    """Return the numbers in their order, each with its sign, separators and percent sign.

    Words such as "is" count as well. They look the same in both texts that are compared.
    """
    return [
        ("-" if _MINUS_RE.search(text[max(0, found.start() - 10) : found.start()]) else "")
        + found[1]
        + found[2]
        for found in _FIGURE_RE.finditer(text.translate(_LOOKALIKES))
    ]


def _is_same_word(first: str, second: str) -> bool:
    """Tell whether two words are the same, apart from one letter of a longer word without digits.

    The finder of letters takes one for another now and then. It does not add a "not".
    """
    a, b = _plain(first), _plain(second)
    if a == b:
        return True
    if len(a) != len(b) or len(a) < 5 or re.search(r"\d", first + second):
        return False
    return sum(x != y for x, y in zip(a, b, strict=True)) == 1


def _says_the_same(stated: str, seen: str) -> bool:
    """Tell whether the file states what the page shows: each number, and each word."""
    if _figures(stated) != _figures(seen):
        return False
    if _plain(stated) == _plain(seen):
        return True
    first, second = _WORD_RE.findall(stated), _WORD_RE.findall(seen)
    return len(first) == len(second) and all(map(_is_same_word, first, second))


def _stated_for(line: Line, stated: list[dict[str, Any]], used: set[int]) -> str:
    """Return what the file states at the place of a line, and mark it as used."""
    left, top, right, bottom = line.box
    parts: list[tuple[float, str]] = []
    for index, item in enumerate(stated):
        x1, y1, x2, y2 = item["box"]
        middle = (y1 + y2) / 2
        overlap = min(right, x2) - max(left, x1)
        if top <= middle <= bottom and overlap > 0.6 * max(1.0, min(x2 - x1, right - left)):
            parts.append((x1, item["text"]))
            used.add(index)
    return " ".join(text for _, text in sorted(parts))


def _words(text: str) -> list[str]:
    return [word for word in _WORD_RE.findall(text) if len(word) >= 3]


def _hidden_words(stated: list[str], shown: str) -> int:
    """Count the stated words that stand nowhere on the page."""
    visible = Counter(_plain(word) for word in _words(shown))
    whole = _plain(shown)
    count = 0
    for word in _words(" ".join(stated)):
        plain = _plain(word)
        if visible[plain] > 0:
            visible[plain] -= 1
        elif plain not in whole:
            count += 1
    return count


def read_page(
    engine: Engine, header: dict[str, Any], page: np.ndarray, keep_time: KeepTime = no_limit
) -> dict[str, Any]:
    """Read one page. `header` comes from `reader.pages`."""
    stated: list[dict[str, Any]] = header["native_lines"]
    turns = 0 if stated else engine.quarter_turns(page)
    if turns:
        page = np.ascontiguousarray(np.rot90(page, turns))
    slant = layout.slant_degrees(page) if not stated else 0.0
    if abs(slant) >= 0.2:
        page = layout.rotate(page, slant)
    else:
        slant = 0.0
    grids = layout.find_grids(page)[:_MOST_TABLES]
    keep_time()
    found = engine.find(page)
    if len(found) <= _MOST_LINES:
        found = layout.split_at_cells(found, grids)
    if len(found) > _MOST_LINES:
        raise UnreadablePageError
    lines = engine.read(page, found, keep_time)
    # Both models for Latin text take the Arabic digit five for a zero, with a confidence of 1.0. So on
    # a page with Arabic text their agreement about a number proves nothing.
    has_arabic = any(line.script == "arabic" for line in lines)

    used: set[int] = set()
    not_shown: list[str] = []
    from_file = short = 0
    sources: list[tuple[str, str, str | None]] = []
    for line in lines:
        keep_time()
        text = _stated_for(line, stated, used)
        other = None if has_arabic else line.second_text
        is_doubted = other is not None and _figures(other) != _figures(line.text)
        is_contradicted = bool(text) and _figures(text) != _figures(line.text)
        is_disputed = is_doubted and is_contradicted
        if not text or not _is_alike(text, line.text):
            not_shown.append(text)
            # Where the file states other numbers, two models that agree do not settle it.
            second = None if is_contradicted else other
            # A "no" where the page shows "go" has no word that is long enough to be counted below.
            short += not _words(text) and _plain(text) not in _plain(line.text)
            sources.append((line.text, "ocr_inset", _NOTHING_AGREES if is_disputed else second))
        elif _says_the_same(text, line.text):
            sources.append((text, "vector_glyph", line.text))
            from_file += 1
        else:
            # Nearly the same, such as another rate or one more "not". The page counts, and what the
            # file states is the second reading, so that the difference is doubted. But if the second
            # model saw another number, the file does not settle it.
            shown = _words(line.text)
            not_shown += [w for w in _words(text) if not any(_is_same_word(w, s) for s in shown)]
            second = other if is_doubted else text
            sources.append((line.text, "ocr_inset", _NOTHING_AGREES if is_disputed else second))
    not_shown += [item["text"] for i, item in enumerate(stated) if i not in used]
    hidden = short + _hidden_words(not_shown, " ".join(line.text for line in lines))

    boxes = [line.box for line in lines]
    places = [layout.holding_cell(box, grids) for box in boxes]
    keep_time()
    result: list[dict[str, Any]] = []
    row = 0

    def add(indexes: list[int], place: tuple[int, int] | None) -> None:
        nonlocal row
        arabic = sum(len(lines[i].text) for i in indexes if lines[i].script == "arabic")
        whole = sum(len(lines[i].text) for i in indexes) or 1
        order = layout.reading_order([boxes[i] for i in indexes], arabic / whole > 0.5)
        for group in order:
            for k in group:
                i = indexes[k]
                text, source, second = sources[i]
                result.append(
                    {
                        "text": text[:2000],
                        "box": _box(boxes[i]),
                        "confidence": round(min(1.0, max(0.0, lines[i].confidence)), 4),
                        "source": source,
                        "script": lines[i].script,
                        "row": row,
                        "second_text": None if second is None else second[:2000],
                        "table": None if place is None else place[0],
                        "cell": None if place is None else place[1],
                    }
                )
            row += 1

    # Text above a table, the table cell by cell, the text below it, and so on down the page.
    free = [i for i, place in enumerate(places) if place is None]
    for g, grid in enumerate(grids):
        above = [i for i in free if (boxes[i][1] + boxes[i][3]) / 2 < grid.box[1]]
        add(above, None)
        free = [i for i in free if i not in set(above)]
        for c in range(len(grid.cells)):
            add([i for i, place in enumerate(places) if place == (g, c)], (g, c))
    add(free, None)

    origin = "scan" if not stated else "native" if from_file >= 0.9 * len(lines) else "mixed"
    return {
        "page": header["page"],
        "width": int(page.shape[1]),
        "height": int(page.shape[0]),
        "origin": origin,
        "quarter_turns": turns,
        "slant_degrees": round(slant, 1),
        "sharpness": round(layout.sharpness(page), 1),
        "hidden_words": hidden,
        "lines": result,
        "tables": [
            {
                "box": _box(grid.box),
                "rows": grid.rows,
                "columns": grid.columns,
                "is_regular": grid.is_regular,
                "cells": [
                    {
                        "row": cell.row,
                        "column": cell.column,
                        "row_span": cell.row_span,
                        "column_span": cell.column_span,
                    }
                    for cell in grid.cells
                ],
            }
            for grid in grids
        ],
    }


def _box(box: layout.Box) -> dict[str, float]:
    return {
        name: round(float(v), _ROUND) for name, v in zip(("x1", "y1", "x2", "y2"), box, strict=True)
    }
