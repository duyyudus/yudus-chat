"""`edit_workbook`: changes cells of an Excel file and leaves everything else as it is.

It edits the XML of the sheets it changes and copies every other part byte for byte. Loading and
saving with a library would lose what the library doesn't know: charts, pictures, macros, some
formatting. A changed cell keeps its look; a new one takes that of the cell above.

Formulas that depend on a changed cell get their new results from calc.py. Where it has none, the
old result is removed rather than left wrong, and Excel calculates it when it opens the file.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from .. import calc, documents
from . import files
from . import workbook_shift as moving
from .files import FileToolError, Folder, Planned
from .registry import Tool, ToolContext, ToolResult
from .workbook import (
    BAD_TITLE,
    MAX_CELLS,
    MAX_RESULTS,
    MAX_WIDTH,
    cell_value,
    few,
    put_result,
    text_of,
)

MAX_CHANGES = 500
SECONDS = 5.0
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
# Their results depend on where they or the cells they name are.
_PLACES = re.compile(r"\b(?:ROW|COLUMN)S?\(", re.I)
_LINES = re.compile(r"([A-Z]{1,3}|[1-9]\d{0,6})(?:\s*[:-]\s*([A-Z]{1,3}|[1-9]\d{0,6}))?", re.I)
_CELL = re.compile(r"\$?([A-Z]{1,3})\$?([1-9]\d{0,6})", re.I)

Place = tuple[str, int, int]  # sheet, row, column


def _where(name: str, r: int, c: int) -> str:
    from openpyxl.utils import get_column_letter

    return f"{name}!{get_column_letter(c)}{r}"


def _parse(raw: bytes) -> Any:
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        return etree.fromstring(raw, parser)
    except etree.XMLSyntaxError:  # Excel's old drawing format for notes has HTML line breaks
        return etree.fromstring(raw.replace(b"<br>", b"<br/>"), parser)


def _xml(root: Any) -> bytes:
    from lxml import etree

    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)


def _child(parent: Any, name: str) -> Any:
    return parent.find("{*}" + name)


def _make(parent: Any, tag: str, /, **attrs: str) -> Any:
    """A new element in the parent's namespace, not yet in it."""
    ns = parent.tag.rpartition("}")[0]
    return parent.makeelement(f"{ns}}}{tag}" if ns else tag, attrs)


class _Styles:
    """styles.xml: what looks cells can have, by number."""

    def __init__(self, root: Any) -> None:
        from openpyxl.styles.numbers import BUILTIN_FORMATS

        self.root = root
        self.looks = _child(root, "cellXfs")
        self.changed = False
        self.codes = dict(BUILTIN_FORMATS)
        self.formats = _child(root, "numFmts")
        for f in self.formats if self.formats is not None else []:
            self.codes[int(f.get("numFmtId"))] = f.get("formatCode")
        self.made: dict[tuple[int, str | None, bool], int] = {}

    def code(self, look: int) -> str:
        if not 0 <= look < len(self.looks):
            return "General"
        return self.codes.get(int(self.looks[look].get("numFmtId") or 0)) or "General"

    def like(self, look: int, code: str | None = None, bold: bool = False) -> int:
        """A look like another, with a number format or in bold."""
        if (code is None or code == self.code(look)) and not bold:
            return look
        key = (look, code, bold)
        if key not in self.made:
            xf = copy.deepcopy(self.looks[look if 0 <= look < len(self.looks) else 0])
            if code is not None:
                xf.set("numFmtId", str(self._format(code)))
                xf.set("applyNumberFormat", "1")
            if bold:
                fonts = _child(self.root, "fonts")
                font = copy.deepcopy(fonts[int(xf.get("fontId") or 0)])
                if _child(font, "b") is None:
                    font.insert(0, _make(font, "b"))
                fonts.append(font)
                fonts.set("count", str(len(fonts)))
                xf.set("fontId", str(len(fonts) - 1))
                xf.set("applyFont", "1")
            self.looks.append(xf)
            self.looks.set("count", str(len(self.looks)))
            self.made[key] = len(self.looks) - 1
            self.changed = True
        return self.made[key]

    def _format(self, code: str) -> int:
        for n, known in self.codes.items():
            if known == code:
                return n
        n = max(163, *self.codes) + 1
        if self.formats is None:
            self.formats = _make(self.root, "numFmts")
            self.root.insert(0, self.formats)
        self.formats.append(_make(self.formats, "numFmt", numFmtId=str(n), formatCode=code))
        self.formats.set("count", str(len(self.formats)))
        self.codes[n] = code
        return n


