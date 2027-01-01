"""Measures how well the reader reads SSRA's own pages, and which mistakes nobody would notice.

    uv run --no-project --with-requirements services/document-reader/requirements.txt \\
        --with ./libs/ssra_documents python services/document-reader/measure.py \\
        --models <folder> --part 0/4 --out part0.json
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
from pathlib import Path
from typing import Any

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageEnhance, ImageFilter
from ssra_documents import DocumentReading, FieldStatus, approved_model_versions, extract_fields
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

# What a release must reach. `silent_wrong` is a share of all numbers that were read.
GATES = {
    "clean": {"word_recall": 0.97, "silent_wrong_share": 0.005, "silent_wrong_values_share": 0.005},
    "poor": {"word_recall": 0.95, "silent_wrong_share": 0.01, "silent_wrong_values_share": 0.01},
}


def poor_photo(page: np.ndarray, seed: int) -> np.ndarray:
    """Make a page look like a bad phone photo: small, slanted, blurred, pale, noisy, compressed."""
    dice = random.Random(seed)  # noqa: S311 - repeatable noise, no secret
    image = Image.fromarray(page).convert("L")
    image = image.resize((round(image.width * 0.75), round(image.height * 0.75)))
    image = image.rotate(dice.uniform(-1.3, 1.3), fillcolor=245)
    image = ImageEnhance.Contrast(image.filter(ImageFilter.GaussianBlur(0.7))).enhance(0.7)
    noise = np.random.default_rng(seed).normal(0, 11, (image.height, image.width))
    noisy = np.clip(np.asarray(image, np.float32) + noise, 0, 255).astype(np.uint8)
    packed = io.BytesIO()
    Image.fromarray(noisy).save(packed, "JPEG", quality=35)
    return np.asarray(Image.open(packed).convert("RGB"))


def _words(text: str) -> Counter[str]:
    return Counter(re.findall(r"[^\W\d_]{2,}", text.lower()))


def compare(stated: str, reading: dict[str, Any]) -> tuple[Counter[str], list[str]]:
    """Count what was read rightly, and list each wrong number that no rule doubts."""
    count: Counter[str] = Counter()
    silent: list[str] = []
    lines = reading["lines"]
    words, read_words = _words(stated), _words("\n".join(line["text"] for line in lines))
    count["words"] = words.total()
    count["words_read"] = (words & read_words).total()
    left = Counter(numbers_in(stated))
    count["numbers"] = left.total()
    is_unreliable = page_is_unreliable((line["text"], line["second_text"]) for line in lines)
    count["unreliable_pages"] = int(is_unreliable)
    for line in lines:
        text = line["text"]
        for word, suggestion in lookalike_words(text):
            count["lookalikes"] += 1
            count["lookalikes_suggested_rightly"] += left[suggestion] > 0
            left[suggestion] -= 1
            text = text.replace(word, " ", 1)
        for number in numbers_in(text):
            is_right = left[number] > 0
            left[number] -= 1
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


def _values(page: dict[str, Any]) -> list[tuple[str, str, bool]]:
    """Return name, text and "no doubt" of each value on a page, as the public check finds them."""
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
    return [
        (f.name.value, f.value, f.status is FieldStatus.USE_WITH_WARNING)
        for f in extract_fields(reading, language="en")[0]
    ]


_DASHES = str.maketrans("–−‐‑", "----")


def _plain_value(text: str) -> str:
    return "".join(western_digits(text).translate(_DASHES).split()).casefold()


def stands_in(value: str, stated: str) -> bool:
    """Tell whether the page has this value, and not only as a piece of a longer number.

    A space can stand inside a number. A tab in `stated` is the gap between two columns.
    """
    letters = [re.escape(c) for c in _plain_value(value)]
    before = r"(?<!\d)(?<!\d[.,/])(?<!\d[.,/] )" if value[0].isdigit() else ""
    after = r"(?! ?[.,/]?\d)" if value[-1].isdigit() else ""
    text = western_digits(stated).translate(_DASHES).casefold()
    return re.search(before + r"\s*".join(letters) + after, text) is not None


def compare_values(stated: str, reading: dict[str, Any]) -> tuple[Counter[str], list[str]]:
    """Count the values that were found, and list each wrong one that has no doubt."""
    count: Counter[str] = Counter()
    silent: list[str] = []
    line = {"confidence": 1, "source": "vector_glyph", "script": "latin", "box": _NO_BOX}
    key = [
        {**line, "row": row, "text": text[:2000], "second_text": text[:2000]}
        for row, text in enumerate(filter(str.strip, stated.splitlines()))
    ]
    expected = Counter(
        (name, _plain_value(value))
        for name, value, _ in _values({**reading, "lines": key, "tables": [], "hidden_words": 0})
    )
    count["values_on_page"] = expected.total()
    found = _values(reading)
    count["values_found"] = (expected & Counter((n, _plain_value(v)) for n, v, _ in found)).total()
    for name, value, has_no_doubt in found:
        is_right = stands_in(value, stated)
        count["values_read"] += 1
        count["values_right"] += is_right
        count["right_values_but_doubted"] += is_right and not has_no_doubt
        if has_no_doubt and not is_right:
            count["silent_wrong_values"] += 1
            silent.append(f"{name} {value!r}")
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

    by_row: dict[tuple[int, int], list[str]] = {}
    for (table, row, _), text in sorted(table_cells(reading).items()):
        if text:
            by_row.setdefault((table, row), []).append(text)
    found = {"|".join(plain(t) for t in cells): cells for cells in by_row.values()}
    wrong = [" | ".join(row) for row in rows if "|".join(plain(t) for t in row) not in found]
    return len(rows) - len(wrong), wrong


def _stated_text(sheet: pdfium.PdfPage) -> str:
    """Return the text that the page shows, with a tab where a gap is wider than the letters are high."""
    left, bottom, right, top = sheet.get_bbox()
    text_page = sheet.get_textpage()
    letters: list[str] = []
    last: tuple[float, float, float, float] | None = None
    for index in range(text_page.count_chars()):
        letter = chr(pdfium_c.FPDFText_GetUnicode(text_page, index))
        if letter.isspace():
            letters.append(letter)
            last = None if letter in "\r\n" else last
            continue
        box = text_page.get_charbox(index, loose=True)
        if not (left <= (box[0] + box[2]) / 2 <= right and bottom <= (box[1] + box[3]) / 2 <= top):
            continue
        if last and letters[-1] == " " and box[0] - last[2] > last[3] - last[1]:
            letters[-1] = "\t"
        letters.append(letter)
        last = box
    return "".join(letters)


def render(path: Path, page: int) -> tuple[np.ndarray, str]:
    pdf = pdfium.PdfDocument(path)
    sheet = pdf[page - 1]
    stated = _stated_text(sheet).replace("\u00ad", "").replace("\ufffe", "")
    return sheet.render(scale=200 / 72, rev_byteorder=True).to_numpy()[:, :, :3].copy(), stated


def measure(models: Path, page_set: str, part: int, parts: int, threads: int) -> dict[str, Any]:
    engine = Engine(models, LOCK, threads=threads)
    key = json.loads(KEY.read_text(encoding="utf-8"))
    pages = [(name, page) for name, numbers in key[page_set].items() for page in numbers]
    result: dict[str, Any] = {"models": engine.versions, "conditions": {}, "pages": len(pages)}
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
                count, missed = check(stated, reading)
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
    whole: dict[str, Any] = {"models": parts[0]["models"], "pages": parts[0]["pages"]}
    whole["scan_table"] = next(p["scan_table"] for p in parts if "scan_table" in p)
    is_good = whole["scan_table"]["right"] == whole["scan_table"]["rows"]
    for condition, gate in GATES.items():
        counts: Counter[str] = Counter()
        for part in parts:
            counts.update(part["conditions"][condition]["counts"])
        seconds = sorted(s for p in parts for s in p["conditions"][condition]["seconds"])
        recall = round(counts["words_read"] / counts["words"], 4)
        share = round(counts["silent_wrong"] / counts["numbers_read"], 4)
        values_share = round(counts["silent_wrong_values"] / max(1, counts["values_read"]), 4)
        passes = (
            recall >= gate["word_recall"]
            and share <= gate["silent_wrong_share"]
            and values_share <= gate["silent_wrong_values_share"]
        )
        is_good = is_good and passes
        whole[condition] = {
            "pages_read": len(seconds),
            "word_recall": recall,
            "silent_wrong_share": share,
            "silent_wrong_values_share": values_share,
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
