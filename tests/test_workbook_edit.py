"""`edit_workbook`: changing cells and leaving the rest (tools/workbook_edit.py)."""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.table import Table

from test_file_tools import ctx_for
from yudus_chat.checkpoints import Checkpoint
from yudus_chat.context_fit import _short_arguments
from yudus_chat.tools import workbook_edit
from yudus_chat.tools.files import FileToolError
from yudus_chat.tools.workbook_shift import Shift


def make(path: Path) -> None:
    w = Workbook()
    ws = w.active
    ws.title = "Costs"
    for row in (
        ["Day", "Item", "Net", "Gross"],
        [dt.date(2026, 1, 5), "Desk", 1000, "=C2*1.2"],
        [dt.date(2026, 2, 5), "Chair", 250, "=C3*1.2"],
        ["Total", None, "=SUM(C2:C3)", "=SUM(D2:D3)"],
    ):
        ws.append(row)
    for r in (2, 3):
        ws.cell(r, 1).number_format = "dd/mm/yyyy"
        ws.cell(r, 3).number_format = "0.00"
        ws.cell(r, 3).fill = PatternFill("solid", fgColor="FFFF00")
    ws["C4"].font = Font(bold=True)
    ws["C4"].comment = Comment("the total", "me")
    ws.merge_cells("A6:B6")
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=3, min_row=2, max_row=3))
    ws.add_chart(chart, "G8")
    w.defined_names["net"] = DefinedName("net", attr_text="Costs!$C$2:$C$3")
    other = w.create_sheet("Other one")
    other["A1"] = "=Costs!C4*2"
    other["A2"] = "=1+1"
    w.save(path)


async def edit(folder: Path, *changes, path: str = "a.xlsx", new=None):
    args = {"path": path, "changes": list(changes), "new_sheets": new}
    return await workbook_edit.edit_workbook(args, ctx_for(folder))


def values(path: Path, sheet: str = "Costs"):
    return load_workbook(path, data_only=True)[sheet]