class _Sheet:
    def __init__(self, name: str, part: str, root: Any, tables: list[Any]) -> None:
        from openpyxl.utils.cell import coordinate_to_tuple

        self.name, self.part, self.root = name, part, root
        self.data = _child(root, "sheetData")
        if self.data is None:
            raise FileToolError(f"{name} can't be changed: it isn't a normal sheet.")
        self.rows: dict[int, Any] = {}
        self.cells: dict[tuple[int, int], Any] = {}
        n = 0
        for row in self.data.iterfind("{*}row"):
            n = int(row.get("r") or n + 1)
            row.set("r", str(n))
            self.rows[n] = row
            k = 0
            for cell in row.iterfind("{*}c"):
                k = coordinate_to_tuple(cell.get("r"))[1] if cell.get("r") else k + 1
                self.cells[n, k] = cell
        self.last = max(self.rows, default=0)
        self.tables = tables
        self.new_headers: dict[tuple[int, int], Any] = {}  # of columns put in tables
        self.index()

    def index(self) -> None:
        """Find the cells that can't be changed freely."""
        from openpyxl.utils.cell import range_boundaries

        merged = _child(self.root, "mergeCells")
        self.merged = [
            range_boundaries(m.get("ref")) for m in (merged if merged is not None else [])
        ]
        # Excel calls a file damaged if a table's column names differ from its header cells.
        self.headers = [
            (*range_boundaries(t.get("ref")), t.get("displayName") or t.get("name"))
            for t in self.tables
            if t.get("headerRowCount") != "0"
        ]
        self.blocks = []
        for at, cell in self.cells.items():
            f = _child(cell, "f")
            if f is not None and f.get("t") in ("array", "dataTable") and ":" in f.get("ref", ""):
                self.blocks.append((*range_boundaries(f.get("ref")), at))

    def check(self, r: int, c: int) -> None:
        where = _where(self.name, r, c)
        for c1, r1, c2, r2 in self.merged:
            if r1 <= r <= r2 and c1 <= c <= c2 and (r, c) != (r1, c1):
                raise FileToolError(
                    f"{where} is part of merged cells: change {_where(self.name, r1, c1)} instead."
                )
        for c1, r1, c2, _, name in self.headers:
            if r == r1 and c1 <= c <= c2 and (r, c) not in self.new_headers:
                raise FileToolError(
                    f"{where} is a column name of the table {name}, which this tool can't change."
                )
        for c1, r1, c2, r2, _ in self.blocks:
            if r1 <= r <= r2 and c1 <= c <= c2:
                raise FileToolError(f"{where} is part of a formula that fills several cells.")

    def check_shift(self, shift: moving.Shift) -> None:
        """Refuse what would take a merged cell's text, or part of a table or a formula."""
        lines = "columns" if shift.columns else "rows"
        k = 0 if shift.columns else 1
        for box in self.blocks:
            a, b = box[k], box[k + 2]
            if shift.count > 0:
                split = a < shift.at <= b
            else:
                split = a < shift.end and shift.span(a, b) not in (None, (a, b))
            if split:
                raise FileToolError(
                    f"{self.name} has a formula that fills several cells across these {lines}."
                )
        if shift.count > 0:
            return
        for box in self.merged:
            a, b = box[k], box[k + 2]
            top = self.cells.get((box[1], box[0]))
            if shift.gone(a) and not shift.gone(b) and top is not None and len(top):
                raise FileToolError(
                    f"{_where(self.name, box[1], box[0])} is the first of merged cells that go on "
                    f"after these {lines}, and has their text. This tool can't delete it."
                )
        for t in self.tables:
            from openpyxl.utils.cell import range_boundaries

            name = t.get("displayName") or t.get("name")
            box = range_boundaries(t.get("ref"))
            a, b = box[k], box[k + 2]
            if shift.columns:
                if shift.gone(a) and shift.gone(b):
                    raise FileToolError(f"That is all of the table {name}: it can't be deleted.")
                continue
            head = int(t.get("headerRowCount") or 1)
            foot = int(t.get("totalsRowCount") or 0)
            if any(shift.gone(r) for r in (*range(a, a + head), *range(b - foot + 1, b + 1))):
                raise FileToolError(
                    f"These rows have the column names or the totals of the table {name}, which "
                    "can't be deleted."
                )
            if shift.gone(a + head) and shift.gone(b - foot):
                raise FileToolError(f"The table {name} must keep at least one row of data.")

    def shift(self, shift: moving.Shift, styles: _Styles) -> None:
        """Move or delete the cells. New ones look like those before them."""
        from openpyxl.styles.numbers import is_date_format
        from openpyxl.utils import get_column_letter

        at, count = shift.at, shift.count
        if not shift.columns:
            rows = {}
            for r, row in self.rows.items():
                if shift.gone(r):
                    self.data.remove(row)
                else:
                    rows[shift.line(r)] = row
                    row.set("r", str(shift.line(r)))
            self.rows = rows
            self.last = max(self.rows, default=0)
        cells = {}
        for (r, c), cell in self.cells.items():
            to = shift.cell(r, c)
            if to is None:
                if shift.columns:
                    cell.getparent().remove(cell)
                continue
            cell.set("r", f"{get_column_letter(to[1])}{to[0]}")
            cells[to] = cell
        self.cells = cells
        if shift.columns:
            for row in self.rows.values():
                row.attrib.pop("spans", None)
        self.new_headers = {
            to: v for at_, v in self.new_headers.items() if (to := shift.cell(*at_)) is not None
        }
        if count > 0:
            # As the line before, but not as a header or the first column, which often differ.
            model = at - 1 if at > 2 else at + count
            looks = []
            for (r, c), cell in self.cells.items():
                if (c if shift.columns else r) == model and cell.get("s"):
                    look = int(cell.get("s"))
                    if shift.columns and (
                        is_date_format(code := styles.code(look)) or "%" in code
                    ):  # what is in the column before says little about a new one
                        look = styles.like(look, "General")
                    looks.append((r if shift.columns else c, str(look)))
            for n in range(at, at + count):
                for k, look in looks:
                    self.cell(*((k, n) if shift.columns else (n, k))).set("s", look)
        # What says where merged cells and tables are has changed.
        self.index()

    def shift_table_columns(self, table: Any, shift: moving.Shift) -> dict[tuple[int, int], Any]:
        """Add or take out columns of a table, before its range moves. Gives the new ones by
        where their names will be."""
        from openpyxl.utils.cell import range_boundaries

        added = {}
        first, top, last, _ = range_boundaries(table.get("ref"))
        columns = _child(table, "tableColumns")
        kept = list(columns)
        for column in kept:
            f = _child(column, "calculatedColumnFormula")
            if f is not None and f.text:
                f.text = shift.formula(f.text, self.name)
        if shift.count < 0:
            for i, column in enumerate(kept):
                if shift.gone(first + i):
                    columns.remove(column)
        elif first < shift.at <= last:
            ids = max(int(c.get("id") or 0) for c in kept)
            names = {(c.get("name") or "").lower() for c in kept}
            n = 0
            for i in range(shift.count):
                n += 1
                while f"column{n}" in names:
                    n += 1
                new = _make(columns, "tableColumn", id=str(ids + i + 1), name=f"Column{n}")
                columns.insert(shift.at - first + i, new)
                if table.get("headerRowCount") != "0":
                    added[top, shift.at + i] = new
        columns.set("count", str(len(columns)))
        return added

    def last_used(self) -> int:
        """The last row that has something in it, not only a look."""
        return max((r for (r, _), cell in self.cells.items() if len(cell)), default=0)

    def row(self, r: int) -> Any:
        row = self.rows.get(r)
        if row is None:
            row = _make(self.data, "row", r=str(r))
            if r > self.last:
                self.data.append(row)
                self.last = r
            else:
                before = max((n for n in self.rows if n < r), default=None)
                if before is None:
                    self.data.insert(0, row)
                else:
                    self.rows[before].addnext(row)
            self.rows[r] = row
        return row

    def cell(self, r: int, c: int) -> Any:
        from openpyxl.utils import get_column_letter

        if (r, c) in self.cells:
            return self.cells[r, c]
        row = self.row(r)
        row.attrib.pop("spans", None)
        cell = _make(row, "c", r=f"{get_column_letter(c)}{r}")
        before = max((k for n, k in self.cells if n == r and k < c), default=None)
        if before is None:
            row.insert(0, cell)
        else:
            self.cells[r, before].addnext(cell)
        self.cells[r, c] = cell
        return cell

    def unshare(self, cell: Any) -> None:
        """Formulas can refer to another cell's. Before that one changes, they get their own."""
        from openpyxl.formula.translate import Translator

        f = _child(cell, "f")
        if f is None or f.get("t") != "shared" or not f.text:
            return
        group = f.get("si")
        first = Translator("=" + f.text, origin=cell.get("r"))
        for other in list(self.cells.values()):
            g = _child(other, "f")
            if g is not None and g.get("t") == "shared" and g.get("si") == group:
                own = first.translate_formula(other.get("r"))[1:]
                g.attrib.clear()
                g.text = own


