"""Opening untrusted documents in a process of their own."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from PIL import Image

from conftest import pdf_with, text_at

OPENER = Path(__file__).resolve().parents[1] / "open_pages.py"


def opened(data: bytes, kind: str = "pdf", pages: int = 5) -> list[dict[str, Any]]:
    """Return the headers that the opener writes."""
    done = subprocess.run(  # noqa: S603 - our own program
        [sys.executable, "-I", str(OPENER), kind, str(pages), "20"],
        input=data,
        capture_output=True,
        timeout=40,
        check=False,
    )
    out, headers = io.BytesIO(done.stdout), []
    while line := out.readline():
        header = json.loads(line)
        headers.append(header)
        if "error" not in header:
            size = header["height"] * header["width"] * 3
            assert len(out.read(size)) == size
    return headers


def picture(width: int = 400, height: int = 300, kind: str = "PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(out, kind)
    return out.getvalue()


def test_a_page_comes_with_the_text_that_the_file_states() -> None:
    header = opened(pdf_with(text_at(60, 760, "Payment notice")))[0]
    assert [line["text"] for line in header["native_lines"]] == ["Payment notice"]
    assert (header["page_count"], header["width"]) == (1, 1653)


def test_text_under_a_picture_that_fills_the_page_does_not_count() -> None:
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(595, 842)
    image = pdfium.PdfImage.new(pdf)
    image.load_jpeg(io.BytesIO(picture(kind="JPEG")), inline=True)
    image.set_matrix(pdfium.PdfMatrix().scale(595, 842))
    page.insert_obj(image)
    page.gen_content()
    scan = io.BytesIO()
    pdf.save(scan)
    assert opened(scan.getvalue())[0]["native_lines"] == []


def test_a_turned_page_is_read_like_a_scan() -> None:
    header = opened(pdf_with(text_at(60, 760, "Payment notice"), turned=90))[0]
    assert header["native_lines"] == []
    assert header["width"] > header["height"]


@pytest.mark.parametrize(
    ("data", "kind", "error"),
    [
        (b"%PDF-1.7\nnothing", "pdf", "encrypted_or_damaged_pdf"),
        (b"\x89PNG\r\n\x1a\nnothing", "png", "unreadable_image"),
        (picture(kind="GIF"), "png", "unreadable_image"),
    ],
)
def test_what_cannot_be_opened_is_refused_with_a_fixed_word(
    data: bytes, kind: str, error: str
) -> None:
    assert opened(data, kind) == [{"error": error}]


def test_a_picture_that_grows_in_memory_is_refused() -> None:
    bomb = io.BytesIO()
    Image.new("1", (20_000, 20_000)).save(bomb, "PNG")
    assert len(bomb.getvalue()) < 200_000
    assert opened(bomb.getvalue(), "png")[0]["error"] in {"image_too_large", "unreadable_image"}


def test_a_long_strip_is_refused() -> None:
    """The models would blow it up until the memory is full."""
    strip = io.BytesIO()
    Image.new("L", (100, 1001)).save(strip, "PNG")
    assert opened(strip.getvalue(), "png") == [{"error": "image_too_large"}]
    assert opened(pdf_with(b"", size=(2000, 199))) == [{"error": "image_too_large"}]
    receipt = io.BytesIO()
    Image.new("L", (100, 1000)).save(receipt, "PNG")
    assert opened(receipt.getvalue(), "png")[0]["height"] == 1000


def test_a_page_cannot_state_a_book() -> None:
    page = b"".join(text_at(60, 800 - 4 * row, f"w{row:03} " * 300) for row in range(200))
    stated = opened(pdf_with(page))[0]["native_lines"]
    assert 90_000 < sum(len(line["text"]) for line in stated) < 102_000


def test_no_more_pages_are_opened_than_asked() -> None:
    frames = [Image.new("RGB", (60, 60)) for _ in range(4)]
    out = io.BytesIO()
    frames[0].save(out, "TIFF", save_all=True, append_images=frames[1:])
    headers = opened(out.getvalue(), "tiff", pages=2)
    assert [(h["page"], h["page_count"]) for h in headers] == [(1, 4), (2, 4)]


def test_the_opener_cannot_write_files(tmp_path: Path) -> None:
    target = tmp_path / "left.txt"
    code = (
        "import runpy,sys,io;sys.argv=['x','pdf','1','5'];"
        "sys.stdin=io.TextIOWrapper(io.BytesIO(b'%PDF-'));"
        f"runpy.run_path({str(OPENER)!r});"
        f"open({str(target)!r},'wb',buffering=0).write(b'x')"
    )
    done = subprocess.run(  # noqa: S603 - our own program
        [sys.executable, "-c", code], capture_output=True, check=False
    )
    assert done.returncode != 0
    assert b"File too large" in done.stderr
    assert target.stat().st_size == 0


def test_the_part_of_pillow_with_an_open_notice_is_never_loaded() -> None:
    """A division in ImageMath can stop the program (GHSA-rr9w-vmjp-9cg9)."""
    code = (
        "import io, sys; sys.path.insert(0, sys.argv[1]); import numpy; from PIL import Image; "
        "import reader.engine, reader.assemble, reader.pages; "
        "file = io.BytesIO(); Image.new('I', (9, 9)).save(file, 'TIFF'); "
        "sys.stdin = io.TextIOWrapper(io.BytesIO(file.getvalue())); "
        "sys.argv = ['open_pages.py', 'tiff', '1', '20']; sys.stdout = io.TextIOWrapper(io.BytesIO()); "
        "reader.pages.main(); sys.exit('PIL.ImageMath' in sys.modules)"
    )
    done = subprocess.run(  # noqa: S603 - our own program
        [sys.executable, "-I", "-c", code, str(OPENER.parent)],
        capture_output=True,
        timeout=40,
        check=False,
    )
    assert done.returncode == 0, done.stderr
