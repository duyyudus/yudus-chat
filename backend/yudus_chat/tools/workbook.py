"""`write_workbook`: an Excel file from rows of values and formulas.

The model gives plain rows, as it would for a CSV file. Dates and percentages become real ones,
the first row is a header, and columns get a fitting width. Formulas are checked before
anything is written: Excel calls a file with a broken formula damaged, and the model wouldn't
hear of it. calc.py works out their results, which go in the file and in the tool's answer: the
model would otherwise guess them. Excel calculates them again when it opens the file.

It writes whole files. A change is shown, asked about and undone like `write_file`'s.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import calc, documents
from . import files
from .files import FileToolError, Folder, Planned
from .registry import Tool, ToolContext, ToolResult

MAX_SHEETS = 50
MAX_CELLS = 200_000
MAX_CELL_CHARS = 32_767  # Excel's limit
MAX_WIDTH = 60
MAX_RESULTS = 60  # said in the tool's answer

_DATE = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?)?")
_PERCENT = re.compile(r"-?\d{1,15}(?:\.(\d{1,10}))?%")
BAD_TITLE = re.compile(r"[\[\]:*?/\\]")
# Where a number format goes: B, B:D, 7, B7 or B7:N7.
_PLACE = re.compile(r"([A-Z]{0,3})(\d{0,7})(?::([A-Z]{0,3})(\d{0,7}))?")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

# Newer than the file format: without the prefix Excel shows #NAME?.
_NEW = (
    "CONCAT IFNA IFS MAXIFS MINIFS SWITCH TEXTJOIN XLOOKUP XMATCH DAYS ISOWEEKNUM NUMBERVALUE "
    "XOR FORMULATEXT ISFORMULA SHEET SHEETS PDURATION RRI STDEV.S STDEV.P VAR.S VAR.P MODE.SNGL "
    "PERCENTILE.INC PERCENTILE.EXC QUARTILE.INC QUARTILE.EXC PERCENTRANK.INC PERCENTRANK.EXC "
    "RANK.EQ RANK.AVG NORM.DIST NORM.INV NORM.S.DIST NORM.S.INV T.TEST COVARIANCE.P "
    "COVARIANCE.S CONFIDENCE.NORM FORECAST.LINEAR CEILING.MATH FLOOR.MATH"
)
# These work without it, whether openpyxl knows them or not.
_OLD = "IFERROR SUMIFS COUNTIFS AVERAGEIF AVERAGEIFS NETWORKDAYS.INTL"
# Their results fill several cells, which takes more than a formula in one cell.
_SPILL = "FILTER SORT SORTBY UNIQUE SEQUENCE RANDARRAY TEXTSPLIT VSTACK HSTACK LET"
# These reach outside the workbook: a page or file the model read could have asked for it.
_REACH = "WEBSERVICE RTD IMAGE CALL REGISTER REGISTER.ID EXEC SQL.REQUEST STOCKHISTORY"
_NEW_FUNCTIONS, _OLD_FUNCTIONS = set(_NEW.split()), set(_OLD.split())
_SPILLING, _OUTSIDE = set(_SPILL.split()), set(_REACH.split())


def check_formula(text: str, sheets: set[str] | None, where: str) -> str:
    """The formula as it goes in the file, or FileToolError saying what is wrong with it. `sheets`
    has the names it may use, in lower case; None doesn't check them."""
    from openpyxl.formula import Tokenizer
    from openpyxl.utils import FORMULAE

    def bad(why: str) -> FileToolError:
        return FileToolError(f"{where}: {text} {why}")

    try:
        tokens = Tokenizer(text).items
    except Exception:
        raise bad("isn't a valid formula: check its brackets and quotes.") from None
    waits = False  # an operator needs something after it: not 2**3, or "5+"
    for t in tokens:
        if t.type == "WHITE-SPACE":
            continue
        ends = t.type in ("OPERATOR-INFIX", "OPERATOR-POSTFIX", "SEP") or t.subtype == "CLOSE"
        if waits and ends:
            raise bad(f"isn't a valid formula: something is missing before {t.value}")
        waits = t.type in ("OPERATOR-INFIX", "OPERATOR-PREFIX")
    if waits:
        raise bad("isn't a valid formula: it ends with an operator.")
    out = ["="]
    depth = arrays = 0
    for t in tokens:
        value = t.value
        if t.subtype == "OPEN":
            depth += 1
            arrays += t.type == "ARRAY"
        elif t.subtype == "CLOSE":
            depth -= 1
            arrays -= t.type == "ARRAY"
        if t.type == "FUNC" and t.subtype == "OPEN":
            name = value[:-1].upper().removeprefix("_XLFN.").removeprefix("_XLWS.")
            if name in _OUTSIDE:
                raise bad(f"uses {name}, which reaches outside the workbook; that isn't allowed.")
            if name in _SPILLING:
                raise bad(f"uses {name}, which this tool can't write. Work out the rows yourself.")
            if name in _NEW_FUNCTIONS:
                value = f"_xlfn.{name}("
            elif name in FORMULAE or name in _OLD_FUNCTIONS:
                value = f"{name}("
            else:
                raise bad(f"uses {name}, which isn't an Excel function (in English).")
        elif t.type == "OPERAND" and t.subtype == "RANGE":
            sheet, bang, _ = value.rpartition("!")
            if "|" in value or (bang and "[" in sheet) or "\\" in value:
                raise bad("refers to something outside the workbook; that isn't allowed.")
            name = sheet.strip("'").replace("''", "'").lower()
            if bang and sheets is not None and name not in sheets:
                raise bad(f"refers to a sheet {sheet} that isn't in this workbook.")
            if ";" in value:
                raise bad("must have commas between arguments, not semicolons.")
        elif value == ";" and t.type == "SEP" and not arrays:
            raise bad("must have commas between arguments, not semicolons.")
        out.append(value)
    if depth or len(out) == 1:
        raise bad("isn't a valid formula: check its brackets.")
    return "".join(out)


