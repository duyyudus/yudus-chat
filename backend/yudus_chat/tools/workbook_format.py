"""`format_workbook`: how an Excel file looks, and its charts.

Like `edit_workbook` it changes the XML and copies every other part byte for byte. A cell keeps
what a change doesn't name: making it bold leaves its fill, borders and number format.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import json
import posixpath
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .. import calc, documents
from . import files
from .files import FileToolError, Folder, Planned
from .registry import Tool, ToolContext, ToolResult
from .workbook import MAX_WIDTH, check_formula
from .workbook_edit import _REL, _Book, _child, _make, _parse, _Sheet, _where

MAX_FORMATS = 300
MAX_CHARTS = 20
MAX_CELLS = 100_000
_ROWS, _COLUMNS = 1_048_576, 16_384

Box = tuple[int, int, int, int]  # first column, first row, last column, last row

_COLORS = {
    "black": "000000",
    "white": "FFFFFF",
    "red": "C00000",
    "green": "548235",
    "blue": "2F5597",
    "yellow": "FFFF00",
    "orange": "ED7D31",
    "purple": "7030A0",
    "grey": "808080",
    "gray": "808080",
    "light red": "F8CBAD",
    "light green": "C6E0B4",
    "light blue": "DDEBF7",
    "light yellow": "FFF2CC",
    "light orange": "FCE4D6",
    "light grey": "EDEDED",
    "light gray": "EDEDED",
    "dark blue": "1F3864",
    "dark green": "375623",
    "dark red": "833C0B",
}
_LINE_STYLES = {"thin", "medium", "thick", "dashed", "dotted", "double"}
_SIDES = ("left", "right", "top", "bottom")
_ALIGN = {"left", "center", "right", "justify", "general"}

# The order Excel wants an element's children in.
_FONT = "b i strike condense extend outline shadow u vertAlign sz color name family charset scheme"
_SHEET = (
    "sheetPr dimension sheetViews sheetFormatPr cols sheetData sheetCalcPr sheetProtection "
    "protectedRanges scenarios autoFilter sortState dataConsolidate customSheetViews mergeCells "
    "phoneticPr conditionalFormatting dataValidations hyperlinks printOptions pageMargins "
    "pageSetup headerFooter rowBreaks colBreaks customProperties cellWatches ignoredErrors "
    "smartTags drawing legacyDrawing legacyDrawingHF drawingHF picture oleObjects controls "
    "webPublishItems tableParts extLst"
)
_STYLES = (
    "numFmts fonts fills borders cellStyleXfs cellXfs cellStyles dxfs tableStyles colors extLst"
)


def _tag(e: Any) -> str:
    return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""


def _put(parent: Any, child: Any, order: str, again: bool = False) -> Any:
    """Put a child in its place, instead of the one there is, or (`again`) after it."""
    names = order.split()
    at = names.index(_tag(child))
    if not again:
        for old in list(parent):
            if _tag(old) == _tag(child):
                parent.remove(old)
    for i, e in enumerate(parent):
        if _tag(e) in names and names.index(_tag(e)) > at:
            parent.insert(i, child)
            break
    else:
        parent.append(child)
    return child


# --- what is asked for ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Dress:
    """What to change of a cell's look. None: as it is."""

    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    strike: bool | None = None
    color: str | None = None  # "FF112233", or "none"
    fill: str | None = None
    size: float | None = None
    align: str | None = None
    wrap: bool | None = None
    number_format: str | None = None
    border: str | None = None  # a line style, or "none"
    sides: frozenset[str] = frozenset()

    @property
    def font(self) -> bool:
        some = (self.bold, self.italic, self.underline, self.strike, self.color, self.size)
        return any(x is not None for x in some)


_ALIASES = {
    "cells": "range",
    "cell": "range",
    "ranges": "range",
    "background": "fill",
    "bg_color": "fill",
    "background_color": "fill",
    "fill_color": "fill",
    "font_color": "color",
    "text_color": "color",
    "font_size": "size",
    "wrap_text": "wrap",
    "strikethrough": "strike",
    "alignment": "align",
    "borders": "border",
    "format": "number_format",
    "column_width": "width",
    "row_height": "height",
    "condition": "when",
    "freeze_panes": "freeze",
    "autofilter": "filter",
}
_FLAGS = ("bold", "italic", "underline", "strike", "wrap")
_KNOWN = [
    "sheet",
    "range",
    "when",
    "bold",
    "italic",
    "underline",
    "strike",
    "color",
    "fill",
    "size",
    "align",
    "wrap",
    "number_format",
    "border",
    "width",
    "height",
    "hidden",
    "merge",
    "filter",
    "freeze",
]


def _color(raw: Any, where: str) -> str:
    text = " ".join(str(raw).strip().lower().replace("_", " ").replace("-", " ").split())
    if text in ("none", "", "transparent", "no fill", "auto", "automatic"):
        return "none"
    text = _COLORS.get(text, text).lstrip("#")
    if m := re.fullmatch(r"(?:[0-9a-f]{2})?([0-9a-f]{6})", text, re.I):
        return "FF" + m[1].upper()
    raise FileToolError(
        f'{where}: {raw!r} isn\'t a color. Give one like "#1F3864", or one of '
        f"{', '.join(k for k in _COLORS if 'gray' not in k)}."
    )


def _is_dark(color: str | None) -> bool:
    if color is None or color == "none":
        return False
    r, g, b = (int(color[i : i + 2], 16) for i in (2, 4, 6))
    return 0.299 * r + 0.587 * g + 0.114 * b < 115


