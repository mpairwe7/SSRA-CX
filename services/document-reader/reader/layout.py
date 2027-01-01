"""Order of reading and tables, worked out from positions and printed lines.

Nothing here guesses. A table is reported only where the page shows its lines, and each cell holds the
text that lies inside its four sides. Text in columns without printed lines stays ordinary lines.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

import numpy as np
from PIL import Image
from scipy import ndimage

Box = tuple[float, float, float, float]

# The limits of a table in the contract (`ssra_documents.reading.Table`).
MAX_ROWS, MAX_COLUMNS, MAX_CELLS = 500, 100, 5_000


@dataclass
class Cell:
    row: int
    column: int
    row_span: int
    column_span: int
    box: Box


@dataclass
class Grid:
    """A table with printed lines. `is_regular` is false when its cells do not fill the rectangle."""

    box: Box
    rows: int
    columns: int
    is_regular: bool
    cells: list[Cell] = field(default_factory=list[Cell])


def grey_of(page: np.ndarray) -> np.ndarray:
    return np.asarray(Image.fromarray(page).convert("L"))


def sharpness(page: np.ndarray) -> float:
    """Return the variance of the second derivative at a width of 1,000 pixels. Blur makes it small."""
    image = Image.fromarray(page).convert("L")
    image = image.resize((1000, max(1, round(image.height * 1000 / image.width))))
    return float(ndimage.laplace(np.asarray(image, np.float32)).var())


def slant_degrees(page: np.ndarray) -> float:
    """Return by how many degrees the lines of text slope, between -4 and 4."""
    image = Image.fromarray(page).convert("L")
    image.thumbnail((800, 800))
    pixels = np.asarray(image)
    dark = Image.fromarray(((pixels < pixels.mean() - 0.7 * pixels.std()) * 255).astype(np.uint8))

    def steps(angle: float) -> float:
        rows = np.asarray(dark.rotate(angle)).sum(axis=1, dtype=np.float64)
        return float(((rows[1:] - rows[:-1]) ** 2).sum())

    coarse = max((a / 2 for a in range(-8, 9)), key=steps)
    fine = max((coarse + a / 10 for a in range(-5, 6)), key=steps)
    return fine if steps(fine) > 1.05 * steps(0) else 0.0


def rotate(page: np.ndarray, degrees: float) -> np.ndarray:
    """Turn the page on a sheet that is large enough, so that nothing at an edge is cut off."""
    turned = Image.fromarray(page).rotate(
        degrees, Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255)
    )
    return np.asarray(turned)


def _edges(values: list[float], tolerance: float) -> list[float]:
    """Merge positions that belong to one printed line."""
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - groups[-1][-1] <= tolerance:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / len(group) for group in groups]


def _long_runs(dark: np.ndarray, length: int, axis: int) -> np.ndarray:
    """Keep only dark runs of at least this length along one axis: printed lines, not letters."""
    full = ndimage.minimum_filter1d(dark.astype(np.uint8), length, axis=axis)
    # An even window lies one pixel off the middle, and the second pass has to undo that.
    return (
        ndimage.maximum_filter1d(full, length, axis=axis, origin=-1 if length % 2 == 0 else 0) > 0
    )


def _thin_lines(dark: np.ndarray, length: int, thickness: int, axis: int) -> np.ndarray:
    """Return printed lines along one axis: long in it and thin across it.

    White letters on a dark bar would otherwise look like a table: the bar is darker than the letters.
    """
    lines = _long_runs(dark, length, axis)
    return lines & ~_long_runs(lines, thickness, 1 - axis)


def _widened(mask: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    return ndimage.maximum_filter(mask.astype(np.uint8), size) > 0


def find_grids(page: np.ndarray) -> list[Grid]:
    """Return the tables of the page whose lines are printed."""
    grey = grey_of(page).astype(np.float32)
    height, width = grey.shape
    unit = max(height, width) / 2339  # An A4 page at 200 dots per inch.
    dark = grey < ndimage.uniform_filter(grey, 31) - 12
    long = max(20, round(48 * unit))
    bridge = max(3, round(7 * unit)) | 1
    thick = max(6, round(9 * unit))
    across = _widened(_thin_lines(dark, long, thick, axis=1), (3, bridge * 2 + 1))
    down = _widened(_thin_lines(dark, long, thick, axis=0), (bridge * 2 + 1, 3))
    lines = across | down
    labels, _ = ndimage.label(lines, structure=np.ones((3, 3)))
    grids: list[Grid] = []
    for place in ndimage.find_objects(labels):
        top, left = place[0].start, place[1].start
        high, wide = place[0].stop - top, place[1].stop - left
        if wide < 0.15 * width or high < 30 * unit:
            continue
        part = lines[top : top + high, left : left + wide]
        grid = _cells(part, (left, top), unit)
        if grid is not None:
            grids.append(grid)
    return sorted(grids, key=lambda g: g.box[1])


def _cells(part: np.ndarray, origin: tuple[int, int], unit: float) -> Grid | None:
    labels, _ = ndimage.label(~np.pad(part, 1))
    outside = int(labels[0, 0])
    areas = np.bincount(labels.ravel())
    boxes: list[tuple[int, int, int, int]] = []
    for index, place in enumerate(ndimage.find_objects(labels), start=1):
        y, x = place[0].start, place[1].start
        h, w = place[0].stop - y, place[1].stop - x
        if index == outside or w < 14 * unit or h < 14 * unit:
            continue
        if areas[index] < 0.8 * w * h:  # Not a rectangle: a stamp, a drawing or an open corner.
            continue
        boxes.append((x - 1, y - 1, x - 1 + w, y - 1 + h))
    if not 4 <= len(boxes) <= MAX_CELLS:
        return None
    near = 10 * unit
    xs = _edges([b[0] for b in boxes] + [b[2] for b in boxes], near)
    ys = _edges([b[1] for b in boxes] + [b[3] for b in boxes], near)

    def at(edges: list[float], value: float) -> int:
        return min(range(len(edges)), key=lambda i: abs(edges[i] - value))

    rows, columns = len(ys) - 1, len(xs) - 1
    if not (2 <= rows <= MAX_ROWS and 2 <= columns <= MAX_COLUMNS):
        return None
    taken = np.zeros((rows, columns), np.int32)
    cells: list[Cell] = []
    for x1, y1, x2, y2 in sorted(boxes, key=lambda b: (b[1], b[0])):
        row, column = at(ys, y1), at(xs, x1)
        row_span, column_span = max(1, at(ys, y2) - row), max(1, at(xs, x2) - column)
        taken[row : row + row_span, column : column + column_span] += 1
        left, top = origin
        cells.append(
            Cell(row, column, row_span, column_span, (x1 + left, y1 + top, x2 + left, y2 + top))
        )
    cells.sort(key=lambda cell: (cell.row, cell.column))
    left, top = origin
    return Grid(
        box=(left, top, left + part.shape[1], top + part.shape[0]),
        rows=rows,
        columns=columns,
        is_regular=bool((taken == 1).all()),
        cells=cells,
    )


def split_at_cells(boxes: list[Box], grids: list[Grid]) -> list[Box]:
    """Cut a found line where it crosses from one cell into the next.

    The finder joins neighbouring columns now and then, and `100 | 50` would be read as `100,50`.
    """
    result: list[Box] = []
    for box in boxes:
        left, top, right, bottom = box
        middle = (top + bottom) / 2
        parts: list[Box] = []
        for grid in grids:
            if not (grid.box[1] <= middle <= grid.box[3]):
                continue
            for cell in grid.cells:
                x1, y1, x2, y2 = cell.box
                if y1 <= middle <= y2 and min(right, x2) - max(left, x1) > 0.3 * (bottom - top):
                    parts.append((max(left, x1), top, min(right, x2), bottom))
        if len(parts) > 1:
            result.extend(parts)
            # What stands beside the table on the same line is a piece of its own.
            end = left
            for start, stop in [*sorted((p[0], p[2]) for p in parts), (right, right)]:
                if start - end > 0.3 * (bottom - top):
                    result.append((end, top, start, bottom))
                end = max(end, stop)
        else:
            result.append(box)
    return result


def holding_cell(box: Box, grids: list[Grid]) -> tuple[int, int] | None:
    """Return the table and the cell in which the middle of the box lies."""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    for g, grid in enumerate(grids):
        for c, cell in enumerate(grid.cells):
            x1, y1, x2, y2 = cell.box
            if x1 <= x <= x2 and y1 <= y <= y2:
                return g, c
    return None


def reading_order(boxes: list[Box], right_to_left: bool = False) -> list[list[int]]:
    """Return the boxes in the order of reading, grouped into printed lines.

    The page is cut along empty stripes: first between columns, then between paragraphs.
    """
    if not boxes:
        return []
    tall = median(b[3] - b[1] for b in boxes)

    def stripe(indexes: list[int], low: int, high: int) -> tuple[float, float]:
        """Return the widest empty stripe and its middle, along one axis."""
        end, best, middle = -1e9, 0.0, 0.0
        for start, stop in sorted((boxes[i][low], boxes[i][high]) for i in indexes):
            if end > -1e9 and start - end > best:
                best, middle = start - end, (start + end) / 2
            end = max(end, stop)
        return best, middle

    def cut(indexes: list[int]) -> list[list[int]]:
        if len(indexes) > 1:
            gap, where = stripe(indexes, 0, 2)
            rows_left = [i for i in indexes if boxes[i][0] < where]
            rows_right = [i for i in indexes if boxes[i][0] >= where]
            # A column has several lines. One wide space within a single line is no column.
            if gap > 1.1 * tall and min(len(rows_left), len(rows_right)) >= 2:
                first, second = (
                    (rows_right, rows_left) if right_to_left else (rows_left, rows_right)
                )
                return cut(first) + cut(second)
            gap, where = stripe(indexes, 1, 3)
            if gap > 0.15 * tall:
                return cut([i for i in indexes if boxes[i][1] < where]) + cut(
                    [i for i in indexes if boxes[i][1] >= where]
                )
        return _rows(indexes)

    def _rows(indexes: list[int]) -> list[list[int]]:
        rows: list[list[int]] = []
        for i in sorted(indexes, key=lambda i: (boxes[i][1] + boxes[i][3]) / 2):
            middle = (boxes[i][1] + boxes[i][3]) / 2
            if rows:
                last = [(boxes[j][1] + boxes[j][3]) / 2 for j in rows[-1]]
                if middle - sum(last) / len(last) < 0.5 * tall:
                    rows[-1].append(i)
                    continue
            rows.append([i])
        return [sorted(row, key=lambda i: boxes[i][0], reverse=right_to_left) for row in rows]

    return cut(list(range(len(boxes))))
