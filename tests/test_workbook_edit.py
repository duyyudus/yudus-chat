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
        ("SUM(A4:C4)+SUM(A4:A4)+SUM(A2:C4)", "My sheet", 9, "SUM(A4:C4)+SUM(A4:A6)+SUM(A2:C6)"),
        ("$4:$4", "My sheet", None, "$4:$4"),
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
        ({"sheet": "Costs", "insert_before": "x1y", "rows": [[1]]}, "row's number"),
        ({"sheet": "T", "cell": "A1", "value": "c"}, "column name of the table"),
        ({"sheet": "T", "delete": "1"}, "column names"),
        ({"sheet": "T", "delete": "2"}, "at least one row"),
        ({"sheet": "T", "delete": "A:B"}, "all of the table"),
        ({"sheet": "Costs", "delete": "2-D"}, "row numbers or column letters"),
        ({"sheet": "Costs", "delete": "50"}, "nothing in 50"),
        ({"sheet": "Costs", "delete": "2", "value": 1}, "of its own"),
        ({"sheet": "Costs", "delete": "4"}, r"would break: Other one!A1 \(=Costs!C4\*2\)"),
        ({"sheet": "Costs", "delete": "2:3"}, r"Costs!C2 \(=SUM|Costs!C4 \(=SUM"),
        ({"sheet": "Costs", "delete": "C"}, "would break"),
        ({"sheet": "Costs", "insert_before": "C", "cell": "B2", "rows": [[1]]}, "in column C"),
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


