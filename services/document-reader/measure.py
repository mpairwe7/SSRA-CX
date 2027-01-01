"""Measures how well the reader reads SSRA's own pages, and which mistakes nobody would notice.

    PYTHONPATH=libs/ssra_documents/src uv run --no-project --with pydantic==2.14.4 \\
        --with-requirements services/document-reader/requirements.txt \\
        python services/document-reader/measure.py --models <folder> --part 0/4 --out part0.json
    ... --merge part0.json part1.json part2.json part3.json --out evals/results/...

Pages whose text the PDF states are turned into pictures, clean and as a poor phone photo, and read
without that text. The stated text is the key. One scanned page of the Financial Act has a typed key.

The number that matters is `silent_wrong`: numbers that were read wrongly and that no rule of
`ssra_documents.numbers` doubts. A wrong number that is doubted goes to a person. `silent_wrong_values`
says the same about whole values, such as `SSP 1,250,000`, as a visitor sees them.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import re
import sys
import time
from collections import Counter
from collections.abc import Iterator
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageEnhance, ImageFilter
from ssra_documents import (
    DocumentReading,
    ExtractedField,
    FieldStatus,
    approved_model_versions,
    extract_fields,
)
from ssra_documents.numbers import (
    Doubt,
    doubts_about_numbers,
    is_well_grouped,
    lookalike_words,
    numbers_in,
    page_is_unreliable,
    western_digits,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

from reader.assemble import read_page
from reader.engine import Engine

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "knowledge/corpus/pdfs"
KEY = ROOT / "evals/datasets/document-reading-key.json"
LOCK = ROOT / "libs/ssra_documents/src/ssra_documents/models.lock.json"

_SCALE = 200 / 72
_POOR_SCALE = 0.75

# What a release must reach. `silent_wrong` is a share of all numbers that were read.
GATES = {
    "clean": {"word_recall": 0.97, "silent_wrong_share": 0.005, "silent_wrong_values_share": 0.005},
    "poor": {"word_recall": 0.95, "silent_wrong_share": 0.01, "silent_wrong_values_share": 0.01},
}


def poor_photo(page: np.ndarray, seed: int) -> np.ndarray:
    """Make a page look like a bad phone photo: small, slanted, blurred, pale, noisy, compressed."""
    dice = random.Random(seed)  # noqa: S311 - repeatable noise, no secret
    image = Image.fromarray(page).convert("L")
    image = image.resize((round(image.width * _POOR_SCALE), round(image.height * _POOR_SCALE)))
    image = image.rotate(dice.uniform(-1.3, 1.3), fillcolor=245)
    image = ImageEnhance.Contrast(image.filter(ImageFilter.GaussianBlur(0.7))).enhance(0.7)
    noise = np.random.default_rng(seed).normal(0, 11, (image.height, image.width))
    noisy = np.clip(np.asarray(image, np.float32) + noise, 0, 255).astype(np.uint8)
    packed = io.BytesIO()
    Image.fromarray(noisy).save(packed, "JPEG", quality=35)
    return np.asarray(Image.open(packed).convert("RGB"))


# A number with its points and commas, or what stands between two of them.
_PIECE_RE = re.compile(r"\d+(?:[.,]\d+)*|[^\s\d]+")
_NEXT_GROUP_RE = re.compile(r"(?<=\d) \d{3}(?!\d)")
# A minus before a value, and not the dash that joins two of them as in `18%-20%`.
_MINUS_BESIDE_RE = re.compile(r"(?<![^\s(])[-–−‐‑] *$")
# The groups before `000` in `1 250 000`. A year as in `2024 250` is none.
_GROUP_BEFORE_RE = re.compile(r"(?<![\d.,])\d{1,3} $")
_GROUP_RE = re.compile(r"\d{3}(?!\d)")
# Stands in a key where the number goes on outside the box. No page has this character.
_GOES_ON = "\ue000"


class Key(NamedTuple):
    """What a page states, and where each letter stands: its distance from the middle, in pixels.

    The reader turns a slanted picture about its middle, so the distances stay the same.
    """

    text: str
    places: list[tuple[float, float] | None]

    def at(self, box: dict[str, float], reading: dict[str, Any], scale: float) -> str:
        """Return the words that stand in a box of a reading, from left to right.

        A number counts as a whole, also when the box holds only a part of it. Otherwise the box of a
        reading that lost the end of a number would cut the key in the same way. Its neighbours stay
        outside. In `1 250 000` the box may end after a group, and then a mark says that it goes on.
        The same holds for a box that begins after a group. A minus just before the box belongs to the
        key as well.

        A file can store an amount before the label that stands to its left. So each piece that
        begins anew is sorted by its place, and a tab stands between two pieces.
        """
        spare = 0.25 * (box["y2"] - box["y1"])
        x, y = reading["width"] / 2, reading["height"] / 2
        pieces: list[tuple[float, str]] = []
        # Where the word before ends, if it stands in the box.
        last: tuple[int, float] | None = None
        for start, end in self._spans():
            places = [place for place in self.places[start:end] if place is not None]
            if not any(
                box["x1"] - spare <= x + across * scale <= box["x2"] + spare
                and box["y1"] - spare <= y + down * scale <= box["y2"] + spare
                for across, down in places
            ):
                if last is not None and _NEXT_GROUP_RE.match(self.text, last[0]):
                    pieces[-1] = (pieces[-1][0], pieces[-1][1] + _GOES_ON)
                last = None
                continue
            first = places[0][0]
            if last is None or first < last[1]:
                lost = self._lost_before(start) if last is None else ""
                pieces.append((first, lost + self.text[start:end]))
            else:
                pieces[-1] = (pieces[-1][0], pieces[-1][1] + self.text[last[0] : end])
            last = end, places[-1][0]
        return "\t".join(text for _, text in sorted(pieces))

    def _lost_before(self, start: int) -> str:
        """Return what belongs to the word at `start` and stands outside the box on its left."""
        before = self.text[max(0, start - 100) : start]
        if _MINUS_BESIDE_RE.search(before):
            return "-"
        is_group = _GROUP_RE.match(self.text, start) and _GROUP_BEFORE_RE.search(before)
        return _GOES_ON if is_group else ""

    def _spans(self) -> Iterator[tuple[int, int]]:
        """Return where each number and word stands. What begins further left is another one."""
        for word in _PIECE_RE.finditer(self.text):
            start, last = word.start(), None
            for index in range(*word.span()):
                place = self.places[index]
                if place is None:
                    continue
                if last is not None and place[0] < last:
                    yield start, index
                    start = index
                last = place[0]
            yield start, word.end()


def _words(text: str) -> Counter[str]:
    return Counter(re.findall(r"[^\W\d_]{2,}", text.lower()))


def _right_places(here: list[str], read: list[str]) -> set[int]:
    """Return which numbers of a line were read rightly. Two that changed places are both wrong."""
    if len(here) == len(read):
        return {i for i, pair in enumerate(zip(here, read, strict=True)) if pair[0] == pair[1]}
    blocks = SequenceMatcher(None, here, read, autojunk=False).get_matching_blocks()
    places = {block.b + i: block.a + i for block in blocks for i in range(block.size)}
    # A number that the page has elsewhere on the line has moved past each one that it crosses.
    moved = [
        (old, new)
        for new in range(len(read))
        for old in range(len(here))
        if new not in places and old not in places.values() and read[new] == here[old]
    ]
    return {
        new
        for new, old in places.items()
        if not any((old - before) * (new - after) < 0 for before, after in moved)
    }


def compare(key: Key, reading: dict[str, Any], scale: float) -> tuple[Counter[str], list[str]]:
    """Count what was read rightly, and list each wrong number that no rule doubts.

    A number is right if the page states it at the same place. Two swapped rates are two mistakes.
    """
    count: Counter[str] = Counter()
    silent: list[str] = []
    lines = reading["lines"]
    words, read_words = _words(key.text), _words("\n".join(line["text"] for line in lines))
    count["words"] = words.total()
    count["words_read"] = (words & read_words).total()
    count["numbers"] = len(numbers_in(key.text))
    is_unreliable = page_is_unreliable((line["text"], line["second_text"]) for line in lines)
    count["unreliable_pages"] = int(is_unreliable)
    for line in lines:
        text, here = line["text"], numbers_in(key.at(line["box"], reading, scale))
        for word, suggestion in lookalike_words(text):
            count["lookalikes"] += 1
            count["lookalikes_suggested_rightly"] += suggestion in here
            text = text.replace(word, " ", 1)
        numbers = numbers_in(text)
        right = _right_places(here, numbers)
        for index, number in enumerate(numbers):
            is_right = index in right
            doubts = doubts_about_numbers(number, line["second_text"], is_value=True)
            # A number in running text may be a section such as 4.1.2, unlike an amount.
            doubts.discard(Doubt.GROUPING)
            is_doubted = is_unreliable or bool(doubts) or not is_well_grouped(number)
            count["numbers_read"] += 1
            count["numbers_right"] += is_right
            count["right_but_doubted"] += is_right and is_doubted
            count["wrong_and_doubted"] += not is_right and is_doubted
            if not is_right and not is_doubted:
                count["silent_wrong"] += 1
                silent.append(f"{number!r} in {text[:60]!r}")
    return count, silent


def _values(page: dict[str, Any]) -> list[ExtractedField]:
    """Return the values of a page, as the public check finds them."""
    reading = DocumentReading.model_validate(
        {
            "reading_id": "rdg_" + "0" * 32,
            "document_sha256": "0" * 64,
            "kind": "png",
            "page_count": 1,
            "reader_version": "measure",
            "models": approved_model_versions(),
            "pages": [page],
        }
    )
    return list(extract_fields(reading, language="en")[0])


_DASHES = str.maketrans("–−‐‑", "----")


def _plain_value(text: str) -> str:
    return "".join(western_digits(text).translate(_DASHES).split()).casefold()


def _stands_at(value: str, stated: str) -> list[int]:
    """Return where the page has this value, and not only as a piece of a longer number.

    A space can stand inside a number. A tab in `stated` is the gap between two columns.
    """
    plain = _plain_value(value)
    letters = " *".join(map(re.escape, plain))
    before = r"(?<!\d)(?<!\d[.,/])(?<!\d[.,/] )" if value[0].isdigit() else ""
    after = rf"(?! ?[.,/]?\d|{_GOES_ON})" if value[-1].isdigit() else ""
    text = western_digits(stated).translate(_DASHES).casefold()
    return [
        found.start()
        for found in re.finditer(before + letters + after, text)
        if not _has_lost_its_start(plain, text[: found.start()])
    ]


def _has_lost_its_start(value: str, before: str) -> bool:
    """Tell whether a minus or the first groups of the number stand before the value."""
    if value[0] != "-" and before.rstrip(" ").endswith("-"):
        return True
    return _GROUP_RE.match(value) is not None and (
        before.endswith(_GOES_ON) or _GROUP_BEFORE_RE.search(before) is not None
    )


def right_values(values: list[str], stated: str) -> list[bool]:
    """Tell for each value of one line whether the page has it there. Two that changed places are wrong."""
    places: list[int | None] = []
    for value in values:
        free = [place for place in _stands_at(value, stated) if place not in places]
        last = max((place for place in places if place is not None), default=-1)
        places.append(next((place for place in free if place > last), min(free, default=None)))
    in_order = iter(sorted(place for place in places if place is not None))
    return [place is not None and place == next(in_order) for place in places]


def compare_values(
    key: Key, reading: dict[str, Any], scale: float
) -> tuple[Counter[str], list[str]]:
    """Count the values that were found at their places, and list each wrong one without a doubt."""
    count: Counter[str] = Counter()
    silent: list[str] = []
    line = {"confidence": 1, "source": "vector_glyph", "script": "latin", "box": _NO_BOX}
    stated = [
        {**line, "row": row, "text": text[:2000], "second_text": text[:2000]}
        for row, text in enumerate(filter(str.strip, key.text.splitlines()))
    ]
    expected = Counter(
        (value.name, _plain_value(value.value))
        for value in _values({**reading, "lines": stated, "tables": [], "hidden_words": 0})
    )
    count["values_on_page"] = expected.total()
    found: Counter[tuple[str, str]] = Counter()
    read: list[tuple[ExtractedField, bool]] = []
    for box, line_values in groupby(_values(reading), key=lambda value: value.bbox):
        values = list(line_values)
        here = key.at(box.model_dump(), reading, scale)
        read += zip(values, right_values([v.value for v in values], here), strict=True)
    for value, is_right in read:
        has_no_doubt = value.status is FieldStatus.USE_WITH_WARNING
        found[value.name, _plain_value(value.value)] += is_right
        count["values_read"] += 1
        count["values_right"] += is_right
        count["right_values_but_doubted"] += is_right and not has_no_doubt
        if has_no_doubt and not is_right:
            count["silent_wrong_values"] += 1
            silent.append(f"{value.name.value} {value.value!r}")
    count["values_found"] = (expected & found).total()
    return count, silent


_NO_BOX = {"x1": 0, "y1": 0, "x2": 1, "y2": 1}


def table_cells(reading: dict[str, Any]) -> dict[tuple[int, int, int], str]:
    texts: dict[tuple[int, int], list[str]] = {}
    for line in reading["lines"]:
        if line["table"] is not None:
            texts.setdefault((line["table"], line["cell"]), []).append(line["text"])
    return {
        (table, cell["row"], cell["column"]): " ".join(texts.get((table, index), []))
        for table, grid in enumerate(reading["tables"])
        for index, cell in enumerate(grid["cells"])
    }


def check_table(reading: dict[str, Any], rows: list[list[str]]) -> tuple[int, list[str]]:
    """Return how many rows have exactly the cells of the key, in order, and the ones that differ."""

    def plain(text: str) -> str:
        # Commas and points count inside numbers only. A scan has specks between its words.
        return re.sub(r"(?<!\d)[.,]|[.,](?!\d)|[^\w%.,]+", "", text)

    by_row: dict[tuple[int, int], dict[int, str]] = {}
    for (table, row, column), text in table_cells(reading).items():
        if text:
            by_row.setdefault((table, row), {})[column] = plain(text)
    found = list(by_row.values())
    wrong = [
        " | ".join(row)
        for row in rows
        if {column: plain(text) for column, text in enumerate(row) if text} not in found
    ]
    return len(rows) - len(wrong), wrong


def _stated_text(sheet: pdfium.PdfPage) -> Key:
    """Return the text that the page shows, with a tab where a gap is wider than the letters are high."""
    left, bottom, right, top = sheet.get_bbox()
    text_page = sheet.get_textpage()
    letters: list[str] = []
    places: list[tuple[float, float] | None] = []
    last: tuple[float, float, float, float] | None = None
    for index in range(text_page.count_chars()):
        letter = chr(pdfium_c.FPDFText_GetUnicode(text_page, index))
        if letter in "\u00ad\ufffe":
            continue
        if letter.isspace():
            letters.append(letter)
            places.append(None)
            last = None if letter in "\r\n" else last
            continue
        box = text_page.get_charbox(index, loose=True)
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if not (left <= x <= right and bottom <= y <= top):
            continue
        if last and letters[-1] == " " and box[0] - last[2] > last[3] - last[1]:
            letters[-1] = "\t"
        letters.append(letter)
        places.append(((x - (left + right) / 2) * _SCALE, ((bottom + top) / 2 - y) * _SCALE))
        last = box
    return Key("".join(letters), places)


def render(path: Path, page: int) -> tuple[np.ndarray, Key]:
    pdf = pdfium.PdfDocument(path)
    sheet = pdf[page - 1]
    picture = sheet.render(scale=_SCALE, rev_byteorder=True).to_numpy()[:, :, :3].copy()
    return picture, _stated_text(sheet)


def measure(models: Path, page_set: str, part: int, parts: int, threads: int) -> dict[str, Any]:
    engine = Engine(models, LOCK, threads=threads)
    key = json.loads(KEY.read_text(encoding="utf-8"))
    pages = [(name, page) for name, numbers in key[page_set].items() for page in numbers]
    result: dict[str, Any] = {
        "models": engine.versions,
        "conditions": {},
        "pages": len(pages),
        "page_set": page_set,
        "part": part,
        "parts": parts,
    }
    for condition in ("clean", "poor"):
        total: Counter[str] = Counter()
        silent: list[str] = []
        seconds: list[float] = []
        for name, number in pages[part::parts]:
            picture, stated = render(CORPUS / name, number)
            if condition == "poor":
                picture = poor_photo(picture, number)
            started = time.perf_counter()
            reading = read_page(engine, {"page": number, "native_lines": []}, picture)
            seconds.append(round(time.perf_counter() - started, 2))
            total["pages_with_arabic"] += any(x["script"] == "arabic" for x in reading["lines"])
            for check in (compare, compare_values):
                count, missed = check(stated, reading, _POOR_SCALE if condition == "poor" else 1)
                total += count
                silent += [f"{name} p. {number}: {item}" for item in missed]
        result["conditions"][condition] = {
            "counts": dict(total),
            "silent_wrong": silent,
            "seconds": seconds,
        }
    if part == 0:
        scan = key["scan"]
        picture, _ = render(CORPUS / scan["file"], scan["page"])
        reading = read_page(engine, {"page": scan["page"], "native_lines": []}, picture)
        right, wrong = check_table(reading, scan["rows"])
        result["scan_table"] = {"rows": len(scan["rows"]), "right": right, "wrong": wrong}
    return result


def merge(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Add up all parts of one measurement. Raises ValueError if one is missing or does not belong."""
    first = parts[0]
    same = ("models", "pages", "page_set", "parts")
    if any(part[name] != first[name] for part in parts for name in same):
        raise ValueError("the parts are of different measurements")
    if sorted(part["part"] for part in parts) != list(range(first["parts"])):
        raise ValueError(f"each of the {first['parts']} parts is needed once")
    whole: dict[str, Any] = {name: first[name] for name in ("page_set", "models", "pages")}
    whole["scan_table"] = next(p["scan_table"] for p in parts if "scan_table" in p)
    is_good = whole["scan_table"]["right"] == whole["scan_table"]["rows"]
    for condition, gate in GATES.items():
        counts: Counter[str] = Counter()
        for part in parts:
            counts.update(part["conditions"][condition]["counts"])
        seconds = sorted(s for p in parts for s in p["conditions"][condition]["seconds"])
        recall = counts["words_read"] / counts["words"]
        share = counts["silent_wrong"] / counts["numbers_read"]
        values_share = counts["silent_wrong_values"] / max(1, counts["values_read"])
        passes = (
            recall >= gate["word_recall"]
            and share <= gate["silent_wrong_share"]
            and values_share <= gate["silent_wrong_values_share"]
        )
        is_good = is_good and passes
        whole[condition] = {
            "pages_read": len(seconds),
            "word_recall": round(recall, 4),
            "silent_wrong_share": round(share, 4),
            "silent_wrong_values_share": round(values_share, 4),
            "gate": gate,
            "passes": passes,
            "counts": dict(counts),
            "silent_wrong": [
                item for p in parts for item in p["conditions"][condition]["silent_wrong"]
            ],
            "median_seconds_a_page": seconds[len(seconds) // 2],
        }
    whole["passes"] = is_good
    return whole


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the document reader")
    parser.add_argument("--models", type=Path)
    parser.add_argument("--pages", choices=("native", "second", "unseen"), default="native")
    parser.add_argument("--part", default="0/1", help="for example 0/4, to measure in parallel")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--merge", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    given = parser.parse_args()
    if given.merge:
        result = merge([json.loads(p.read_text(encoding="utf-8")) for p in given.merge])
    else:
        part, parts = (int(v) for v in given.part.split("/"))
        result = measure(given.models, given.pages, part, parts, given.threads)
    given.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if result.get("passes", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
