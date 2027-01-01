"""Which pages of the official PDFs are pictures (`tools/download_official_pdfs.py`, ADR-058)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
PDFS = ROOT / "knowledge/corpus/pdfs"

SIZES = "Pages:  3\nPage    1 size:  595 x 842 pts (A4)\nPage    2 size:  595 x 842 pts (A4)\nPage    3 size:  595 x 842 pts (A4)\n"
HEAD = (
    "page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\n"
    + "-" * 90
    + "\n"
)
WORDS = "The tax on personal income is stated in this section of the Act. " * 3


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "official_pdfs", ROOT / "tools/download_official_pdfs.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def picture(page: int, width: int, height: int) -> str:
    return f"   {page}     0 image    {width}  {height}  gray    1   8  jpeg   no   {page}  0   300   300  150K 1.8%\n"


def test_each_page_is_judged_by_itself(tool: ModuleType) -> None:
    """One scanned page at the end, such as the signatures, does not make the others scans."""
    pictures = HEAD + picture(3, 2480, 3508)
    assert tool.scanned_pages(f"{WORDS}\f{WORDS}\f\f", pictures, SIZES) == [3]


def test_text_under_a_picture_of_the_whole_page_does_not_count(tool: ModuleType) -> None:
    """The signed Taxation Amendment Act 2012 has such text, with `l0%` for 10%."""
    pictures = HEAD + picture(1, 2480, 3508) + picture(2, 400, 200)
    assert tool.scanned_pages(f"{WORDS}\f{WORDS}\f{WORDS}\f", pictures, SIZES) == [1]


def test_a_page_with_a_small_picture_and_hardly_a_word_is_read(tool: ModuleType) -> None:
    pictures = HEAD + picture(2, 1200, 900)
    assert tool.scanned_pages(f"{WORDS}\fPage 2\f\f", pictures, SIZES) == [2]


def test_the_list_in_the_repository_says_what_must_be_read() -> None:
    files = json.loads((PDFS / "pdf-manifest.json").read_text(encoding="utf-8"))["files"]
    by_name = {item["filename"]: item for item in files}
    for item in files:
        assert bool(item["pages_to_read"]) == (item["extraction_mode"] != "NATIVE_TEXT_LAYER")
        if item["same_file_as"]:
            assert by_name[item["same_file_as"]]["sha256"] == item["sha256"]
    act = by_name["Financial_Act_2024_2025_464925c180.pdf"]
    assert (act["page_count"], act["pages_to_read"]) == (165, "1-165")
    signed = by_name["Taxation_Amend_Act_2012_Signed_55a70989d4.pdf"]
    assert signed["extraction_mode"] == "SCANNED_IMAGE_OCR_REQUIRED"