def _flag(raw: Any, where: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if str(raw).strip().lower() in ("true", "yes", "1"):
        return True
    if str(raw).strip().lower() in ("false", "no", "0", "none"):
        return False
    raise FileToolError(f"{where} must be true or false.")


def _number(raw: Any, where: str, low: float, high: float) -> float:
    try:
        n = float(raw)
    except (TypeError, ValueError):
        n = -1.0
    if isinstance(raw, bool) or not low <= n <= high:
        raise FileToolError(f"{where} must be a number from {low:g} to {high:g}.")
    return n


def _dress(change: dict[str, Any], where: str) -> Dress:
    out: dict[str, Any] = {
        k: _flag(change[k], f"{where}: {k}") for k in _FLAGS if change.get(k) is not None
    }
    for k in ("color", "fill"):
        if change.get(k) is not None:
            out[k] = _color(change[k], where)
    if "color" not in out and _is_dark(out.get("fill")):
        out["color"] = "FFFFFFFF"  # black on it couldn't be read
    if change.get("size") is not None:
        out["size"] = _number(change["size"], f"{where}: size", 1, 400)
    if change.get("align") is not None:
        out["align"] = str(change["align"]).strip().lower().replace("centre", "center")
        if out["align"] not in _ALIGN:
            raise FileToolError(f"{where}: align must be left, center, right or justify.")
    if change.get("number_format") is not None:
        out["number_format"] = str(change["number_format"]) or "General"
    if change.get("border") is not None:
        raw = change["border"]
        text = {True: "thin", False: "none"}.get(raw) if isinstance(raw, bool) else str(raw)
        words = str(text).lower().replace(",", " ").split()
        lines = [w for w in words if w in _LINE_STYLES]
        sides = [w for w in words if w in (*_SIDES, "outline", "all")]
        if words == ["none"]:
            out["border"] = "none"
        elif len(lines) > 1 or len(lines) + len(sides) != len(words) or not words:
            raise FileToolError(
                f"{where}: border is a line ({', '.join(sorted(_LINE_STYLES))}) and which sides, "
                'like "thin", "medium outline" or "double top"; or "none".'
            )
        else:
            out["border"] = lines[0] if lines else "thin"
            out["sides"] = frozenset(_SIDES if not sides or "all" in sides else sides)
    return Dress(**out)


_PLACE = re.compile(r"([A-Z]{0,3})([1-9]\d{0,6})?(?::([A-Z]{0,3})([1-9]\d{0,6})?)?", re.I)


@dataclass(frozen=True, slots=True)
class Range:
    box: Box
    whole: str = ""  # "columns" or "rows", if it is whole ones

    @property
    def text(self) -> str:
        from openpyxl.utils import get_column_letter

        c1, r1, c2, r2 = self.box
        a, b = get_column_letter(c1), get_column_letter(c2)
        if self.whole == "columns":
            return a if a == b else f"{a}:{b}"
        if self.whole == "rows":
            return str(r1) if r1 == r2 else f"{r1}:{r2}"
        return f"{a}{r1}" if (c1, r1) == (c2, r2) else f"{a}{r1}:{b}{r2}"


def _range(text: str, where: str) -> Range:
    """ "A1:D1", "B", "B:D", "3" or "3:5"."""
    from openpyxl.utils import column_index_from_string

    m = _PLACE.fullmatch(text.strip().replace("$", ""))
    a, r1, b, r2 = m.groups() if m else (None, None, None, None)
    again = ":" in text
    if not m or not (a or r1) or (again and (bool(a), bool(r1)) != (bool(b), bool(r2))):
        raise FileToolError(
            f'{where}: {text.strip()!r} isn\'t a range. Give cells like "A1:D1", columns like "B" '
            'or "B:D", or rows like "3:5".'
        )
    cols = sorted(column_index_from_string(x.upper()) for x in (a, b if again else a) if x)
    rows = sorted(int(x) for x in (r1, r2 if again else r1) if x)
    if (cols and cols[1] > _COLUMNS) or (rows and rows[1] > _ROWS):
        raise FileToolError(f"{where}: {text.strip()} is outside of a sheet.")
    whole = "" if cols and rows else "columns" if cols else "rows"
    cols = cols or [1, _COLUMNS]
    rows = rows or [1, _ROWS]
    return Range((cols[0], rows[0], cols[1], rows[1]), whole)


def _ranges(raw: Any, where: str) -> list[Range]:
    if isinstance(raw, list):
        raw = ",".join(str(x) for x in raw)
    return [_range(one, where) for one in re.split(r"[,;]", str(raw)) if one.strip()]


# --- cells' looks --------------------------------------------------------------------------


class _Looks:
    """Makes looks for cells: an existing one with something changed."""

    def __init__(self, book: _Book) -> None:
        self.styles = book.styles
        self.root = book.styles.root
        self.made: dict[tuple[int, Dress, frozenset[str]], int] = {}
        self.known: dict[str, dict[bytes, int]] = {}

    def _keep(self, group: str, e: Any) -> int:
        """The number of a font, fill or border, adding it if it is new."""
        from lxml import etree

        holder = _child(self.root, group)
        if group not in self.known:
            self.known[group] = {}
            for i, old in enumerate(holder):
                self.known[group].setdefault(etree.tostring(old, method="c14n"), i)
        key = etree.tostring(e, method="c14n")
        if key not in self.known[group]:
            holder.append(e)
            holder.set("count", str(len(holder)))
            self.known[group][key] = len(holder) - 1
        return self.known[group][key]

    def _copy(self, group: str, n: str | None) -> Any:
        holder = _child(self.root, group)
        i = int(n or 0)
        return copy.deepcopy(holder[i if i < len(holder) else 0])

    def dressed(self, look: int, dress: Dress, sides: frozenset[str]) -> int:
        key = (look, dress, sides)
        if key in self.made:
            return self.made[key]
        looks = self.styles.looks
        base = self.styles.like(look, dress.number_format)
        xf = copy.deepcopy(looks[base if 0 <= base < len(looks) else 0])
        if dress.font:
            font = self._copy("fonts", xf.get("fontId"))
            dress_font(font, dress)
            xf.set("fontId", str(self._keep("fonts", font)))
            xf.set("applyFont", "1")
        if dress.fill is not None:
            n = 0  # the first fill is always none
            if dress.fill != "none":
                fill = _make(_child(self.root, "fills"), "fill")
                pattern = _make(fill, "patternFill", patternType="solid")
                pattern.append(_make(fill, "fgColor", rgb=dress.fill))
                pattern.append(_make(fill, "bgColor", indexed="64"))
                fill.append(pattern)
                n = self._keep("fills", fill)
            xf.set("fillId", str(n))
            xf.set("applyFill", "1")
        if dress.border is not None and (sides or dress.border == "none"):
            border = self._copy("borders", xf.get("borderId"))
            for side in _SIDES if dress.border == "none" else sides:
                line = _make(border, side)
                if dress.border != "none":
                    line.set("style", dress.border)
                    line.append(_make(border, "color", auto="1"))
                _put(border, line, "left right start end top bottom diagonal vertical horizontal")
            xf.set("borderId", str(self._keep("borders", border)))
            xf.set("applyBorder", "1")
        if dress.align is not None or dress.wrap is not None:
            place = _child(xf, "alignment")
            if place is None:
                place = _make(xf, "alignment")
                xf.insert(0, place)
            if dress.align is not None:
                place.set("horizontal", dress.align)
            if dress.wrap is not None:
                place.set("wrapText", "1" if dress.wrap else "0")
                if dress.wrap and not place.get("vertical"):
                    place.set("vertical", "top")
            xf.set("applyAlignment", "1")
        looks.append(xf)
        looks.set("count", str(len(looks)))
        self.styles.changed = True
        self.made[key] = len(looks) - 1
        return self.made[key]

    def rule(self, dress: Dress) -> int:
        """A look for a conditional format, which only has what it changes."""
        holder = _child(self.root, "dxfs")
        if holder is None:
            holder = _put(self.root, _make(self.root, "dxfs"), _STYLES)
        dxf = _make(holder, "dxf")
        if dress.font:
            font = _make(dxf, "font")
            dress_font(font, dress)
            dxf.append(font)
        if dress.fill is not None:
            fill = _make(dxf, "fill")
            pattern = _make(fill, "patternFill", patternType="solid")
            for name in ("fgColor", "bgColor"):  # Excel takes the second, others the first
                pattern.append(_make(fill, name, rgb=dress.fill))
            fill.append(pattern)
            dxf.append(fill)
        holder.append(dxf)
        holder.set("count", str(len(holder)))
        self.styles.changed = True
        return len(holder) - 1


def dress_font(font: Any, dress: Dress) -> None:
    for tag, on in (("b", dress.bold), ("i", dress.italic), ("strike", dress.strike)):
        if on is not None:
            _put(font, _make(font, tag, **({} if on else {"val": "0"})), _FONT)
    if dress.underline is not None:
        _put(font, _make(font, "u", **({} if dress.underline else {"val": "none"})), _FONT)
    if dress.size is not None:
        _put(font, _make(font, "sz", val=f"{dress.size:g}"), _FONT)
    if dress.color == "none":
        if (old := _child(font, "color")) is not None:
            font.remove(old)
    elif dress.color is not None:
        _put(font, _make(font, "color", rgb=dress.color), _FONT)


def _used(sheet: _Sheet) -> Box | None:
    """The cells that have something in them."""
    full = [at for at, cell in sheet.cells.items() if len(cell)]
    if not full:
        return None
    rows, cols = [r for r, _ in full], [c for _, c in full]
    return min(cols), min(rows), max(cols), max(rows)


def _clip(sheet: _Sheet, one: Range) -> Box | None:
    """Of whole rows and columns, the part that is used: a look for the rest only shows as
    color without end."""
    used = _used(sheet)
    c1, r1, c2, r2 = one.box
    if not one.whole:
        return one.box
    if used is None:
        return None
    if one.whole == "columns":
        return c1, used[1], c2, used[3]
    return used[0], r1, used[2], r2


def _column(sheet: _Sheet, n: int) -> Any:
    """The settings of one column. One element may stand for several, and is split then."""
    cols = _child(sheet.root, "cols")
    if cols is None:
        cols = _make(sheet.root, "cols")
        sheet.data.addprevious(cols)
    before = None
    for col in cols:
        a, b = int(col.get("min")), int(col.get("max"))
        if a <= n <= b:
            for start, end in ((a, n - 1), (n + 1, b)):
                if start <= end:
                    part = copy.deepcopy(col)
                    part.set("min", str(start))
                    part.set("max", str(end))
                    (col.addprevious if end < n else col.addnext)(part)
            col.set("min", str(n))
            col.set("max", str(n))
            return col
        if b < n:
            before = col
    new = _make(cols, "col", min=str(n), max=str(n), width="9.140625")
    if before is None:
        cols.insert(0, new)
    else:
        before.addnext(new)
    return new


def _look_of(sheet: _Sheet, r: int, c: int) -> int:
    """The look of a cell, or for one that isn't there, of its row or column."""
    cell = sheet.cells.get((r, c))
    if cell is not None:
        return int(cell.get("s") or 0)
    row = sheet.rows.get(r)
    if row is not None and row.get("customFormat") in ("1", "true"):
        return int(row.get("s") or 0)
    cols = _child(sheet.root, "cols")
    for col in cols if cols is not None else []:
        if int(col.get("min")) <= c <= int(col.get("max")):
            return int(col.get("style") or 0)
    return 0


def _paint(sheet: _Sheet, box: Box, dress: Dress, looks: _Looks) -> None:
    c1, r1, c2, r2 = box
    # Of merged cells, the first has the look; borders are drawn from all of them.
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            sides = set(dress.sides)
            if "outline" in sides:
                edge = {"left": c == c1, "right": c == c2, "top": r == r1, "bottom": r == r2}
                sides = (sides - {"outline"}) | {k for k, on in edge.items() if on}
            look = _look_of(sheet, r, c)
            sheet.cell(r, c).set("s", str(looks.dressed(look, dress, frozenset(sides))))


# --- widths, merges, freezing, filters -----------------------------------------------------


def _auto_width(book: _Book, sheet: _Sheet, c: int) -> float:
    longest = 0
    for (r, k), cell in sheet.cells.items():
        if k != c or not len(cell) or r > 5000:
            continue
        if any(x1 <= k <= x2 and y1 <= r <= y2 and x1 != x2 for x1, y1, x2, y2 in sheet.merged):
            continue
        text = book.shown(sheet, r, c)
        if text.startswith("="):  # never calculated
            text = "0" * 10
        longest = max(longest, *(len(line) for line in text.split("\n")))
    return min(longest * 1.1 + 2.5, MAX_WIDTH) if longest else 9.140625


def _meets(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _tables(sheet: _Sheet) -> Iterator[tuple[Box, str]]:
    from openpyxl.utils.cell import range_boundaries

    for t in sheet.tables:
        yield range_boundaries(t.get("ref")), t.get("displayName") or t.get("name")


def _merge(sheet: _Sheet, one: Range, on: bool, where: str) -> None:
    from openpyxl.utils.cell import range_boundaries

    box = one.box
    holder = _child(sheet.root, "mergeCells")
    inside = [
        m
        for m in (holder if holder is not None else [])
        if _meets(range_boundaries(m.get("ref")), box)
    ]
    if on:
        if one.whole or box[:2] == box[2:]:
            raise FileToolError(f'{where}: merge needs several cells, like "A1:D1".')
        if [m.get("ref") for m in inside] == [one.text]:
            return
        if inside:
            raise FileToolError(
                f"{where}: {inside[0].get('ref')} is merged already. Set merge to false for it "
                "first."
            )
        for table, name in _tables(sheet):
            if _meets(table, box):
                raise FileToolError(f"{where}: cells of the table {name} can't be merged.")
        for (r, c), cell in sheet.cells.items():
            if len(cell) and _meets((c, r, c, r), box) and (c, r) != box[:2]:
                raise FileToolError(
                    f"{where}: merging {one.text} would lose what {_where(sheet.name, r, c)} "
                    "says. Empty it first, if the user agrees."
                )
        if holder is None:
            holder = _put(sheet.root, _make(sheet.root, "mergeCells"), _SHEET)
        holder.append(_make(holder, "mergeCell", ref=one.text))
    else:
        for m in inside:
            holder.remove(m)
    if holder is not None:
        holder.set("count", str(len(holder)))
        if not len(holder):
            sheet.root.remove(holder)
    sheet.index()


def _freeze(sheet: _Sheet, raw: Any, where: str) -> str:
    text = "A2" if raw is True else "none" if raw is False else str(raw).strip()
    views = _child(sheet.root, "sheetViews")
    if views is None:
        views = _put(sheet.root, _make(sheet.root, "sheetViews"), _SHEET)
    if not len(views):
        views.append(_make(views, "sheetView", workbookViewId="0"))
    view = views[0]
    for old in list(view):
        if _tag(old) in ("pane", "selection"):
            view.remove(old)
    if text.lower() == "none":
        return "nothing frozen"
    one = _range(text, where)
    c, r = one.box[:2]
    if one.whole or (c, r) == (1, 1):
        raise FileToolError(
            f'{where}: freeze is the first cell that scrolls: "A2" keeps row 1 in view, "B2" also '
            'column A. "none" ends it.'
        )
    corner = "bottomRight" if c > 1 and r > 1 else "bottomLeft" if r > 1 else "topRight"
    pane = _make(view, "pane")
    if c > 1:
        pane.set("xSplit", str(c - 1))
    if r > 1:
        pane.set("ySplit", str(r - 1))
    for k, v in (("topLeftCell", one.text), ("activePane", corner), ("state", "frozen")):
        pane.set(k, v)
    view.insert(0, pane)
    view.insert(1, _make(view, "selection", pane=corner))
    return f"frozen at {one.text}"


def _filter(book: _Book, sheet: _Sheet, box: Box, on: bool, where: str) -> None:
    old = _child(sheet.root, "autoFilter")
    if old is not None:
        sheet.root.remove(old)
    # Excel's own name for the filtered cells; it makes it again.
    names = _child(book.book, "definedNames")
    order = [s.get("name") for s in _child(book.book, "sheets")]
    for n in list(names) if names is not None else []:
        i = n.get("localSheetId")
        if n.get("name") == "_xlnm._FilterDatabase" and i and order[int(i)] == sheet.name:
            names.remove(n)
    if names is not None and not len(names):
        book.book.remove(names)
    if not on:
        return
    for table, name in _tables(sheet):
        if _meets(table, box):
            raise FileToolError(f"{where}: the table {name} has filters of its own.")
    _put(sheet.root, _make(sheet.root, "autoFilter", ref=Range(box).text), _SHEET)


# --- looks that depend on the value ---------------------------------------------------------

_COMPARE = re.compile(r"(>=|<=|<>|!=|==|>|<)\s*(.+)")
_WHEN_LIKE = (
    '"> 100", "<= 0", "between 5 and 10", "is Paid", "contains late", "top 10", "bottom 5%", '
    '"duplicates", "scale" (colors from low to high), "bars", or a formula for the first cell '
    'like "=$C2>$D2"; "none" takes them off'
)


def _operand(text: str, where: str) -> str:
    text = text.strip().strip("\"'")
    if re.fullmatch(r"-?\d[\d,]*(\.\d+)?%?", text):
        n = text.replace(",", "")
        return repr(float(n[:-1]) / 100) if n.endswith("%") else n
    if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        try:
            return f"{float(calc.serial(dt.date.fromisoformat(text))):g}"
        except ValueError:
            pass
    if re.fullmatch(r"\$?[A-Z]{1,3}\$?[1-9]\d{0,6}", text, re.I):
        return text.upper()
    raise FileToolError(f"{where}: when can compare with a number, a date or a cell, not {text!r}.")


def _rule(root: Any, when: str, first: str, sheets: set[str], where: str) -> Any:
    """A rule without its look, or None for "none"."""
    text = when.strip().replace("≥", ">=").replace("≤", "<=").replace("≠", "<>")
    low = " ".join(text.lower().split())
    said = first.replace("$", "")

    def by(formula: str) -> Any:
        rule = _make(root, "cfRule", type="expression")
        f = _make(root, "formula")
        f.text = formula
        rule.append(f)
        return rule

    def quoted(t: str) -> str:
        return '"' + t.strip().strip("\"'").replace('"', '""') + '"'

    if low in ("none", "never"):
        return None
    if low in ("scale", "color scale", "colour scale", "colors"):
        rule = _make(root, "cfRule", type="colorScale")
        scale = _make(root, "colorScale")
        for kind in ("min", "percentile", "max"):
            scale.append(_make(root, "cfvo", type=kind, **({"val": "50"} if "p" in kind else {})))
        for color in ("FFF8696B", "FFFFEB84", "FF63BE7B"):
            scale.append(_make(root, "color", rgb=color))
        rule.append(scale)
        return rule
    if low in ("bars", "data bars", "bar"):
        rule = _make(root, "cfRule", type="dataBar")
        bar = _make(root, "dataBar")
        for kind in ("min", "max"):
            bar.append(_make(root, "cfvo", type=kind))
        bar.append(_make(root, "color", rgb="FF8EA9DB"))
        rule.append(bar)
        return rule
    if low in ("duplicates", "duplicate"):
        return _make(root, "cfRule", type="duplicateValues")
    if low in ("empty", "blank"):
        return by(f'{said}=""')
    if low in ("not empty", "not blank"):
        return by(f'{said}<>""')
    if m := re.fullmatch(r"(top|bottom) (\d{1,4}) ?(%?)", low):
        rule = _make(root, "cfRule", type="top10", rank=m[2])
        if m[1] == "bottom":
            rule.set("bottom", "1")
        if m[3]:
            rule.set("percent", "1")
        return rule
    if m := re.fullmatch(r"between (.+?) and (.+)", text, re.I):
        a, b = _operand(m[1], where), _operand(m[2], where)
        return by(f"AND(ISNUMBER({said}),{said}>={a},{said}<={b})")
    if m := re.fullmatch(r"(?:is|equals) (.+)", text, re.I | re.S):
        return by(f"{said}={quoted(m[1])}")
    if m := re.fullmatch(r"contains (.+)", text, re.I | re.S):
        return by(f"NOT(ISERROR(SEARCH({quoted(m[1])},{said})))")
    if m := _COMPARE.fullmatch(text):
        op = {"!=": "<>", "==": "="}.get(m[1], m[1])
        # Text counts as more than any number, and an empty cell as 0.
        return by(f"AND(ISNUMBER({said}),{said}{op}{_operand(m[2], where)})")
    if text.startswith("="):
        return by(check_formula(text, sheets, where).removeprefix("="))
    raise FileToolError(f"{where}: when can be {_WHEN_LIKE}.")


def _conditional(
    book: _Book, sheet: _Sheet, one: Range, when: str, dress: Dress, looks: _Looks, where: str
) -> None:
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.cell import range_boundaries

    first = f"{get_column_letter(one.box[0])}{one.box[1]}"
    rule = _rule(sheet.root, when, first, book.all_names, where)
    old = [e for e in sheet.root if _tag(e) == "conditionalFormatting"]
    if rule is None:
        for e in old:
            left = [
                x
                for x in (e.get("sqref") or "").split()
                if not _meets(range_boundaries(x), one.box)
            ]
            if left:
                e.set("sqref", " ".join(left))
            else:
                sheet.root.remove(e)
        return
    if rule.get("type") not in ("colorScale", "dataBar"):
        if not dress.font and dress.fill is None:
            raise FileToolError(f"{where}: say how such cells look, with fill, color or bold.")
        rule.set("dxfId", str(looks.rule(dress)))
    ranks = [int(r.get("priority") or 0) for e in old for r in e if _tag(r) == "cfRule"]
    rule.set("priority", str(max(ranks, default=0) + 1))
    c1, r1, c2, r2 = one.box
    ref = f"{first}:{get_column_letter(c2)}{r2}" if (c1, r1) != (c2, r2) else first
    holder = _make(sheet.root, "conditionalFormatting", sqref=ref)
    holder.append(rule)
    _put(sheet.root, holder, _SHEET, again=True)


# --- one entry of formats --------------------------------------------------------------------


def _sheet_of(book: _Book, raw: Any, where: str) -> _Sheet:
    name = str(raw or "").strip().strip("'")
    if not name and len(book.parts) == 1:
        name = next(iter(book.parts))
    if name.lower() not in book.names:
        raise FileToolError(
            f"{where}: there's no sheet {name!r}. The sheets are: {', '.join(book.parts)}."
        )
    return book.sheet(book.names[name.lower()])


def _format(book: _Book, looks: _Looks, change: dict[str, Any], i: int, room: list[int]) -> str:
    where = f"Format {i}"
    change = {_ALIASES.get(k, k): v for k, v in change.items() if v is not None}
    unknown = [k for k in change if k not in _KNOWN]
    if unknown:
        raise FileToolError(
            f"{where}: there's no {unknown[0]!r}. It can have: {', '.join(_KNOWN)}."
        )
    ranges = change.get("range")
    if isinstance(ranges, str) and "!" in ranges:
        name, _, ranges = ranges.rpartition("!")
        change.setdefault("sheet", name)
    sheet = _sheet_of(book, change.get("sheet"), where)
    dress = _dress(change, where)
    said: list[str] = []
    if "freeze" in change:
        said.append(_freeze(sheet, change["freeze"], where))
    todo = {k: v for k, v in change.items() if k not in ("sheet", "range", "freeze")}
    if not todo:
        if not said:
            raise FileToolError(f"{where}: say what to change, like bold, fill or width.")
        return f"{sheet.name}: {said[0]}"
    places = _ranges(ranges or "", where)
    if not places:
        raise FileToolError(f'{where}: give the range, like "A1:D1".')
    when = str(change["when"]) if "when" in change else None
    other = [k for k in todo if k not in ("when", "bold", "italic", "underline", "strike")]
    if when is not None and (extra := [k for k in other if k not in ("color", "fill")]):
        raise FileToolError(
            f"{where}: {extra[0]} can't depend on the value. Give it in a change without when."
        )
    for one in places:
        if when is not None:
            _conditional(book, sheet, one, when, dress, looks, where)
            continue
        if "merge" in change:
            _merge(sheet, one, _flag(change["merge"], f"{where}: merge"), where)
        if replace(dress, sides=frozenset()) != Dress():
            box = _clip(sheet, one)
            if box is not None:
                size = (box[2] - box[0] + 1) * (box[3] - box[1] + 1)
                room[0] -= size
                if room[0] < 0:
                    raise FileToolError(
                        f"{where}: that is more than {MAX_CELLS:,} cells. Give a smaller range."
                    )
                _paint(sheet, box, dress, looks)
        if "filter" in change:
            box = _clip(sheet, one)
            if box is None or len(places) > 1:
                raise FileToolError(f"{where}: filter needs one range with cells in it.")
            used = _used(sheet)
            if box[1] == box[3] and used is not None:  # only the header was given
                box = (box[0], box[1], box[2], max(box[3], used[3]))
            _filter(book, sheet, box, _flag(change["filter"], f"{where}: filter"), where)
        _lines(book, sheet, one, change, where)
    names = {"when": lambda v: f"when {v}", "number_format": lambda v: f"number format {v}"}
    for k, v in todo.items():
        if v is True:
            said.append(k)
        elif v is False:
            said.append(f"not {k}")
        else:
            said.append(names[k](v) if k in names else f"{k} {v}")
    return f"{sheet.name}!{', '.join(p.text for p in places)}: {', '.join(said)}"


def _lines(book: _Book, sheet: _Sheet, one: Range, change: dict[str, Any], where: str) -> None:
    """Widths and heights, and whole rows or columns hidden."""
    c1, r1, c2, r2 = one.box
    hide = change.get("hidden")
    if hide is not None and not one.whole:
        raise FileToolError(f'{where}: hidden is for whole columns or rows, like "D" or "7:9".')
    if "width" in change or (hide is not None and one.whole == "columns"):
        if one.whole == "rows":
            used = _used(sheet)
            c1, c2 = (used[0], used[2]) if used else (1, 1)
        if c2 - c1 >= 500:
            raise FileToolError(f"{where}: that is too many columns.")
        width = change.get("width")
        auto = str(width).strip().lower() in ("auto", "fit", "autofit")
        for c in range(c1, c2 + 1):
            col = _column(sheet, c)
            if hide is not None and one.whole == "columns":
                if _flag(hide, f"{where}: hidden"):
                    col.set("hidden", "1")
                else:
                    col.attrib.pop("hidden", None)
            if width is None:
                continue
            n = _auto_width(book, sheet, c) if auto else _number(width, f"{where}: width", 0, 255)
            col.set("width", f"{n:g}")
            col.set("customWidth", "1")
    if "height" in change or (hide is not None and one.whole == "rows"):
        if one.whole == "columns" or r2 - r1 >= 5000:
            raise FileToolError(f'{where}: give the rows, like "1" or "2:9", at most 5000.')
        height = change.get("height")
        auto = str(height).strip().lower() in ("auto", "fit", "autofit")
        for r in range(r1, r2 + 1):
            row = sheet.row(r)
            if hide is not None and one.whole == "rows":
                if _flag(hide, f"{where}: hidden"):
                    row.set("hidden", "1")
                else:
                    row.attrib.pop("hidden", None)
            if height is None:
                continue
            if auto:
                row.attrib.pop("ht", None)
                row.attrib.pop("customHeight", None)
            else:
                row.set("ht", f"{_number(height, f'{where}: height', 0, 409):g}")
                row.set("customHeight", "1")


# --- charts ----------------------------------------------------------------------------------

_KINDS = {
    "column": "column",
    "columns": "column",
    "bar": "bar",
    "bars": "bar",
    "stacked column": "stacked column",
    "stacked": "stacked column",
    "stacked bar": "stacked bar",
    "line": "line",
    "lines": "line",
    "area": "area",
    "pie": "pie",
    "doughnut": "doughnut",
    "donut": "doughnut",
    "scatter": "scatter",
    "xy": "scatter",
}
_CHART_KNOWN = [
    "sheet",
    "old",
    "delete",
    "type",
    "at",
    "title",
    "labels",
    "values",
    "x_title",
    "y_title",
]
_CHART_ALIASES = {
    "kind": "type",
    "chart_type": "type",
    "position": "at",
    "anchor": "at",
    "cell": "at",
    "categories": "labels",
    "x": "labels",
    "y": "values",
    "series": "values",
    "data": "values",
    "replace": "old",
    "chart": "old",
    "x_axis_title": "x_title",
    "y_axis_title": "y_title",
}
_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_LINKS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CM = 360_000
_PALETTE = ("4472C4", "ED7D31", "70AD47", "FFC000", "7030A0", "C00000", "808080")


@dataclass(slots=True)
class Series:
    sheet: str
    values: Box
    name: tuple[int, int] | None  # the cell with its name: row, column
    skipped: int = 0  # 1 if the first cell was the name


def _ref(sheet: str, box: Box) -> str:
    from openpyxl.utils import get_column_letter, quote_sheetname

    c1, r1, c2, r2 = box
    a, b = f"${get_column_letter(c1)}${r1}", f"${get_column_letter(c2)}${r2}"
    return f"{quote_sheetname(sheet)}!{a}" + (f":{b}" if a != b else "")


class _Charts:
    def __init__(self, book: _Book) -> None:
        self.book = book

    # --- parts and what they refer to

    def _links_part(self, part: str) -> str:
        folder, _, file = part.rpartition("/")
        return f"{folder}/_rels/{file}.rels".lstrip("/")

    def links(self, part: str, make: bool = False) -> Any:
        name = self._links_part(part)
        if name not in self.book.others:
            if name in self.book.pkg.names:
                return self.book.other(name)
            if not make:
                return []
            self.book.others[name] = _parse(f'<Relationships xmlns="{_LINKS}"/>'.encode())
        return self.book.others[name]

    def target(self, part: str, link: Any) -> str:
        target = link.get("Target") or ""
        if target.startswith("/"):
            return target.lstrip("/")
        return posixpath.normpath(posixpath.join(part.rpartition("/")[0], target))

    def link(self, part: str, kind: str, to: str) -> str:
        links = self.links(part, make=True)
        ids = {x.get("Id") for x in links}
        n = next(i for i in range(1, len(ids) + 2) if f"rId{i}" not in ids)
        links.append(
            _make(links, "Relationship", Id=f"rId{n}", Type=f"{_REL}/{kind}", Target=f"/{to}")
        )
        return f"rId{n}"

    def free(self, pattern: str) -> str:
        base = self.book.main.rpartition("/")[0]
        n = 1
        while True:
            name = f"{base}/{pattern.format(n)}".lstrip("/")
            if name not in self.book.pkg.names and name not in self.book.others:
                return name
            n += 1

    def drawing(self, sheet: _Sheet, make: bool = False) -> tuple[str, Any] | None:
        for link in self.links(sheet.part):
            if (link.get("Type") or "").endswith("/drawing"):
                part = self.target(sheet.part, link)
                return part, self.book.other(part)
        if not make:
            return None
        part = self.free("drawings/drawing{}.xml")
        root = _parse(f'<xdr:wsDr xmlns:xdr="{_XDR}" xmlns:a="{_A}"/>'.encode())
        self.book.others[part] = root
        self.book.new_types[part] = "application/vnd.openxmlformats-officedocument.drawing+xml"
        here = _make(sheet.root, "drawing")
        here.set(f"{{{_REL}}}id", self.link(sheet.part, "drawing", part))
        _put(sheet.root, here, _SHEET)
        return part, root

    def found(self, sheet: _Sheet) -> list[tuple[Any, str, Any]]:
        """The sheet's charts: anchor, part, root."""
        at = self.drawing(sheet)
        if at is None:
            return []
        part, root = at
        links = {x.get("Id"): self.target(part, x) for x in self.links(part)}
        return [
            (anchor, links[i], self.book.other(links[i]))
            for anchor, i in documents.chart_anchors(root)
            if i in links
        ]

    def list(self, sheet: _Sheet) -> list[str]:
        return [documents.about_chart(a, root) for a, _, root in self.found(sheet)]

    # --- the changes

    def change(self, entry: dict[str, Any], i: int) -> tuple[str, bool]:
        """What was done, and whether it was only taking a chart away."""
        where = f"Chart {i}"
        entry = {_CHART_ALIASES.get(k, k): v for k, v in entry.items() if v is not None}
        unknown = [k for k in entry if k not in _CHART_KNOWN]
        if unknown:
            raise FileToolError(
                f"{where}: there's no {unknown[0]!r}. It can have: {', '.join(_CHART_KNOWN)}."
            )
        sheet = _sheet_of(self.book, entry.get("sheet"), where)
        gone = entry.get("delete")
        if gone is not None and not isinstance(gone, bool) and "old" not in entry:
            entry["old"] = gone
            gone = True
        gone = gone is not None and _flag(gone, f"{where}: delete")
        if gone and "old" not in entry:
            raise FileToolError(f"{where}: give old, the title or number of the chart to delete.")
        spot = None
        if "old" in entry:
            anchor, name = self._remove(sheet, entry["old"], where)
            if gone:
                return f"{sheet.name}: chart {name}", True
            spot = anchor
        return self._add(sheet, entry, spot, where), False

    def _remove(self, sheet: _Sheet, which: Any, where: str) -> tuple[Any, str]:
        charts = self.found(sheet)
        titles = [documents.chart_title(root) for _, _, root in charts]
        text = str(which).strip()
        hits = [n for n, t in enumerate(titles) if t.lower() == text.lower()]
        if not hits and text.isdigit() and 1 <= int(text) <= len(charts):
            hits = [int(text) - 1]
        if len(hits) != 1:
            have = "; ".join(f"{n}. {t}" for n, t in enumerate(self.list(sheet), 1)) or "none"
            why = f"there are {len(hits)} charts" if hits else "there's no chart"
            raise FileToolError(
                f"{where}: {why} {text!r} in {sheet.name}. Its charts: {have}. Give the number."
            )
        anchor, part, _ = charts[hits[0]]
        drawing = self.drawing(sheet)
        assert drawing is not None
        for link in list(self.links(drawing[0])):
            if self.target(drawing[0], link) == part:
                self.links(drawing[0]).remove(link)
        for link in self.links(part):  # its colors and style
            if link.get("TargetMode") != "External":
                self._drop(self.target(part, link))
        self._drop(self._links_part(part))
        self._drop(part)
        drawing[1].remove(anchor)
        return anchor, titles[hits[0]] or str(hits[0] + 1)

    def _drop(self, part: str) -> None:
        self.book.others.pop(part, None)
        self.book.new_types.pop(part, None)
        if part in self.book.pkg.names:
            self.book.gone.add(part)

    def _box(self, raw: str, sheet: _Sheet, where: str) -> tuple[_Sheet, Box]:
        name, _, place = raw.strip().rpartition("!")
        if name:
            sheet = _sheet_of(self.book, name, where)
        one = _range(place, where)
        box = _clip(sheet, one)
        if box is None:
            raise FileToolError(f"{where}: {sheet.name} is empty.")
        return sheet, box

    def _is_text(self, sheet: _Sheet, r: int, c: int) -> bool:
        cell = sheet.cells.get((r, c))
        if cell is None or not len(cell):
            return False
        return cell.get("t") in ("s", "str", "inlineStr")

    def _series(self, entry: dict[str, Any], sheet: _Sheet, where: str) -> list[Series]:
        raw = entry.get("values")
        items = (
            raw
            if isinstance(raw, list)
            else re.split(r"[,;](?=(?:[^']*'[^']*')*[^']*$)", str(raw or ""))
        )
        texts = [
            str(x.get("values") or x.get("range") or "") if isinstance(x, dict) else str(x)
            for x in items
        ]
        texts = [t for t in texts if t.strip()]
        if not texts:
            raise FileToolError(
                f'{where}: give values, the cells to draw, like "B1:B7" or ["B1:B7", "D1:D7"].'
            )
        labels = entry.get("labels")
        across = False  # the numbers of a series are in a row, not in a column
        if labels:
            _, b = self._box(str(labels), sheet, where)
            across = b[1] == b[3] and b[0] != b[2]
        out = []
        for text in texts:
            on, (c1, r1, c2, r2) = self._box(text, sheet, where)
            if not labels:
                across = r1 == r2 and c1 != c2
            lines = (
                [(c1, r, c2, r) for r in range(r1, r2 + 1)]
                if across
                else [(c, r1, c, r2) for c in range(c1, c2 + 1)]
            )
            if len(lines) > 30:
                raise FileToolError(f"{where}: {text} would be {len(lines)} lines in one chart.")
            for a, b, c, d in lines:
                name, skipped = None, 0
                if self._is_text(on, b, a) and (a, b) != (c, d):
                    name, skipped = (b, a), 1
                    a, b = (a + 1, b) if across else (a, b + 1)
                else:
                    before = (b, a - 1) if across else (b - 1, a)
                    if min(before) > 0 and self._is_text(on, *before):
                        name = before
                numbers = any(
                    len(cell) and not self._is_text(on, r, k)
                    for r in range(b, d + 1)
                    for k in range(a, c + 1)
                    if (cell := on.cells.get((r, k))) is not None
                )
                if not numbers:
                    raise FileToolError(
                        f"{where}: there are no numbers in {on.name}!{Range((a, b, c, d)).text}."
                    )
                out.append(Series(on.name, (a, b, c, d), name, skipped))
        return out

    def _add(self, sheet: _Sheet, entry: dict[str, Any], spot: Any, where: str) -> str:
        from openpyxl.utils import get_column_letter

        kind = _KINDS.get(
            str(entry.get("type") or "").lower().replace("_", " ").removesuffix(" chart").strip()
        )
        if kind is None:
            kinds = ", ".join(dict.fromkeys(_KINDS.values()))
            raise FileToolError(f"{where}: type must be one of {kinds}.")
        if "schemas.openxmlformats.org" not in sheet.root.tag:
            raise FileToolError(f"{where}: this workbook is in a format charts can't be added to.")
        series = self._series(entry, sheet, where)
        labels = None
        if entry.get("labels"):
            on, box = self._box(str(entry["labels"]), sheet, where)
            c1, r1, c2, r2 = box
            if c1 != c2 and r1 != r2:
                raise FileToolError(f"{where}: labels must be one column or one row.")
            size = max(c2 - c1, r2 - r1) + 1
            want = (
                max(s.values[2] - s.values[0], s.values[3] - s.values[1]) + 1
                if (s := series[0])
                else 0
            )
            if size == want + 1 and s.skipped:
                c1, r1 = (c1 + 1, r1) if r1 == r2 else (c1, r1 + 1)
            elif size != want:
                raise FileToolError(
                    f"{where}: there are {size} labels for {want} values. Give the same rows for "
                    "both."
                )
            labels = (on, (c1, r1, c2, r2))
        if kind in ("pie", "doughnut") and len(series) > 1:
            raise FileToolError(f"{where}: a {kind} shows one line of numbers. Use column or bar.")
        if kind == "scatter" and labels is None:
            raise FileToolError(f"{where}: a scatter chart needs labels: the cells with x.")
        root = self._draw(kind, entry, series, labels)
        many = max(s.values[2] - s.values[0] + s.values[3] - s.values[1] + 1 for s in series)
        wide, high = 15.0, 7.5
        if "bar" in kind:
            high = min(max(high, 2.5 + 0.55 * many * (1 if "stacked" in kind else len(series))), 30)
        drawing = self.drawing(sheet, make=True)
        assert drawing is not None
        part, holder = drawing
        chart = self.free("charts/chart{}.xml")
        self.book.others[chart] = root
        self.book.new_types[chart] = (
            "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
        )
        link = self.link(part, "chart", chart)
        if "at" in entry:
            one = _range(str(entry["at"]).rpartition("!")[2], where)
            col, row = one.box[:2]
        elif spot is not None and (start := _child(spot, "from")) is not None:
            col, row = int(_child(start, "col").text) + 1, int(_child(start, "row").text) + 1
        else:
            used = _used(sheet)
            col = used[2] + 2 if used else 1
            below = [
                int(_child(e, "from").find("{*}row").text) + 18
                for e in holder
                if _child(e, "from") is not None
                and int(_child(e, "from").find("{*}col").text) >= col - 1
            ]
            row = max([2, *below])
        ids = [
            int(e.get("id") or 0) for e in holder.iter("{*}cNvPr") if (e.get("id") or "").isdigit()
        ]
        n = max(ids, default=1) + 1
        holder.append(
            _parse(
                f'<xdr:oneCellAnchor xmlns:xdr="{_XDR}" xmlns:a="{_A}"><xdr:from><xdr:col>{col - 1}'
                f"</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{row - 1}</xdr:row>"
                f'<xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:ext cx="{round(wide * _CM)}" '
                f'cy="{round(high * _CM)}"/><xdr:graphicFrame macro=""><xdr:nvGraphicFramePr>'
                f'<xdr:cNvPr id="{n}" name="Chart {n}"/><xdr:cNvGraphicFramePr/>'
                '</xdr:nvGraphicFramePr><xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
                f'</xdr:xfrm><a:graphic><a:graphicData uri="{_C}"><c:chart xmlns:c="{_C}" '
                f'xmlns:r="{_REL}" r:id="{link}"/></a:graphicData></a:graphic></xdr:graphicFrame>'
                "<xdr:clientData/></xdr:oneCellAnchor>".encode()
            )
        )
        text = f"{sheet.name}: {documents.about_chart(holder[-1], root)}"
        covered = self._covered(sheet, col, row, wide, high)
        if covered:
            free = get_column_letter((_used(sheet) or (0, 0, 0, 0))[2] + 2)
            self.book.notes.append(
                f"the chart at {get_column_letter(col)}{row} in {sheet.name} covers data "
                f"(such as {covered}); column {free} is free"
            )
        return text

    def _covered(self, sheet: _Sheet, col: int, row: int, wide: float, high: float) -> str:
        """A cell with something in it that a chart lies on."""
        widths: dict[int, float] = {}
        cols = _child(sheet.root, "cols")
        for e in cols if cols is not None else []:
            for c in range(int(e.get("min")), min(int(e.get("max")), col + 60) + 1):
                widths[c] = 0 if e.get("hidden") == "1" else float(e.get("width") or 9.14)
        left, last = wide / 2.54 * 96, col
        while (left := left - (widths.get(last, 9.14) * 7 + 5)) > 0 and last < col + 60:
            last += 1
        bottom = row + int(high / 2.54 * 96 / 20)
        for (r, c), cell in sheet.cells.items():
            if len(cell) and col <= c <= last and row <= r <= bottom:
                return _where(sheet.name, r, c)
        return ""

    def _draw(
        self,
        kind: str,
        entry: dict[str, Any],
        series: list[Series],
        labels: tuple[_Sheet, Box] | None,
    ) -> Any:
        from openpyxl import chart as charts
        from openpyxl.chart.data_source import AxDataSource, NumRef, StrRef
        from openpyxl.chart.label import DataLabelList
        from openpyxl.chart.legend import Legend
        from openpyxl.chart.series import SeriesLabel
        from openpyxl.chart.shapes import GraphicalProperties
        from openpyxl.xml.functions import tostring

        make = {
            "line": charts.LineChart,
            "area": charts.AreaChart,
            "pie": charts.PieChart,
            "doughnut": charts.DoughnutChart,
            "scatter": charts.ScatterChart,
        }.get(kind, charts.BarChart)
        chart: Any = make()
        chart.roundedCorners = False
        round_ = kind in ("pie", "doughnut")
        if make is charts.BarChart:
            chart.type = "bar" if "bar" in kind else "col"
            chart.gapWidth = 60
            if "stacked" in kind:
                chart.grouping, chart.overlap = "stacked", 100
        if kind == "scatter":
            chart.style, chart.scatterStyle = None, "lineMarker"
        x_ref = _ref(labels[0].name, labels[1]) if labels else None
        for s in series:
            values = _ref(s.sheet, s.values)
            one = charts.Series(values, xvalues=x_ref if kind == "scatter" else None)
            if s.name:
                r, c = s.name
                one.tx = SeriesLabel(strRef=StrRef(_ref(s.sheet, (c, r, c, r))))
            if labels and kind != "scatter":
                on, (c1, r1, c2, r2) = labels
                text = any(
                    self._is_text(on, r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)
                )
                one.cat = AxDataSource(
                    **({"strRef": StrRef(x_ref)} if text else {"numRef": NumRef(f=x_ref)})
                )
            if kind == "scatter":
                one.marker.symbol = "circle"
                color = _PALETTE[len(chart.series) % len(_PALETTE)]
                one.marker.graphicalProperties = GraphicalProperties(solidFill=color)
                one.marker.graphicalProperties.line.solidFill = color
                one.graphicalProperties.line.noFill = True
            if kind == "line":
                one.smooth = False
            chart.series.append(one)
        if entry.get("title"):
            chart.title = str(entry["title"])
            chart.title.overlay = False
        if round_ or len(series) > 1:
            chart.legend = Legend()
            chart.legend.position = "r" if round_ else "b"
            chart.legend.overlay = False
        else:
            chart.legend = None
        if round_:
            chart.dataLabels = DataLabelList(
                showPercent=True,
                showVal=False,
                showSerName=False,
                showCatName=False,
                showLegendKey=False,
                showLeaderLines=False,
            )
        else:
            for axis, key in ((chart.x_axis, "x_title"), (chart.y_axis, "y_title")):
                axis.delete = False
                if axis.majorGridlines is not None:
                    axis.majorGridlines.spPr = GraphicalProperties()
                    axis.majorGridlines.spPr.line.solidFill = "D9D9D9"
                if entry.get(key):
                    axis.title = str(entry[key])
                    axis.title.overlay = False
            if "bar" in kind:  # the first at the top, as in the sheet
                chart.x_axis.scaling.orientation = "maxMin"
                chart.y_axis.crosses = "max"
            if kind == "scatter":
                chart.x_axis.majorGridlines = None
        return _parse(tostring(chart._write()))


# --- the tool --------------------------------------------------------------------------------


def format_(
    raw: bytes, formats: list[dict[str, Any]], charts: list[dict[str, Any]]
) -> tuple[bytes, list[str], list[str], str]:
    """The changed workbook, what was done, which charts were taken out, and what to add."""
    book = _Book(raw)
    looks = _Looks(book)
    room = [MAX_CELLS]
    did = [_format(book, looks, f, i, room) for i, f in enumerate(formats, 1)]
    drawn = _Charts(book)
    gone: list[str] = []
    for i, entry in enumerate(charts, 1):
        text, only_gone = drawn.change(entry, i)
        (gone if only_gone else did).append(text)
    note = f" Check: {'; '.join(dict.fromkeys(book.notes))}." if book.notes else ""
    return book.save(), did, gone, note


def plan(
    folder: Folder, path: Path, formats: list[dict[str, Any]], charts: list[dict[str, Any]]
) -> Planned:
    files._check_writable(folder, path)
    rel = folder.rel(path)
    if not path.is_file():
        raise FileToolError(f"{rel} isn't there. Make it first, with write_workbook.")
    if path.stat().st_size > documents.MAX_DOCUMENT_BYTES:
        raise FileToolError(f"{rel} is too big to change with this tool.")
    raw = path.read_bytes()
    try:
        documents.check(path.name, raw)
        data, did, gone, note = format_(raw, formats, charts)
        documents.extract(path.name, data)
    except documents.DocumentError as exc:
        raise FileToolError(f"{exc}.") from None
    except (
        LookupError,
        TypeError,
        ValueError,
        AttributeError,
        SyntaxError,
        StopIteration,
        zipfile.BadZipFile,
    ) as exc:
        if isinstance(exc, FileToolError):
            raise
        raise FileToolError(f"{rel} is built in a way this tool can't change.") from exc
    # The text of the file doesn't show looks, so the card lists them instead of a diff.
    lines = [f"-{x}" for x in gone] + [f"+{x}" for x in did]
    meta = {
        "path": rel,
        "created": False,
        "bytes": len(data),
        "diff": "\n".join(x.replace("\n", " ") for x in lines),
        "added": len(did),
        "removed": len(gone),
    }
    text = f"Changed {rel}."
    if did:
        more = f"; and {len(did) - 20} more" if len(did) > 20 else ""
        text += f" Done: {'; '.join(did[:20])}{more}."
    if gone:
        text += f" Deleted: {'; '.join(gone)}."
    return Planned(path, data, text + note, meta)


def _list(raw: Any, name: str, like: str, most: int) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [None]
    if isinstance(raw, dict):
        raw = [raw]
    raw = raw or []
    if not isinstance(raw, list) or any(not isinstance(x, dict) for x in raw):
        raise FileToolError(f"{name} must be a list like {like}.")
    if len(raw) > most:
        raise FileToolError(f"At most {most} {name} at once. Put ranges together.")
    return raw


_FORMATS_LIKE = '[{"sheet": "Costs", "range": "A1:D1", "bold": true, "fill": "light blue"}]'
_CHARTS_LIKE = (
    '[{"sheet": "Costs", "type": "column", "title": "Costs per month", "labels": "A2:A7", '
    '"values": ["B1:B7"]}]'
)


def _args(
    args: dict[str, Any], ctx: ToolContext
) -> tuple[Folder, Path, list[dict[str, Any]], list[dict[str, Any]]]:
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"))
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        raise FileToolError("The path must be an Excel file (.xlsx or .xlsm).")
    files._check_whole(json.dumps([args.get("formats"), args.get("charts")], ensure_ascii=False))
    formats = _list(args.get("formats"), "formats", _FORMATS_LIKE, MAX_FORMATS)
    charts = _list(args.get("charts"), "charts", _CHARTS_LIKE, MAX_CHARTS)
    if not formats and not charts:
        raise FileToolError(f"Give formats, like {_FORMATS_LIKE}, or charts, like {_CHARTS_LIKE}.")
    return folder, path, formats, charts


async def format_workbook(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, path, formats, charts = _args(args, ctx)
    async with files.lock(path):
        planned = await asyncio.to_thread(plan, folder, path, formats, charts)
        await asyncio.to_thread(files.store, planned, ctx.checkpoint, folder)
    return ToolResult(planned.text, summary="Changed", meta=planned.meta)


async def preview_format(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return (await asyncio.to_thread(plan, *_args(args, ctx))).meta


_ON = {"type": "boolean"}

TOOL = Tool(
    name="format_workbook",
    title="Format Excel file",
    group=files.GROUP,
    needs_folder=True,
    cache=False,
    own_limits=True,
    description=(
        "Change how an Excel file in the chat's folder looks: fonts, colors, borders, number "
        "formats, column widths, merged cells, frozen rows, filters, highlighting by value; and "
        "add, replace or delete charts. The cells' values stay, and so does all that isn't named. "
        "Read the file first to know which cells are used. To change values, use edit_workbook. "
        "Do all of a file's formatting in one call. Keep it plain: a clear header, number formats "
        "and widths that fit help more than many colors."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {**files._PATH, "description": "The .xlsx or .xlsm file"},
            "formats": {
                "type": "array",
                "description": f"E.g. {_FORMATS_LIKE}",
                "items": {
                    "type": "object",
                    "properties": {
                        # llama.cpp has the model write them in this order: where, then what.
                        "sheet": {"type": "string", "description": "The sheet's name"},
                        "range": {
                            "type": "string",
                            "description": 'Cells "A1:D1", columns "B" or "B:D", rows "1"; several '
                            "with commas. Of columns and rows, the used cells",
                        },
                        "when": {
                            "type": "string",
                            "description": "Only cells whose value fits get the fill, color and "
                            f"bold, also when it changes later: {_WHEN_LIKE}",
                        },
                        "bold": _ON,
                        "italic": _ON,
                        "underline": _ON,
                        "color": {
                            "type": "string",
                            "description": 'Of the text: "#C00000" or a name like "dark blue"',
                        },
                        "fill": {
                            "type": "string",
                            "description": 'Background; "none" for none. On a dark one, text '
                            "without a color gets white",
                        },
                        "size": {"type": "number", "description": "Font size"},
                        "align": {"type": "string", "enum": ["left", "center", "right"]},
                        "wrap": {**_ON, "description": "Long text goes on in a new line"},
                        "number_format": {
                            "type": "string",
                            "description": 'Excel\'s code: "#,##0.00", "0.0%", "dd/mm/yyyy"',
                        },
                        "border": {
                            "type": "string",
                            "description": '"thin" (all sides), "thin outline", "double top", '
                            '"none"',
                        },
                        "width": {
                            "type": ["string", "number"],
                            "description": 'Of the columns: "auto" or a number of characters',
                        },
                        "height": {"type": "number", "description": "Of the rows, in points"},
                        "hidden": {**_ON, "description": "Hide whole columns or rows"},
                        "merge": {**_ON, "description": "Merge the cells; false splits them"},
                        "filter": {**_ON, "description": "Filter buttons; range with the header"},
                        "freeze": {
                            "type": "string",
                            "description": 'Without range: "A2" keeps row 1 in view, "B2" also '
                            'column A, "none"',
                        },
                    },
                    "required": ["sheet"],
                },
            },
            "charts": {
                "type": "array",
                "description": f"E.g. {_CHARTS_LIKE}",
                "items": {
                    "type": "object",
                    "properties": {
                        "sheet": {"type": "string", "description": "Where the chart goes"},
                        "old": {
                            "type": "string",
                            "description": "To replace or delete a chart: its title or number, as "
                            "read_file lists them",
                        },
                        "delete": {**_ON, "description": "Delete the old chart; nothing else"},
                        "type": {"type": "string", "enum": list(dict.fromkeys(_KINDS.values()))},
                        "at": {
                            "type": "string",
                            "description": "Its top left cell. Without it, right of the data. It "
                            "takes about 9 columns and 15 rows",
                        },
                        "title": {"type": "string"},
                        "labels": {
                            "type": "string",
                            "description": 'The names along the axis, or x of a scatter: "A2:A7"',
                        },
                        "values": {
                            "type": "array",
                            "description": "A range for each line of numbers, with its header: "
                            '["B1:B7", "C1:C7"]. Another sheet: "Data!B1:B7". Leave totals out',
                            "items": {"type": "string"},
                        },
                        "x_title": {"type": "string"},
                        "y_title": {"type": "string"},
                    },
                    "required": ["sheet"],
                },
            },
        },
        "required": ["path"],
    },
    run=format_workbook,
    preview=preview_format,
    aliases={
        **files._PATH_ALIASES,
        "changes": "formats",
        "formatting": "formats",
        "styles": "formats",
        "chart": "charts",
    },
    needs_approval=True,
    always_ask=files.is_private_change,
)
