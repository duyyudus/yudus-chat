"""`diagram`: the model says which boxes there are and what leads where; ELK places them.

With `draw` the model guesses every coordinate, which goes wrong once there are many boxes:
they overlap, and lines cross them. Here it gives no positions at all. The app measures the
texts, ELK (elk/) finds the places and routes the lines around the boxes, and the result is an
SVG that goes the way of `draw`'s.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape

from ..elk import LayoutError, layout
from .draw import finish
from .pictures import REPLACES, REPLACES_ALIASES
from .registry import ArgumentError, Tool, ToolContext, ToolResult

MAX_NODES = 200
MAX_EDGES = 400
MAX_LABEL = 400  # characters

FONT = "Arial, 'Liberation Sans', Helvetica, sans-serif"
SIZE, SMALL = 14, 12  # px: labels, and details and labels of lines
WRAP = 190  # px, how wide a label gets before it is broken
MARGIN = 24
GROUP_TOP = 40  # room for a group's name

# Fill, border.
COLORS = {
    "blue": ("#e3eefc", "#4a7fc1"),
    "green": ("#e2f4e6", "#4b9a62"),
    "yellow": ("#fdf3d0", "#c29a2b"),
    "orange": ("#fde8d7", "#d07c3a"),
    "red": ("#fce3e3", "#c95454"),
    "purple": ("#eee6fa", "#8562bd"),
    "teal": ("#dcf3f2", "#38918d"),
    "gray": ("#eef0f3", "#7b8594"),
    "white": ("#ffffff", "#7b8594"),
}
SHAPES = ("box", "pill", "diamond", "ellipse", "cylinder", "document")
_SHAPE_NAMES = {
    **dict.fromkeys(("start", "end", "stadium", "terminator", "terminal", "rounded"), "pill"),
    **dict.fromkeys(("decision", "rhombus", "condition", "choice"), "diamond"),
    **dict.fromkeys(("circle", "oval"), "ellipse"),
    **dict.fromkeys(("database", "db", "storage", "datastore"), "cylinder"),
    **dict.fromkeys(("doc", "file", "report", "note"), "document"),
}
_DIRECTIONS = {
    **dict.fromkeys(("down", "tb", "td", "vertical", "top-down", "top_down"), "DOWN"),
    **dict.fromkeys(("right", "lr", "horizontal", "left-right", "left_right"), "RIGHT"),
}


# --- text ------------------------------------------------------------------------------

# Widths of Arial's characters from space to ~, in thousandths of the font size.
_ARIAL = [
    *(278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278),
    *(556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556),
    *(1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778),
    *(667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556),
    *(333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556),
    *(556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584),
]


def text_width(text: str, size: float, bold: bool = False) -> float:
    """About how wide the text is. Fonts differ between computers, so a little generous."""
    total = 0
    for ch in unicodedata.normalize("NFD", text):
        if unicodedata.combining(ch) or ch in "\u200d\ufe0f":
            continue
        if " " <= ch <= "~":
            total += _ARIAL[ord(ch) - 32]
        elif unicodedata.east_asian_width(ch) in "WF":
            total += 1000 if ord(ch) < 0x1F000 else 1350  # emoji are wider
        else:
            total += 640
    return total * size / 1000 * (1.1 if bold else 1.04)


def wrap(text: str, size: float, width: float, bold: bool = False) -> list[str]:
    """The text in lines of at most `width`: broken at spaces, or anywhere if there are none."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            tried = f"{line} {word}".strip()
            if text_width(tried, size, bold) <= width:
                line = tried
                continue
            if line:
                lines.append(line)
            line = ""
            for ch in word:
                if line and text_width(line + ch, size, bold) > width:
                    lines.append(line)
                    line = ""
                line += ch
        if line:
            lines.append(line)
    return lines


# --- what the model gave ---------------------------------------------------------------


@dataclass(slots=True)
class Node:
    key: str  # its id in ELK's graph
    label: str
    detail: str = ""
    shape: str = "box"
    color: str = "blue"
    parent: Group | None = None
    lines: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Group:
    key: str
    label: str
    color: str = "gray"
    parent: Group | None = None


