"""Opens one untrusted document and hands out its pages as pixels and text lines.

This module runs in a process of its own for every document (`python -m reader.pages`). PDF and image
parsers are the part of the service that hostile bytes reach first, so the process gets no models, no
secrets and hard limits on memory and processor time, and the parent ends it when its time is over.

Input: the document on standard input. Output: for each page one line of JSON, followed by the pixels
(`height * width * 3` bytes, RGB). An error is one line of JSON with the key `error`.
"""

from __future__ import annotations

import io
import json
import resource
import sys
from typing import Any, BinaryIO

import numpy as np

RENDER_DPI = 200
MAX_PAGE_PIXELS = 12_000_000
MAX_NATIVE_LINES = 4_000
MAX_LINE_CHARS = 2_000
MEMORY_LIMIT_BYTES = 2 * 1024**3
_IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "TIFF")


class DocumentRefusedError(Exception):
    """The document cannot be read. The text is safe to show: it never repeats the document."""


def _emit(out: BinaryIO, header: dict[str, Any], pixels: np.ndarray | None = None) -> None:
    out.write(json.dumps(header, ensure_ascii=True).encode() + b"\n")
    if pixels is not None:
        out.write(np.ascontiguousarray(pixels).tobytes())
    out.flush()


def _native_lines(page: Any, scale: float) -> tuple[list[dict[str, Any]], bool]:
    """Return the text that the file itself states, line by line, with boxes in page pixels."""
    height = page.get_height()
    text_page = page.get_textpage()
    lines: list[dict[str, Any]] = []
    try:
        for index in range(text_page.count_rects()):
            if len(lines) >= MAX_NATIVE_LINES:
                return lines, True
            left, bottom, right, top = text_page.get_rect(index)
            text = text_page.get_text_bounded(left, bottom, right, top)
            text = " ".join(text.split())[:MAX_LINE_CHARS]
            if text:
                box = [left, height - top, right, height - bottom]
                lines.append({"text": text, "box": [round(v * scale, 1) for v in box]})
    finally:
        text_page.close()
    return lines, False


def _pdf_pages(data: bytes, max_pages: int, out: BinaryIO) -> None:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise DocumentRefusedError("encrypted_or_damaged_pdf") from exc
    try:
        count = len(pdf)
        if count == 0:
            raise DocumentRefusedError("no_pages")
        for number in range(1, min(count, max_pages) + 1):
            page = pdf[number - 1]
            scale = RENDER_DPI / 72
            pixels = page.get_width() * page.get_height() * scale * scale
            if pixels <= 0:
                raise DocumentRefusedError("empty_page")
            if pixels > MAX_PAGE_PIXELS:
                scale *= (MAX_PAGE_PIXELS / pixels) ** 0.5
            lines, cut = _native_lines(page, scale)
            # Annotations and form fields are drawn too: what a person sees is what is read.
            image = page.render(scale=scale, rev_byteorder=True).to_numpy()[:, :, :3]
            _emit(
                out,
                {
                    "page": number,
                    "page_count": count,
                    "height": image.shape[0],
                    "width": image.shape[1],
                    "native_lines": lines,
                    "native_lines_cut": cut,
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
            frame = ImageOps.exif_transpose(image).convert("RGB")
            if frame.width * frame.height > MAX_PAGE_PIXELS:
                factor = (MAX_PAGE_PIXELS / (frame.width * frame.height)) ** 0.5
                frame = frame.resize((int(frame.width * factor), int(frame.height * factor)))
            pixels = np.asarray(frame)
            _emit(
                out,
                {
                    "page": number,
                    "page_count": count,
                    "height": pixels.shape[0],
                    "width": pixels.shape[1],
                    "native_lines": [],
                    "native_lines_cut": False,
                },
                pixels,
            )
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise DocumentRefusedError("unreadable_image") from exc


def main() -> None:
    kind, max_pages, cpu_seconds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    out = sys.stdout.buffer
    data = sys.stdin.buffer.read()
    try:
        if kind == "pdf":
            _pdf_pages(data, max_pages, out)
        else:
            _image_pages(data, max_pages, out)
    except DocumentRefusedError as exc:
        _emit(out, {"error": str(exc)})
    except MemoryError:
        _emit(out, {"error": "too_large_to_open"})


if __name__ == "__main__":
    main()
