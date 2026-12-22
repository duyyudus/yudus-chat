"""calc.py: formulas' results. What is here was compared with LibreOffice; see docs/LOG.md."""

from __future__ import annotations

import datetime as dt
import io
import time
from typing import Any

import pytest
from openpyxl import Workbook

from yudus_chat import calc, documents
from yudus_chat.calc import ExcelError, Formula

DATA: list[list[Any]] = [
    ["Day", "Who", "Amount", "Rate"],
    [dt.date(2026, 1, 31), "Ana", 100.5, 0.2],
    [dt.date(2026, 2, 10), "ben", 50, 0.1],
    [dt.date(2026, 2, 28), "Ana", None, 0.3],
    [dt.date(2026, 3, 1), "12", -20, None],
]


def grid(rows: list[list[Any]]) -> dict[tuple[int, int], Any]:
    return {
        (r, c): Formula(v) if isinstance(v, str) and v[:1] == "=" else v
        for r, row in enumerate(rows, 1)
        for c, v in enumerate(row, 1)
        if v is not None
    }


def result(formula: str) -> Any:
    out = calc.calculate({"Data": grid(DATA), "S": {(1, 1): Formula(formula)}})
    got = out.get(("S", 1, 1), "none")
    return got.code if isinstance(got, ExcelError) else got


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("=SUM(Data!C2:C5)", 130.5),
        ("=SUM(Data!C:C)", 130.5),
        ("=-2^2", 4),
        ("=2^3^2", 64),
        ("=1-0.9-0.1", pytest.approx(0, abs=1e-15)),
        ("=0.1+0.2=0.3", True),
        ("=50%*8", 4),
        ('="5"+1', 6),
        ('="a"+1', "#VALUE!"),
        ("=1/0", "#DIV/0!"),
        ('=IFERROR(1/0,"x")', "x"),
        ("=ROUND(1.005,2)", 1.01),
        ("=ROUND(-2.5,0)", -3),
        ("=MOD(-7,3)", 2),
        ('=COUNTIF(Data!B2:B5,"a*")', 2),
        ("=COUNTIF(Data!B2:B5,12)", 1),
        ('=SUMIFS(Data!C:C,Data!A:A,">="&DATE(2026,2,1),Data!B:B,"BEN")', 50),
        ("=SUMPRODUCT((MONTH(Data!A2:A5)=2)*Data!D2:D5)", pytest.approx(0.4)),
        ('=VLOOKUP("Ben",Data!B2:D5,2,FALSE)', 50),
        ('=VLOOKUP("Zoe",Data!B2:D5,2,FALSE)', "#N/A"),
        ("=INDEX(Data!B2:B5,MATCH(MAX(Data!C2:C5),Data!C2:C5,0))", "Ana"),
        ('=_xlfn.XLOOKUP("x",Data!B2:B5,Data!C2:C5,"no")', "no"),
        ("=Data!A3-Data!A2", 10),
        ("=EOMONTH(Data!A2,1)", 46081),
        ('=TEXT(Data!A2,"mmm yyyy")', "Jan 2026"),
        ("=ROUND(PMT(6.4%/12,12,-7300),2)", 629.63),
        ('=IF(Data!C9="","empty",1)', "empty"),
        # No guessing: not known, in another language's style, or not in order.
        ('=INDIRECT("A1")', "none"),
        ('="1,234"+1', "none"),
        ("=MATCH(5,{1,9,3},1)", "none"),
        ("=Data!A2:A5*2", "none"),
        ("=SomeName*2", "none"),
        ("=A1+1", "none"),  # itself
        ('=IFERROR(INDIRECT("A1"),0)', "none"),
    ],
)
def test_results(formula: str, expected: Any) -> None:
    assert result(formula) == expected


def test_chains_circles_and_what_depends_on_an_unknown() -> None:
    rows: list[list[Any]] = [[1.0]] + [[f"=A{i}+1"] for i in range(1, 5000)]
    out = calc.calculate({"S": grid([[f"=A{5000}"], *rows[1:]]), "T": grid(rows[::1])})
    assert out["T", 5000, 1] == 5000
    assert not any(s == "S" for s, _, _ in out)  # a circle of 5,000 cells
    out = calc.calculate({"S": grid([["=RAND()", "=A1*2", "=SUM(A1:B1)", "=1+1"]])})
    assert out == {("S", 1, 4): 2}


def test_a_hostile_workbook_takes_no_longer_than_allowed() -> None:
    n = 3000
    rows = [[float(i), f"=SUMPRODUCT((A1:A{n}>A{i + 1})*(A1:A{n}<9))"] for i in range(n)]
    rows[0].append('=REPT(REPT("x",32000),32000)')
    rows[1].append("=9^9^9^9")
    rows[2].append("=" + "(" * 5000 + "1" + ")" * 5000)
    rows[3].append("=SUMPRODUCT(A1:A3000*A1:XFD1)")
    start = time.monotonic()
    calc.calculate({"S": grid(rows)}, seconds=1)
    assert time.monotonic() - start < 3


def test_a_file_without_results_is_read_with_them() -> None:
    w = Workbook()
    ws = w.active
    for row in ([dt.date(2026, 1, 31), "=A1+1"], [0.5, "=A2/4"], [3, '=INDIRECT("A1")']):
        ws.append(row)
    ws["B2"].number_format = "0.0%"
    ws["C1"] = "=NA()"
    out = io.BytesIO()
    w.save(out)
    text = documents.extract("a.xlsx", out.getvalue())
    assert "| 1 | 2026-01-31 | 2026-02-01 | #N/A |" in text
    assert "| 2 | 0.5 | 12.5% |" in text and '| 3 | 3 | =INDIRECT("A1") |' in text
    assert "B1 =A1+1" in text  # the formulas are still listed
