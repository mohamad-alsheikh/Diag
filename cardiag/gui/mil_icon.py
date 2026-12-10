"""The check-engine symbol (yellow), shown next to the engine control unit on
the Auto scan page when its warning light is on (OBD2 PID 01, MIL bit).

One shape, drawn two ways: on a Canvas (topology) and as a small image (the
List tab). No text: it is the symbol the technician knows from the dashboard.
"""

from __future__ import annotations

import tkinter as tk

AMBER = "#f5b400"
DARK = "#3b2a00"
BADGE_W, BADGE_H = 28, 20

# The engine pictogram in a 24 x 16 box (x, y): block, oil cap on top,
# connector on the left, fan housing on the right.
ENGINE = [(2, 6), (4, 6), (4, 4), (8, 4), (8, 2), (15, 2), (15, 4), (18, 4),
          (20, 6), (22, 5), (23, 5), (23, 13), (22, 13), (20, 12), (18, 14),
          (7, 14), (5, 12), (4, 12), (4, 10), (2, 10)]


def _shape(x: float, y: float, w: float, h: float) -> list[float]:
    """The engine points fitted into the box at (x, y) of size w x h."""
    sx, sy = w / 25, h / 16
    out: list[float] = []
    for px, py in ENGINE:
        out += [x + px * sx, y + py * sy]
    return out


def draw(canvas: tk.Canvas, x: float, y: float, tags=()) -> None:
    """A yellow badge with the engine symbol, top-left corner at (x, y)."""
    canvas.create_rectangle(x, y, x + BADGE_W, y + BADGE_H, fill=AMBER, outline=DARK,
                            width=1, tags=tags)
    canvas.create_polygon(*_shape(x + 2, y + 2, BADGE_W - 4, BADGE_H - 4), fill=DARK,
                          outline=DARK, tags=tags)


def _inside(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(poly) - 1
    for i, (xi, yi) in enumerate(poly):
        xj, yj = poly[j]
        if (yi > py) != (yj > py) and px < (xj - xi) * (py - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def photo(master) -> tk.PhotoImage:
    """The same badge as an image, for widgets that cannot draw."""
    img = tk.PhotoImage(master=master, width=BADGE_W, height=BADGE_H)
    pts = _shape(2, 2, BADGE_W - 4, BADGE_H - 4)
    poly = list(zip(pts[0::2], pts[1::2]))
    rows = []
    for y in range(BADGE_H):
        row = []
        for x in range(BADGE_W):
            edge = x in (0, BADGE_W - 1) or y in (0, BADGE_H - 1)
            row.append(DARK if edge or _inside(x + 0.5, y + 0.5, poly) else AMBER)
        rows.append("{" + " ".join(row) + "}")
    img.put(" ".join(rows))
    return img