_FORMATS_LIKE = '{"B": "#,##0.00", "B7:N7": "0.0%"}'


def _format(place: str, number_format: Any, where: str) -> tuple[int, int, int, int, str]:
    """First and last column, first and last row, and the format they get."""
    from openpyxl.utils import column_index_from_string

    m = _PLACE.fullmatch(str(place).upper().replace("$", ""))
    if not m or not (m[1] or m[2]) or not isinstance(number_format, str):
        raise FileToolError(
            f"{where}: formats must be number formats by column, row or range, like "
            f"{_FORMATS_LIKE}."
        )
    col, row, last_col, last_row = m.groups()
    c1 = column_index_from_string(col) if col else 1
    r1 = int(row) if row else 1
    c2 = column_index_from_string(last_col) if last_col else c1 if col else 16_384
    r2 = int(last_row) if last_row else r1 if row else 1_048_576
    return c1, c2, r1, r2, number_format


def _rows(raw: Any, where: str) -> list[list[Any]]:
    if not isinstance(raw, list):
        raise FileToolError(f"{where}: give rows as a list of rows, each a list of cells.")
    if raw and all(isinstance(r, dict) for r in raw):  # records: their keys are the header
        keys = list(dict.fromkeys(k for r in raw for k in r))
        return [keys, *([r.get(k) for k in keys] for r in raw)]
    if any(not isinstance(r, list) for r in raw):
        raise FileToolError(f"{where}: every row must be a list of cells.")
    return raw