async def test_a_cell_changes_and_the_rest_stays(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    before = zipfile.ZipFile(io.BytesIO(path.read_bytes()))
    r = await edit(tmp_path, {"sheet": "costs", "cell": "$c$3", "value": 500})
    assert "Changed a.xlsx, 1 cell: Costs!C3." in r.text
    assert "Costs!C4 = 1500" in r.text and "Other one!A1 = 3000" in r.text
    ws = load_workbook(path)["Costs"]
    assert ws["C3"].value == 500 and ws["C3"].number_format == "0.00"
    assert ws["C3"].fill.fgColor.rgb == "00FFFF00" and ws["C4"].value == "=SUM(C2:C3)"
    assert values(path)["D4"].value == 1800
    after = zipfile.ZipFile(path)
    assert after.testzip() is None
    same = [n for n in before.namelist() if "chart" in n or "comment" in n or "theme" in n]
    assert len(same) >= 3 and all(before.read(n) == after.read(n) for n in same)
    assert "-| 3 |" in r.meta["diff"] and r.meta["created"] is False
    # The formulas' results are told with what they were, once the file has some.
    r = await edit(tmp_path, {"sheet": "Costs", "cell": "C3", "value": 250})
    assert "Costs!C4 = 1250 (was 1500)" in r.text and "A2" not in r.text


async def test_kinds_of_values(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    await edit(
        tmp_path,
        {"sheet": "Costs", "cell": "A2", "value": "2026-03-01"},
        {"sheet": "Costs", "cell": "B2", "value": " a < b & c"},
        {"sheet": "Costs", "cell": "B3", "value": None},
        {"sheet": "Costs", "cell": "E1", "rows": [["Share", True], ["12.5%", "2026-03-02"]]},
        {"sheet": "Costs", "cell": "E3", "value": "=C3/C4", "format": "0.0%"},
    )
    ws = values(tmp_path / "a.xlsx")
    assert ws["A2"].value == dt.datetime(2026, 3, 1) and ws["A2"].number_format == "dd/mm/yyyy"
    assert ws["B2"].value == " a < b & c" and ws["B3"].value is None and ws["F1"].value is True
    assert ws["E2"].value == 0.125 and ws["E2"].number_format == "0.0%"
    assert ws["F2"].value == dt.datetime(2026, 3, 2)
    assert ws["E3"].value == 0.2 and ws["E3"].number_format == "0.0%"


async def test_rows_below_the_last(tmp_path: Path) -> None:
    w = Workbook()
    w.active.append(["Item", "Cost"])
    for n in (10, 20):
        w.active.append(["x", n])
        w.active.cell(w.active.max_row, 2).number_format = "0.00"
    w.active["D1"] = "=SUM(B2:B3)"
    w.save(tmp_path / "a.xlsx")
    r = await edit(tmp_path, {"rows": [["y", 5], ["z", None]]})
    ws = load_workbook(tmp_path / "a.xlsx").active
    assert ws["A4"].value == "y" and ws["B4"].number_format == "0.00" and ws["A5"].value == "z"
    assert "D1 stops at B3, without the new B4" in r.text


async def test_inserted_rows_move_what_refers_to_them(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    r = await edit(
        tmp_path,
        {"sheet": "Costs", "insert_before": 4, "rows": [["2026-03-05", "Lamp", 50, "=C4*1.2"]]},
        {"sheet": "Costs", "cell": "B5", "value": "all"},
    )
    assert "1 row inserted, old row 4 is now 5" in r.text and "Costs!C5 = 1300" in r.text
    book = load_workbook(path)
    ws = book["Costs"]
    assert ws["C5"].value == "=SUM(C2:C4)" and ws["B5"].value == "all" and ws["C5"].font.bold
    assert ws["C4"].fill.fgColor.rgb == "00FFFF00" and ws["A4"].number_format == "dd/mm/yyyy"
    assert ws["C5"].comment.text == "the total" and ws["C4"].comment is None
    assert str(ws.merged_cells) == "A7:B7"
    assert book["Other one"]["A1"].value == "=Costs!C5*2"
    assert book.defined_names["net"].attr_text == "Costs!$C$2:$C$4"
    chart = ws._charts[0]
    assert chart.series[0].val.numRef.f.replace("'", "") == "Costs!$C$2:$C$4"
    assert chart.anchor._from.row == 8
    assert values(path)["C5"].value == 1300 and values(path, "Other one")["A1"].value == 2600


def test_moving_references() -> None:
    s = Shift("My sheet", 5, 2)
    for formula, own, row, moved in (
        ("A4+A5+$B$9", "my sheet", 9, "A4+A7+$B$11"),
        ("SUM(A2:A4)", "My sheet", 5, "SUM(A2:A6)"),
        ("SUM(A2:A4)", "My sheet", 3, "SUM(A2:A4)"),
        ("SUM(A2:A4)", "My sheet", 1, "SUM(A2:A6)"),
        ("SUM(A2:A9,A:A,4:6)", "My sheet", 3, "SUM(A2:A11,A:A,4:8)"),
        ("A5&'My sheet'!A5", "Other", 1, "A5&'My sheet'!A7"),
        ('IF(A5="A5",Tab[A5],LOG10(5))', "My sheet", 9, 'IF(A7="A5",Tab[A5],LOG10(5))'),
        ("Other!A5", "My sheet", 9, "Other!A5"),
    ):
        assert s.formula(formula, own, row) == moved


async def test_shared_formulas_get_their_own(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    old = zipfile.ZipFile(tmp_path / "a.xlsx")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n in old.namelist():
            data = old.read(n)
            if n == "xl/worksheets/sheet1.xml":
                text = data.decode()
                text = text.replace("<f>C2*1.2</f>", '<f t="shared" ref="D2:D3" si="0">C2*1.2</f>')
                data = re.sub(r"<f>C3\*1.2</f>", '<f t="shared" si="0"/>', text).encode()
                assert data.count(b"shared") == 2
            z.writestr(n, data)
    old.close()
    (tmp_path / "a.xlsx").write_bytes(out.getvalue())
    await edit(tmp_path, {"sheet": "Costs", "cell": "D2", "value": 7})
    assert load_workbook(tmp_path / "a.xlsx")["Costs"]["D3"].value == "=C3*1.2"
    assert values(tmp_path / "a.xlsx")["D3"].value == 300


async def test_new_sheets(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    rows = [["What", "Value"], ["All", "=Costs!C4"]]
    r = await edit(tmp_path, {"sheet": "Sum up", "cell": "A1", "rows": rows}, new=["Sum up"])
    assert "new sheet Sum up" in r.text and "Sum up!B2 = 1250" in r.text
    book = load_workbook(tmp_path / "a.xlsx")
    assert book.sheetnames == ["Costs", "Other one", "Sum up"]
    assert book["Sum up"]["A1"].font.bold and not book["Sum up"]["A2"].font.bold
    with pytest.raises(FileToolError, match="already"):
        await edit(tmp_path, new=["costs"])


async def test_results_it_cannot_work_out_are_removed(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    r = await edit(tmp_path, {"sheet": "Costs", "cell": "C2", "value": '=INDIRECT("A9")'})
    assert "can't be calculated here" in r.text and "Costs!C2" in r.text
    assert values(tmp_path / "a.xlsx")["C4"].value is None


async def test_what_is_refused_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    book = load_workbook(path)
    t = book.create_sheet("T")
    t.append(["a", "b"])
    t.append([1, 2])
    t.add_table(Table(displayName="Tab", ref="A1:B2"))
    book.save(path)
    before = path.read_bytes()
    for change, why in (
        ({"cell": "A1", "value": 1}, "name the sheet"),
        ({"sheet": "Nope", "cell": "A1", "value": 1}, "no sheet 'Nope', only Costs"),
        ({"sheet": "Costs", "cell": "11", "value": 1}, "isn't a cell"),
        ({"sheet": "Costs", "value": 1}, "which cell"),
        ({"sheet": "Costs", "cell": "A1"}, "either value"),
        ({"sheet": "Costs", "cell": "A1", "value": 1, "rows": [[1]]}, "either value"),
        ({"sheet": "Costs", "cell": "B6", "value": 1}, "merged cells: change Costs!A6"),
        ({"sheet": "Costs", "cell": "A1", "value": "=SUM(A2"}, "Costs!A1"),
        ({"sheet": "Costs", "cell": "A1", "value": "=Nope!A2"}, "Nope"),
        ({"sheet": "Costs", "insert_before": 3}, "either value"),
        ({"sheet": "Costs", "insert_before": "x", "rows": [[1]]}, "row's number"),
        ({"sheet": "T", "cell": "A1", "value": "c"}, "column name of the table"),
    ):
        with pytest.raises(FileToolError, match=why):
            await edit(tmp_path, change)
    with pytest.raises(FileToolError, match="write_workbook"):
        await edit(tmp_path, {"cell": "A1", "value": 1}, path="b.xlsx")
    (tmp_path / "c.xlsx").write_text("no")
    with pytest.raises(FileToolError):
        await edit(tmp_path, {"cell": "A1", "value": 1}, path="c.xlsx")
    assert path.read_bytes() == before


async def test_a_table_grows_with_inserted_rows(tmp_path: Path) -> None:
    w = Workbook()
    for row in (["a", "b"], [1, 2], [3, 4]):
        w.active.append(row)
    w.active.add_table(Table(displayName="Tab", ref="A1:B3"))
    w.save(tmp_path / "a.xlsx")
    await edit(tmp_path, {"insert_before": 3, "rows": [[8, 9]]})
    ws = load_workbook(tmp_path / "a.xlsx").active
    assert ws.tables["Tab"].ref == "A1:B4" and [c.value for c in ws[4]] == [3, 4]


async def test_preview_and_undo(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    before = path.read_bytes()
    ctx = ctx_for(tmp_path)
    ctx.checkpoint = keep = Checkpoint(tmp_path / "kept", "r1", tmp_path)
    args = {"path": "a.xlsx", "changes": {"sheet": "Costs", "cell": "B2", "value": "Table"}}
    shown = await workbook_edit.preview_edit(args, ctx)
    assert "Table" in shown["diff"] and path.read_bytes() == before
    await workbook_edit.edit_workbook(args, ctx)
    assert path.read_bytes() != before
    assert any(f.read_bytes() == before for f in keep.dir.rglob("*") if f.is_file())


def test_long_changes_are_shortened_in_old_calls() -> None:
    long = '{"path": "a.xlsx", "changes": [{"rows": [' + ",".join(["[1,2,3]"] * 200) + "]}]}"
    assert len(_short_arguments("edit_workbook", long) or "") < 400