@dataclass(slots=True)
class Edge:
    key: str
    source: str
    target: str
    label: str = ""
    dashed: bool = False
    arrow: str = "end"  # end, both, none
    lines: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Graph:
    nodes: list[Node]
    groups: list[Group]
    edges: list[Edge]


def _items(args: dict[str, Any], name: str) -> list[Any]:
    value = args.get(name)
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ArgumentError(f"`{name}` must be a list: {exc}") from exc
    if isinstance(value, dict):  # {"a": "Label"} or {"a": {"label": "Label"}}
        value = [
            {"id": k, **(v if isinstance(v, dict) else {"label": v})} for k, v in value.items()
        ]
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ArgumentError(f"`{name}` must be a list")
    return value


def _text(item: dict[str, Any], *names: str) -> str:
    """The first of these the item has, without what XML can't hold."""
    for name in names:
        value = item.get(name)
        if value not in (None, "", [], {}) and not isinstance(value, dict):
            text = str(value).replace("\\n", "\n")
            text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
            text = re.sub(r"[^\t\n\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text)
            return text.strip()[:MAX_LABEL]
    return ""


def _color(value: str, default: str) -> str:
    value = value.strip().lower().replace("grey", "gray")
    return value if value in COLORS or re.fullmatch(r"#[0-9a-f]{6}", value) else default


def _fold(name: str) -> str:
    return " ".join(name.split()).casefold()


# "a -> b". Those with a head first: ids may have hyphens in them ("step-1 -> step-2").
_ARROWS = [
    re.compile(rf"^(.+?)\s*({arrow})\s*(?:\|([^|]*)\|\s*)?(.+)$", re.S)
    for arrow in (
        r"<?-\.+-+>|<?[-=]+>|<-\.+-+|<[-=]+|→|↔",
        r"-\.+-+|--+|==+|(?<=\s)-(?=\s)",
    )
]


def _edge_item(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return item
    if isinstance(item, list) and len(item) >= 2:
        return dict(zip(("from", "to", "label"), item, strict=False))
    text = item.strip() if isinstance(item, str) else ""
    if m := next((m for arrow in _ARROWS if (m := arrow.match(text))), None):
        to, _, label = m[4].partition(":")
        back, on = m[2][0] in "<↔", m[2][-1] in ">→↔"
        return {
            "from": to if back and not on else m[1],
            "to": m[1] if back and not on else to,
            "label": m[3] or label,
            "arrow": "both" if back and on else "end" if back or on else "none",
            "dashed": "." in m[2],
        }
    raise ArgumentError('Give each of `edges` as {"from": "id", "to": "id", "label": "..."}')


def read_graph(args: dict[str, Any]) -> Graph:
    """The arguments as a graph, forgiving how they are written. Raises ArgumentError."""
    known: dict[str, Node | Group] = {}  # by id
    labels: dict[str, Node | Group | None] = {}  # by label; None: several have it

    def add(name: str, label: str, it: Node | Group) -> None:
        if _fold(name) in known:
            raise ArgumentError(f"Two boxes or groups have the id {name!r}: each needs its own")
        known[_fold(name)] = it
        labels[_fold(label)] = None if _fold(label) in labels else it

    def lookup(name: str) -> Node | Group | None:
        return known.get(_fold(name)) or labels.get(_fold(name))

    groups: list[Group] = []
    inside: list[tuple[Node | Group, str]] = []
    for item in _items(args, "groups"):
        item = item if isinstance(item, dict) else {"id": str(item)}
        name = _text(item, "id", "name", "label", "title")
        if not name:
            raise ArgumentError("Each of `groups` needs an id")
        label = _text(item, "label", "title", "name", "id")
        group = Group(f"g{len(groups)}", label, _color(_text(item, "color"), "gray"))
        groups.append(group)
        add(name, label, group)
        inside.append((group, _text(item, "parent", "group")))

    nodes: list[Node] = []
    for item in _items(args, "nodes"):
        item = item if isinstance(item, dict) else {"id": str(item)}
        name = _text(item, "id", "name", "label", "text")
        if not name:
            raise ArgumentError("Each of `nodes` needs an id")
        label = _text(item, "label", "text", "title", "name", "id")
        shape = _text(item, "shape", "type").lower()
        shape = _SHAPE_NAMES.get(shape, shape)
        node = Node(
            f"n{len(nodes)}",
            label,
            _text(item, "detail", "details", "subtitle", "description"),
            shape if shape in SHAPES else "box",
            _color(_text(item, "color", "fill"), "blue"),
        )
        nodes.append(node)
        add(name, label, node)
        inside.append((node, _text(item, "group", "parent")))
    if not nodes:
        raise ArgumentError("Give `nodes`: the boxes, each with an id and a label")

    for it, name in inside:
        if not name:
            continue
        parent = lookup(name)
        if parent is None:  # named only here
            parent = Group(f"g{len(groups)}", name)
            groups.append(parent)
            add(name, name, parent)
        if not isinstance(parent, Group):
            raise ArgumentError(f"{name!r} is a box, not a group, so nothing can be in it")
        it.parent = parent
    for group in groups:
        above, seen = group.parent, {group.key}
        while above is not None:
            if above.key in seen:
                raise ArgumentError(f"The group {group.label!r} is inside itself")
            seen.add(above.key)
            above = above.parent

    edges: list[Edge] = []
    unknown: list[str] = []
    for item in map(_edge_item, _items(args, "edges")):
        ends = [
            _text(item, "from", "source", "src", "start"),
            _text(item, "to", "target", "dst", "end"),
        ]
        found = [lookup(e) if e else None for e in ends]
        if found[0] is None or found[1] is None:
            unknown += [e or "(none)" for e, f in zip(ends, found, strict=True) if f is None]
            continue
        arrow = _text(item, "arrow", "arrows").lower()
        edges.append(
            Edge(
                f"e{len(edges)}",
                found[0].key,
                found[1].key,
                _text(item, "label", "text"),
                bool(re.search(r"dash|dot", _text(item, "style", "line").lower()))
                or item.get("dashed") is True,
                arrow if arrow in ("both", "none") else "end",
            )
        )
    if unknown:
        names = ", ".join(dict.fromkeys(unknown))
        raise ArgumentError(
            f"`edges` lead to ids that aren't in `nodes` or `groups` (or that several labels "
            f"fit): {names[:500]}"
        )
    if len(nodes) > MAX_NODES or len(edges) > MAX_EDGES:
        raise ArgumentError(
            f"That is too much for one picture ({len(nodes)} boxes, {len(edges)} lines; at most "
            f"{MAX_NODES} and {MAX_EDGES}). Split it into an overview and parts."
        )
    # A group with nothing in it is a box: it would have no size.
    full = {it.parent.key for it in (*nodes, *groups) if it.parent}
    for group in [g for g in groups if g.key not in full]:
        nodes.append(Node(group.key, group.label, color=group.color, parent=group.parent))
        groups.remove(group)
    return Graph(nodes, groups, edges)


# --- layout ----------------------------------------------------------------------------


def _line_height(size: float) -> float:
    return round(size * 1.3, 1)


def _measure(node: Node) -> tuple[float, float]:
    """Breaks the node's text into lines, and returns the size the node needs."""
    width = {"diamond": 130, "ellipse": 140}.get(node.shape, WRAP)
    node.lines = wrap(node.label, SIZE, width, bold=bool(node.detail)) or [""]
    node.details = wrap(node.detail, SMALL, width)
    w = max(
        [text_width(s, SIZE, bool(node.detail)) for s in node.lines]
        + [text_width(s, SMALL) for s in node.details]
    )
    h = len(node.lines) * _line_height(SIZE) + len(node.details) * _line_height(SMALL)
    if node.shape == "diamond":  # the text's corners must be inside
        return max(2 * w * 0.86 + 16, 90), max(2.4 * h + 8, 60)
    if node.shape == "ellipse":
        return max(w * 1.42 + 12, 60), max(h * 1.42 + 8, 44)
    extra = {"cylinder": 20, "document": 12}.get(node.shape, 0)
    side = 22 if node.shape == "pill" else 16
    return max(w + 2 * side, 80), max(h + 22 + extra, 42)


def _is_tree(graph: Graph) -> bool:
    above = {e.target: e.source for e in graph.edges}
    if len(above) < len(graph.edges) or any(e.label or e.dashed for e in graph.edges):
        return False
    for key in above:  # each has one box above it at most, so only a circle is left to rule out
        at, seen = key, {key}
        while at in above:
            at = above[at]
            if at in seen:
                return False
            seen.add(at)
    return True


def _rows(graph: Graph, direction: str) -> list[tuple[str, str]]:
    """Lines that aren't drawn, which put boxes and groups that nothing leads to or from into a
    grid. ELK would put them all in one row."""
    parents = {it.key: it.parent for it in (*graph.nodes, *graph.groups)}

    def around(key: str) -> list[str]:
        """The box or group itself, and the groups it is in."""
        out, above = [key], parents[key]
        while above:
            out.append(above.key)
            above = above.parent
        return out

    # A line inside a group leaves the group itself unconnected.
    connected: set[str] = set()
    for edge in graph.edges:
        connected |= set(around(edge.source)) ^ set(around(edge.target))
    alone: dict[str, list[str]] = {}
    for key in _in_order(graph):
        if key not in connected:
            above = parents[key]
            alone.setdefault(above.key if above else "", []).append(key)
    out = []
    for keys in alone.values():
        if len(keys) > 3:
            # About as wide as high: a box takes about twice as much room across as down.
            side = 0.55 if direction == "DOWN" else 1 / 0.55
            n = min(len(keys), math.ceil(math.sqrt(len(keys) * side)))
            out += zip(keys, keys[n:], strict=False)
    return out


def _in_order(graph: Graph) -> list[str]:
    """Boxes and groups as the model listed them; a group comes where its first box does."""
    first: dict[str, int] = {}
    for i, node in enumerate(graph.nodes):
        first[node.key] = i
        above = node.parent
        while above:
            first.setdefault(above.key, i)
            above = above.parent
    return sorted((it.key for it in (*graph.nodes, *graph.groups)), key=lambda key: first[key])


def _elk_graph(graph: Graph, direction: str) -> dict[str, Any]:
    # An org chart: a box's lines leave it as one, and it is in the middle of what is below it.
    how = {"elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX"}
    if _is_tree(graph):
        how = {
            "elk.layered.mergeEdges": "true",
            "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
            "elk.layered.nodePlacement.bk.fixedAlignment": "BALANCED",
        }
    if graph.edges:
        how["elk.hierarchyHandling"] = "INCLUDE_CHILDREN"
    else:  # nothing can cross, so keep the order; ELK can if each group is laid out by itself
        how["elk.hierarchyHandling"] = "SEPARATE_CHILDREN"
        how["elk.layered.considerModelOrder.strategy"] = "NODES_AND_EDGES"
        how["elk.separateConnectedComponents"] = "false"  # it sorts them by size
        how["elk.layered.crossingMinimization.forceNodeModelOrder"] = "true"
    how |= {
        "elk.algorithm": "layered",
        "elk.direction": direction,
        "elk.edgeRouting": "ORTHOGONAL",
        "elk.spacing.nodeNode": "28",
        "elk.spacing.edgeNode": "18",
        "elk.spacing.edgeEdge": "14",
        "elk.layered.spacing.nodeNodeBetweenLayers": "44" if graph.edges else "28",
        "elk.layered.spacing.edgeNodeBetweenLayers": "20",
        "elk.layered.spacing.edgeEdgeBetweenLayers": "14",
    }
    shapes: dict[str, dict[str, Any]] = {}
    for group in graph.groups:
        # ELK turns a graph on its side to lay it out downwards, but not this size of the groups
        # that it lays out together with the rest.
        least = [round(text_width(group.label, SIZE, bold=True) + 32), GROUP_TOP + 20]
        if direction == "DOWN" and graph.edges:
            least.reverse()
        shapes[group.key] = {
            "id": group.key,
            "children": [],
            "layoutOptions": {
                **how,
                "elk.padding": f"[top={GROUP_TOP},left=18,bottom=18,right=18]",
                "elk.nodeSize.constraints": "MINIMUM_SIZE",
                "elk.nodeSize.minimum": f"({least[0]},{least[1]})",
            },
        }
    for node in graph.nodes:
        w, h = _measure(node)
        shapes[node.key] = {"id": node.key, "width": round(w), "height": round(h)}
    # ELK goes by the order of the shapes.
    parents = {it.key: it.parent for it in (*graph.nodes, *graph.groups)}
    root: list[dict[str, Any]] = []
    for key in _in_order(graph):
        parent = parents[key]
        (shapes[parent.key]["children"] if parent else root).append(shapes[key])
    edges = []
    for edge in graph.edges:
        out: dict[str, Any] = {"id": edge.key, "sources": [edge.source], "targets": [edge.target]}
        edge.lines = wrap(edge.label, SMALL, 140)
        if edge.lines:
            out["labels"] = [
                {
                    "text": edge.label,
                    "width": round(max(text_width(s, SMALL) for s in edge.lines) + 10),
                    "height": round(len(edge.lines) * _line_height(SMALL) + 4),
                    "layoutOptions": {"elk.edgeLabels.inline": "true"},
                }
            ]
        edges.append(out)
    for i, (above, below) in enumerate(_rows(graph, direction)):
        edges.append({"id": f"row{i}", "sources": [above], "targets": [below]})
    return {
        "id": "root",
        "layoutOptions": {
            "elk.json.shapeCoords": "ROOT",
            "elk.json.edgeCoords": "ROOT",
            "elk.padding": f"[top={MARGIN},left={MARGIN},bottom={MARGIN},right={MARGIN}]",
            # Keep the order the model gave where it costs no crossings.
            "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
            # In a loop, the line back is the one against that order: the start stays first.
            "elk.layered.cycleBreaking.strategy": "MODEL_ORDER",
            **how,
        },
        "children": root,
        "edges": edges,
    }


def _readable(laid: dict[str, Any]) -> float:
    """How large it can be shown in a chat about 760 wide, before one has to scroll far."""
    return min(1.0, 760 / laid["width"], 1100 / laid["height"])


def place(graph: Graph, direction: str, keep: bool = False) -> tuple[dict[str, Any], str]:
    """The laid out graph and which way it runs. Without a direction, the one that can be shown
    larger. `keep`: the user asked for the direction."""
    if direction:
        laid = layout([_elk_graph(graph, direction)])[0]
        if keep or _readable(laid) >= 0.5:
            return laid, direction
        # Models like to name one though nobody asked, and then the text can't be read.
        turned = "RIGHT" if direction == "DOWN" else "DOWN"
        other = layout([_elk_graph(graph, turned)])[0]
        better = _readable(other) > 1.5 * _readable(laid)
        return (other, turned) if better else (laid, direction)
    down, right = layout([_elk_graph(graph, d) for d in ("DOWN", "RIGHT")])
    return (right, "RIGHT") if _readable(right) > 1.2 * _readable(down) else (down, "DOWN")


# --- drawing ---------------------------------------------------------------------------


def _n(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _paint(color: str) -> tuple[str, str, str]:
    """Fill, border and text color."""
    if color in COLORS:
        return (*COLORS[color], "#1f2733")
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    border = "#" + "".join(f"{int(c * 0.7):02x}" for c in (r, g, b))
    return color, border, "#1f2733" if 0.3 * r + 0.59 * g + 0.11 * b > 140 else "#ffffff"


def _shape(node: Node, x: float, y: float, w: float, h: float) -> str:
    fill, border, _ = _paint(node.color)
    look = f'fill="{fill}" stroke="{border}" stroke-width="1.5"'
    X, Y, R, B, cx, cy = (_n(v) for v in (x, y, x + w, y + h, x + w / 2, y + h / 2))
    if node.shape == "diamond":
        return f'<path d="M{cx} {Y}L{R} {cy}L{cx} {B}L{X} {cy}Z" stroke-linejoin="round" {look}/>'
    if node.shape == "ellipse":
        return f'<ellipse cx="{cx}" cy="{cy}" rx="{_n(w / 2)}" ry="{_n(h / 2)}" {look}/>'
    if node.shape == "cylinder":
        rx, top, low = _n(w / 2), _n(y + 8), _n(y + h - 8)
        return (
            f'<path d="M{X} {top}A{rx} 8 0 0 1 {R} {top}V{low}A{rx} 8 0 0 1 {X} {low}Z" {look}/>'
            f'<path d="M{X} {top}A{rx} 8 0 0 0 {R} {top}" fill="none" stroke="{border}" '
            'stroke-width="1.5"/>'
        )
    if node.shape == "document":
        low, quarter = _n(y + h - 6), w / 4
        return (
            f'<path d="M{X} {Y}H{R}V{low}Q{_n(x + 3 * quarter)} {_n(y + h - 16)} {cx} {low}'
            f'T{X} {low}Z" stroke-linejoin="round" {look}/>'
        )
    corner = _n(h / 2 if node.shape == "pill" else 6)
    return f'<rect x="{X}" y="{Y}" width="{_n(w)}" height="{_n(h)}" rx="{corner}" {look}/>'


def _lines(
    rows: list[tuple[str, float, bool]], x: float, middle: float, color: str, anchor: str = "middle"
) -> str:
    """Rows of (text, font size, bold), centred on `middle`."""
    out: list[str] = []
    y = middle - sum(_line_height(size) for _, size, _ in rows) / 2
    for text, size, bold in rows:
        # The base line is about this far below the row's top.
        base = y + _line_height(size) / 2 + size * 0.35
        weight = ' font-weight="bold"' if bold else ""
        out.append(
            f'<text x="{_n(x)}" y="{_n(base)}" font-size="{_n(size)}" fill="{color}" '
            f'text-anchor="{anchor}"{weight}>{escape(text)}</text>'
        )
        y += _line_height(size)
    return "".join(out)


def _route(points: list[tuple[float, float]]) -> str:
    """A path along the points with its corners rounded."""
    d = f"M{_n(points[0][0])} {_n(points[0][1])}"
    for (ax, ay), (bx, by), (cx, cy) in zip(points, points[1:], points[2:], strict=False):
        before, after = abs(ax - bx) + abs(ay - by), abs(bx - cx) + abs(by - cy)
        r = min(7.0, before / 2, after / 2)
        if r <= 0:
            continue
        px, py = bx + (ax - bx) * r / before, by + (ay - by) * r / before
        qx, qy = bx + (cx - bx) * r / after, by + (cy - by) * r / after
        d += f"L{_n(px)} {_n(py)}Q{_n(bx)} {_n(by)} {_n(qx)} {_n(qy)}"
    return d + f"L{_n(points[-1][0])} {_n(points[-1][1])}"


def _touch(node: Node, box: dict[str, Any], p: tuple[float, float]) -> tuple[float, float]:
    """The point on the shape's border for a line that ELK ended at `p`, on the box around it."""
    w, h = box["width"] / 2, box["height"] / 2
    x, y = p[0] - box["x"] - w, p[1] - box["y"] - h  # from the middle
    along = abs(abs(y) - h) < 1  # on the top or bottom, so it runs up or down
    share = min(1.0, abs(x) / w if along else abs(y) / h)
    if node.shape == "diamond":
        reach = 1 - share
    elif node.shape == "ellipse":
        reach = (1 - share**2) ** 0.5
    elif node.shape == "cylinder" and along:
        reach = 1 - 8 * (1 - (1 - share**2) ** 0.5) / h
    elif node.shape == "document" and along and y > 0:
        # The wave of _shape: two curves, down on the left half and up on the right one.
        t = abs(x) / w
        reach = 1 - (6 + (20 if x > 0 else -20) * t * (1 - t)) / h
    else:
        return p
    if along:
        return p[0], p[1] - y * (1 - reach)
    return p[0] - x * (1 - reach), p[1]


def to_svg(graph: Graph, laid: dict[str, Any]) -> str:
    at: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}

    def collect(shape: dict[str, Any]) -> None:
        at[shape["id"]] = shape
        for edge in shape.get("edges") or []:
            edges[edge["id"]] = edge
        for child in shape.get("children") or []:
            collect(child)

    collect(laid)
    width, height = laid["width"], laid["height"]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(width)} {_n(height)}" '
        f'font-family="{FONT}">',
        '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" '
        'markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse">'
        '<path d="M0 0L10 5L0 10Z" fill="#5b6675"/></marker></defs>',
        f'<rect width="{_n(width)}" height="{_n(height)}" fill="#ffffff"/>',
    ]

    def depth(group: Group) -> int:
        return 1 + depth(group.parent) if group.parent else 0

    names: list[str] = []
    for group in sorted(graph.groups, key=depth):
        s = at[group.key]
        fill, border, ink = _paint(group.color)
        out.append(
            f'<rect x="{_n(s["x"])}" y="{_n(s["y"])}" width="{_n(s["width"])}" '
            f'height="{_n(s["height"])}" rx="10" fill="{fill}" fill-opacity="0.45" '
            f'stroke="{border}" stroke-opacity="0.6"/>'
        )
        ink = "#1f2733" if ink == "#ffffff" else ink  # the fill is pale here
        # Over the lines, which may cross it, with a pale edge around the letters.
        name = _lines([(group.label, SIZE, True)], s["x"] + 14, s["y"] + 21, ink, "start")
        names.append(
            f'<g stroke="#ffffff" stroke-width="5" stroke-linejoin="round" '
            f'paint-order="stroke">{name}</g>'
        )
    labels: list[str] = []
    boxes = {node.key: node for node in graph.nodes}
    for edge in graph.edges:
        e = edges[edge.key]
        dash = ' stroke-dasharray="6 4"' if edge.dashed else ""
        ends = ' marker-end="url(#arrow)"' if edge.arrow != "none" else ""
        ends += ' marker-start="url(#arrow)"' if edge.arrow == "both" else ""
        for section in e.get("sections") or []:
            stops = [section["startPoint"], *section.get("bendPoints", []), section["endPoint"]]
            points = [(p["x"], p["y"]) for p in stops]
            for i, key in ((0, edge.source), (-1, edge.target)):
                if key in boxes:
                    points[i] = _touch(boxes[key], at[key], points[i])
            out.append(
                f'<path d="{_route(points)}" fill="none" '
                f'stroke="#5b6675" stroke-width="1.5"{dash}{ends}/>'
            )
        for label in e.get("labels") or []:
            x, y, w, h = (label[k] for k in ("x", "y", "width", "height"))
            labels.append(
                f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" rx="4" '
                'fill="#ffffff"/>'
            )
            rows = [(line, float(SMALL), False) for line in edge.lines]
            labels.append(_lines(rows, x + w / 2, y + h / 2, "#4a5463"))
    for node in graph.nodes:
        s = at[node.key]
        x, y, w, h = s["x"], s["y"], s["width"], s["height"]
        out.append(_shape(node, x, y, w, h))
        middle = y + h / 2 + {"cylinder": 6, "document": -5}.get(node.shape, 0)
        rows = [(line, float(SIZE), bool(node.detail)) for line in node.lines]
        rows += [(line, float(SMALL), False) for line in node.details]
        out.append(_lines(rows, x + w / 2, middle, _paint(node.color)[2]))
    return "".join([*out, *names, *labels, "</svg>"])


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    graph = read_graph(args)
    direction = _DIRECTIONS.get(str(args.get("direction") or "").strip().lower(), "")
    try:
        laid, runs = await asyncio.to_thread(
            place, graph, direction, args.get("keep_direction") is True
        )
    except LayoutError as exc:
        raise ArgumentError(f"The diagram couldn't be laid out: {exc}") from exc
    note = ""
    if direction and runs != direction:
        note = (
            f"It runs {runs.lower()}, not {direction.lower()}: that way its text would be too "
            "small to read in the chat. If the user asked for that direction, call diagram again "
            "with keep_direction. "
        )
    if _readable(laid) < 0.5:
        note += (
            "It is large, so its text is small in the chat until the user opens the picture: "
            "consider an overview and a diagram for each part."
        )
    return await finish(
        to_svg(graph, laid),
        args,
        ctx,
        what=f"a diagram of {len(graph.nodes)} boxes and {len(graph.edges)} lines",
        check="the boxes, their texts and what leads where; the places are worked out for you",
        note=note.strip(),
        limit=False,
    )


