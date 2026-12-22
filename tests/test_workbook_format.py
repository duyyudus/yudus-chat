"""`format_workbook`: looks and charts (tools/workbook_format.py)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from test_file_tools import ctx_for
from test_workbook_edit import make
from yudus_chat import document_view, documents
from yudus_chat.tools import workbook_edit, workbook_format
from yudus_chat.tools.files import FileToolError


async def fmt(folder: Path, *formats, charts=None, path: str = "a.xlsx"):
    args = {"path": path, "formats": list(formats), "charts": charts}
    return await workbook_format.format_workbook(args, ctx_for(folder))


def sheet(folder: Path, name: str = "Costs"):
    return load_workbook(folder / "a.xlsx")[name]


async def test_looks_change_only_what_is_named(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    before = zipfile.ZipFile(io.BytesIO((tmp_path / "a.xlsx").read_bytes()))
    r = await fmt(
        tmp_path,
        {"sheet": "costs", "range": "A1:D1", "bold": True, "fill": "#1f3864", "color": "white"},
        {"sheet": "Costs", "range": "C", "bold": True, "size": 14, "align": "right"},
        {"sheet": "Costs", "range": "D2:D4, C2", "number_format": '#,##0.00 "€"'},
        {"sheet": "Costs", "range": "A4:D4", "border": "double top"},
        {"sheet": "Costs", "range": "F2:G3", "border": "thin outline", "wrap": True},
    )
    assert r.meta["added"] == 5 and "+Costs!A1:D1: bold, fill #1f3864" in r.meta["diff"]
    ws = sheet(tmp_path)
    assert ws["A1"].font.b and ws["A1"].fill.fgColor.rgb == "FF1F3864"
    assert ws["A1"].font.color.rgb == "FFFFFFFF" and ws["A1"].font.sz == 11
    # Its yellow, its format and its value are still there.
    assert ws["C3"].fill.fgColor.rgb == "00FFFF00" and ws["C3"].number_format == "0.00"
    assert ws["C3"].font.b and ws["C3"].font.sz == 14 and ws["C3"].value == 250
    assert ws["C3"].alignment.horizontal == "right" and not ws["B3"].font.b
    assert ws["C2"].number_format == '#,##0.00 "€"' == ws["D4"].number_format
    assert ws["B4"].border.top.style == "double" and ws["B4"].border.left.style is None
    assert ws["F2"].border.left.style == "thin" == ws["F2"].border.top.style
    assert ws["F2"].border.right.style is None and ws["G3"].border.bottom.style == "thin"
    assert ws["C5"].font.sz == 11  # a column is its used cells
    after = zipfile.ZipFile(tmp_path / "a.xlsx")
    same = [n for n in before.namelist() if before.read(n) == after.read(n)]
    assert "xl/charts/chart1.xml" in same and "xl/worksheets/sheet2.xml" in same
    # Taking looks off again.
    await fmt(tmp_path, {"sheet": "Costs", "range": "A1:D3", "bold": False, "fill": "none"})
    ws = sheet(tmp_path)
    assert not ws["A1"].font.b and ws["C3"].fill.fill_type is None


async def test_text_on_a_dark_fill_is_white(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    await fmt(
        tmp_path,
        {"sheet": "Costs", "range": "A1", "fill": "red"},
        {"sheet": "Costs", "range": "B1", "fill": "red", "color": "yellow"},
        {"sheet": "Costs", "range": "C1", "fill": "light red"},
    )
    ws = sheet(tmp_path)
    assert ws["A1"].font.color.rgb == "FFFFFFFF" and ws["B1"].font.color.rgb == "FFFFFF00"
    assert ws["C1"].font.color.type == "theme"


async def test_widths_merges_freeze_filter_hide(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    await workbook_edit.edit_workbook(
        {"path": "a.xlsx", "changes": [{"sheet": "Costs", "cell": "B2", "value": "x" * 30}]},
        ctx_for(tmp_path),
    )
    await fmt(
        tmp_path,
        {"sheet": "Costs", "range": "A:C", "width": "auto"},
        {"sheet": "Costs", "range": "D", "width": 22},
        {"sheet": "Costs", "range": "1", "height": 30},
        {"sheet": "Costs", "range": "E", "hidden": True},
        {"sheet": "Costs", "range": "F1:H1", "merge": True, "align": "center"},
        {"sheet": "Costs", "range": "A6:B6", "merge": False},
        {"sheet": "Costs", "range": "A1:D3", "filter": True},
        {"sheet": "Costs", "freeze": "B2"},
    )
    ws = sheet(tmp_path)
    w = {k: d.width for k, d in ws.column_dimensions.items()}
    assert w["B"] > 30 > 15 > w["C"] and w["D"] == 22
    assert ws.row_dimensions[1].height == 30 and ws.column_dimensions["E"].hidden
    assert [str(m) for m in ws.merged_cells.ranges] == ["F1:H1"]
    assert ws.auto_filter.ref == "A1:D3" and ws.freeze_panes == "B2"
    await fmt(
        tmp_path,
        {"sheet": "Costs", "freeze": "none"},
        {"sheet": "Costs", "range": "A1", "filter": False},
        {"sheet": "Costs", "range": "E", "hidden": False},
    )
    ws = sheet(tmp_path)
    assert ws.freeze_panes is None and ws.auto_filter.ref is None
    await fmt(tmp_path, {"sheet": "Costs", "range": "A1:D1", "filter": True})
    assert sheet(tmp_path).auto_filter.ref == "A1:D4"
    assert not ws.column_dimensions["E"].hidden


async def test_highlighting_by_value(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    whens = [">= 1,000", "between 5% and 2026-01-31", "is Desk", 'contains "a"', "top 10%"]
    whens += ["duplicates", "=$C2>$D2", "empty", "≤ $F$1"]
    await fmt(
        tmp_path,
        *({"sheet": "Costs", "range": "C2:C4", "when": w, "fill": "light red"} for w in whens),
        {"sheet": "Costs", "range": "D", "when": "scale"},
        {"sheet": "Costs", "range": "C", "when": "bars"},
    )
    found = sheet(tmp_path).conditional_formatting
    rules = [(str(c.sqref), r) for c in found for r in c.rules]
    formulas = [r.formula[0] for _, r in rules if r.formula]
    assert formulas[0] == "AND(ISNUMBER(C2),C2>=1000)"
    assert formulas[1].startswith("AND(ISNUMBER(C2),C2>=0.05,C2<=46053")
    assert formulas[2:] == [
        'C2="Desk"',
        'NOT(ISERROR(SEARCH("a",C2)))',
        "$C2>$D2",
        'C2=""',
        "AND(ISNUMBER(C2),C2<=$F$1)",
    ]
    assert rules[0][1].dxf.fill.bgColor.rgb == "FFF8CBAD"
    assert {r.type for _, r in rules} >= {"colorScale", "dataBar", "top10", "duplicateValues"}
    assert len({r.priority for _, r in rules}) == 11
    await fmt(tmp_path, {"sheet": "Costs", "range": "C", "when": "none"})
    left = sheet(tmp_path).conditional_formatting
    assert [str(c.sqref) for c in left] == ["D1:D1048576"]


async def test_charts_come_change_and_go(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    text = documents.extract("a.xlsx", path.read_bytes())
    assert "Charts:\n1. column chart at G8, from 'Costs'!$C$2:$C$3" in text
    r = await fmt(
        tmp_path,
        charts=[
            {
                "sheet": "Costs",
                "type": "bar",
                "title": "Net & gross",
                "labels": "B1:B3",
                "values": ["C1:C3", "D1:D3"],
                "x_title": "Item",
            },
            {"sheet": "Other one", "type": "pie", "labels": "Costs!B2:B3", "values": "Costs!C2:C3"},
            {"sheet": "Other one", "type": "line", "values": ["Costs!C1:D3"], "at": "C20"},
        ],
    )
    assert 'bar chart "Net & gross" at F25' in r.text
    w = load_workbook(path)
    first, new = w["Costs"]._charts
    assert [s.tx.strRef.f for s in new.series] == ["'Costs'!$C$1", "'Costs'!$D$1"]
    assert new.series[0].val.numRef.f == "'Costs'!$C$2:$C$3"
    assert new.series[0].cat.strRef.f == "'Costs'!$B$2:$B$3"
    assert first.series and len(w["Other one"]._charts) == 2
    text = documents.extract("a.xlsx", path.read_bytes())
    assert '2. bar chart "Net & gross" at F25' in text and "2. line chart at C20" in text

    r = await fmt(
        tmp_path,
        charts=[
            {"sheet": "Costs", "old": "net & gross", "type": "column", "values": "D1:D3"},
            {"sheet": "Costs", "old": "1", "delete": True},
        ],
    )
    assert "Deleted: Costs: chart 1" in r.text and r.meta["removed"] == 1
    [one] = load_workbook(path)["Costs"]._charts
    assert one.type == "col" and one.anchor._from.col == 5 and one.anchor._from.row == 24
    z = zipfile.ZipFile(path)
    types = z.read("[Content_Types].xml").decode()
    charts = [n for n in z.namelist() if n.startswith("xl/charts/")]
    assert len(charts) == 3 and all(f"/{n}" in types for n in charts)
    assert types.count("/xl/charts/") == 3
    # Rows put in later move the new charts' cells too.
    await workbook_edit.edit_workbook(
        {
            "path": "a.xlsx",
            "changes": [{"sheet": "Costs", "insert_before": "4", "rows": [[None, "Lamp", 30]]}],
        },
        ctx_for(tmp_path),
    )
    text = documents.extract("a.xlsx", path.read_bytes())
    assert "1. column chart at F26, from 'Costs'!$D$2:$D$4" in text


async def test_what_is_refused_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "a.xlsx"
    make(path)
    before = path.read_bytes()
    chart = {"sheet": "Costs", "type": "line"}
    for formats, charts, why in (
        ([{"sheet": "Nope", "range": "A1", "bold": True}], [], "The sheets are: Costs, Other one"),
        ([{"sheet": "Costs", "range": "A1", "fill": "blurple"}], [], "isn't a color"),
        ([{"sheet": "Costs", "range": "1A", "bold": True}], [], "isn't a range"),
        ([{"sheet": "Costs", "range": "A1"}], [], "say what to change"),
        ([{"sheet": "Costs", "range": "A1", "shadow": True}], [], "no 'shadow'"),
        ([{"sheet": "Costs", "range": "A1:B1", "merge": True}], [], "would lose"),
        ([{"sheet": "Costs", "range": "B6:C6", "merge": True}], [], "merged already"),
        ([{"sheet": "Costs", "range": "C", "when": "big", "bold": True}], [], "when can be"),
        ([{"sheet": "Costs", "range": "C", "when": "> 5"}], [], "how such cells look"),
        ([{"sheet": "Costs", "range": "C", "when": "> 5", "width": 9}], [], "without when"),
        ([{"sheet": "Costs", "range": "A1:XFD99", "bold": True}], [], "smaller range"),
        ([], [{**chart, "values": "B2:B3"}], "no numbers"),
        ([], [{**chart, "values": "C2:C3", "labels": "A2:A4"}], "3 labels for 2 values"),
        ([], [{**chart, "type": "radar", "values": "C2:C3"}], "type must be"),
        ([], [{"sheet": "Costs", "old": "Sales", "delete": True}], "Its charts: 1. column chart"),
        ([], [], "Give formats"),
    ):
        with pytest.raises(FileToolError, match=why):
            await fmt(tmp_path, *formats, charts=charts)
    assert path.read_bytes() == before


async def test_a_column_setting_for_several_is_split(tmp_path: Path) -> None:
    w = Workbook()
    w.active.append([1, 2, 3, 4])
    w.save(tmp_path / "a.xlsx")
    raw = (tmp_path / "a.xlsx").read_bytes()
    z = zipfile.ZipFile(io.BytesIO(raw))
    with zipfile.ZipFile(tmp_path / "a.xlsx", "w") as new:
        for n in z.namelist():
            data = z.read(n)
            if n.endswith("sheet1.xml"):
                cols = b'<cols><col min="1" max="4" width="30" customWidth="1"/></cols><sheetData>'
                data = data.replace(b"<sheetData>", cols)
            new.writestr(n, data)
    await fmt(tmp_path, {"sheet": "Sheet", "range": "B", "width": 5})
    cols = zipfile.ZipFile(tmp_path / "a.xlsx").read("xl/worksheets/sheet1.xml").decode()
    found = [p.split('"')[0:6:1] for p in cols.split("<col ")[1:]]
    assert [(p[1], p[3], p[5]) for p in found] == [
        ("1", "1", "30"),
        ("2", "2", "5"),
        ("3", "4", "30"),
    ]


async def test_the_preview_shows_looks(tmp_path: Path) -> None:
    make(tmp_path / "a.xlsx")
    await fmt(tmp_path, {"sheet": "Costs", "range": "A1", "bold": True, "color": "red"})
    html = document_view._workbook((tmp_path / "a.xlsx").read_bytes())
    assert '<td style="font-weight:600;color:#C00000">Day</td>' in html
    assert "background:#FFFF00;color:#000" in html