def _sheets(raw: Any) -> list[dict[str, Any]]:
    """The `sheets` argument in the shapes models give it."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise FileToolError("sheets must be a list of {name, rows}.") from None
    if isinstance(raw, dict):
        raw = [raw] if "rows" in raw else [{"name": k, "rows": v} for k, v in raw.items()]
    if not isinstance(raw, list) or not raw or any(not isinstance(s, dict) for s in raw):
        raise FileToolError("sheets must be a list of {name, rows}, with at least one sheet.")
    if len(raw) > MAX_SHEETS:
        raise FileToolError(f"A workbook can have at most {MAX_SHEETS} sheets here.")
    out = []
    names: set[str] = set()
    for i, s in enumerate(raw, 1):
        name = str(s.get("name") or f"Sheet{i}").strip()
        if len(name) > 31 or BAD_TITLE.search(name) or name[0] == "'" or name[-1] == "'":
            raise FileToolError(
                f"{name!r} can't be a sheet's name: at most 31 characters, without []:*?/\\ and "
                "without ' at either end."
            )
        if name.lower() in names:
            raise FileToolError(f"Two sheets are named {name!r}.")
        names.add(name.lower())
        formats = s.get("formats") or {}
        if not isinstance(formats, dict):
            raise FileToolError(f"{name}: formats must be an object, like {_FORMATS_LIKE}.")
        out.append(
            {
                "name": name,
                "rows": _rows(s.get("rows"), name),
                "formats": [_format(k, v, name) for k, v in formats.items()],
                "header": s.get("header") is not False,
            }
        )
    return out


def cell_value(v: Any, sheets: set[str], where: str) -> tuple[Any, str | None]:
    """A cell's value and number format."""
    if v is None or isinstance(v, bool | int | float):
        if (isinstance(v, float) and v != v) or v in (float("inf"), float("-inf")):
            raise FileToolError(f"{where}: {v} isn't a number Excel can hold.")
        return v, None
    if isinstance(v, dict) and isinstance(v.get("formula"), str):
        v = "=" + v["formula"].lstrip("=")
    if not isinstance(v, str):
        v = json.dumps(v, ensure_ascii=False)
    v = _CONTROL.sub("", v)
    if len(v) > MAX_CELL_CHARS:
        raise FileToolError(f"{where}: a cell can hold at most {MAX_CELL_CHARS:,} characters.")
    if v.startswith("=") and len(v) > 1:
        return check_formula(v, sheets, where), None
    if _DATE.fullmatch(v):
        try:
            if len(v) == 10:
                return dt.date.fromisoformat(v), "yyyy-mm-dd"
            return dt.datetime.fromisoformat(v), "yyyy-mm-dd hh:mm"
        except ValueError:
            return v, None
    if m := _PERCENT.fullmatch(v):
        return round(float(v[:-1]) / 100, 14), "0" + ("." + "0" * len(m[1]) if m[1] else "") + "%"
    return v, None


Place = tuple[str, int, int]  # sheet, row, column


@dataclass(slots=True)
class Built:
    data: bytes
    rows: int
    formulas: list[Place]
    results: dict[Place, Any]  # of the formulas that could be calculated
    formats: dict[Place, str]


def build(sheets: list[dict[str, Any]]) -> Built:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    names = {s["name"].lower() for s in sheets}
    rows = cells = 0
    formulas: list[Place] = []
    values: dict[str, dict[calc.Cell, Any]] = {}
    for s in sheets:
        ws = wb.create_sheet(s["name"])
        widths: dict[int, int] = {}
        kept = values[s["name"]] = {}
        for r, row in enumerate(s["rows"], 1):
            rows += 1
            cells += len(row)
            if cells > MAX_CELLS:
                raise FileToolError(
                    f"That is over {MAX_CELLS:,} cells: too many for this tool. Use run_python."
                )
            for c, raw in enumerate(row, 1):
                if raw is None or raw == "":
                    continue
                letter = get_column_letter(c)
                value, number_format = cell_value(raw, names, f"{s['name']}!{letter}{r}")
                cell = ws.cell(r, c)
                formula = isinstance(value, str) and value.startswith("=") and len(value) > 1
                cell.value = value
                kept[r, c] = calc.Formula(value) if formula else value
                if formula:
                    formulas.append((s["name"], r, c))
                if isinstance(value, str) and not formula:
                    cell.data_type = "s"  # not "#N/A" or "=" as something else
                    if "\n" in value:
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
                header = r == 1 and s["header"]
                if not header and (number_format or not isinstance(value, str) or formula):
                    for c1, c2, r1, r2, wanted in s["formats"]:  # a later one wins
                        if c1 <= c <= c2 and r1 <= r <= r2:
                            number_format = wanted
                    cell.number_format = number_format or "General"
                if header:
                    cell.font = Font(name="Calibri", size=11, bold=True)
                if not formula:
                    longest = max((len(x) for x in str(value).split("\n")), default=0)
                    widths[c] = max(widths.get(c, 0), longest)
        for c in range(1, max((len(r) for r in s["rows"]), default=0) + 1):
            width = min(max(widths.get(c, 0) + 2, 10), MAX_WIDTH)
            ws.column_dimensions[get_column_letter(c)].width = width
        if s["header"] and len(s["rows"]) > 1:
            ws.freeze_panes = "A2"
    results = calc.calculate(values) if formulas else {}
    formats = {}
    for name, r, c in formulas:
        cell, result = wb[name].cell(r, c), results.get((name, r, c))
        if isinstance(result, calc.Day) and cell.number_format == "General":
            cell.number_format = "yyyy-mm-dd" + (" hh:mm" if result % 1 else "")
        formats[name, r, c] = cell.number_format
    out = io.BytesIO()
    wb.save(out)
    data = out.getvalue()
    if results:
        data = _with_results(data, [s["name"] for s in sheets], results)
    return Built(data, rows, formulas, results, formats)


