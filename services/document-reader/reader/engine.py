"""Finds and recognises text lines with ONNX models on the processor.

Three recognisers share the work, because none is right for everything that SSRA receives:

* `latin` reads English and Juba Arabic in Latin letters.
* `arabic` reads Arabic letters.
* `digits` reads every line with a number a second time. It is another model with other training data,
  so the two seldom make the same mistake. A number on which they differ is never used without a person.

The models are files that a person has put in place. Their SHA-256 must match `models.lock.json`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage

# The official builds report their use to Microsoft unless this is set before the import.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime as ort

_LINE_HEIGHT = 48
_WIDEST_LINE = 3200
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
# Runs that are written from left to right inside an Arabic line: Latin words, numbers, addresses.
_LEFT_TO_RIGHT_RE = re.compile(
    r"[0-9A-Za-z\u0660-\u0669]"
    # With the Arabic point and comma for numbers, U+066B and U+066C.
    r"(?:[0-9A-Za-z\u0660-\u0669\u066b\u066c.,:/%+\-@_&=?#' ]*[0-9A-Za-z\u0660-\u0669/%])?"
)
_MIRRORED = str.maketrans("()[]{}<>«»", ")(][}{><»«")


class ModelRefusedError(RuntimeError):
    """A model file is missing or is not the file that was approved."""


@dataclass
class Line:
    """One recognised piece of text. `box` is left, top, right, bottom in page pixels."""

    text: str
    confidence: float
    box: tuple[float, float, float, float]
    script: str = "latin"
    second_text: str | None = None
    weakest: float = 1.0


def logical_order(shown: str) -> str:
    """Turn a line with Arabic letters from the order on the page into the order of reading.

    The recogniser writes what it sees from left to right. Arabic is read from right to left, but
    numbers and Latin words inside it keep their direction.
    """
    if not _ARABIC_RE.search(shown):
        return shown
    turned = shown[::-1].translate(_MIRRORED)
    return _LEFT_TO_RIGHT_RE.sub(lambda match: match.group(0)[::-1], turned)


def resized(pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    return np.asarray(Image.fromarray(pixels).resize((width, height), Image.Resampling.BILINEAR))


def load_lock(path: Path) -> dict[str, dict[str, Any]]:
    models: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["models"]
    return models


def verified_model_files(folder: Path, lock: dict[str, dict[str, Any]]) -> dict[str, Path]:
    """Return the path of every locked file, or refuse if one is missing or differs."""
    found: dict[str, Path] = {}
    for role, model in lock.items():
        for kind, expected in model["files"].items():
            path = folder / model["name"] / kind
            if not path.is_file():
                raise ModelRefusedError(f"{role}: {model['name']}/{kind} is missing")
            with path.open("rb") as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
            if actual != expected:
                raise ModelRefusedError(f"{role}: {model['name']}/{kind} is not the approved file")
            found[f"{role}/{kind}"] = path
    return found


def _alphabet(config: Path) -> list[str]:
    """Read `PostProcess.character_dict` from the model's own configuration (JSON or YAML list)."""
    letters: list[str] = []
    inside = False
    for raw in config.read_text(encoding="utf-8").splitlines():
        if raw.strip() == "character_dict:":
            inside = True
        elif inside:
            if not raw.startswith("  - "):
                break
            letters.append(_yaml_scalar(raw[4:]))
    if not letters:
        raise ModelRefusedError(f"{config.parent.name}: no alphabet")
    return ["", *letters, " "]


