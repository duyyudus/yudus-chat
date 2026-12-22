"""Inserting and deleting rows or columns in a workbook: what refers to those behind has to move.

A `Shift` says where lines (rows or columns) go in or out. It moves the references in formulas,
and the ranges that merged cells, tables, charts, conditional formats and so on are given by. As
in Excel, a range with the place inside it grows or shrinks, and a reference to a deleted cell
becomes #REF!. A range that ends right before new lines grows too, which Excel only does
sometimes: it is what puts a new line in the total below. Not for a formula in one of the range's
own lines: that is a running total, and complete. Nor sideways: a column of numbers doesn't take
in a new column beside it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_PART = re.compile(r"(\$?)([A-Z]{1,3})?(\$?)([1-9]\d{0,6})?", re.I)
GONE = "#REF!"


@dataclass(slots=True)
class Shift:
    sheet: str
    at: int  # the first line that moves, or is deleted
    count: int  # how many lines go in; negative: how many are deleted
    columns: bool = False
    # Set when a formula's range has other cells in it now, so its result can differ.
    resized: bool = False

    @property
    def end(self) -> int:
        """The line after the deleted ones."""
        return self.at - self.count

    def gone(self, n: int) -> bool:
        return self.count < 0 and self.at <= n < self.end

    def line(self, n: int) -> int:
        """Where a line is now; for a deleted one, where the next is."""
        return self.at if self.gone(n) else n + self.count if n >= self.at else n

    def cell(self, r: int, c: int) -> tuple[int, int] | None:
        if self.gone(c if self.columns else r):
            return None
        return (r, self.line(c)) if self.columns else (self.line(r), c)

    def span(self, a: int, b: int, grow: bool = True) -> tuple[int, int] | None:
        """The lines a to b, or None if all of them are deleted."""
        if self.count > 0:
            return self.line(a), self.line(b) + (self.count if grow and b == self.at - 1 else 0)
        if self.gone(a) and self.gone(b):
            return None
        return self.line(a), self.line(b + 1) - 1

    def place(self, text: str, grow: bool = True, line: int | None = None) -> str:
        """A reference without its sheet: B5, $B$5:C9, 3:4 or B:C. `line` is where it is used."""
        from openpyxl.utils import column_index_from_string, get_column_letter

        ends = text.split(":")
        found = [m for e in ends if (m := _PART.fullmatch(e)) and (m[2] or m[4])]
        if len(ends) > 2 or len(found) != len(ends):
            return text
        if len(ends) == 1 and not (found[0][2] and found[0][4]):
            return text  # a name
        given = [m[2] if self.columns else m[4] for m in found]
        if not all(given):  # whole rows or columns, the other way
            self.resized |= self.count < 0
            return text
        at = [column_index_from_string(g.upper()) if self.columns else int(g) for g in given]
        a, b = min(at), max(at)
        inside = line is not None and a <= line <= b
        # Only in the direction it runs: a column of numbers must not take in the column beside it.
        across = {m[4] if self.columns else m[2] and m[2].upper() for m in found}
        one = len(across) == 1 and None not in across
        along = one and a < b if self.columns else one or a < b
        new = self.span(a, b, grow and len(at) == 2 and not inside and along)
        if new is None:
            self.resized = True
            return GONE
        self.resized |= new[1] - new[0] != b - a
        out = []
        for m, n in zip(found, new if at[0] <= at[-1] else new[::-1], strict=False):
            column, row = m[2] or "", m[4] or ""
            if self.columns:
                column = get_column_letter(n)
            else:
                row = str(n)
            out.append(f"{m[1]}{column}{m[3]}{row}")
        return ":".join(out)

    def places(self, text: str, grow: bool = True) -> str:
        """Several, with spaces between, as in sqref. Empty if all are deleted."""
        moved = [self.place(p, grow) for p in text.split()]
        return " ".join(p for p in moved if p != GONE)

    def formula(self, text: str, own: str | None, line: int | None = None) -> str:
        """A formula without its `=`, in a cell of the sheet `own` (None: in no sheet)."""
        from openpyxl.formula import Tokenizer

        if own is None or own.lower() != self.sheet.lower():
            line = None
        out = []
        for t in Tokenizer("=" + text).items:
            value = t.value
            if t.type == "OPERAND" and t.subtype == "RANGE":
                sheet, bang, place = value.rpartition("!")
                name = sheet.strip("'").replace("''", "'").lower() if bang else own and own.lower()
                if name == self.sheet.lower():
                    moved = self.place(place, line=line)
                    value = GONE if moved == GONE else sheet + bang + moved
            out.append(value)
        return "".join(out)


def _tag(e: Any) -> str:
    return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""


# Lists in a sheet's XML that can't be there empty.
_LISTS = {
    "mergeCells",
    "hyperlinks",
    "dataValidations",
    "conditionalFormattings",
    "protectedRanges",
    "ignoredErrors",
    "cellWatches",
    "rowBreaks",
    "colBreaks",
    "sparklines",
    "sparklineGroup",
    "sparklineGroups",
    "ext",
    "extLst",
}


def _remove(e: Any, top: Any) -> None:
    """Take an element out, and the lists that are empty without it."""
    parent = e.getparent()
    if parent is None:
        return
    parent.remove(e)
    if parent is top:
        return
    if _tag(parent) in _LISTS and not any(_tag(x) not in ("extLst", "") for x in parent):
        _remove(parent, top)
    elif parent.get("count"):
        parent.set("count", str(len(parent)))


def shift_sheet_rest(root: Any, shift: Shift, own: str) -> None:
    """What a sheet's XML has beside its cells. Other sheets' too: rules there can refer here."""
    here = own.lower() == shift.sheet.lower()
    for part in list(root):
        kind = _tag(part)
        if kind in ("sheetData", "sheetViews", "customSheetViews"):
            continue
        if here and shift.columns and kind == "cols":
            _shift_widths(part, shift)
            continue
        if here and kind == ("colBreaks" if shift.columns else "rowBreaks"):
            _shift_breaks(part, shift)
            continue
        for e in list(part.iter()):
            tag = _tag(e)
            if tag in ("f", "formula", "formula1", "formula2") and e.text:
                e.text = shift.formula(e.text, own)
            if tag == "hyperlink" and "!" in (e.get("location") or ""):
                to = shift.formula(e.get("location"), None)
                if to != GONE:
                    e.set("location", to)
            if not here:
                continue
            if tag == "autoFilter":
                shift_filter(e, shift)
                continue
            if tag == "sqref" and e.text:
                e.text = shift.places(e.text)
                if not e.text:
                    _remove(e.getparent(), root)
            for name in ("ref", "sqref"):
                if not e.get(name):
                    continue
                new = shift.places(e.get(name), tag not in ("mergeCell", "hyperlink"))
                if new and not (tag == "mergeCell" and ":" not in _plain(new)):
                    e.set(name, new)
                else:
                    _remove(e, root)


def _plain(ref: str) -> str:
    """B5:B5 is B5."""
    a, _, b = ref.partition(":")
    return a if a == b else ref


def _shift_widths(cols: Any, shift: Shift) -> None:
    for e in list(cols):
        new = shift.span(int(e.get("min")), int(e.get("max")))
        if new is None or new[0] > 16_384:
            cols.remove(e)
        else:
            e.set("min", str(new[0]))
            e.set("max", str(min(new[1], 16_384)))
    if not len(cols):
        cols.getparent().remove(cols)


def _shift_breaks(breaks: Any, shift: Shift) -> None:
    seen = set()
    for e in list(breaks):
        n = shift.line(int(e.get("id") or 0) + 1) - 1  # it is after the line `id`
        if n < 1 or n in seen:
            breaks.remove(e)
        seen.add(n)
        e.set("id", str(n))
    if not len(breaks):
        breaks.getparent().remove(breaks)
        return
    breaks.set("count", str(len(breaks)))
    breaks.set("manualBreakCount", str(sum(e.get("man") in ("1", "true") for e in breaks)))


def shift_filter(e: Any, shift: Shift, grow: bool = True) -> None:
    """An autoFilter. Its columns are counted from its first."""
    from openpyxl.utils.cell import range_boundaries

    ref = e.get("ref")
    if not ref:
        return
    first = range_boundaries(ref)[0]
    new = shift.place(ref, grow)
    if new == GONE:
        e.getparent().remove(e)
        return
    e.set("ref", new)
    if shift.columns:
        start = range_boundaries(new)[0]
        for column in list(e.iterfind("{*}filterColumn")):
            at = first + int(column.get("colId") or 0)
            if shift.gone(at):
                e.remove(column)
            else:
                column.set("colId", str(shift.line(at) - start))
    shift_sort(e, shift)


def shift_sort(root: Any, shift: Shift) -> None:
    """The order it was last sorted in, which is only a note for the next time."""
    for state in list(root.iterfind("{*}sortState")):
        for e in list(state.iter()):
            if e.get("ref"):
                new = shift.place(e.get("ref"), False)
                if new != GONE:
                    e.set("ref", new)
                elif e.getparent() is not None:
                    e.getparent().remove(e)


def shift_table(root: Any, shift: Shift) -> None:
    grow = not shift.columns and root.get("totalsRowCount") in (None, "0")
    root.set("ref", shift.place(root.get("ref"), grow))
    for e in root.iterfind("{*}autoFilter"):
        shift_filter(e, shift, grow)
    shift_sort(root, shift)


def shift_chart(root: Any, shift: Shift) -> bool:
    """True if a series has lost its cells."""
    lost = False
    for e in root.iter("{*}f"):
        if e.text:
            new = shift.formula(e.text, None)
            lost |= GONE in new and GONE not in e.text
            e.text = new
    return lost


def shift_drawing(root: Any, shift: Shift) -> None:
    """Where charts and pictures sit. Deleting lines moves them but doesn't make them smaller."""
    name = "{*}col" if shift.columns else "{*}row"
    for anchor in root:
        if anchor.get("editAs") == "absolute":
            continue
        start, end = (
            next((x for e in anchor if _tag(e) == tag for x in e.iterfind(name)), None)
            for tag in ("from", "to")
        )
        if start is None:
            continue
        a = int(start.text)
        start.text = str(shift.line(a + 1) - 1)
        if end is not None:
            b = int(end.text)
            new = int(start.text) + b - a if shift.count < 0 else shift.line(b + 1) - 1
            end.text = str(new)