def _with_results(data: bytes, names: list[str], results: dict[Place, Any]) -> bytes:
    """The workbook with the formulas' results in it, which openpyxl can't write. Programs that
    don't calculate read them."""
    from lxml import etree
    from openpyxl.utils.cell import coordinate_to_tuple

    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as old,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new,
    ):
        parts = {f"xl/worksheets/sheet{i}.xml": n for i, n in enumerate(names, 1)}
        for item in old.infolist():
            raw = old.read(item)
            if item.filename in parts:
                root = etree.fromstring(raw)
                for f in root.iter("{*}f"):
                    cell = f.getparent()
                    at = (parts[item.filename], *coordinate_to_tuple(cell.get("r")))
                    if at in results:
                        put_result(cell, results[at])
                raw = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
            new.writestr(item, raw)
    return out.getvalue()


def put_result(cell: Any, result: Any) -> None:
    from lxml import etree

    kind, value = None, ""
    if isinstance(result, bool):
        kind, value = "b", str(int(result))
    elif isinstance(result, int | float):
        value = repr(float(result)).removesuffix(".0")
    elif isinstance(result, calc.ExcelError):
        kind, value = "e", result.code
    else:
        kind, value = "str", result
    cell.attrib.pop("t", None)
    if kind:
        cell.set("t", kind)
    v = cell.find("{*}v")
    if v is None:
        v = etree.SubElement(cell, cell.tag.rpartition("}")[0] + "}v")
    v.text = value


def _said(built: Built, sheets: int) -> str:
    """What the formulas give, for the model."""
    if not built.formulas:
        return ""
    from openpyxl.utils import get_column_letter

    done, open_, errors = [], [], []
    for at in built.formulas:
        name, r, c = at
        where = f"{name}!{get_column_letter(c)}{r}" if sheets > 1 else f"{get_column_letter(c)}{r}"
        shown = None
        if at in built.results:
            shown = documents.show_result(built.results[at], built.formats[at])
        if shown is None:
            open_.append(where)
            continue
        done.append(f"{where} = {shown[:80]}")
        if isinstance(built.results[at], calc.ExcelError):
            errors.append(f"{where} gives {shown}")
    out = ""
    if done:
        out += f"\nResults of the formulas: {'; '.join(done[:MAX_RESULTS])}"
        if len(done) > MAX_RESULTS:
            out += f"; and {len(done) - MAX_RESULTS} more, which read_file shows"
        out += "."
    if errors:
        out += f"\nCheck: {few(errors)}."
    if open_:
        out += (
            f"\nNot calculated here, only when the file is opened in Excel: {few(open_)}. Don't "
            "tell the user what they give unless you work it out with a tool."
        )
    return out


def few(items: list[str]) -> str:
    return ", ".join(items[:10]) + (f" and {len(items) - 10} more" if len(items) > 10 else "")


def _too_long(sheets: list[dict[str, Any]]) -> str:
    """A hint for rows with more cells than the header: a value too many shifts a total."""
    for s in sheets:
        rows = [len(r) for r in s["rows"]]
        if s["header"] and rows and rows[0] > 1:
            longer = [str(i) for i, n in enumerate(rows, 1) if n > rows[0]]
            if longer:
                more = " and more" if len(longer) > 5 else ""
                return (
                    f"\nCheck {s['name']}: the header has {rows[0]} cells, but row "
                    f"{', '.join(longer[:5])}{more} has more."
                )
    return ""