def _yaml_scalar(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return str(json.loads(value))
    return value


KeepTime = Callable[[], None]
"""Raises an error as soon as the time for the document is over. It is called between steps."""


def no_limit() -> None:
    """Let the work take as long as it takes, for the tools on the command line."""


class _Recogniser:
    def __init__(self, model: Path, config: Path, options: ort.SessionOptions) -> None:
        self._session = ort.InferenceSession(
            str(model), options, providers=["CPUExecutionProvider"]
        )
        self._input = self._session.get_inputs()[0].name
        self._alphabet = _alphabet(config)

    def read(self, crops: list[np.ndarray], keep_time: KeepTime) -> list[tuple[str, float, float]]:
        """Return text, mean confidence and the confidence of the weakest letter for each crop."""
        results: list[tuple[str, float, float]] = [("", 0.0, 0.0)] * len(crops)
        by_width = sorted(range(len(crops)), key=lambda i: crops[i].shape[1] / crops[i].shape[0])
        batch: list[int] = []
        for position, index in enumerate(by_width):
            batch.append(index)
            upcoming = by_width[position + 1] if position + 1 < len(by_width) else None
            if len(batch) == 8 or upcoming is None or self._is_wider(crops, batch[0], upcoming):
                keep_time()
                self._read_batch(crops, batch, results)
                batch = []
        return results

    @staticmethod
    def _is_wider(crops: list[np.ndarray], first: int, upcoming: int) -> bool:
        def ratio(i: int) -> float:
            return crops[i].shape[1] / crops[i].shape[0]

        return ratio(upcoming) > max(4.0, ratio(first) * 1.3)

    def _read_batch(
        self, crops: list[np.ndarray], batch: list[int], results: list[tuple[str, float, float]]
    ) -> None:
        widths = [
            min(_WIDEST_LINE, max(16, round(crops[i].shape[1] * _LINE_HEIGHT / crops[i].shape[0])))
            for i in batch
        ]
        full = max(320, (max(widths) + 7) // 8 * 8)
        pixels = np.zeros((len(batch), 3, _LINE_HEIGHT, full), np.float32)
        for row, (index, width) in enumerate(zip(batch, widths, strict=True)):
            shrunk = resized(crops[index], width, _LINE_HEIGHT)
            # The models were trained with the colour channels in the order blue, green, red.
            pixels[row, :, :, :width] = (
                shrunk[:, :, ::-1].astype(np.float32).transpose(2, 0, 1) / 127.5 - 1
            )
        scores = self._session.run(None, {self._input: pixels})[0]
        best = scores.argmax(axis=2)
        sure = scores.max(axis=2)
        for row, index in enumerate(batch):
            letters = best[row]
            kept = letters != 0
            kept[1:] &= letters[1:] != letters[:-1]
            if kept.any():
                text = "".join(self._alphabet[int(i)] for i in letters[kept])
                results[index] = (text, float(sure[row][kept].mean()), float(sure[row][kept].min()))


class Engine:
    """The verified models, ready to read pages. One page at a time: the caller holds a lock."""

    def __init__(
        self, folder: Path, lock_file: Path, threads: int = 2, longest_side: int = 1600
    ) -> None:
        lock = load_lock(lock_file)
        files = verified_model_files(folder, lock)
        self.versions = {
            role: {"name": model["name"], "sha256": model["files"]["inference.onnx"]}
            for role, model in lock.items()
        }
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self._longest_side = longest_side
        self._finder = ort.InferenceSession(
            str(files["finder/inference.onnx"]), options, providers=["CPUExecutionProvider"]
        )
        self._turner = ort.InferenceSession(
            str(files["turner/inference.onnx"]), options, providers=["CPUExecutionProvider"]
        )
        self._readers = {
            role: _Recogniser(
                files[f"{role}/inference.onnx"], files[f"{role}/inference.yml"], options
            )
            for role in ("latin", "arabic", "digits")
        }

    def quarter_turns(self, page: np.ndarray) -> int:
        """Return how many quarter turns (counter-clockwise) bring the page upright."""
        height, width = page.shape[:2]
        scale = 256 / min(height, width)
        small = resized(page, max(256, round(width * scale)), max(256, round(height * scale)))
        top, left = (small.shape[0] - 224) // 2, (small.shape[1] - 224) // 2
        cut = small[top : top + 224, left : left + 224, ::-1].astype(np.float32) / 255
        pixels = ((cut - _MEAN) / _STD).transpose(2, 0, 1)[None].astype(np.float32)
        scores = self._turner.run(None, {self._turner.get_inputs()[0].name: pixels})[0][0]
        turned = int(scores.argmax())
        return turned if float(scores[turned]) >= 0.9 else 0

    def find(self, page: np.ndarray) -> list[tuple[float, float, float, float]]:
        """Return the boxes of the text lines of an upright page."""
        height, width = page.shape[:2]
        scale = min(1.0, self._longest_side / max(height, width))
        size = (max(32, round(width * scale / 32) * 32), max(32, round(height * scale / 32) * 32))
        small = resized(page, *size)[:, :, ::-1].astype(np.float32) / 255
        pixels = ((small - _MEAN) / _STD).transpose(2, 0, 1)[None].astype(np.float32)
        heat = self._finder.run(None, {self._finder.get_inputs()[0].name: pixels})[0][0, 0]
        labels, count = ndimage.label(heat > 0.2, structure=np.ones((3, 3)))
        places = ndimage.find_objects(labels)
        sure = ndimage.mean(heat, labels, range(1, count + 1))
        boxes: list[tuple[float, float, float, float]] = []
        across, down = width / size[0], height / size[1]
        for place, confidence in zip(places, sure, strict=True):
            rows, columns = place
            h, w = rows.stop - rows.start, columns.stop - columns.start
            if min(w, h) < 3 or confidence < 0.45:
                continue
            # The model marks the middle of a line. This much is missing on each side.
            grow = w * h * 1.4 / (2 * (w + h))
            boxes.append(
                (
                    max(0.0, (columns.start - grow) * across),
                    max(0.0, (rows.start - grow) * down),
                    min(float(width), (columns.stop + grow) * across),
                    min(float(height), (rows.stop + grow) * down),
                )
            )
        return boxes

    def read(
        self,
        page: np.ndarray,
        boxes: list[tuple[float, float, float, float]],
        keep_time: KeepTime = no_limit,
    ) -> list[Line]:
        """Recognise the text in the boxes, with the alphabet that fits each line."""
        crops: list[np.ndarray] = []
        kept: list[tuple[float, float, float, float]] = []
        for left, top, right, bottom in boxes:
            crop = page[int(top) : int(np.ceil(bottom)), int(left) : int(np.ceil(right))]
            if crop.shape[0] >= 6 and crop.shape[1] >= 4:
                crops.append(crop)
                kept.append((left, top, right, bottom))
        lines = [
            Line(text.strip(), sure, box, weakest=weakest)
            for (text, sure, weakest), box in zip(
                self._readers["latin"].read(crops, keep_time), kept, strict=True
            )
        ]
        doubtful = [i for i, line in enumerate(lines) if line.confidence < 0.9]
        # A page in Arabic gives many doubtful lines. Read all of it again, or only the doubtful ones.
        again = list(range(len(lines))) if len(doubtful) * 3 > len(lines) else doubtful
        for i, (text, sure, weakest) in zip(
            again,
            self._readers["arabic"].read([crops[i] for i in again], keep_time),
            strict=True,
        ):
            if _ARABIC_RE.search(text) and sure > lines[i].confidence:
                lines[i] = Line(
                    logical_order(text.strip()), sure, kept[i], "arabic", weakest=weakest
                )
        numbered = [i for i, line in enumerate(lines) if re.search(r"\d", line.text)]
        second = self._readers["digits"].read(
            [crops[i] for i in numbered if lines[i].script == "latin"], keep_time
        )
        for i, (text, _, _) in zip(
            [i for i in numbered if lines[i].script == "latin"], second, strict=True
        ):
            lines[i].second_text = text.strip()
        return [line for line in lines if line.text]
