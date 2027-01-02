"""Opening untrusted documents in a process of their own."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

from conftest import form_with, paragraph, pdf_with, run, text_at, word_file, word_table

OPENER = Path(__file__).resolve().parents[1] / "open_pages.py"


def written(data: bytes, kind: str, pages: int) -> io.BytesIO:
    """Return what the opener writes: for each page a line of JSON and the pixels."""
    done = subprocess.run(  # noqa: S603 - our own program
        [sys.executable, "-I", str(OPENER), kind, str(pages), "20"],
        input=data,
        capture_output=True,
        timeout=40,
        check=False,
    )
    return io.BytesIO(done.stdout)


def pixels_of(data: bytes, kind: str) -> np.ndarray:
    out = written(data, kind, 1)
    header = json.loads(out.readline())
    shape = (header["height"], header["width"], 3)
    return np.frombuffer(out.read(), np.uint8).reshape(shape)


def opened(data: bytes, kind: str = "pdf", pages: int = 5) -> list[dict[str, Any]]:
    """Return the headers that the opener writes."""
    out, headers = written(data, kind, pages), []
    while line := out.readline():
        header = json.loads(line)
        headers.append(header)
        if "error" not in header:
            size = header["height"] * header["width"] * 3
            assert len(out.read(size)) == size
    return headers


def page_without_a_picture(data: bytes, kind: str) -> dict[str, Any]:
    """Return the only line that the opener writes for a Word or text file."""
    [line] = written(data, kind, 5).readlines()
    return json.loads(line)


def picture(width: int = 400, height: int = 300, kind: str = "PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(out, kind)
    return out.getvalue()


def test_a_page_comes_with_the_text_that_the_file_states() -> None:
    header = opened(pdf_with(text_at(60, 760, "Payment notice")))[0]
    assert [line["text"] for line in header["native_lines"]] == ["Payment notice"]
    assert (header["page_count"], header["width"]) == (1, 1653)


def test_text_under_a_picture_that_fills_the_page_does_not_count() -> None:
    fills = b"q 595 0 0 842 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \xff EI Q\n"
    scan = pdf_with(text_at(60, 760, "Payment notice") + fills)
    stated = pdfium.PdfDocument(scan)[0].get_textpage().get_text_bounded()
    assert stated.strip() == "Payment notice"
    assert opened(scan)[0]["native_lines"] == []


def test_what_was_typed_into_a_form_is_seen() -> None:
    """The file keeps it apart from the page, as a drawing or only as a value."""
    empty = pixels_of(form_with(""), "pdf")
    assert (pixels_of(form_with("SSP 5,000"), "pdf") < 100).sum() > (empty < 100).sum() + 500


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_what_is_transparent_in_a_picture_is_not_seen(mode: str) -> None:
    image = Image.new("RGBA", (200, 100), (255, 255, 255, 255))
    image.paste((0, 0, 0, 0), (20, 20, 80, 80))
    image.paste((0, 0, 0, 255), (120, 20, 180, 80))
    if mode == "P":
        image = image.quantize(4)
        assert image.has_transparency_data
    out = io.BytesIO()
    image.convert(mode).save(out, "PNG")
    pixels = pixels_of(out.getvalue(), "png")
    assert pixels[50, 50].tolist() == [255, 255, 255]
    assert pixels[50, 150].tolist() == [0, 0, 0]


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
        (b"PK\x03\x04 nothing", "docx", "unreadable_word_file"),
        (b"\x00\x01", "text", "unreadable_document"),
        (b"x" * 200_001, "text", "too_large_to_open"),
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


# What a hostile file could try after it has taken over a parser.
ATTEMPTS = {
    "read a file": "open('/etc/hostname').read()",
    "write a file": "open(sys.argv[2], 'w')",
    "delete a file": "os.remove(sys.argv[2])",
    "read the keys of a service": "open(f'/proc/{os.getppid()}/environ', 'rb').read()",
    "look into the memory of a service": "call('process_vm_readv', os.getppid(), None, 0, None, 0, 0)",
    "take over a service": "call('ptrace', 16, os.getppid(), 0, 0)",
    "stop a service": "os.kill(os.getppid(), 0)",
    # With an owner set, the system itself sends a signal when something is read or written.
    "have the system stop a service": "fcntl.fcntl(0, fcntl.F_SETOWN, 0)",
    "see whether a file or a process exists": "os.stat('/proc/1')",
    "change the limits of a service": "resource.prlimit(os.getppid(), resource.RLIMIT_NOFILE, (9, 9))",
    "connect to a server": "socket.socket()",
    "start a program": "os.execv('/bin/true', ['true'])",
    "start a process": "os.fork()",
}
ATTEMPT = """
import ctypes, fcntl, os, resource, socket, sys
sys.path.insert(0, sys.argv[1])
from reader.lock import lock
libc = ctypes.CDLL(None, use_errno=True)
def call(name, *values):
    if getattr(libc, name)(*values) == -1:
        raise OSError(ctypes.get_errno(), name)
if sys.argv[3] == "locked":
    lock()
try:
    exec(sys.argv[4])
except PermissionError as exc:
    os._exit(13 if exc.errno == 1 else 14)
except OSError:
    os._exit(15)