def _moved(shift: moving.Shift, p: Place) -> tuple[int, int] | None:
    return shift.cell(p[1], p[2]) if p[0] == shift.sheet else (p[1], p[2])


def _name_column(sheet: _Sheet, r: int, c: int, value: Any) -> None:
    """A table's column is named as its header cell says."""
    column = sheet.new_headers[r, c]
    where = _where(sheet.name, r, c)
    if not isinstance(value, str) or not value.strip() or value.startswith("="):
        raise FileToolError(f"{where} names a column of a table: give it a text.")
    others = {(x.get("name") or "").lower() for x in column.getparent() if x is not column}
    if value.lower() in others:
        raise FileToolError(f"{where}: the table has a column {value!r} already.")
    column.set("name", value.replace("\n", "_x000a_"))


def _kind(v: Any) -> str:
    return "text" if isinstance(v, str) and not isinstance(v, calc.Formula) else "number"


class _Book:
    def __init__(self, raw: bytes) -> None:
        self.z = zipfile.ZipFile(io.BytesIO(raw))
        self.pkg = documents._Package(self.z)
        self.main = self.pkg.main()
        self.book = _parse(self.z.read(self.main))
        rels = self.pkg.rels(self.main)
        self.parts: dict[str, str] = {}  # a sheet's name → its part
        for s in _child(self.book, "sheets"):
            kind, part = rels.get(s.get(f"{{{_REL}}}id") or "", ("", ""))
            if kind == "worksheet":
                self.parts[s.get("name")] = part
        self.names = {n.lower(): n for n in self.parts}
        self.all_names = {s.get("name").lower() for s in _child(self.book, "sheets")}
        self.open: dict[str, _Sheet] = {}
        self.others: dict[str, Any] = {}  # changed parts that aren't sheets
        self.new_types: dict[str, str] = {}  # new parts that aren't sheets, and what they are
        self.gone: set[str] = set()  # parts to leave out
        self.fresh: set[Place] = set()  # cells that were empty before
        self.touched: set[Place] = set()  # formulas whose ranges have other cells in them now
        self.did: list[str] = []  # what to say about lines put in and deleted
        self.notes: list[str] = []
        self.texts: list[str] | None = None
        self.added: list[str] = []
        style = next((p for k, p in rels.values() if k == "styles"), None)
        if style is None:
            raise FileToolError("This workbook has no styles, which this tool needs. Use Python.")
        self.style_part = style
        self.styles = _Styles(_parse(self.z.read(style)))

    def sheet(self, name: str) -> _Sheet:
        if name not in self.open:
            part = self.parts[name]
            tables = [self.other(p) for k, p in self.pkg.rels(part).values() if k == "table"]
            self.open[name] = _Sheet(name, part, _parse(self.z.read(part)), tables)
        return self.open[name]

    def other(self, part: str) -> Any:
        if part not in self.others:
            self.others[part] = _parse(self.z.read(part))
        return self.others[part]

    def shift(self, sheet: _Sheet, shift: moving.Shift) -> None:
        """Insert or delete rows or columns, and move all that refers to those behind."""
        links = [] if sheet.name in self.added else list(self.pkg.rels(sheet.part).values())
        lines = "columns" if shift.columns else "rows"
        do = "inserted" if shift.count > 0 else "deleted"
        if any(kind == "pivotTable" for kind, _ in links):
            raise FileToolError(f"{sheet.name} has a pivot table: {lines} can't be {do} there.")
        sheet.check_shift(shift)
        names = self._lost_table_columns(sheet, shift)
        touched, broken = set(), []
        for name in list(self.parts):
            one = self.sheet(name)
            here = name == sheet.name
            for (r, c), cell in list(one.cells.items()):
                one.unshare(cell)
                f = _child(cell, "f")
                if f is None:
                    continue
                to = shift.cell(r, c) if here else (r, c)
                if to is None:
                    continue
                if f.text:
                    old = f.text
                    shift.resized = False
                    f.text = shift.formula(old, name, c if shift.columns else r)
                    if f.text.count(moving.GONE) > old.count(moving.GONE) or any(
                        n in old.lower() for n in names
                    ):
                        broken.append(f"{_where(name, r, c)} (={old[:80]})")
                    if shift.resized or _PLACES.search(old):
                        touched.add((name, *to))
                if here:
                    for key in ("ref", "r1", "r2"):
                        if f.get(key):
                            f.set(key, shift.place(f.get(key), False))
            moving.shift_sheet_rest(one.root, shift, name)
        if broken:
            raise FileToolError(
                f"Nothing was changed: formulas use what would be deleted from {sheet.name}, and "
                f"would break: {few(broken)}. Give them another formula first, or empty them if "
                "the user wants that; it can be in the same call, before the delete."
            )
        headers: dict[tuple[int, int], Any] = {}
        for kind, part in links:
            if kind == "table":
                if shift.columns:
                    headers |= sheet.shift_table_columns(self.other(part), shift)
                moving.shift_table(self.other(part), shift)
            elif kind == "drawing":
                moving.shift_drawing(self.other(part), shift)
            elif kind in ("comments", "threadedComment"):
                moving.shift_comments(self.other(part), shift)
            elif kind == "vmlDrawing":
                moving.shift_comment_boxes(self.other(part), shift)
        for part in sorted(self.pkg.names):
            chart = re.search(r"/charts/chart[^/]*\.xml$", part)
            pivot = re.search(r"/pivotCache/pivotCacheDefinition[^/]*\.xml$", part)
            if chart and moving.shift_chart(self.other(part), shift):
                self.notes.append("a chart showed the deleted cells, and has lost that part")
            if pivot and moving.shift_pivot_source(self.other(part), shift):
                self.notes.append("a pivot table has lost its source")
        self._shift_names(shift)
        moved = {p: (p[0], *to) for p in self.touched | self.fresh if (to := _moved(shift, p))}
        self.touched = {moved[p] for p in self.touched if p in moved} | touched
        self.fresh = {moved[p] for p in self.fresh if p in moved}
        sheet.shift(shift, self.styles)
        sheet.new_headers |= headers
        for at, column in sheet.new_headers.items():
            if (cell := sheet.cell(*at)) is not None and not len(cell):
                self._text(cell, column.get("name"))

    def _lost_table_columns(self, sheet: _Sheet, shift: moving.Shift) -> list[str]:
        """Names of the table columns to be deleted, as formulas have them."""
        from openpyxl.utils.cell import range_boundaries

        out = []
        for t in sheet.tables if shift.columns and shift.count < 0 else []:
            first = range_boundaries(t.get("ref"))[0]
            for i, column in enumerate(_child(t, "tableColumns")):
                if shift.gone(first + i):
                    name = (column.get("name") or "").lower()
                    out += [f"[{name}]", f"@{name}]"]
        return out

    def _shift_names(self, shift: moving.Shift) -> None:
        names = _child(self.book, "definedNames")
        for n in list(names) if names is not None else []:
            if not n.text:
                continue
            new = shift.formula(n.text, None)
            if moving.GONE in new and moving.GONE not in n.text:
                if n.get("name").startswith("_xlnm."):  # what to print, or a filter
                    names.remove(n)
                    continue
                self.notes.append(f"the name {n.get('name')} stood for deleted cells")
            n.text = new
        if names is not None and not len(names):
            self.book.remove(names)

    def shown(self, sheet: _Sheet, r: int, c: int) -> str:
        """What a cell shows, for saying what was deleted."""
        cell = sheet.cells.get((r, c))
        if cell is None:
            return ""
        v = _child(cell, "v")
        kind, text = cell.get("t"), "" if v is None else v.text or ""
        if kind == "inlineStr":
            return "".join(t.text or "" for t in cell.iter("{*}t"))
        if kind == "s":
            if self.texts is None:
                part = next(p for k, p in self.pkg.rels(self.main).values() if k == "sharedStrings")
                self.texts = [
                    "".join(t.text or "" for t in si.iter("{*}t"))
                    for si in _parse(self.z.read(part)).iterfind("{*}si")
                ]
            return self.texts[int(text)]
        if not text or kind in ("str", "e"):
            f = _child(cell, "f")
            return text or (f"={f.text}" if f is not None and f.text else "")
        if kind == "b":
            return "TRUE" if text == "1" else "FALSE"
        code = self.styles.code(int(cell.get("s") or 0))
        return documents.show_result(float(text), code) or text

    def _text(self, cell: Any, text: str) -> None:
        cell.set("t", "inlineStr")
        box = _make(cell, "is")
        t = _make(box, "t")
        t.text = text
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        box.append(t)
        cell.append(box)

    def add(self, name: str) -> None:
        name = name.strip()
        if not 0 < len(name) <= 31 or BAD_TITLE.search(name) or "'" in (name[0], name[-1]):
            raise FileToolError(
                f"{name!r} can't be a sheet's name: at most 31 characters, without []:*?/\\."
            )
        if name.lower() in self.all_names:
            raise FileToolError(f"There is a sheet {name!r} already.")
        ns = self.book.tag.rpartition("}")[0][1:]
        folder = self.main.rpartition("/")[0]
        n = 1
        while f"{folder}/worksheets/sheet{n}.xml".lstrip("/") in (
            self.pkg.names | set(self.parts.values())
        ):
            n += 1
        part = f"{folder}/worksheets/sheet{n}.xml".lstrip("/")
        root = _parse(f'<worksheet xmlns="{ns}"><sheetData/></worksheet>'.encode())
        self.parts[name] = part
        self.names[name.lower()] = name
        self.all_names.add(name.lower())
        self.open[name] = _Sheet(name, part, root, [])
        self.added.append(name)

    def set(self, sheet: _Sheet, r: int, c: int, value: Any, code: str | None) -> Any:
        """Change one cell; gives back its value as formulas see it."""
        from openpyxl.styles.numbers import is_date_format

        sheet.check(r, c)
        value, own = (
            (None, None)
            if value is None
            else cell_value(value, self.all_names, _where(sheet.name, r, c))
        )
        if (r, c) in sheet.new_headers:
            _name_column(sheet, r, c, value)
        new = (r, c) not in sheet.cells
        if value is None and new:
            return None
        cell = sheet.cell(r, c)
        sheet.unshare(cell)
        look = int(cell.get("s") or 0)
        if new and r > 2 and (above := sheet.cells.get((r - 1, c))) is not None:
            text = above.get("t") in ("s", "str", "inlineStr")
            if text == (_kind(value) == "text"):
                look = int(above.get("s") or 0)
        for part in list(cell):
            cell.remove(part)
        cell.attrib.pop("t", None)
        if value is None:
            return None
        formula = isinstance(value, str) and value.startswith("=") and len(value) > 1
        now = self.styles.code(look)
        if code is None and not formula and not isinstance(value, str):
            is_date = isinstance(value, dt.date)
            if is_date != is_date_format(now):
                code = own or ("General" if is_date_format(now) else None)
            elif own and own.endswith("%") and "%" not in now:
                code = own
        look = self.styles.like(look, code)
        if look:
            cell.set("s", str(look))
        if formula:
            f = _make(cell, "f")
            f.text = value[1:]
            cell.append(f)
            return calc.Formula(value)
        if isinstance(value, bool):
            cell.set("t", "b")
        if isinstance(value, str):
            self._text(cell, value)
            return value
        v = _make(cell, "v")
        if isinstance(value, dt.date):
            try:
                number = float(calc.serial(value))
            except calc.Unknown:
                raise FileToolError(f"{value} is too early for an Excel date.") from None
            v.text = repr(number).removesuffix(".0")
        else:
            v.text = str(int(value)) if isinstance(value, bool) else repr(value)
        cell.append(v)
        return value

    def save(self) -> bytes:
        """The workbook with its changes. Parts nothing changed are copied as they are.
        Can be called again after more changes."""
        book = copy.deepcopy(self.book)
        parts = {**self.others, **{s.part: s.root for s in self.open.values()}}
        for sheet in self.open.values():
            size = _child(sheet.root, "dimension")
            if size is not None:
                sheet.root.remove(size)
            if sheet.name in self.added and sheet.cells and _child(sheet.root, "cols") is None:
                widths: dict[int, int] = {}
                for (_, c), cell in sheet.cells.items():
                    text = "" if _child(cell, "f") is not None else "".join(cell.itertext())
                    widths[c] = max(widths.get(c, 8), min(len(text), MAX_WIDTH - 2))
                cols = _make(sheet.root, "cols")
                for c in sorted(widths):
                    n = str(c)
                    width = str(widths[c] + 2)
                    cols.append(_make(cols, "col", min=n, max=n, width=width, customWidth="1"))
                sheet.data.addprevious(cols)
        if self.styles.changed:
            parts[self.style_part] = self.styles.root
        folder, _, file = self.main.rpartition("/")
        rels_part = f"{folder}/_rels/{file}.rels".lstrip("/")
        rels = _parse(self.z.read(rels_part))
        types = _parse(self.z.read("[Content_Types].xml"))
        # Which formulas to calculate in what order: Excel makes it again, and an entry for a
        # cell without a formula would be an error.
        dropped = set(self.gone)
        for rel in list(rels):
            if (rel.get("Type") or "").endswith("/calcChain"):
                dropped.add(self.pkg.rels(self.main)[rel.get("Id")][1])
                rels.remove(rel)
        for t in list(types):
            if (t.get("PartName") or "").lstrip("/") in dropped:
                types.remove(t)
        for part, kind in self.new_types.items():
            types.append(_make(types, "Override", PartName=f"/{part}", ContentType=kind))
        sheets = _child(book, "sheets")
        for name in self.added:
            ids = {r.get("Id") for r in rels}
            n = next(i for i in range(1, len(ids) + 2) if f"rId{i}" not in ids)
            kind = next(
                (r.get("Type") for r in rels if (r.get("Type") or "").endswith("/worksheet")),
                f"{_REL}/worksheet",
            )
            part = self.parts[name]
            rels.append(_make(rels, "Relationship", Id=f"rId{n}", Type=kind, Target=f"/{part}"))
            types.append(
                _make(
                    types,
                    "Override",
                    PartName=f"/{part}",
                    ContentType="application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.worksheet+xml",
                )
            )
            number = max(int(s.get("sheetId")) for s in sheets) + 1
            sheet = _make(sheets, "sheet", name=name, sheetId=str(number))
            sheet.set(f"{{{_REL}}}id", f"rId{n}")
            sheets.append(sheet)
        how = _child(book, "calcPr")
        if how is None:
            how = _make(book, "calcPr")
            after = next(
                (
                    e
                    for tag in ("definedNames", "externalReferences", "functionGroups", "sheets")
                    if (e := _child(book, tag)) is not None
                ),
                sheets,
            )
            after.addnext(how)
        how.set("fullCalcOnLoad", "1")
        parts |= {self.main: book, rels_part: rels, "[Content_Types].xml": types}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
            for item in self.z.infolist():
                if item.filename in dropped:
                    continue
                root = parts.pop(item.filename, None)
                data = self.z.read(item) if root is None else _xml(root)
                new.writestr(copy.copy(item), data)  # writing changes the entry it is given
            for part, root in parts.items():
                new.writestr(part, _xml(root))
        return out.getvalue()


