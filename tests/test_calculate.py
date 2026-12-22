"""The `calculate` tool (tools/calculate.py). What formulas give is in test_calc.py."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook

from test_file_tools import ctx_for
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import calculate as c
from yudus_chat.tools.files import FileToolError
from yudus_chat.tools.registry import ToolContext, ToolResult, normalize_arguments


async def ask(ctx: ToolContext, **args: Any) -> ToolResult:
    return await c.calculate(normalize_arguments(c.TOOL, args), ctx)


@pytest.fixture
def book(tmp_path: Path) -> Path:
    w = Workbook()
    ws = w.active
    ws.title = "Costs"
    for row in (["Food", 40], ["Rent", 1100], ["Food", "=B1/4"], ["Odd", None, '=INDIRECT("B1")']):
        ws.append(row)
    w.create_sheet("Q 2")["A1"] = 7
    w.save(tmp_path / "a.xlsx")
    return tmp_path


async def test_formulas_by_themselves(tmp_path: Path) -> None:
    ctx = ctx_for(tmp_path)
    r = await ask(ctx, formulas=["=3200-1100-450-120", "7300*6.4%", "=1/0"])
    assert r.text == ("=3200-1100-450-120 gives 1530\n=7300*6.4% gives 467.2\n=1/0 gives #DIV/0!")
    assert r.ok and r.summary == "3 of 3 results"
    r = await ask(ctx, expression="=DATE(2026,2,27)+2")
    assert r.summary == "2026-03-01"
    assert r.meta["calculations"] == [{"formula": "=DATE(2026,2,27)+2", "result": "2026-03-01"}]
    r = await ask(ctx, formulas=['=TEXT(1,"[h]")'])
    assert not r.ok and "can't be calculated here" in r.text and "Don't guess" in r.text


async def test_on_a_workbook(book: Path) -> None:
    before = (book / "a.xlsx").read_bytes()
    ctx = ctx_for(book)
    r = await ask(
        ctx,
        path="a.xlsx",
        formulas=['=SUMIF(A:A,"food",B:B)', "=costs!B2+'Q 2'!A1", "=SUM(B1:C4)", "=Nope!A1"],
    )
    lines = r.text.split("\n")
    assert lines[0].endswith(" gives 50") and lines[1].endswith(" gives 1107")
    assert lines[2].endswith("can't be calculated here")  # one of its cells can't
    assert lines[3].endswith(" gives #REF!")
    assert (await ask(ctx, path="a.xlsx", sheet="q 2", formulas=["=A1*2"])).summary == "14"
    assert (book / "a.xlsx").read_bytes() == before


async def test_what_it_refuses(book: Path) -> None:
    (book / "bad.xlsx").write_bytes(b"x")
    for args, why in (
        ({"formulas": ["=B1*2"]}, "no workbook is given"),
        ({"formulas": []}, "list of texts"),
        ({"formulas": ["=1"] * 51}, "At most 50"),
        ({"formulas": ["=2**3"]}, "Formula 1"),
        ({"formulas": ['=WEBSERVICE("http://x")']}, "outside the workbook"),
        ({"formulas": ["=A1"], "path": "a.xlsx", "sheet": "Nope"}, "The sheets: Costs, Q 2"),
        ({"formulas": ["=A1"], "path": "../a.xlsx"}, "folder"),
        ({"formulas": ["=A1"], "path": "none.xlsx"}, "isn't there"),
        ({"formulas": ["=A1"], "path": "a.csv"}, "must be an Excel file"),
        ({"formulas": ["=A1"], "path": "bad.xlsx"}, "damaged"),
    ):
        with pytest.raises((FileToolError, ValueError), match=why):
            await ask(ctx_for(book), **args)


def test_the_model_is_told_to_use_it() -> None:
    assert "sums in your head" in tool_guidance([c.TOOL])
    assert "sums in your head" not in tool_guidance([])
