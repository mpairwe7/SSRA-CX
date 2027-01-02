"""Opens one untrusted document and hands out its pages as pixels and text lines.

This module runs in a process of its own for every document (`open_pages.py <kind> <most pages> <processor seconds> [first page]`). PDF and image
parsers are the part of the service that hostile bytes reach first, so the process gets no models, no
secrets and hard limits on memory and processor time, and the parent ends it when its time is over.
Before it looks at the document it gives up files, connections, programs and other processes
(`lock.py`), so whatever a parser needs has to be loaded in `_load_parsers`.

`open_pages.py check` only tells whether the lock holds on this computer.

Input: the document on standard input. Output: for each page one line of JSON, followed by the pixels
(`height * width * 3` bytes, RGB). A Word or text file has no picture (ADR-063): its output is one line
of JSON with the whole page of the contract. An error is one line of JSON with the key `error`.
"""

from __future__ import annotations

import codecs
import io
import json
import resource
import sys
from typing import Any, BinaryIO

import numpy as np

from reader.lock import LockError, lock

RENDER_DPI = 200
MAX_PAGE_PIXELS = 12_000_000
# The models get a picture whose short side has a fixed size. A strip of 100 x 60,000 pixels would
# become a picture that fills the memory.
MAX_SIDES_RATIO = 10
MAX_NATIVE_LINES = 4_000
# A page full of small print has about 10,000 letters.
MAX_NATIVE_CHARS = 100_000
MAX_LINE_CHARS = 2_000
SCAN_SHARE = 0.7
MEMORY_LIMIT_BYTES = 2 * 1024**3
_IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "TIFF")


class DocumentRefusedError(Exception):
    """The document cannot be read. The text is safe to show: it never repeats the document."""


def _emit(out: BinaryIO, header: dict[str, Any], pixels: np.ndarray | None = None) -> None:
    out.write(json.dumps(header, ensure_ascii=True).encode() + b"\n")
    if pixels is not None:
        out.write(np.ascontiguousarray(pixels).tobytes())
    out.flush()


def _refuse_strip(width: float, height: float) -> None:
    if max(width, height) > MAX_SIDES_RATIO * min(width, height):
        raise DocumentRefusedError("image_too_large")


def _native_lines(page: Any, scale: float) -> list[dict[str, Any]]:
    """Return the text that the file itself states, line by line, with boxes in page pixels."""
    height = page.get_height()
    text_page = page.get_textpage()
    lines: list[dict[str, Any]] = []
    left_over = MAX_NATIVE_CHARS
    try:
        for index in range(text_page.count_rects()):
            if len(lines) >= MAX_NATIVE_LINES or left_over <= 0:
                break
            left, bottom, right, top = text_page.get_rect(index)
            text = text_page.get_text_bounded(left, bottom, right, top)
            text = " ".join(text.split())[:MAX_LINE_CHARS]
            left_over -= len(text)
            if text:
                box = [left, height - top, right, height - bottom]
                lines.append({"text": text, "box": [round(v * scale, 1) for v in box]})
    finally:
        text_page.close()
    return lines


def _is_one_picture(page: Any) -> bool:
    """Tell whether a picture fills the page, as in a scan.

    Text under such a picture is the guess of another machine. In SSRA's signed Taxation Amendment Act
    2012 it says `l0%` where the page shows 10%. So it does not count as text that the file states.
    """
    import pypdfium2.raw as raw

    width, height = page.get_size()
    for item in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3):
        left, bottom, right, top = item.get_bounds()
        wide = min(right, width) - max(left, 0.0)
        high = min(top, height) - max(bottom, 0.0)
        if wide > 0 and high > 0 and wide * high > SCAN_SHARE * width * height:
            return True
    return False