def shift_comments(root: Any, shift: Shift) -> None:
    for e in list(root.iter()):
        if e.get("ref"):
            new = shift.place(e.get("ref"), False)
            if new == GONE:
                e.getparent().remove(e)
            else:
                e.set("ref", new)


def shift_comment_boxes(root: Any, shift: Shift) -> None:
    """The old drawing format that notes still use for their boxes."""
    first, last = (0, 4) if shift.columns else (2, 6)
    for shape in list(root):
        for e in shape.iter():
            if _tag(e) == ("Column" if shift.columns else "Row") and e.text:
                n = int(e.text) + 1
                if shift.gone(n):
                    root.remove(shape)
                    break
                e.text = str(shift.line(n) - 1)
            elif _tag(e) == "Anchor" and e.text:
                n = [int(x) for x in e.text.split(",")]
                if len(n) == 8:
                    size = n[last] - n[first]
                    n[first] = shift.line(n[first] + 1) - 1
                    n[last] = n[first] + size
                    e.text = ", ".join(map(str, n))


def shift_pivot_source(root: Any, shift: Shift) -> bool:
    """True if a pivot table's source is deleted."""
    lost = False
    for e in root.iter("{*}worksheetSource"):
        if (e.get("sheet") or "").lower() == shift.sheet.lower() and e.get("ref"):
            new = shift.place(e.get("ref"))
            if new == GONE:
                lost = True
            else:
                e.set("ref", new)
    return lost