async def test_deleted_rows(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    r = await edit(tmp_path, {"sheet": "Costs", "delete": "3"})
    assert "Costs: deleted row 3 (2026-02-05 | Chair | 250 | =C3*1.2)." in r.text
    assert "Costs!C3 = 1000" in r.text and "Other one!A1 = 2000" in r.text
    book = load_workbook(path)
    ws = book["Costs"]
    assert ws["C3"].value == "=SUM(C2:C2)" and ws["C3"].comment.text == "the total"
    assert str(ws.merged_cells) == "A5:B5" and book["Other one"]["A1"].value == "=Costs!C3*2"
    assert book.defined_names["net"].attr_text == "Costs!$C$2:$C$2"
    assert values(path)["C3"].value == 1000


async def test_several_deletes_use_the_numbers_from_before(tmp_path: Path) -> None:
    w = Workbook()
    for n in range(1, 11):
        w.active.append([n, n, n, n, n])
    w.save(tmp_path / "a.xlsx")
    r = await edit(tmp_path, {"cell": "A9", "value": 90}, {"delete": "2, 5:7, D, 10"})
    ws = load_workbook(tmp_path / "a.xlsx").active
    assert [c.value for c in ws["A"]] == [1, 3, 4, 8, 90] and ws.max_column == 4
    assert "deleted rows 5:7 (5 | 5 | 5 | 5 | 5; 6" in r.text and "deleted column D" in r.text
    with pytest.raises(FileToolError, match="Put the delete last"):
        await edit(tmp_path, {"delete": "2"}, {"cell": "A3", "value": 1})


async def test_a_formula_in_the_way_can_be_changed_first(tmp_path: Path) -> None:
    w = Workbook()
    for row in (["In", "Balance"], [5, "=A2"], [7, "=B2+A3"], [9, "=B3+A4"]):
        w.active.append(row)
    w.save(tmp_path / "a.xlsx")
    with pytest.raises(FileToolError, match=r"B4 \(=B3\+A4\)"):
        await edit(tmp_path, {"delete": "3"})
    r = await edit(tmp_path, {"cell": "B4", "value": "=B2+A4"}, {"delete": "3"})
    ws = load_workbook(tmp_path / "a.xlsx").active
    assert ws["B3"].value == "=B2+A3" and ws.max_row == 3 and "Sheet!B3 = 14" in r.text


async def test_columns_go_in_and_out(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    book = load_workbook(path)
    ws = book["Costs"]
    ws.column_dimensions["C"].width, ws.column_dimensions["D"].width = 20, 30
    ws.auto_filter.ref = "A1:D3"
    ws.auto_filter.add_filter_column(3, ["1200"])
    book.save(path)
    rows = [["VAT"], ["=C2*0.2"], ["=C3*0.2"], ["=SUM(D2:D3)"]]
    r = await edit(tmp_path, {"sheet": "Costs", "insert_before": "D", "rows": rows})
    assert "1 column inserted, old column D is now E" in r.text and "Costs!D4 = 250" in r.text
    book = load_workbook(path)
    ws = book["Costs"]
    assert ws["E2"].value == "=C2*1.2" and ws["E4"].value == "=SUM(E2:E3)"
    assert ws["D2"].number_format == "0.00" and ws["D4"].font.bold
    assert ws["C4"].value == "=SUM(C2:C3)" and book.defined_names["net"].attr_text.endswith("$C$3")
    assert ws._charts[0].series[0].val.numRef.f.replace("'", "") == "Costs!$C$2:$C$3"
    assert ws.column_dimensions["E"].width == 30 and ws.auto_filter.ref == "A1:E3"
    assert ws.auto_filter.filterColumn[0].colId == 4 and ws._charts[0].anchor._from.col == 7
    r = await edit(tmp_path, {"sheet": "Costs", "delete": "B, D"})
    assert "deleted column B (Item | Desk | Chair)" in r.text
    book = load_workbook(path)
    ws = book["Costs"]
    assert ws["C2"].value == "=B2*1.2" and ws["B4"].comment is not None
    assert book["Other one"]["A1"].value == "=Costs!B4*2" and not ws.merged_cells.ranges
    assert ws._charts[0].series[0].val.numRef.f.replace("'", "") == "Costs!$B$2:$B$3"
    assert values(path)["C4"].value == 1500


async def test_columns_of_a_table(tmp_path: Path) -> None:
    w = Workbook()
    for row in (["a", "b", "c"], [1, 2, "=Tab[[#This Row],[b]]"], [3, 4, 5]):
        w.active.append(row)
    w.active.add_table(Table(displayName="Tab", ref="A1:C3"))
    w.save(tmp_path / "a.xlsx")
    with pytest.raises(FileToolError, match="already"):
        await edit(tmp_path, {"insert_before": "B", "rows": [["C"], [1]]})
    await edit(tmp_path, {"insert_before": "B", "rows": [["New", None], [8, 9]]})
    ws = load_workbook(tmp_path / "a.xlsx").active
    names = ["a", "New", "Column2", "b", "c"]
    assert ws.tables["Tab"].ref == "A1:E3" and ws.tables["Tab"].column_names == names
    assert [c.value for c in ws[1]] == names and len({c.id for c in ws.tables["Tab"].tableColumns})
    with pytest.raises(FileToolError, match="would break"):
        await edit(tmp_path, {"delete": "D"})
    await edit(tmp_path, {"delete": "C"})
    ws = load_workbook(tmp_path / "a.xlsx").active
    assert ws.tables["Tab"].column_names == ["a", "New", "b", "c"]
    await edit(tmp_path, {"delete": "2"})
    assert load_workbook(tmp_path / "a.xlsx").active.tables["Tab"].ref == "A1:D2"


async def test_what_belongs_to_deleted_rows_goes_too(tmp_path: Path) -> None:
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.worksheet.datavalidation import DataValidation

    w = Workbook()
    ws = w.active
    for n in range(1, 9):
        ws.append([n, n])
    ws["A3"].comment, ws["A6"].comment = Comment("goes", "me"), Comment("stays", "me")
    ws["B3"].hyperlink = "https://a.example"
    ws.merge_cells("C3:C4")
    ws.conditional_formatting.add("A3:A4", CellIsRule(operator="lessThan", formula=["3"]))
    check = DataValidation(type="whole", formula1="1")
    check.add("A3")
    ws.add_data_validation(check)
    ws.print_area = "A3:B4"
    w.save(tmp_path / "a.xlsx")
    await edit(tmp_path, {"delete": "3:4"})
    ws = load_workbook(tmp_path / "a.xlsx").active
    assert ws["A4"].comment.text == "stays" and ws["A3"].comment is None
    assert not ws.merged_cells.ranges and not len(ws.conditional_formatting)
    assert not ws.data_validations.dataValidation and not ws.print_area
    assert ws["B3"].hyperlink is None
    raw = zipfile.ZipFile(tmp_path / "a.xlsx").read("xl/worksheets/sheet1.xml")
    for empty in (b"mergeCells", b"dataValidations", b"<hyperlinks"):
        assert empty not in raw


def test_moving_references_both_ways() -> None:
    out, right, left = Shift("S", 5, -2), Shift("S", 3, 1, True), Shift("S", 3, -1, True)
    for s, formula, line, moved in (
        (out, "A4+A5+A7", 9, "A4+#REF!+A5"),
        (out, "SUM(A2:A5)+SUM(A5:A9)+SUM(A6:A5)", 9, "SUM(A2:A4)+SUM(A5:A7)+SUM(#REF!)"),
        (out, "SUM(A:A)+SUM($5:$9)+Other!A5", 9, "SUM(A:A)+SUM($5:$7)+Other!A5"),
        (out, "SUM(S!A5:B6)", 9, "SUM(#REF!)"),
        (right, "B1+C1+$D$2", 9, "B1+D1+$E$2"),
        (right, "SUM(A1:B1)+SUM(C:D)+SUM(1:2)", 9, "SUM(A1:C1)+SUM(D:E)+SUM(1:2)"),
        (right, "SUM($A1:B1)", 2, "SUM($A1:B1)"),
        (right, "SUM(B1:B9)+SUM(A1:B9)+SUM(A:B)", 9, "SUM(B1:B9)+SUM(A1:B9)+SUM(A:B)"),
        (right, 'net+TAX+IF(TRUE,"C1",LOG10(C1))', 9, 'net+TAX+IF(TRUE,"C1",LOG10(D1))'),
        (left, "SUM(A1:C1)+D1+Z1+AA1", 9, "SUM(A1:B1)+C1+Y1+Z1"),
    ):
        assert s.formula(formula, "S", line) == moved


def test_fields_say_where_before_what() -> None:
    """llama.cpp has the model write them in this order, and leaves no way back."""
    items = workbook_edit.TOOL.parameters["properties"]["changes"]["items"]
    order = ["sheet", "cell", "insert_before", "delete", "value", "rows", "format"]
    assert list(items["properties"]) == order