def _changes(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or any(not isinstance(c, dict) for c in raw):
        raise FileToolError(
            'changes must be a list like [{"sheet": "Q1", "cell": "B5", "value": 3}].'
        )
    if len(raw) > MAX_CHANGES:
        raise FileToolError(f"At most {MAX_CHANGES} changes at once. Put cells together in rows.")
    return raw


def _lines(text: str, i: int) -> list[tuple[bool, int, int]]:
    """What to delete, like "7", "7:9", "D" or "3, 7:9": (columns?, first, last), last first."""
    from openpyxl.utils import column_index_from_string

    found: dict[bool, set[int]] = {False: set(), True: set()}
    for one in re.split(r"[,;]", text.replace("$", "")):
        m = _LINES.fullmatch(one.strip().removesuffix(".0"))
        a, b = (m[1], m[2] or m[1]) if m else ("", "")
        if not m or a.isdigit() != b.isdigit():
            raise FileToolError(
                f'Change {i}: delete takes row numbers or column letters, like "7", "7:9" or "D".'
            )
        ends = sorted(
            int(x) if x.isdigit() else column_index_from_string(x.upper()) for x in (a, b)
        )
        if ends[1] - ends[0] >= 100_000:
            raise FileToolError(f"Change {i}: that is too much to delete at once.")
        found[not a.isdigit()] |= set(range(ends[0], ends[1] + 1))
    out = []
    for columns, lines in found.items():
        for n in sorted(lines, reverse=True):
            if out and out[-1][0] == columns and out[-1][1] == n + 1:
                out[-1] = (columns, n, out[-1][2])
            else:
                out.append((columns, n, n))
    return out


def _delete(book: _Book, sheet: _Sheet, text: str, i: int) -> list[moving.Shift]:
    from openpyxl.utils import get_column_letter

    shifts, said = [], []
    for columns, a, b in _lines(text, i):
        k = 1 if columns else 0
        if a > max((at[k] for at in sheet.cells), default=0):
            raise FileToolError(f"Change {i}: there is nothing in {text} of {sheet.name}.")
        what = []
        for n in range(a, min(b, a + 3) + 1):
            line = sorted(at for at in sheet.cells if at[k] == n)
            texts = [t for at in line[:20] if (t := book.shown(sheet, *at))]
            what.append(" | ".join(texts[: 4 if columns else 20])[:160] or "empty")
        more = f"; and {b - a - 3} more" if b - a > 3 else ""
        name = [get_column_letter(n) if columns else str(n) for n in (a, b)]
        kind = ("column" if columns else "row") + "s" * (a != b)
        said.append(
            f"{sheet.name}: deleted {kind} {name[0] if a == b else ':'.join(name)} "
            f"({'; '.join(what)}{more})."
        )
        shift = moving.Shift(sheet.name, a, a - b - 1, columns)
        book.shift(sheet, shift)
        shifts.append(shift)
    book.did += said[::-1]
    return shifts


def _apply(book: _Book, changes: list[dict[str, Any]]) -> dict[Place, Any]:
    """Make the changes; gives back every changed cell with its new value."""
    from openpyxl.utils import column_index_from_string, get_column_letter

    done: dict[Place, Any] = {}
    cut_from: set[str] = set()
    for i, change in enumerate(changes, 1):
        wanted = str(change.get("sheet") or "").strip()
        if wanted:
            name = book.names.get(wanted.lower())
        elif len(book.parts) == 1:
            name = next(iter(book.parts))
        else:
            raise FileToolError(f"Change {i}: name the sheet. There are {', '.join(book.parts)}.")
        if name is None:
            raise FileToolError(
                f"Change {i}: there's no sheet {wanted!r}, only {', '.join(book.parts)}. To make "
                "a sheet, name it in new_sheets too."
            )
        sheet = book.sheet(name)
        if name in cut_from:
            raise FileToolError(
                f"Change {i}: nothing in {name} can be changed after a delete in the same call, as "
                'its rows or columns have moved. Put the delete last, all in one, like "3, 7:9".'
            )
        rows = change.get("rows")
        if change.get("delete") not in (None, ""):
            if any(change.get(k) is not None for k in ("value", "rows", "insert_before", "cell")):
                raise FileToolError(f"Change {i}: delete goes in a change of its own.")
            for shift in _delete(book, sheet, str(change["delete"]), i):
                done = {(p[0], *to): v for p, v in done.items() if (to := _moved(shift, p))}
            cut_from.add(name)
            continue
        before = change.get("insert_before")
        into = re.fullmatch(
            r"\s*(?:([A-Z]{1,3})|[A-Z]{0,3}([1-9]\d{0,6})(?:\.0)?)\s*", str(before), re.I
        )
        columns = before is not None and into is not None and into[1] is not None
        if isinstance(rows, list) and rows and not any(isinstance(r, list) for r in rows):
            rows = [[v] for v in rows] if columns else [rows]
        if ("value" in change) == (rows is not None):
            raise FileToolError(f"Change {i}: give either value (one cell) or rows.")
        if rows is not None and (
            not isinstance(rows, list) or any(not isinstance(r, list) for r in rows)
        ):
            raise FileToolError(f"Change {i}: rows must be a list of rows, each a list of cells.")
        at = str(change.get("cell") or "").strip().split(":")[0]
        if at:
            m = _CELL.fullmatch(at)
            if not m:
                raise FileToolError(f"Change {i}: {at!r} isn't a cell, like B5.")
            r0, c0 = int(m[2]), column_index_from_string(m[1].upper())
        elif rows is not None:
            r0, c0 = sheet.last_used() + 1, 1
            if before is not None:
                r0 = 0  # said by insert_before
        else:
            raise FileToolError(f"Change {i}: say which cell, like B5.")
        code = change.get("format")
        if code is not None and not isinstance(code, str):
            raise FileToolError(f'Change {i}: format must be a number format, like "0.0%".')
        block = [[change["value"]]] if rows is None else rows
        if before is not None:
            if not into or not rows or not any(rows):
                raise FileToolError(
                    f"Change {i}: insert_before is a row's number or a column's letter, with the "
                    "new cells in rows."
                )
            line = column_index_from_string(into[1].upper()) if columns else int(into[2])
            if r0 and (c0 if columns else r0) != line:
                raise FileToolError(
                    f"Change {i}: cell must be in {'column' if columns else 'row'} "
                    f"{into[1] or into[2]}, where the new cells go; or leave it out to start in "
                    f"{'row 1' if columns else 'column A'}."
                )
            count = max(map(len, rows)) if columns else len(rows)
            r0, c0 = (r0 or 1, line) if columns else (line, c0)
            used = max((at[1 if columns else 0] for at in sheet.cells), default=0)
            if max(used, line) + count > (16_384 if columns else 1_048_576):
                raise FileToolError(f"Change {i}: that is past the end of the sheet.")
            shift = moving.Shift(name, line, count, columns)
            book.shift(sheet, shift)
            done = {(p[0], *to): v for p, v in done.items() if (to := _moved(shift, p))}
            if columns:
                old, now = into[1].upper(), get_column_letter(line + count)
                what = f"{files._count(count, 'column')} inserted, old column"
            else:
                old, now = str(line), str(line + count)
                what = f"{files._count(count, 'row')} inserted, old row"
            book.did.append(f"{name}: {what} {old} is now {now}.")
        if r0 + len(block) > 1_048_576 or c0 + max(map(len, block), default=0) > 16_384:
            raise FileToolError(f"Change {i}: that is past the end of the sheet.")
        for r, row in enumerate(block, r0):
            for c, value in enumerate(row, c0):
                if rows is not None and value is None:
                    continue  # leave that cell
                old = sheet.cells.get((r, c))
                if (old is None or not len(old)) and before is None:
                    book.fresh.add((name, r, c))
                done[name, r, c] = book.set(sheet, r, c, None if value == "" else value, code)
        if len(done) > MAX_CELLS:
            raise FileToolError(f"That is over {MAX_CELLS:,} cells: too many. Use run_python.")
        first = block[0] if block else []
        if name in book.added and r0 == 1 and all(_kind(v) == "text" for v in first):
            for c in range(c0, c0 + len(first)):  # a header
                if (cell := sheet.cells.get((1, c))) is not None:
                    cell.set("s", str(book.styles.like(int(cell.get("s") or 0), bold=True)))
    return done


def _recalculate(book: _Book, done: dict[Place, Any]) -> tuple[list[str], list[str], list[str]]:
    """Bring the results of the formulas up to date. What changed, what has no result now, and
    totals that seem to miss a new number."""
    raw = book.save()
    cells, known = documents.workbook_cells(raw, SECONDS)
    affected = calc.depending(cells, set(done) | book.touched, SECONDS)
    if affected is None:  # it took too long to find out
        affected = {(n, r, c) for n, s in cells.items() for r, c in _formulas(s)}
    touched = set(affected)
    affected |= {(n, r, c) for n, s in cells.items() for r, c in _formulas(s)} - set(known)
    kept = {k: v for k, v in known.items() if k not in affected}
    results = calc.calculate(cells, SECONDS, kept) if affected else {}
    said, lost = [], []
    for at in sorted(affected, key=lambda p: (list(book.parts).index(p[0]), *p[1:])):
        name, r, c = at
        sheet = book.sheet(name)
        cell = sheet.cells.get((r, c))
        if cell is None or _child(cell, "f") is None:
            continue
        look = int(cell.get("s") or 0)
        before = (
            documents.show_result(calc.as_result(known[at]), book.styles.code(look))
            if (at in known)
            else None
        )
        if at not in results:
            if (v := _child(cell, "v")) is not None:
                cell.remove(v)
            cell.attrib.pop("t", None)
            if before is not None or at in done:
                lost.append(_where(*at))
            continue
        result = results[at]
        if isinstance(result, calc.Day) and book.styles.code(look) == "General" and at in done:
            look = book.styles.like(look, "yyyy-mm-dd")
            cell.set("s", str(look))
        put_result(cell, result)
        shown = documents.show_result(result, book.styles.code(look))
        if at in touched and shown is not None and shown != before:
            was = f" (was {before[:60]})" if before is not None else ""
            said.append(f"{_where(*at)} = {shown[:80]}{was}")
    return said, lost, _left_out(book, cells)


def _left_out(book: _Book, cells: dict[str, dict[calc.Cell, Any]]) -> list[str]:
    """Formulas with a range that ends right above a number that is new: a total that misses it."""
    from openpyxl.utils import get_column_letter

    numbers = {
        (n, r, c)
        for n, r, c in book.fresh
        if (v := cells.get(n, {}).get((r, c))) is not None and _kind(v) == "number"
    }
    if not numbers:
        return []
    out = []
    for name, sheet in cells.items():
        for r, c in _formulas(sheet):
            for ref in calc.references(sheet[r, c]):
                on = book.names.get(ref.sheet or name.lower(), "")
                new = (on, ref.r2 + 1, ref.c1)
                running = on == name and ref.r1 <= r <= ref.r2
                column = ref.c1 == ref.c2 and ref.r2 > ref.r1
                if column and new in numbers and not running and (name, r, c) != new:
                    letter = get_column_letter(ref.c1)
                    out.append(
                        f"{_where(name, r, c)} stops at {letter}{ref.r2}, without the new "
                        f"{letter}{ref.r2 + 1}"
                    )
    return out


def _formulas(cells: dict[calc.Cell, Any]) -> list[calc.Cell]:
    return [at for at, v in cells.items() if isinstance(v, calc.Formula)]


def edit(raw: bytes, changes: list[dict[str, Any]], new_sheets: list[str]) -> tuple[bytes, str]:
    """The changed workbook, and what to say about it."""
    book = _Book(raw)
    for name in new_sheets:
        book.add(name)
    done = _apply(book, changes)
    if not done and not new_sheets and not book.did:
        raise FileToolError("Nothing to change: give changes.")
    said, lost, missed = _recalculate(book, done)
    places = [_where(*at) for at in done]
    text = f"{files._count(len(places), 'cell')}: {few(places)}." if places else ""
    if new_sheets:
        text = f"new sheet{'s' * (len(new_sheets) > 1)} {', '.join(new_sheets)}; " + text
    text = " ".join([text, *book.did]).strip()
    if book.notes:
        text += f"\nTell the user: {'; '.join(dict.fromkeys(book.notes))}."
    if said:
        text += f"\nFormula results now: {'; '.join(said[:MAX_RESULTS])}"
        if len(said) > MAX_RESULTS:
            text += f"; and {len(said) - MAX_RESULTS} more, which read_file shows"
        text += "."
    if lost:
        text += (
            f"\nThese can't be calculated here, only when the file is opened in Excel: {few(lost)}."
            " Don't tell the user what they give."
        )
    if missed:
        text += f"\nCheck: {few(missed)}."
    return book.save(), text


def plan(folder: Folder, path: Path, changes: list[dict[str, Any]], new: list[str]) -> Planned:
    files._check_writable(folder, path)
    rel = folder.rel(path)
    if not path.is_file():
        raise FileToolError(f"{rel} isn't there. To make a workbook, use write_workbook.")
    if path.stat().st_size > documents.MAX_DOCUMENT_BYTES:
        raise FileToolError(f"{rel} is too big to change with this tool.")
    raw = path.read_bytes()
    try:
        documents.check(path.name, raw)
        data, said = edit(raw, changes, new)
        before, after = text_of(path), documents.extract(path.name, data)
    except documents.DocumentError as exc:
        raise FileToolError(f"{exc}.") from None
    except (
        LookupError,
        TypeError,
        ValueError,
        SyntaxError,
        StopIteration,
        zipfile.BadZipFile,
    ) as exc:
        if isinstance(exc, FileToolError):
            raise
        raise FileToolError(f"{rel} is built in a way this tool can't change.") from exc
    meta: dict[str, Any] = {"path": rel, "created": False, "bytes": len(data)}
    meta.update(files.file_diff(before, after))
    return Planned(path, data, f"Changed {rel}, {said}", meta)


def _args(
    args: dict[str, Any], ctx: ToolContext
) -> tuple[Folder, Path, list[dict[str, Any]], list[str]]:
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"))
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        raise FileToolError("The path must be an Excel file (.xlsx or .xlsm).")
    files._check_whole(json.dumps(args.get("changes"), ensure_ascii=False))
    new = args.get("new_sheets") or []
    if isinstance(new, str):
        new = [new]
    if not isinstance(new, list) or any(not isinstance(n, str) for n in new):
        raise FileToolError("new_sheets must be a list of names.")
    return folder, path, _changes(args.get("changes") or []), new


async def edit_workbook(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, path, changes, new = _args(args, ctx)
    async with files.lock(path):
        planned = await asyncio.to_thread(plan, folder, path, changes, new)
        await asyncio.to_thread(files.store, planned, ctx.checkpoint, folder)
    return ToolResult(planned.text, summary="Changed", meta=planned.meta)


async def preview_edit(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return (await asyncio.to_thread(plan, *_args(args, ctx))).meta


TOOL = Tool(
    name="edit_workbook",
    title="Edit Excel file",
    group=files.GROUP,
    needs_folder=True,
    cache=False,
    own_limits=True,
    description=(
        "Change cells of an Excel file in the chat's folder, add, insert or delete rows and "
        "columns, or add sheets. Everything else stays as it is: formatting, charts, other sheets, "
        "macros. Read the file first to see which cells to change. Values are given as for "
        "write_workbook (numbers, text, dates as 2026-06-30, 12.5%, formulas starting with =). "
        "The answer gives the new results of the formulas that depend on the changes. To add a "
        "line above a total, use insert_before: formulas, totals and charts in all sheets then "
        "take the new rows in by themselves, and they follow a delete too. For looks and "
        "charts, use format_workbook."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {**files._PATH, "description": "The .xlsx or .xlsm file"},
            "changes": {
                "type": "array",
                "description": 'E.g. [{"sheet": "Costs", "cell": "B5", "value": 1200}, '
                '{"sheet": "Costs", "rows": [["2026-07-01", "Desk", 310]]}]',
                "items": {
                    "type": "object",
                    "properties": {
                        # llama.cpp has the model write them in this order: where, then what.
                        "sheet": {"type": "string", "description": "The sheet's name"},
                        "cell": {
                            "type": "string",
                            "description": "The cell to change, or the top left one of rows. "
                            "Without it, rows are added below the last used row",
                        },
                        "insert_before": {
                            "type": "string",
                            "description": 'With rows: a row number ("7") or column letter ("D"). '
                            "The new cells are inserted there, and what was there moves down or "
                            "right. Later changes count rows and columns as they are then. A new "
                            'column D in a sheet with 2 rows of data: {"insert_before": "D", '
                            '"rows": [["VAT"], ["=C2*0.2"], ["=C3*0.2"]]}',
                        },
                        "delete": {
                            "type": "string",
                            "description": "Instead of the others: whole rows or columns to "
                            'delete, like "7", "7:9", "D" or "3, 7:9". Must be the last change '
                            "to its sheet in a call. To only empty cells, use value",
                        },
                        "value": {"description": "The new value; null empties the cell"},
                        "rows": {
                            "type": "array",
                            "description": "Instead of value: rows of cells. null leaves a cell "
                            'as it is, "" empties it',
                            "items": {"type": "array", "items": {}},
                        },
                        "format": {
                            "type": "string",
                            "description": 'Excel number format, like "0.0%". Leave out to keep '
                            "the cell's own",
                        },
                    },
                },
            },
            "new_sheets": {
                "type": "array",
                "description": "Names of sheets to add at the end, which changes then fill",
                "items": {"type": "string"},
            },
        },
        "required": ["path", "changes"],
    },
    run=edit_workbook,
    preview=preview_edit,
    aliases={**files._PATH_ALIASES, "edits": "changes", "cells": "changes", "updates": "changes"},
    needs_approval=True,
    always_ask=files.is_private_change,
)
