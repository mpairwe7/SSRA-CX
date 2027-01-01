"""Tables, cells and the order of reading."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw
from reader import layout


def page(width: int = 1654, height: int = 2339, colour: int = 255) -> Image.Image:
    return Image.new("RGB", (width, height), (colour, colour, colour))


def with_table(rows: int, columns: int, *, slant: float = 0) -> np.ndarray:
    image = page()
    draw = ImageDraw.Draw(image)
    for r in range(rows + 1):
        draw.line((200, 300 + 50 * r, 200 + 250 * columns, 300 + 50 * r), fill=(0, 0, 0), width=3)
    for c in range(columns + 1):
        draw.line((200 + 250 * c, 300, 200 + 250 * c, 300 + 50 * rows), fill=(0, 0, 0), width=3)
    if slant:
        image = image.rotate(slant, fillcolor=(255, 255, 255))
    return np.asarray(image)


@pytest.mark.parametrize(("rows", "columns"), [(4, 3), (20, 5)])
def test_a_printed_table_is_found_with_its_cells(rows: int, columns: int) -> None:
    grids = layout.find_grids(with_table(rows, columns))
    assert [(g.rows, g.columns, g.is_regular) for g in grids] == [(rows, columns, True)]
    assert len(grids[0].cells) == rows * columns


def test_a_merged_cell_spans_its_columns() -> None:
    image = Image.fromarray(with_table(4, 3))
    ImageDraw.Draw(image).line((450, 304, 450, 346), fill=(255, 255, 255), width=5)
    cells = layout.find_grids(np.asarray(image))[0].cells
    assert [c.column_span for c in cells if c.row == 0] == [2, 1]


def test_text_beside_a_table_is_not_lost_when_its_line_is_cut() -> None:
    (grid,) = layout.find_grids(with_table(3, 2))
    first, second = (cell for cell in grid.cells if cell.row == 1)
    left, right = grid.box[0] - 150, grid.box[2] + 200
    middle = (first.box[1] + first.box[3]) / 2
    found = layout.split_at_cells([(left, middle - 15, right, middle + 15)], [grid])
    ends = sorted((round(box[0]), round(box[2])) for box in found)
    assert ends == [
        (round(left), round(first.box[0])),
        (round(first.box[0]), round(first.box[2])),
        (round(second.box[0]), round(second.box[2])),
        (round(second.box[2]), round(right)),
    ]


def test_white_letters_on_a_dark_bar_are_no_table() -> None:
    image = page(colour=40)
    draw = ImageDraw.Draw(image)
    for row in range(5):
        for column in range(12):
            draw.rectangle(
                (300 + 60 * column, 400 + 70 * row, 335 + 60 * column, 440 + 70 * row),
                outline=(255, 255, 255),
                width=6,
            )
    assert layout.find_grids(np.asarray(image)) == []


def test_text_in_two_columns_is_read_column_by_column() -> None:
    left = [(100.0, 100.0 + 40 * i, 700.0, 130.0 + 40 * i) for i in range(4)]
    right = [(900.0, 100.0 + 40 * i, 1500.0, 130.0 + 40 * i) for i in range(4)]
    boxes = [box for pair in zip(left, right, strict=True) for box in pair]
    order = [boxes[i] for group in layout.reading_order(boxes) for i in group]
    assert order == left + right
    turned = [boxes[i] for group in layout.reading_order(boxes, True) for i in group]
    assert turned == right + left


def test_pieces_on_one_printed_line_stay_together() -> None:
    boxes = [(500.0, 102.0, 700.0, 130.0), (100.0, 100.0, 480.0, 131.0)]
    assert layout.reading_order(boxes) == [[1, 0]]


@pytest.mark.parametrize("slant", [-2.0, 1.5])
def test_a_slanted_page_is_measured(slant: float) -> None:
    image = page()
    draw = ImageDraw.Draw(image)
    for row in range(40):
        draw.rectangle((200, 200 + 45 * row, 1400, 218 + 45 * row), fill=(0, 0, 0))
    turned = np.asarray(image.rotate(slant, fillcolor=(255, 255, 255)))
    assert abs(layout.slant_degrees(turned) + slant) <= 0.3


def test_a_grid_that_no_table_has_costs_no_time_and_is_no_table() -> None:
    pixels = np.full((3000, 3000, 3), 255, np.uint8)
    pixels[::24] = pixels[1::24] = 0
    pixels[:, ::24] = pixels[:, 1::24] = 0
    assert layout.find_grids(pixels) == []


@pytest.mark.parametrize("degrees", [-4.0, 2.0])
def test_nothing_at_an_edge_is_cut_off_when_a_page_is_turned(degrees: float) -> None:
    page = np.full((1000, 700, 3), 255, np.uint8)
    for rows in (slice(0, 20), slice(-20, None)):
        for columns in (slice(0, 20), slice(-20, None)):
            page[rows, columns] = 0
    dark = (layout.rotate(page, degrees) < 128).all(axis=2).sum()
    assert dark == pytest.approx(4 * 20 * 20, rel=0.05)
