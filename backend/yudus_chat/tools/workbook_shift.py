"""Inserting rows in a workbook: what refers to the rows below has to move with them.

A `Shift` says where rows go in. It moves the references in formulas, and the ranges that merged
cells, tables, charts, conditional formats and so on are given by. As in Excel, a range with the
place inside it grows. One that ends right above it grows too, which Excel only does sometimes:
it is what puts a new line in the total below. Not for a formula in one of the range's own rows:
that is a running total, and complete.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_PART = re.compile(r"(\$?[A-Z]{1,3})?(\$?)([1-9]\d{0,6})?", re.I)


@dataclass(slots=True, frozen=True)
class Shift:
    sheet: str
    at: int  # the first row that moves
    count: int

    def row(self, r: int) -> int:
        return r + self.count if r >= self.at else r

    def place(self, text: str, grow: bool = True, row: int | None = None) -> str:
        """A reference without its sheet: B5, $B$5:C9, 3:4 or B:C. `row` is where it is used."""
        ends = text.split(":")
        found = [_PART.fullmatch(e) for e in ends]
        if len(ends) > 2 or any(m is None or not m[3] for m in found):
            return text  # whole columns, a name, a part of a table
        rows = [int(m[3]) for m in found if m]
        new = [self.row(r) for r in rows]
        inside = row is not None and min(rows) <= row <= max(rows)
        if grow and not inside and len(rows) == 2 and max(rows) == self.at - 1:
            new[rows.index(max(rows)) if rows[0] != rows[1] else 1] += self.count
        return ":".join(f"{m[1] or ''}{m[2]}{r}" for m, r in zip(found, new, strict=True) if m)

    def places(self, text: str, grow: bool = True) -> str:
        """Several, with spaces between, as in sqref."""
        return " ".join(self.place(p, grow) for p in text.split())

    def formula(self, text: str, own: str | None, row: int | None = None) -> str:
        """A formula without its `=`, in a cell of the sheet `own` (None: in no sheet)."""
        from openpyxl.formula import Tokenizer

        if own is None or own.lower() != self.sheet.lower():
            row = None
        out = []
        for t in Tokenizer("=" + text).items:
            value = t.value
            if t.type == "OPERAND" and t.subtype == "RANGE":
                sheet, bang, place = value.rpartition("!")
                name = sheet.strip("'").replace("''", "'").lower() if bang else own and own.lower()
                if name == self.sheet.lower():
                    value = sheet + bang + self.place(place, row=row)
            out.append(value)
        return "".join(out)


def _tag(e: Any) -> str:
    return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""


def shift_sheet_rest(root: Any, shift: Shift, own: str) -> None:
    """What a sheet's XML has beside its cells. Other sheets' too: rules there can refer here."""
    here = own.lower() == shift.sheet.lower()
    for part in root:
        if _tag(part) in ("sheetData", "sheetViews"):
            continue
        for e in part.iter():
            tag = _tag(e)
            if tag in ("f", "formula", "formula1", "formula2") and e.text:
                e.text = shift.formula(e.text, own)
            if not here:
                continue
            if tag == "sqref" and e.text:
                e.text = shift.places(e.text)
            for name in ("ref", "sqref"):
                if e.get(name):
                    grow = tag not in ("mergeCell", "hyperlink")
                    e.set(name, shift.places(e.get(name), grow))
            if tag == "brk" and _tag(part) == "rowBreaks":
                e.set("id", str(shift.row(int(e.get("id") or 0) + 1) - 1))


def shift_table(root: Any, shift: Shift) -> None:
    grow = root.get("totalsRowCount") in (None, "0")
    for e in root.iter():
        if e.get("ref"):
            e.set("ref", shift.place(e.get("ref"), grow))


def shift_chart(root: Any, shift: Shift) -> bool:
    changed = False
    for e in root.iter("{*}f"):
        if e.text and (new := shift.formula(e.text, None)) != e.text:
            e.text, changed = new, True
    return changed


def shift_drawing(root: Any, shift: Shift) -> None:
    """Where charts and pictures sit."""
    for anchor in root:
        if anchor.get("editAs") == "absolute":
            continue
        for e in anchor:
            if _tag(e) in ("from", "to") and (row := e.find("{*}row")) is not None:
                row.text = str(shift.row(int(row.text) + 1) - 1)


def shift_comments(root: Any, shift: Shift) -> None:
    for e in root.iter():
        if e.get("ref"):
            e.set("ref", shift.place(e.get("ref"), False))


def shift_comment_boxes(root: Any, shift: Shift) -> None:
    """The old drawing format that notes still use for their boxes."""
    for e in root.iter():
        if _tag(e) == "Row" and e.text:
            e.text = str(shift.row(int(e.text) + 1) - 1)
        elif _tag(e) == "Anchor" and e.text:
            n = [int(x) for x in e.text.split(",")]
            if len(n) == 8:
                n[2], n[6] = (shift.row(x + 1) - 1 for x in (n[2], n[6]))
                e.text = ", ".join(map(str, n))


def shift_pivot_source(root: Any, shift: Shift) -> bool:
    changed = False
    for e in root.iter("{*}worksheetSource"):
        if (e.get("sheet") or "").lower() == shift.sheet.lower() and e.get("ref"):
            new = shift.place(e.get("ref"))
            changed |= new != e.get("ref")
            e.set("ref", new)
    return changed