_COLOR = {"type": "string", "description": ", ".join(COLORS) + ", or #rrggbb"}

DESCRIPTION = (
    "Show a diagram of boxes and the lines between them: flowcharts, processes, org charts, "
    "systems and how they connect, dependencies, decision trees. You say what the boxes are and "
    "what leads where; places and routes are worked out for you, so nothing overlaps, also with "
    "many boxes. Prefer it to draw for these. To change a diagram, call it again with the whole "
    "of it."
)

TOOL = Tool(
    name="diagram",
    title="Diagram",
    description=DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "nodes": {
                "type": "array",
                "description": "The boxes, in reading order",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "A short name for `edges`"},
                        "label": {"type": "string", "description": "Its text; it wraps by itself"},
                        "detail": {
                            "type": "string",
                            "description": "A smaller second text, like a person's job title",
                        },
                        "shape": {
                            "type": "string",
                            "enum": list(SHAPES),
                            "description": "box (default), pill for start and end, diamond for a "
                            "decision, cylinder for a database",
                        },
                        "color": _COLOR,
                        "group": {"type": "string", "description": "The id of the group it is in"},
                    },
                    "required": ["id", "label"],
                },
            },
            "edges": {
                "type": "array",
                "description": "The lines",
                "items": {
                    "type": "object",
                    "properties": {
                        "from": {"type": "string", "description": "The id of a box or group"},
                        "to": {"type": "string", "description": "The id of a box or group"},
                        "label": {"type": "string", "description": "Like Yes or No"},
                        "style": {"type": "string", "enum": ["solid", "dashed"]},
                        "arrow": {"type": "string", "enum": ["end", "both", "none"]},
                    },
                    "required": ["from", "to"],
                },
            },
            "groups": {
                "type": "array",
                "description": "Frames around boxes, like systems or places. For a process that "
                "moves between departments, a color and `detail` for each read better",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "label": {"type": "string"},
                        "parent": {"type": "string", "description": "The group it is in, if any"},
                        "color": _COLOR,
                    },
                    "required": ["id", "label"],
                },
            },
            "direction": {
                "type": "string",
                "enum": ["down", "right"],
                "description": "Which way it runs. Leave out, for what fits the chat better, "
                "unless the user asked for one. If its text would be too small to read that way, "
                "the other is used.",
            },
            "keep_direction": {
                "type": "boolean",
                "description": "True only if the user asked for that direction: it is then used "
                "however large the picture gets",
            },
            "title": {"type": "string", "description": "A short name for the picture"},
            "replaces": REPLACES,
        },
        "required": ["nodes", "edges"],
    },
    aliases={
        "boxes": "nodes",
        "links": "edges",
        "connections": "edges",
        "arrows": "edges",
        "subgraphs": "groups",
        "name": "title",
        **REPLACES_ALIASES,
    },
    run=run,
    timeout=60.0,
)
