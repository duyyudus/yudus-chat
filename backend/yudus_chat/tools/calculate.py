"""`calculate`: the results of Excel formulas, by themselves or on a workbook in the chat's folder.

For sums a model would otherwise do in its head. It only reads, and runs no code (calc.py works
the formulas out), so it doesn't ask. What can't be worked out is said, never guessed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from .. import calc, documents
from ..chat_files import UPLOADS
from . import files
from .files import FileToolError, Folder
from .registry import Tool, ToolContext, ToolResult
from .workbook import check_formula

MAX_FORMULAS = 50
SECONDS = 5.0
NOT_A_WORKBOOK = "path must be an Excel file (.xlsx). For others, use read_file."


def _formulas(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        raw = value if isinstance(value, list) else [raw]
    if not isinstance(raw, list) or not raw or any(isinstance(f, dict | list) for f in raw):
        raise FileToolError('Give formulas as a list of texts, like ["=3200-1100-450"].')
    if len(raw) > MAX_FORMULAS:
        raise FileToolError(f"At most {MAX_FORMULAS} formulas at once.")
    return ["=" + str(f).strip().removeprefix("=").strip() for f in raw]


def _work_out(
    formulas: list[str], raw: bytes | None, sheet: str | None
) -> list[tuple[str, str | None]]:
    """Each formula with its result, or None where there is none."""
    cells: dict[str, dict[calc.Cell, Any]] = {}
    known: dict[tuple[str, int, int], Any] = {}
    home = None
    if raw is not None:
        cells, known = documents.workbook_cells(raw, SECONDS)
        names = {n.lower(): n for n in cells}
        home = names.get(sheet.lower()) if sheet else next(iter(cells), None)
        if home is None:
            raise FileToolError(f"There's no sheet {sheet!r}. The sheets: {', '.join(cells)}.")
    found = calc.evaluate(formulas, cells, home, SECONDS, known)
    return [
        (f, None if v is None else documents.show_result(v, None))
        for f, v in zip(formulas, found, strict=True)
    ]


def _attached(path: str, ctx: ToolContext) -> tuple[str, bytes]:
    """A workbook attached to a chat without a folder: (its name, its bytes)."""
    name = path.replace("\\", "/").strip(" \"'").removeprefix("./").removeprefix(f"{UPLOADS}/")
    names = [n for n, _, _ in ctx.uploads]
    if ctx.folder is not None:
        with contextlib.suppress(OSError):
            names = [p.name for p in (ctx.folder / UPLOADS).iterdir()]
    books = [n for n in names if documents.kind_of(n) == "xlsx"]
    if name not in books:
        raise FileToolError(
            f"There's no workbook {path}. "
            + (
                f"Attached to the chat: {', '.join(f'{UPLOADS}/{n}' for n in sorted(books))}."
                if books
                else "None is attached to the chat, and the chat has no folder."
            )
        )
    if ctx.folder is not None:
        return name, (ctx.folder / UPLOADS / name).read_bytes()
    return name, next(data for n, _, data in ctx.uploads if n == name)


async def calculate(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    formulas = _formulas(args.get("formulas"))
    name, raw = "", None
    given = str(args.get("path") or "")
    if given and (upload := await asyncio.to_thread(files.side_upload, given, ctx)):
        name, raw = upload
        if documents.kind_of(name) != "xlsx":
            raise FileToolError(NOT_A_WORKBOOK)
    elif given and ctx.work_dir is None:
        name, raw = await asyncio.to_thread(_attached, given, ctx)
    elif given:
        folder = Folder.of(ctx)
        path = folder.resolve(args["path"], reading=True)
        if documents.kind_of(path) != "xlsx":
            raise FileToolError(NOT_A_WORKBOOK)
        if not path.is_file():
            raise FileToolError(f"{folder.rel(path)} isn't there.")
        if path.stat().st_size > documents.MAX_DOCUMENT_BYTES:
            raise FileToolError(f"{folder.rel(path)} is too big.")
        name, raw = path.name, await asyncio.to_thread(path.read_bytes)
    for i, f in enumerate(formulas, 1):
        # Names of sheets are checked with the workbook: a missing one gives #REF!.
        checked = check_formula(f, None, f"Formula {i}")
        if raw is None and calc.has_references(checked):
            raise FileToolError(
                f"Formula {i}: {f} refers to cells, but no workbook is given. Give its path, or "
                "put the numbers in the formula, like =SUM(3,4.5,6)."
            )
    try:
        if raw is not None:
            documents.check(name, raw)
        results = await asyncio.to_thread(_work_out, formulas, raw, args.get("sheet"))
    except documents.DocumentError as exc:
        raise FileToolError(f"{exc}.") from None
    lines = [
        f"{f} gives {r}" if r is not None else f"{f} can't be calculated here" for f, r in results
    ]
    done = [r for _, r in results if r is not None]
    text = "\n".join(lines)
    if len(done) < len(results):
        text += "\nDon't guess what can't be calculated: write it another way, or use another tool."
    if len(results) == 1:
        summary = done[0][:40] if done else "No result"
    else:
        summary = f"{len(done)} of {len(results)} results"
    return ToolResult(
        text,
        ok=bool(done),
        summary=summary,
        meta={"calculations": [{"formula": f, "result": r} for f, r in results]},
    )


TOOL = Tool(
    name="calculate",
    title="Calculate",
    description=(
        "Work out Excel formulas and get the exact results: arithmetic like "
        "=3200-1100-450-120, percentages, dates (=DATE(2026,6,30)-TODAY()), loans "
        "(=PMT(6.4%/12,12,-7300)), statistics. With path, the formulas can use the cells of a "
        "workbook in the chat's folder or attached to the chat, "
        'like =SUMIFS(C:C,A:A,"Food") or =MAX(Sales!B2:B9); '
        "nothing in the file changes. Use it instead of doing sums in your head. Function names "
        "are the English ones, with commas between arguments."
    ),
    parameters={
        "type": "object",
        "properties": {
            "formulas": {
                "type": "array",
                "description": "One or more formulas",
                "items": {"type": "string"},
            },
            "path": {
                "type": "string",
                "description": "An .xlsx file whose cells the formulas use. Leave out if none",
            },
            "sheet": {
                "type": "string",
                "description": "The sheet that cells without a sheet name are on. Default: the "
                "first",
            },
        },
        "required": ["formulas"],
    },
    run=calculate,
    aliases={
        **files._PATH_ALIASES,
        **dict.fromkeys(("formula", "expression", "expressions", "input"), "formulas"),
    },
    cache=False,
    own_limits=True,
)
