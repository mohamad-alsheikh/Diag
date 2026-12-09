"""Where each system box goes in the Auto scan "Topology" view.

Every system of the Quick Scan summary becomes a box under an "OBD" box (the
connector in the car). All control units form one group (a unit that answers
OBD2 and the module scan is one box), laid out in rows that fit the width. In Arabic the whole
picture is mirrored: the first box of a row is on the right.

The lines only say "this system is reached through the OBD connector". They are
not the car's real buses (CAN, K-CAN, body CAN, ...): which module sits on which
bus differs per model, and we have no verified data for that yet. When we do,
give each node a 'bus' and lay them out with group_by=lambda n: n.bus; the
links then carry that bus name for the view to colour.

Only numbers and texts here, so the layout is tested without a window; the
drawing is in gui/topology_view.py.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from typing import Callable

from .quickscan import (SYS_ERROR, SYS_FAULTS, SYS_NO_ANSWER, SYS_NOT_SCANNED, SYS_OK,
                        ScanSummary, SystemRow)

# box fill, border, text colour per result (our own palette)
COLORS = {
    SYS_OK: ("#16a34a", "#15803d", "#ffffff"),          # green: no faults
    SYS_FAULTS: ("#dc2626", "#b91c1c", "#ffffff"),      # red: faults (count badge)
    SYS_NO_ANSWER: ("#d1d5db", "#9ca3af", "#374151"),   # grey: no answer
    SYS_NOT_SCANNED: ("#2563eb", "#1d4ed8", "#ffffff"),  # blue: not scanned yet
    SYS_ERROR: ("#ea580c", "#c2410c", "#ffffff"),       # orange: could not read
}
LEGEND = (SYS_OK, SYS_FAULTS, SYS_NO_ANSWER, SYS_ERROR, SYS_NOT_SCANNED)
ROOT_COLORS = ("#e5e7eb", "#374151", "#111827")

BOX_W, BOX_H = 150, 44
ROOT_W, ROOT_H = 110, 32
GAP_X, GAP_Y = 16, 26
MARGIN = 16
TITLE_H = 22             # room for a group title above its boxes
LABEL_CHARS = 20         # about this many characters fit on one line of a box


@dataclass
class Node:
    key: str                 # SystemRow.key, e.g. "modules:7B0"
    name: str
    lines: list[str]         # the name, wrapped to fit the box
    result: str
    count: int | None
    section: str
    bus: str | None = None   # not known yet (see the module text)
    x: int = 0
    y: int = 0
    w: int = BOX_W
    h: int = BOX_H

    @property
    def badge(self) -> str | None:
        """The red count bubble, only for a system with codes."""
        return str(self.count) if self.result == SYS_FAULTS and self.count else None

    @property
    def colors(self) -> tuple[str, str, str]:
        return COLORS.get(self.result, COLORS[SYS_NOT_SCANNED])

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x <= self.x + self.w and self.y <= y <= self.y + self.h


@dataclass
class Group:
    key: str
    title: str
    x: int
    y: int
    anchor: str              # "w" or "e": where the title starts


@dataclass
class Link:
    points: list[tuple[int, int]]
    bus: str | None = None


@dataclass
class Layout:
    root: Node
    nodes: list[Node] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    width: int = 0
    height: int = 0

    def node(self, key: str) -> Node | None:
        return next((n for n in self.nodes if n.key == key), None)

    def hit(self, x: float, y: float) -> Node | None:
        return next((n for n in self.nodes if n.contains(x, y)), None)


def wrap_label(name: str, chars: int = LABEL_CHARS, max_lines: int = 2) -> list[str]:
    lines = textwrap.wrap(name, chars) or [""]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        lines[-1] = (last[:chars - 1] if len(last) >= chars else last).rstrip() + "…"
    return lines


def nodes_from(summary: ScanSummary) -> list[Node]:
    return [Node(r.key, r.name, wrap_label(r.name), r.result, r.count, r.section)
            for r in summary.rows]


def layout(summary: ScanSummary, width: int, rtl: bool = False,
           titles: dict[str, str] | None = None, root_label: str = "OBD",
           group_by: Callable[[Node], str | None] | None = None,
           scale: float = 1.0) -> Layout:
    """Place the boxes for a canvas 'width' pixels wide.

    titles: group key -> title shown above that group (e.g. the section names).
    group_by: which group a node belongs to; by default all control units are
    one group (one list: OBD2 and module scan are not shown apart).
    scale: the text size from Settings; the boxes grow with the text."""
    box_w, box_h = round(BOX_W * scale), round(BOX_H * scale)
    root_w, root_h = round(ROOT_W * scale), round(ROOT_H * scale)
    by_bus = group_by is not None
    group_by = group_by or (lambda n: None)
    titles = titles or {}
    width = max(width, box_w + 2 * MARGIN)
    cols = max(1, (width - 2 * MARGIN + GAP_X) // (box_w + GAP_X))
    root = Node("root", root_label, [root_label], "root", None, "root",
                x=(width - root_w) // 2, y=MARGIN, w=root_w, h=root_h)
    out = Layout(root=root, width=width)

    def mirror(x: int, w: int) -> int:
        return width - x - w if rtl else x

    groups: dict[str | None, list[Node]] = {}
    for n in nodes_from(summary):
        groups.setdefault(group_by(n), []).append(n)

    # the line from the OBD box runs down the start edge, so it never passes
    # behind a box (a box in its way would look connected to the one above)
    trunk_x = mirror(MARGIN // 2, 0)
    root_x = root.x + root.w // 2
    turn_y = root.y + root.h + GAP_Y // 2
    y = root.y + root.h + GAP_Y
    last_rail = None
    for key, members in groups.items():
        title = titles.get(key) if key is not None else None
        if title:
            out.groups.append(Group(str(key), title, mirror(MARGIN, 0), y,
                                    "e" if rtl else "w"))
            y += TITLE_H
        bus = key if by_bus else None
        for start in range(0, len(members), cols):
            row = members[start:start + cols]
            used = len(row) * box_w + (len(row) - 1) * GAP_X
            x0 = MARGIN + max(0, (width - 2 * MARGIN - used) // 2)
            rail = y + 6
            for i, n in enumerate(row):
                n.x = mirror(x0 + i * (box_w + GAP_X), box_w)
                n.y = y + GAP_Y
                n.w, n.h = box_w, box_h
                n.bus = bus
                cx = n.x + n.w // 2
                out.links.append(Link([(cx, rail), (cx, n.y)], bus))
                out.nodes.append(n)
            xs = [n.x + n.w // 2 for n in row] + [trunk_x]
            out.links.append(Link([(min(xs), rail), (max(xs), rail)], bus))
            last_rail = rail
            y = row[0].y + box_h + GAP_Y // 2
        y += GAP_Y // 2
    if last_rail is not None:
        out.links.insert(0, Link([(root_x, root.y + root.h), (root_x, turn_y),
                                  (trunk_x, turn_y), (trunk_x, last_rail)]))
    out.height = max(y, root.y + root.h) + MARGIN
    return out