os._exit(0)
"""


def _try(attempt: str, target: Path, state: str) -> int:
    target.write_text("x", encoding="utf-8")
    return subprocess.run(  # noqa: S603 - our own program
        [sys.executable, "-I", "-c", ATTEMPT, str(OPENER.parent), str(target), state, attempt],
        timeout=40,
        check=False,
    ).returncode


@pytest.mark.parametrize("what", ATTEMPTS)
def test_a_parser_that_is_taken_over_reaches_nothing(what: str, tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    assert _try(ATTEMPTS[what], target, "locked") == 13
    assert target.read_text(encoding="utf-8") == "x"


@pytest.mark.parametrize(
    "what",
    ["read a file", "delete a file", "stop a service", "have the system stop a service"],
)
def test_without_the_lock_the_same_attempt_works(what: str, tmp_path: Path) -> None:
    assert _try(ATTEMPTS[what], tmp_path / "file.txt", "open") == 0


def test_the_opener_is_locked_before_it_looks_at_a_document(tmp_path: Path) -> None:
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
    assert b"Operation not permitted" in done.stderr
    assert not target.exists()


def test_a_computer_without_a_list_of_system_calls_opens_no_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from reader.lock import LockError, lock

    monkeypatch.setattr("platform.machine", lambda: "riscv64")
    with pytest.raises(LockError, match="riscv64"):
        lock()


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "WEBP", "TIFF"])
def test_every_kind_of_picture_opens_behind_the_lock(kind: str) -> None:
    [header] = opened(picture(kind=kind), kind.lower())
    assert (header["width"], header["height"]) == (400, 300)


@pytest.mark.parametrize("mode", ["1", "L", "P", "RGBA", "CMYK", "YCbCr", "I;16", "I", "F", "LAB"])
def test_every_kind_of_colour_opens_behind_the_lock(mode: str) -> None:
    out = io.BytesIO()
    Image.new(mode, (40, 30)).save(out, "TIFF")
    [header] = opened(out.getvalue(), "tiff")
    assert (header["width"], header["height"]) == (40, 30)


def test_a_photo_that_holds_several_pictures_opens_behind_the_lock() -> None:
    """Some phones and cameras put a second view into the same JPEG file."""
    out = io.BytesIO()
    views = [Image.new("RGB", (40, 30), colour) for colour in ("red", "blue")]
    views[0].save(out, "MPO", save_all=True, append_images=views[1:])
    headers = opened(out.getvalue(), "jpeg")
    assert [(h["page"], h["width"]) for h in headers] == [(1, 40), (2, 40)]


def test_a_word_file_opens_behind_the_lock() -> None:
    table = word_table(["Tax", "SSP"], ["PIT", "5,000"])
    data = word_file(paragraph("Total نقدا") + table, more={"word/ee.xml": "<w:p/>"})
    # An old program writes names with the letters of its own computer.
    page = page_without_a_picture(data.replace(b"word/ee", b"word/\x82\x82"), "docx")
    assert [line["text"] for line in page["lines"]] == ["Total نقدا", "Tax", "SSP", "PIT", "5,000"]


def test_every_part_of_a_word_file_is_read_behind_the_lock_as_without_it() -> None:
    """Python loads some modules only when they are first needed, and behind the lock that fails."""
    from reader.word import word_page

    bold = paragraph(run("Costs", "<w:b/>"))
    text = paragraph("The desk costs SSP 5,000. " * 30)
    note = paragraph("As decided.", run("").replace("<w:t", '<w:footnoteReference w:id="2"/><w:t'))
    office = "http://schemas.openxmlformats.org"
    tricky = paragraph(
        "Stall ",
        run("1", '<w:position w:val="8"/><w:color w:val="0" w:themeColor="accent1"/>'),
        '<w:bdo w:val="rtl">' + run("2   3") + "</w:bdo>",
        '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:checkBox/></w:ffData></w:fldChar></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>',
        "<w:r><mc:AlternateContent><mc:Fallback><w:t> or 4</w:t></mc:Fallback>"
        "</mc:AlternateContent></w:r>",
    )
    section = '<w:sectPr><w:headerReference w:type="default" r:id="header1"/></w:sectPr>'
    data = word_file(
        bold + text + word_table(["Tax", "SSP"], ["PIT", "5,000"]) + tricky + note + section,
        header1=paragraph("Letterhead"),
        footnotes=f'<w:footnote w:id="2">{paragraph("A footnote")}</w:footnote>',
        styles='<w:style w:type="paragraph" w:styleId="A"><w:name w:val="heading 1"/></w:style>',
        relations=f'<Relationship Id="t" Type="{office}/officeDocument/2006/relationships/theme" '
        'Target="theme.xml"/>',
        more={
            "word/theme.xml": f'<a:theme xmlns:a="{office}/drawingml/2006/main"><a:themeElements>'
            '<a:clrScheme><a:accent1><a:srgbClr val="18A303"/></a:accent1></a:clrScheme>'
            "</a:themeElements></a:theme>"
        },
    )
    page = page_without_a_picture(data, "docx")
    texts = [line["text"] for line in page["lines"]]
    assert {"Letterhead", "Costs", "PIT", "A footnote"} <= set(texts)
    assert "\u202e3\u202c☐or 4" in texts
    assert [line["text"] for line in page["lines"] if line["heading"]] == ["Costs"]
    assert page == word_page(data)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_a_text_file_opens_behind_the_lock(encoding: str) -> None:
    page = page_without_a_picture("Tax;SSP\r\nنقدا;5,000\r\n".encode(encoding), "text")
    assert [line["text"] for line in page["lines"]] == ["Tax", "SSP", "نقدا", "5,000"]
    assert len(page["tables"]) == 1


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