def _pdf_pages(data: bytes, first: int, max_pages: int, out: BinaryIO) -> None:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise DocumentRefusedError("encrypted_or_damaged_pdf") from exc
    try:
        # Without this, what somebody typed into a form is left out of the picture without a word.
        pdf.init_forms()
        count = len(pdf)
        if count == 0:
            raise DocumentRefusedError("no_pages")
        for number in range(first, min(count, first + max_pages - 1) + 1):
            page = pdf[number - 1]
            scale = RENDER_DPI / 72
            pixels = page.get_width() * page.get_height() * scale * scale
            if pixels <= 0:
                raise DocumentRefusedError("empty_page")
            _refuse_strip(page.get_width(), page.get_height())
            if pixels > MAX_PAGE_PIXELS:
                scale *= (MAX_PAGE_PIXELS / pixels) ** 0.5
            # The boxes of a turned page do not fit its picture, so such a page is read like a scan.
            as_scan = _is_one_picture(page) or page.get_rotation() != 0
            lines = [] if as_scan else _native_lines(page, scale)
            # Annotations and form fields are drawn too. What a person sees is what is read.
            image = page.render(scale=scale, rev_byteorder=True).to_numpy()[:, :, :3]
            _emit(
                out,
                {
                    "page": number,
                    "page_count": count,
                    "height": image.shape[0],
                    "width": image.shape[1],
                    "native_lines": lines,
                },
                image,
            )
            page.close()
    finally:
        pdf.close()


def _image_pages(data: bytes, max_pages: int, out: BinaryIO) -> None:
    from PIL import Image, ImageOps, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = 60_000_000
    try:
        image = Image.open(io.BytesIO(data), formats=_IMAGE_FORMATS)
        count = int(getattr(image, "n_frames", 1))
        for number in range(1, min(count, max_pages) + 1):
            image.seek(number - 1)
            if image.width * image.height > Image.MAX_IMAGE_PIXELS:
                raise DocumentRefusedError("image_too_large")
            _refuse_strip(image.width, image.height)
            frame = ImageOps.exif_transpose(image)
            frame = frame.convert("RGBA" if frame.has_transparency_data else "RGB")
            if frame.width * frame.height > MAX_PAGE_PIXELS:
                factor = (MAX_PAGE_PIXELS / (frame.width * frame.height)) ** 0.5
                frame = frame.resize((int(frame.width * factor), int(frame.height * factor)))
            if frame.mode == "RGBA":
                # Without a sheet below it, text that nobody can see would become black on white.
                sheet = Image.new("RGBA", frame.size, "white")
                frame = Image.alpha_composite(sheet, frame).convert("RGB")
            pixels = np.asarray(frame)
            _emit(
                out,
                {
                    "page": number,
                    "page_count": count,
                    "height": pixels.shape[0],
                    "width": pixels.shape[1],
                    "native_lines": [],
                },
                pixels,
            )
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise DocumentRefusedError("unreadable_image") from exc


def _load_parsers(kind: str) -> None:
    """Load what the parsers of this kind load later by themselves, when the lock would stop them."""
    if kind == "pdf":
        import pypdfium2.raw  # noqa: F401

        codecs.lookup("utf-16-le")  # For the text of a page.
    elif kind == "docx":
        import reader.word

        codecs.lookup("cp437")  # For the names in an old zip file.
    elif kind == "text":
        import reader.plain  # noqa: F401

        codecs.lookup("utf-8-sig")
        codecs.lookup("utf-16")
    else:
        from PIL import (  # noqa: F401
            ImageCms,
            ImageOps,
            JpegImagePlugin,
            MpoImagePlugin,
            PngImagePlugin,
            TiffImagePlugin,
            WebPImagePlugin,
        )


def _is_locked() -> bool:
    lock()
    try:
        with open("/proc/self/environ", "rb"):
            return False
    except PermissionError:
        return True


def main() -> None:
    if sys.argv[1:] == ["check"]:
        try:
            sys.exit(0 if _is_locked() else 1)
        except LockError as exc:
            sys.exit(str(exc))
    kind, max_pages, cpu_seconds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    first = int(sys.argv[4]) if len(sys.argv) > 4 else 1
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    out = sys.stdout.buffer
    data = sys.stdin.buffer.read()
    _load_parsers(kind)
    lock()
    try:
        if kind == "pdf":
            _pdf_pages(data, first, max_pages, out)
        elif kind == "docx":
            from reader.word import word_page

            _emit(out, word_page(data))
        elif kind == "text":
            from reader.plain import text_page

            _emit(out, text_page(data))
        else:
            _image_pages(data, max_pages, out)
    except DocumentRefusedError as exc:
        _emit(out, {"error": str(exc)})
    except MemoryError:
        _emit(out, {"error": "too_large_to_open"})


if __name__ == "__main__":
    main()