def text_of(path: Path) -> str | None:
    """What a workbook says now, for the diff; None if it can't be read."""
    try:
        return documents.extract_file(path)
    except (documents.DocumentError, OSError):
        return None


def plan(folder: Folder, path: Path, sheets: list[dict[str, Any]]) -> Planned:
    files._check_writable(folder, path)
    rel = folder.rel(path)
    built = build(sheets)
    data, rows = built.data, built.rows
    created = not path.exists()
    meta: dict[str, Any] = {
        "path": rel,
        "created": created,
        "bytes": len(data),
        "sheets": len(sheets),
        "rows": rows,
    }
    if not created:
        meta["replaces_workbook"] = True
    after = documents.extract(path.name, data)
    meta.update(files.file_diff(None if created else text_of(path), after))
    what = f"{files._count(len(sheets), 'sheet')}, {files._count(rows, 'row')}"
    text = f"{'Created' if created else 'Replaced'} {rel} ({what})."
    text += _said(built, len(sheets))
    return Planned(path, data, text + _too_long(sheets), meta)


def _args(args: dict[str, Any], ctx: ToolContext) -> tuple[Folder, Path, list[dict[str, Any]]]:
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"))
    if path.suffix.lower() != ".xlsx":
        raise FileToolError("The path must end in .xlsx. For a CSV file, use write_file.")
    files._check_whole(json.dumps(args.get("sheets"), ensure_ascii=False))
    return folder, path, _sheets(args.get("sheets"))


async def write_workbook(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, path, sheets = _args(args, ctx)
    async with files.lock(path):
        planned = await asyncio.to_thread(plan, folder, path, sheets)
        await asyncio.to_thread(files.store, planned, ctx.checkpoint, folder)
    summary = "Created" if planned.meta["created"] else "Replaced"
    return ToolResult(planned.text, summary=summary, meta=planned.meta)


async def preview_workbook(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    folder, path, sheets = _args(args, ctx)
    return (await asyncio.to_thread(plan, folder, path, sheets)).meta


TOOL = Tool(
    name="write_workbook",
    title="Write Excel file",
    group=files.GROUP,
    needs_folder=True,
    cache=False,
    own_limits=True,
    description=(
        "Make an Excel file (.xlsx) in the chat's folder from rows of cells. A cell is a number, "
        "text, true or false, null for empty, a date as 2026-06-30, a percentage as 12.5%, or a "
        "formula starting with =, like =SUM(B2:B9), with English function names and commas. Use "
        "formulas for totals and anything worked out from other cells, so the file stays right "
        "when a number changes; the answer gives their results. Row 1 is the header (bold and "
        "frozen). It writes the whole file: an existing one is replaced, and its formatting, "
        "charts and other sheets are lost. To change a workbook, use edit_workbook; "
        "for colors, borders and charts, format_workbook afterwards."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {**files._PATH, "description": "Ends in .xlsx, e.g. reports/sales.xlsx"},
            "sheets": {
                "type": "array",
                "description": "The sheets, in order",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "At most 31 characters"},
                        "rows": {
                            "type": "array",
                            "description": "Rows from row 1, e.g. "
                            '[["Item", "Cost"], ["Rent", 900]]',
                            "items": {"type": "array", "items": {}},
                        },
                        "formats": {
                            "type": "object",
                            "description": "Excel number formats by column, row or range, "
                            f"e.g. {_FORMATS_LIKE}. Leave out if not needed",
                        },
                        "header": {
                            "type": "boolean",
                            "description": "false if row 1 isn't a header",
                        },
                    },
                    "required": ["name", "rows"],
                },
            },
        },
        "required": ["path", "sheets"],
    },
    run=write_workbook,
    preview=preview_workbook,
    aliases={**files._PATH_ALIASES, "sheet": "sheets", "worksheets": "sheets", "data": "sheets"},
    needs_approval=True,
    always_ask=files.is_private_change,
)
