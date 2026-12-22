"""`write_workbook`: an Excel file from rows (tools/workbook.py)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from test_file_tools import ctx_for
from yudus_chat.checkpoints import Checkpoint
from yudus_chat.context_fit import _short_arguments
from yudus_chat.tools import workbook as wb
from yudus_chat.tools.files import FileToolError
from yudus_chat.tools.registry import LEFT_OUT_TEXT, ToolResult

ROWS = [["Month", "Income", "Share"], ["2026-01-31", 1200.5, "25%"], ["2026-02-28", 99, "7.5%"]]


async def write(folder: Path, sheets, path: str = "out/a.xlsx") -> ToolResult:
    return await wb.write_workbook({"path": path, "sheets": sheets}, ctx_for(folder))


async def test_rows_become_a_workbook(tmp_path: Path) -> None:
    rows = [*ROWS, ["Total", "=SUM(B2:B3)", None], ["007", "a\nb", True]]
    r = await write(tmp_path, [{"name": "Sales", "rows": rows, "formats": {"b": "#,##0.00"}}])
    assert r.text == (
        "Created out/a.xlsx (1 sheet, 5 rows).\nResults of the formulas: B4 = 1299.5."
    )
    # The result is in the file too, for programs that don't calculate.
    assert load_workbook(tmp_path / "out" / "a.xlsx", data_only=True)["Sales"]["B4"].value == 1299.5
    assert r.summary == "Created" and r.meta["added"] > 5 and r.meta["removed"] == 0
    ws = load_workbook(tmp_path / "out" / "a.xlsx")["Sales"]
    assert ws["A2"].value == dt.datetime(2026, 1, 31) and ws["A2"].number_format == "yyyy-mm-dd"
    assert ws["B2"].value == 1200.5 and ws["B2"].number_format == "#,##0.00"
    assert ws["C3"].value == 0.075 and ws["C3"].number_format == "0.0%"
    assert ws["B4"].value == "=SUM(B2:B3)" and ws["B4"].data_type == "f"
    assert ws["A5"].value == "007" and ws["C5"].value is True and ws["C4"].value is None
    assert ws["A1"].font.bold and not ws["A2"].font.bold and ws.freeze_panes == "A2"


async def test_the_shapes_models_send(tmp_path: Path) -> None:
    for i, sheets in enumerate(
        (
            '[{"name": "S", "rows": [["a", "b"], [1, 2]]}]',
            {"name": "S", "rows": [["a", "b"], [1, 2]]},
            {"S": [["a", "b"], [1, 2]]},
            [{"name": "S", "rows": [{"a": 1}, {"b": 2}]}],
        )
    ):
        await write(tmp_path, sheets, f"{i}.xlsx")
        ws = load_workbook(tmp_path / f"{i}.xlsx")["S"]
        assert [c.value for c in ws[1]] == ["a", "b"]
    for sheets, why in (
        ("nope", "must be a list"),
        ([], "at least one"),
        ([{"name": "S", "rows": ["a"]}], "every row"),
        ([{"name": "a/b", "rows": []}], "can't be a sheet's name"),
        ([{"name": "A", "rows": []}, {"name": "a", "rows": []}], "Two sheets"),
        ([{"name": "S", "rows": [], "formats": {"B-C": "0"}}], "by column, row or range"),
        ([{"name": "S", "rows": [[LEFT_OUT_TEXT]]}], "Read the file"),
    ):
        with pytest.raises(FileToolError, match=why):
            await write(tmp_path, sheets, "bad.xlsx")
    assert not (tmp_path / "bad.xlsx").exists()
    with pytest.raises(FileToolError, match=r"end in \.xlsx"):
        await write(tmp_path, [{"name": "S", "rows": []}], "a.csv")


async def test_formats_for_rows_and_ranges_and_a_row_too_long(tmp_path: Path) -> None:
    rows = [["", "a", "b"], ["x", 1, 2], ["y", "=B2/2", 0.5, 9]]
    formats = {"B:C": "0.00", "3": "0%", "C3": "0.0%"}
    r = await write(tmp_path, [{"name": "S", "rows": rows, "formats": formats}])
    ws = load_workbook(tmp_path / "out" / "a.xlsx")["S"]
    got = [ws[c].number_format for c in ("B2", "C2", "B3", "C3", "D3")]
    assert got == ["0.00", "0.00", "0%", "0.0%", "0%"]
    assert r.text.endswith("Check S: the header has 3 cells, but row 3 has more.")


async def test_what_it_says_about_formulas(tmp_path: Path) -> None:
    rows = [
        ["a", "b"],
        ["2026-01-31", "=EOMONTH(A2,1)"],
        ["x", "=1/0"],
        ["y", '=INDIRECT("A1")'],
        ["z", '="<"&A3'],
        ["t", "=A2<A3"],
    ]
    r = await write(tmp_path, [{"name": "S", "rows": rows}])
    assert "B2 = 2026-02-28; B3 = #DIV/0!; B5 = <x; B6 = TRUE." in r.text
    assert "Check: B3 gives #DIV/0!." in r.text
    assert "Not calculated here, only when the file is opened in Excel: B4." in r.text
    path = tmp_path / "out" / "a.xlsx"
    ws = load_workbook(path, data_only=True)["S"]
    assert ws["B2"].value == dt.datetime(2026, 2, 28)
    assert [ws[c].value for c in ("B3", "B4", "B5", "B6")] == ["#DIV/0!", None, "<x", True]
    assert load_workbook(path)["S"]["B5"].value == '="<"&A3'


def test_formulas_are_checked() -> None:
    def check(text: str) -> str:
        return wb.check_formula(text, {"raw data"}, "S!A1")

    assert check("=if(A1>1,\"a;b\",'Raw data'!B2)") == "=IF(A1>1,\"a;b\",'Raw data'!B2)"
    assert check("=XLOOKUP(A1,B:B,C:C)") == "=_xlfn.XLOOKUP(A1,B:B,C:C)"
    assert check("=SUM({1,2;3,4})") == "=SUM({1,2;3,4})"
    for text, why in (
        ("=SUM(B2:B9", "check its brackets"),
        ('="a', "check its brackets"),
        ("=SUM(B2;B9)", "commas"),
        ("=2**3", "missing before"),
        ("=A1+", "ends with an operator"),
        ("=SUM(A1+)", "missing before"),
        ("=SUMME(B2:B9)", "isn't an Excel function"),
        ("=Other!A1", "isn't in this workbook"),
        ("=UNIQUE(A:A)", "can't write"),
        ('=WEBSERVICE("http://x/"&A1)', "outside the workbook"),
        ("='C:\\x\\[b.xlsx]S'!A1", "outside the workbook"),
    ):
        with pytest.raises(FileToolError, match=why):
            check(text)


async def test_replacing_a_workbook_shows_the_change_and_can_be_undone(tmp_path: Path) -> None:
    old = Workbook()
    old.active.title = "S"
    old.active.append(["a", 1])
    path = tmp_path / "a.xlsx"
    old.save(path)
    before = path.read_bytes()
    args = {"path": "a.xlsx", "sheets": [{"name": "S", "rows": [["a", 2]]}]}
    meta = await wb.preview_workbook(args, ctx_for(tmp_path))
    assert "-| 1 | a | 1 |\n+| 1 | a | 2 |" in meta["diff"] and meta["replaces_workbook"]
    assert path.read_bytes() == before  # only shown so far
    ctx = ctx_for(tmp_path)
    ctx.checkpoint = keep = Checkpoint(tmp_path / "kept", "r1", tmp_path)
    r = await wb.write_workbook(args, ctx)
    assert r.summary == "Replaced" and path.read_bytes() != before
    assert any(f.read_bytes() == before for f in keep.dir.rglob("*") if f.is_file())


def test_old_rows_make_room_in_the_context() -> None:
    import json

    args = {"path": "a.xlsx", "sheets": [{"name": "S", "rows": [["x", 1]] * 200}]}
    short = json.loads(_short_arguments("write_workbook", json.dumps(args)) or "")
    assert short == {"path": "a.xlsx", "sheets": LEFT_OUT_TEXT}
