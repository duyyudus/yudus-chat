"""Calculates the formulas of a workbook, for files no spreadsheet program has calculated yet.

It knows the common functions and works as Excel does with them. What it doesn't know, or
isn't sure of, gets no result rather than a guess (`Unknown`), and so do the cells that depend on
it. An Excel error such as #DIV/0! is a result.

`calculate` takes every sheet's cells and returns the results of the formulas. Formulas can come
from any file, so the work is bounded: by time, and by the size of what a formula puts together.
"""

from __future__ import annotations

import calendar
import datetime as dt
import fnmatch
import math
import re
import statistics
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Any

MAX_ARRAY = 1_000_000
MAX_TEXT = 32_767

Cell = tuple[int, int]  # row, column


class Unknown(Exception):
    """It can't be said what Excel would give."""


class ExcelError(Exception):
    """#DIV/0! and the like. Raised by formulas, and kept as the value of a cell."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ExcelError) and other.code == self.code

    def __hash__(self) -> int:
        return hash(self.code)


class Formula(str):
    """A cell's formula, with its `=`."""

    __slots__ = ("array",)

    def __new__(cls, text: str, array: bool = False) -> Formula:
        self = super().__new__(cls, text)
        self.array = array
        return self


class Day(float):
    """A number that is a date, so its cell can be shown as one."""


class _Needs(Exception):
    def __init__(self, cells: list[tuple[str, int, int]]) -> None:
        self.cells = cells


@dataclass(slots=True, frozen=True)
class Ref:
    sheet: str
    r1: int
    c1: int
    r2: int
    c2: int


class Array(list[list[Any]]):
    """Rows of values worked out by a formula."""


DIV0, VALUE, NA, NUM, REF = "#DIV/0!", "#VALUE!", "#N/A", "#NUM!", "#REF!"
_EPOCH = dt.datetime(1899, 12, 30)


def serial(d: dt.date) -> Day:
    if not isinstance(d, dt.datetime):
        d = dt.datetime(d.year, d.month, d.day)
    delta = d - _EPOCH
    if delta.days < 61:  # Excel counts a 29 February 1900
        raise Unknown
    return Day(delta.days + (delta.seconds + delta.microseconds / 1e6) / 86400)


def to_date(n: float) -> dt.datetime:
    if n < 0:
        raise ExcelError(NUM)
    if n < 61:
        raise Unknown
    if n > 2_958_465:
        raise ExcelError(NUM)
    return _EPOCH + dt.timedelta(days=math.floor(n), seconds=round((n % 1) * 86400))


def calculate(
    sheets: dict[str, dict[Cell, Any]],
    seconds: float = 5,
    known: dict[tuple[str, int, int], Any] | None = None,
) -> dict[tuple[str, int, int], Any]:
    """Results by (sheet, row, column). Formulas without one aren't in it. `known` has results
    the file already holds."""
    return _Calculator(sheets, seconds, known or {}).run()


def evaluate(
    formulas: list[str],
    sheets: dict[str, dict[Cell, Any]],
    home: str | None,
    seconds: float = 5,
    known: dict[tuple[str, int, int], Any] | None = None,
) -> list[Any]:
    """Results of formulas that are in no cell, None where there is none. Cells without a sheet's
    name are on `home`."""
    asked = {(i, 1): Formula(f) for i, f in enumerate(formulas, 1)}
    calculator = _Calculator({_ASKED: asked, **sheets}, seconds, known or {}, home)
    found = calculator.run([_ASKED])
    return [found.get((_ASKED, i, 1)) for i in range(1, len(formulas) + 1)]


def as_result(v: Any) -> Any:
    """A saved result as `calculate` gives it: dates as numbers."""
    out = _Calculator.plain(v)
    return v if out is Unknown else out


def depending(
    sheets: dict[str, dict[Cell, Any]], changed: set[tuple[str, int, int]], seconds: float = 5
) -> set[tuple[str, int, int]] | None:
    """The formulas whose results can differ once these cells changed: those that use them, those
    that use those, and those it can't tell for. None if it takes too long."""
    deadline = time.monotonic() + seconds
    names = {n.lower(): n for n in sheets}
    single: dict[tuple[str, int, int], list[tuple[str, int, int]]] = {}
    wide: dict[str, list[tuple[Ref, tuple[str, int, int]]]] = {}
    out: set[tuple[str, int, int]] = set()
    for sheet, cells in sheets.items():
        for (r, c), v in cells.items():
            if not isinstance(v, Formula):
                continue
            if time.monotonic() > deadline:
                return None
            at = (sheet, r, c)
            if at in changed:
                out.add(at)
            try:
                refs = list(_references(_Parser(v).parse()))
            except Exception:
                out.add(at)
                continue
            for ref in refs:
                on = names.get(ref.sheet) if ref.sheet else sheet
                if on is None:
                    continue
                if (ref.r2 - ref.r1 + 1) * (ref.c2 - ref.c1 + 1) <= 50:
                    for i in range(ref.r1, ref.r2 + 1):
                        for k in range(ref.c1, ref.c2 + 1):
                            single.setdefault((on, i, k), []).append(at)
                else:
                    wide.setdefault(on, []).append((ref, at))
    todo = list(changed | out)
    while todo:
        if time.monotonic() > deadline:
            return None
        sheet, r, c = todo.pop()
        users = single.get((sheet, r, c), []) + [
            at for ref, at in wide.get(sheet, []) if ref.r1 <= r <= ref.r2 and ref.c1 <= c <= ref.c2
        ]
        for at in users:
            if at not in out:
                out.add(at)
                todo.append(at)
    return out


def references(formula: str) -> list[Ref]:
    """The cells a formula names; none if it can't be read."""
    try:
        return list(_references(_Parser(formula).parse()))
    except Exception:
        return []


# What these give depends on more than the cells they name.
_UNSTEADY = {"INDIRECT", "OFFSET", "TODAY", "NOW", "RAND", "RANDBETWEEN", "RANDARRAY", "CELL"}


def _references(node: Any) -> Iterator[Ref]:
    if node[0] == "ref":
        yield Ref(*node[1:])
    elif node[0] == "call":
        if node[1] in _UNSTEADY:
            raise Unknown
        for a in node[2]:
            yield from _references(a)
    elif node[0] in ("op", "neg", "percent"):
        for a in node[1:]:
            if isinstance(a, tuple):
                yield from _references(a)


def has_references(formula: str) -> bool:
    """Whether a formula uses cells."""
    from openpyxl.formula import Tokenizer

    return any(t.type == "OPERAND" and t.subtype == "RANGE" for t in Tokenizer(formula).items)


_ASKED = "\0"  # the sheet evaluate() puts its formulas on; no sheet can have this name


# --- reading a formula -------------------------------------------------------------------

_REF = re.compile(r"\$?([A-Z]{1,3})\$?([1-9]\d{0,6})(?::\$?([A-Z]{1,3})\$?([1-9]\d{0,6}))?", re.I)
_COLUMNS = re.compile(r"\$?([A-Z]{1,3}):\$?([A-Z]{1,3})", re.I)
_ROWS = re.compile(r"\$?([1-9]\d{0,6}):\$?([1-9]\d{0,6})")
_BINARY = {
    **{"=": 1, "<>": 1, "<": 1, ">": 1, "<=": 1, ">=": 1},
    **{"&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5},
}


def _column(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


class _Parser:
    """Tokens to a tree of tuples: ("value", v), ("ref", sheet, r1, c1, r2, c2), ("call", name,
    args), ("op", sign, a, b), ("neg", a), ("percent", a), ("array", rows), ("blank",)."""

    def __init__(self, text: str) -> None:
        from openpyxl.formula import Tokenizer

        self.tokens = [t for t in Tokenizer(text).items if t.type != "WHITE-SPACE"]
        self.at = 0
        self.depth = 0

    def parse(self) -> tuple[Any, ...]:
        tree = self.expression(0)
        if self.at != len(self.tokens):
            raise Unknown
        return tree

    def peek(self) -> Any:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def next(self) -> Any:
        t = self.peek()
        if t is None:
            raise Unknown
        self.at += 1
        return t

    def expression(self, least: int) -> tuple[Any, ...]:
        self.depth += 1
        if self.depth > 100:
            raise Unknown
        left = self.operand()
        while (t := self.peek()) is not None:
            if t.type == "OPERATOR-POSTFIX":
                self.at += 1
                left = ("percent", left)
                continue
            strength = _BINARY.get(t.value) if t.type == "OPERATOR-INFIX" else None
            if strength is None or strength <= least:
                break
            self.at += 1
            left = ("op", t.value, left, self.expression(strength))
        self.depth -= 1
        return left

    def operand(self) -> tuple[Any, ...]:
        t = self.next()
        if t.type == "OPERATOR-PREFIX":
            # Before ^ too: Excel's -2^2 is 4.
            inner = self.expression(5)
            return ("neg", inner) if t.value == "-" else inner
        if t.type == "PAREN" and t.subtype == "OPEN":
            inner = self.expression(0)
            self.close()
            return inner
        if t.type == "FUNC" and t.subtype == "OPEN":
            return self.call(t.value[:-1])
        if t.type == "ARRAY" and t.subtype == "OPEN":
            return self.array()
        if t.type != "OPERAND":
            raise Unknown
        if t.subtype == "NUMBER":
            return ("value", float(t.value))
        if t.subtype == "TEXT":
            return ("value", t.value[1:-1].replace('""', '"'))
        if t.subtype == "LOGICAL":
            return ("value", t.value.upper() == "TRUE")
        if t.subtype == "ERROR":
            return ("value", ExcelError(t.value.upper()))
        return self.reference(t.value)

    def close(self) -> None:
        if self.next().subtype != "CLOSE":
            raise Unknown

    def call(self, name: str) -> tuple[Any, ...]:
        name = name.upper().removeprefix("_XLFN.").removeprefix("_XLWS.")
        args: list[Any] = []
        t = self.peek()
        if t is not None and t.subtype == "CLOSE":
            self.at += 1
            return ("call", name, args)
        while True:
            t = self.peek()
            if t is not None and (t.type == "SEP" or t.subtype == "CLOSE"):
                args.append(("blank",))  # an argument left out: IF(A1,,2)
            else:
                args.append(self.expression(0))
            t = self.next()
            if t.subtype == "CLOSE":
                return ("call", name, args)
            if t.type != "SEP" or t.value != ",":
                raise Unknown

    def array(self) -> tuple[Any, ...]:
        rows: list[list[Any]] = [[]]
        while True:
            node = self.operand()
            if node[0] == "neg" and node[1][0] == "value":
                node = ("value", -node[1][1])
            if node[0] != "value":
                raise Unknown
            rows[-1].append(node[1])
            t = self.next()
            if t.subtype == "CLOSE":
                break
            if t.value == ";":
                rows.append([])
        if len({len(r) for r in rows}) != 1:
            raise Unknown
        return ("array", Array(rows))

    def reference(self, text: str) -> tuple[Any, ...]:
        sheet, _, place = text.rpartition("!")
        if sheet.startswith("'"):
            sheet = sheet[1:-1].replace("''", "'")
        if "[" in sheet or ":" in sheet:
            raise Unknown
        if m := _REF.fullmatch(place):
            c1, r1 = _column(m[1]), int(m[2])
            c2, r2 = (_column(m[3]), int(m[4])) if m[3] else (c1, r1)
        elif m := _COLUMNS.fullmatch(place):
            c1, c2, r1, r2 = _column(m[1]), _column(m[2]), 1, 1_048_576
        elif m := _ROWS.fullmatch(place):
            c1, c2, r1, r2 = 1, 16_384, int(m[1]), int(m[2])
        else:
            raise Unknown  # a name, or part of a table
        if max(c1, c2) > 16_384 or max(r1, r2) > 1_048_576:
            raise Unknown
        return ("ref", sheet.lower(), min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))


# --- values ------------------------------------------------------------------------------

_NUMERIC = re.compile(r"\s*[-+]?(\d+(\.\d*)?|\.\d+)(e[-+]?\d+)?(%?)\s*", re.I)


def _from_text(text: str) -> float | None:
    """The number a text stands for, None if it's none. Unknown where it depends on the
    computer's language."""
    if m := _NUMERIC.fullmatch(text):
        return float(text.strip().rstrip("%")) / (100 if m[4] else 1)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        try:
            return serial(dt.date.fromisoformat(text))
        except ValueError:
            return None
    if re.search(r"\d", text) and not re.search(r"[A-Za-z]{4,}|[_#@]", text):
        raise Unknown  # 1,234 or 3/4/2026 or $5
    return None


def number(v: Any) -> float:
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, int | float):
        return v
    if v is None:
        return 0.0
    if isinstance(v, ExcelError):
        raise v
    n = _from_text(v) if v else None
    if n is None:
        raise ExcelError(VALUE)
    return n


def text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int | float):
        if v == 0:
            return "0"
        if abs(v) >= 1e15 or abs(v) < 1e-9:
            raise Unknown  # Excel's own way of writing these
        return _digits(v)
    if isinstance(v, ExcelError):
        raise v
    return v


def _digits(v: float) -> str:
    s = f"{Decimal(f'{v:.15g}'):f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def logical(v: Any) -> bool:
    if isinstance(v, ExcelError):
        raise v
    if isinstance(v, str):
        if v.upper() in ("TRUE", "FALSE"):
            return v.upper() == "TRUE"
        raise ExcelError(VALUE)
    return bool(v)


def _same(a: float) -> float:
    return float(f"{a:.15g}")  # Excel compares 15 digits


def compare(a: Any, b: Any) -> int:
    """-1, 0 or 1. Numbers come before texts, and texts before TRUE and FALSE."""
    for v in (a, b):
        if isinstance(v, ExcelError):
            raise v
    if a is None:
        a = "" if isinstance(b, str) else False if isinstance(b, bool) else 0.0
    if b is None:
        b = "" if isinstance(a, str) else False if isinstance(a, bool) else 0.0

    def rank(v: Any) -> int:
        return 2 if isinstance(v, bool) else 1 if isinstance(v, str) else 0

    if rank(a) != rank(b):
        return -1 if rank(a) < rank(b) else 1
    if isinstance(a, str):
        a, b = a.lower(), b.lower()
        if a != b and not (a.isalnum() and b.isalnum() and (a + b).isascii()):
            # Signs or accents: they differ, but which comes first depends on the language.
            return _Differs(1)
    elif not isinstance(a, bool):
        a, b = _same(a), _same(b)
    return (a > b) - (a < b)


class _Differs(int):
    """Not equal, in an order that isn't known."""


def _operate(sign: str, a: Any, b: Any) -> Any:
    if sign == "&":
        out = text(a) + text(b)
        if len(out) > MAX_TEXT:
            raise ExcelError(VALUE)
        return out
    if sign in ("=", "<>", "<", ">", "<=", ">="):
        d = compare(a, b)
        if isinstance(d, _Differs) and sign not in ("=", "<>"):
            raise Unknown
        return {
            "=": d == 0,
            "<>": d != 0,
            "<": d < 0,
            ">": d > 0,
            "<=": d <= 0,
            ">=": d >= 0,
        }[sign]
    x, y = number(a), number(b)
    if sign in "+-":
        out = x + y if sign == "+" else x - y
        if out and abs(out) < 1e-15 * max(abs(x), abs(y)):
            out = 0.0
        if isinstance(x, Day) != isinstance(y, Day) and (sign == "+" or isinstance(x, Day)):
            return Day(out)
        return float(out)
    if sign == "*":
        return float(x) * float(y)
    if sign == "/":
        if y == 0:
            raise ExcelError(DIV0)
        return float(x) / float(y)
    return _power(x, y)


def _power(x: float, y: float) -> float:
    if x == 0 and y == 0:
        raise ExcelError(NUM)
    if x == 0 and y < 0:
        raise ExcelError(DIV0)
    out = float(x) ** float(y)
    if isinstance(out, complex):
        raise ExcelError(NUM)
    return out


def _clean(v: Any) -> Any:
    if isinstance(v, float) and (v != v or v in (math.inf, -math.inf)):
        raise ExcelError(NUM)
    return v


# --- functions of plain values ------------------------------------------------------------


def _round(mode: str) -> Callable[..., float]:
    def run(x: Any, digits: Any = 0.0) -> float:
        n, places = number(x), int(number(digits))
        if abs(places) > 300:
            raise Unknown
        exact = Decimal(f"{n:.15g}").scaleb(places).to_integral_value(rounding=mode)
        return float(exact.scaleb(-places))

    return run


def _to_step(mode: str) -> Callable[..., float]:
    def run(x: Any, step: Any) -> float:
        n, s = number(x), number(step)
        if n == 0 or s == 0:
            if n and mode == ROUND_FLOOR:
                raise ExcelError(DIV0)
            return 0.0
        if n > 0 > s:
            raise ExcelError(NUM)
        if n < 0:  # Excel and LibreOffice have several variants
            raise Unknown
        d = Decimal(f"{s:.15g}")
        return float((Decimal(f"{n:.15g}") / d).to_integral_value(rounding=mode) * d)

    return run


def _mod(x: Any, y: Any) -> float:
    a, b = number(x), number(y)
    if b == 0:
        raise ExcelError(DIV0)
    return float(a - b * math.floor(a / b))


def _sqrt(x: Any) -> float:
    n = number(x)
    if n < 0:
        raise ExcelError(NUM)
    return math.sqrt(n)


def _log(x: Any, base: Any = 10.0) -> float:
    n, b = number(x), number(base)
    if n <= 0 or b <= 0:
        raise ExcelError(NUM)
    if b == 1:
        raise ExcelError(DIV0)
    return math.log10(n) if b == 10 else math.log(n) / math.log(b)


def _ln(x: Any) -> float:
    return _log(x, math.e)


def _count_arg(n: Any, least: int = 0) -> int:
    out = math.floor(number(n))
    if out < least:
        raise ExcelError(VALUE)
    return out


def _left(s: Any, n: Any = 1.0) -> str:
    return text(s)[: _count_arg(n)]


def _right(s: Any, n: Any = 1.0) -> str:
    k = _count_arg(n)
    return text(s)[-k:] if k else ""


def _mid(s: Any, start: Any, n: Any) -> str:
    at = _count_arg(start, 1) - 1
    return text(s)[at : at + _count_arg(n)]


def _find(what: Any, within: Any, start: Any = 1.0) -> float:
    at = text(within).find(text(what), _count_arg(start, 1) - 1)
    if at < 0:
        raise ExcelError(VALUE)
    return float(at + 1)


def _search(what: Any, within: Any, start: Any = 1.0) -> float:
    if re.search(r"[*?~]", text(what)):
        raise Unknown
    return _find(text(what).lower(), text(within).lower(), start)


def _substitute(s: Any, old: Any, new: Any, nth: Any = None) -> str:
    if nth is not None:
        raise Unknown
    return text(s).replace(text(old), text(new)) if text(old) else text(s)


def _rept(s: Any, n: Any) -> str:
    k = _count_arg(n)
    if len(text(s)) * k > MAX_TEXT:
        raise ExcelError(VALUE)
    return text(s) * k


def _value(v: Any) -> float:
    if isinstance(v, bool):
        raise ExcelError(VALUE)
    return number(v)


def _text(v: Any, pattern: Any) -> str:
    p = text(pattern)
    if isinstance(v, str) and _from_text(v) is None:
        return v
    n = number(v)
    if m := re.fullmatch(r"(#,##)?0(?:\.(0+))?(%?)", p):
        places = len(m[2] or "")
        rounded = _round(ROUND_HALF_UP)(n * 100 if m[3] else n, float(places))
        return f"{rounded + 0.0:{',' if m[1] else ''}.{places}f}{m[3]}"
    parts = re.findall(r"y+|m+|d+|[-/. ]", p.lower())
    if parts and "".join(parts) == p.lower():
        d = to_date(n)
        forms = {"yyyy": "%Y", "yy": "%y", "mm": "%m", "dd": "%d"}
        out = []
        for part in parts:
            if part in forms:
                out.append(d.strftime(forms[part]))
            elif part in ("m", "d"):
                out.append(str(d.month if part == "m" else d.day))
            elif part in ("mmm", "mmmm"):
                names = calendar.month_abbr if part == "mmm" else calendar.month_name
                out.append(names[d.month])
            elif part[0] in "ymd":
                raise Unknown
            else:
                out.append(part)
        return "".join(out)
    raise Unknown


def _date(y: Any, m: Any, d: Any) -> Day:
    year, month, day = (math.floor(number(v)) for v in (y, m, d))
    if 0 <= year < 1900:
        year += 1900
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    try:
        return serial(dt.datetime(year, month, 1) + dt.timedelta(days=day - 1))
    except (ValueError, OverflowError):
        raise ExcelError(NUM) from None


def _months_on(v: Any, n: Any, end: bool) -> Day:
    d = to_date(number(v))
    month = d.month - 1 + math.trunc(number(n))
    year, month = d.year + month // 12, month % 12 + 1
    if not 1900 <= year <= 9999:
        raise ExcelError(NUM)
    last = calendar.monthrange(year, month)[1]
    return serial(dt.datetime(year, month, last if end else min(d.day, last)))


def _weekday(v: Any, kind: Any = 1.0) -> float:
    day, k = to_date(number(v)).weekday(), number(kind)
    if k == 1:
        return float((day + 1) % 7 + 1)
    if k in (2, 11):
        return float(day + 1)
    if k == 3:
        return float(day)
    raise Unknown


def _datedif(a: Any, b: Any, unit: Any) -> float:
    x, y, u = to_date(number(a)), to_date(number(b)), text(unit).upper()
    if x > y:
        raise ExcelError(NUM)
    if u == "D":
        return float((y.date() - x.date()).days)
    months = (y.year - x.year) * 12 + y.month - x.month - (y.day < x.day)
    if u == "M":
        return float(months)
    if u == "Y":
        return float(months // 12)
    raise Unknown


def _payment(rate: Any, n: Any, pv: Any, fv: Any = 0.0, due: Any = 0.0) -> float:
    r, n, pv, fv = (number(v) for v in (rate, n, pv, fv))
    if n == 0:
        raise ExcelError(NUM)
    if r == 0:
        return -(pv + fv) / n
    grown = _power(1 + r, n)
    out = -(pv * grown + fv) * r / (grown - 1)
    return out / (1 + r) if logical(due) else out


def _future(rate: Any, n: Any, pmt: Any, pv: Any = 0.0, due: Any = 0.0) -> float:
    r, n, pmt, pv = (number(v) for v in (rate, n, pmt, pv))
    if r == 0:
        return -(pv + pmt * n)
    grown = _power(1 + r, n)
    return -(pv * grown + pmt * (1 + r * logical(due)) * (grown - 1) / r)


def _present(rate: Any, n: Any, pmt: Any, fv: Any = 0.0, due: Any = 0.0) -> float:
    r, n, pmt, fv = (number(v) for v in (rate, n, pmt, fv))
    if r == 0:
        return -(fv + pmt * n)
    grown = _power(1 + r, n)
    return -(fv + pmt * (1 + r * logical(due)) * (grown - 1) / r) / grown


def _periods(rate: Any, pmt: Any, pv: Any, fv: Any = 0.0) -> float:
    r, pmt, pv, fv = (number(v) for v in (rate, pmt, pv, fv))
    if r == 0:
        if pmt == 0:
            raise ExcelError(NUM)
        return -(pv + fv) / pmt
    try:
        return math.log((pmt - fv * r) / (pmt + pv * r)) / math.log(1 + r)
    except (ValueError, ZeroDivisionError):
        raise ExcelError(NUM) from None


def _interest(rate: Any, per: Any, n: Any, pv: Any, fv: Any = 0.0) -> float:
    k = number(per)
    if not 1 <= k <= number(n):
        raise ExcelError(NUM)
    return _future(rate, k - 1, _payment(rate, n, pv, fv), pv) * number(rate)


def _principal(rate: Any, per: Any, n: Any, pv: Any, fv: Any = 0.0) -> float:
    return _payment(rate, n, pv, fv) - _interest(rate, per, n, pv, fv)


def _no_error(v: Any) -> Any:
    if isinstance(v, ExcelError):
        raise v
    return v


def _whole(v: Any) -> float:
    return float(math.floor(number(v)))


# Arguments are single values. Inside SUMPRODUCT they also work on ranges, cell by cell.
_PLAIN: dict[str, Callable[..., Any]] = {
    "ABS": lambda x: abs(number(x)),
    "INT": _whole,
    "TRUNC": _round(ROUND_DOWN),
    "ROUND": _round(ROUND_HALF_UP),
    "ROUNDUP": _round(ROUND_UP),
    "ROUNDDOWN": _round(ROUND_DOWN),
    "CEILING": _to_step(ROUND_CEILING),
    "FLOOR": _to_step(ROUND_FLOOR),
    "MROUND": _to_step(ROUND_HALF_UP),
    "MOD": _mod,
    "SIGN": lambda x: float((number(x) > 0) - (number(x) < 0)),
    "SQRT": _sqrt,
    "POWER": lambda x, y: _power(number(x), number(y)),
    "EXP": lambda x: math.exp(number(x)),
    "LN": _ln,
    "LOG": _log,
    "LOG10": _log,
    "PI": lambda: math.pi,
    "NOT": lambda v: not logical(v),
    "TRUE": lambda: True,
    "FALSE": lambda: False,
    "LEFT": _left,
    "RIGHT": _right,
    "MID": _mid,
    "LEN": lambda s: float(len(text(s))),
    "TRIM": lambda s: re.sub(" +", " ", text(s)).strip(" "),
    "UPPER": lambda s: text(s).upper(),
    "LOWER": lambda s: text(s).lower(),
    "SUBSTITUTE": _substitute,
    "FIND": _find,
    "SEARCH": _search,
    "REPT": _rept,
    "EXACT": lambda a, b: text(a) == text(b),
    "VALUE": _value,
    "TEXT": _text,
    "DATE": _date,
    "YEAR": lambda v: float(to_date(number(v)).year),
    "MONTH": lambda v: float(to_date(number(v)).month),
    "DAY": lambda v: float(to_date(number(v)).day),
    "EDATE": lambda v, n: _months_on(v, n, False),
    "EOMONTH": lambda v, n: _months_on(v, n, True),
    "WEEKDAY": _weekday,
    "DAYS": lambda end, start: float(math.floor(number(end)) - math.floor(number(start))),
    "DATEDIF": _datedif,
    "TODAY": lambda: serial(dt.date.today()),
    "NOW": lambda: serial(dt.datetime.now()),
    "PMT": _payment,
    "FV": _future,
    "PV": _present,
    "NPER": _periods,
    "IPMT": _interest,
    "PPMT": _principal,
    "NA": lambda: ExcelError(NA),
    "ISBLANK": lambda v: v is None,
    "ISNUMBER": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "ISTEXT": lambda v: isinstance(v, str),
    "ISERROR": lambda v: isinstance(v, ExcelError),
    "ISNA": lambda v: v == ExcelError(NA),
}
_TAKE_ERRORS = {"ISERROR", "ISNA", "ISNUMBER", "ISTEXT", "ISBLANK"}


# --- functions of many values --------------------------------------------------------------


def _some(xs: list[float], code: str = NUM) -> list[float]:
    if not xs:
        raise ExcelError(code)
    return xs


def _mean(xs: list[float]) -> float:
    return math.fsum(_some(xs, DIV0)) / len(xs)


def _spread(xs: list[float], sample: bool, root: bool) -> float:
    if len(xs) <= sample:
        raise ExcelError(DIV0)
    out = statistics.variance(xs) if sample else statistics.pvariance(xs)
    return math.sqrt(out) if root else out


def _product(xs: list[float]) -> float:
    return math.prod(xs) if xs else 0.0


_MANY: dict[str, Callable[[list[float]], float]] = {
    "SUM": lambda xs: math.fsum(xs),
    "PRODUCT": _product,
    "AVERAGE": _mean,
    "MIN": lambda xs: min(xs) if xs else 0.0,
    "MAX": lambda xs: max(xs) if xs else 0.0,
    "MEDIAN": lambda xs: statistics.median(_some(xs)),
    "STDEV": lambda xs: _spread(xs, True, True),
    "STDEV.S": lambda xs: _spread(xs, True, True),
    "STDEV.P": lambda xs: _spread(xs, False, True),
    "STDEVP": lambda xs: _spread(xs, False, True),
    "VAR": lambda xs: _spread(xs, True, False),
    "VAR.S": lambda xs: _spread(xs, True, False),
    "VAR.P": lambda xs: _spread(xs, False, False),
    "VARP": lambda xs: _spread(xs, False, False),
}
_SUBTOTALS = {
    **{1: "AVERAGE", 2: "COUNT", 3: "COUNTA", 4: "MAX", 5: "MIN", 6: "PRODUCT"},
    **{7: "STDEV", 8: "STDEVP", 9: "SUM"},
}


def _percentile(xs: list[float], k: float) -> float:
    xs = sorted(_some(xs))
    if not 0 <= k <= 1:
        raise ExcelError(NUM)
    at = k * (len(xs) - 1)
    low = math.floor(at)
    high = min(low + 1, len(xs) - 1)
    return float(xs[low] + (xs[high] - xs[low]) * (at - low))


def _pattern(s: str) -> re.Pattern[str] | None:
    """A text with * or ? as a pattern, None if it has none."""
    if "~" in s:
        raise Unknown
    if "*" not in s and "?" not in s:
        return None
    return re.compile(fnmatch.translate(s.lower().replace("[", "[[]")), re.S)


def _criterion(v: Any) -> Callable[[Any], bool]:
    """What COUNTIF and its relatives test a cell with: 5, "x*", ">=5"."""
    if isinstance(v, ExcelError):
        return lambda x: x == v
    if v is None:
        v = 0.0
    if not isinstance(v, str):
        return lambda x: (type(x) is type(v) and x == v) or _is_equal_number(x, v)
    m = re.match(r"<>|<=|>=|=|<|>", v)
    sign, rest = (m[0], v[m.end() :]) if m else ("=", v)
    if rest.upper() in ("TRUE", "FALSE"):
        raise Unknown
    n = _from_text(rest) if rest else None
    if sign in ("=", "<>"):
        if n is not None:
            test = lambda x: _is_equal_number(x, n)  # noqa: E731
        elif not rest:
            # "=" finds only empty cells, "" also empty texts.
            test = lambda x: x is None or (not m and x == "")  # noqa: E731
        elif p := _pattern(rest):
            test = lambda x: isinstance(x, str) and p.match(x.lower()) is not None  # noqa: E731
        else:
            low = rest.lower()
            test = lambda x: isinstance(x, str) and x.lower() == low  # noqa: E731
        return test if sign == "=" else lambda x: not test(x)
    if n is None:
        raise Unknown  # an order of texts

    def ordered(x: Any) -> bool:
        if isinstance(x, bool) or not isinstance(x, int | float):
            return False
        return bool(_operate(sign, x, n))

    return ordered


def _is_equal_number(x: Any, n: Any) -> bool:
    if isinstance(x, bool) or isinstance(n, bool):
        return x is n
    if isinstance(x, str):
        try:
            x = _from_text(x)
        except Unknown:
            return False
    return isinstance(x, int | float) and _same(x) == _same(n)


# --- the calculator ------------------------------------------------------------------------


class _Calculator:
    def __init__(
        self,
        sheets: dict[str, dict[Cell, Any]],
        seconds: float,
        known: dict[tuple[str, int, int], Any],
        home: str | None = None,
    ) -> None:
        self.home = home.lower() if home else None
        self.names = {n.lower(): n for n in sheets}
        self.cells = {n.lower(): cells for n, cells in sheets.items()}
        self.size = {
            n: (max((r for r, _ in c), default=0), max((k for _, k in c), default=0))
            for n, c in self.cells.items()
        }
        self.deadline = time.monotonic() + seconds
        self.done: dict[tuple[str, int, int], Any] = {
            (n.lower(), r, c): self.plain(v) for (n, r, c), v in known.items()
        }
        self.given = set(self.done)
        self.trees: dict[str, Any] = {}
        self.ranges: dict[Ref, list[list[Any]]] = {}
        self.kept = 0
        self.here = ("", 0, 0)

    def run(self, only: list[str] | None = None) -> dict[tuple[str, int, int], Any]:
        """The formulas' results: all, or those of some sheets and what they need."""
        try:
            for sheet in only or self.cells:
                cells = self.cells[sheet]
                for (r, c), v in cells.items():
                    if isinstance(v, Formula):
                        self.settle((sheet, r, c))
        except TimeoutError:
            pass
        return {
            (self.names[s], r, c): v
            for (s, r, c), v in self.done.items()
            if v is not Unknown and (s, r, c) not in self.given
        }

    def settle(self, first: tuple[str, int, int]) -> None:
        """Work out a cell, after the cells it needs. A list instead of recursion: a running
        total can be thousands of cells deep."""
        stack = [first]
        begun = set()  # cells that wait for others
        while stack:
            at = stack[-1]
            if at in self.done:
                begun.discard(stack.pop())
                continue
            try:
                self.done[at] = self.result(at)
            except _Needs as needs:
                begun.add(at)
                if any(c in begun for c in needs.cells):  # it depends on itself
                    self.done[at] = Unknown
                else:
                    stack += needs.cells

    def result(self, at: tuple[str, int, int]) -> Any:
        self.tick()
        self.here = at
        formula = self.cells[at[0]][at[1:]]
        try:
            if formula not in self.trees:
                self.trees[formula] = _Parser(formula).parse()
            v = self.one(self.eval(self.trees[formula], formula.array), formula.array)
            return 0.0 if v is None else _clean(v)
        except ExcelError as exc:
            return exc
        except (OverflowError, ZeroDivisionError):
            return ExcelError(NUM)
        except (_Needs, TimeoutError):
            raise
        except Exception:  # Unknown, or a formula it can't read
            return Unknown

    def tick(self) -> None:
        if time.monotonic() > self.deadline:
            raise TimeoutError

    @staticmethod
    def plain(v: Any) -> Any:
        """A cell's value as formulas see it."""
        if isinstance(v, dt.datetime | dt.date):
            try:
                return serial(v.replace(tzinfo=None) if isinstance(v, dt.datetime) else v)
            except Unknown:
                return Unknown
        if isinstance(v, dt.time):
            return (v.hour * 3600 + v.minute * 60 + v.second) / 86400
        if isinstance(v, dt.timedelta):
            return v.total_seconds() / 86400
        return v

    # Reading cells

    def rows(self, ref: Ref) -> list[list[Any]]:
        """A range's values, up to the last cell the sheet uses."""
        if ref in self.ranges:
            return self.ranges[ref]
        self.tick()
        cells = self.cells.get(ref.sheet)
        if cells is None:
            raise ExcelError(REF)
        height, width = self.size[ref.sheet]
        r2 = max(min(ref.r2, height), ref.r1)
        c2 = max(min(ref.c2, width), ref.c1)
        if (r2 - ref.r1 + 1) * (c2 - ref.c1 + 1) > MAX_ARRAY:
            raise Unknown
        out: list[list[Any]] = []
        needs = []
        unknown = False
        for r in range(ref.r1, r2 + 1):
            row = []
            for c in range(ref.c1, c2 + 1):
                v = cells.get((r, c))
                if isinstance(v, Formula):
                    at = (ref.sheet, r, c)
                    if at not in self.done:
                        needs.append(at)
                        continue
                    v = self.done[at]
                    unknown |= v is Unknown
                elif v is not None:
                    v = self.plain(v)
                    unknown |= v is Unknown
                row.append(v)
            out.append(row)
        if needs:
            raise _Needs(needs)
        if unknown:
            raise Unknown
        self.kept += len(out) * len(out[0])
        if self.kept > 2 * MAX_ARRAY:
            self.ranges.clear()
            self.kept = 0
        self.ranges[ref] = out
        return out

    def one(self, v: Any, array: bool = False) -> Any:
        """A single value. What a range gives where one is wanted depends on where it stands."""
        if isinstance(v, Ref):
            if (v.r1, v.c1) != (v.r2, v.c2) and not array:
                raise Unknown
            return self.rows(Ref(v.sheet, v.r1, v.c1, v.r1, v.c1))[0][0]
        if isinstance(v, Array):
            if not array and (len(v) > 1 or len(v[0]) > 1):
                raise Unknown
            return v[0][0]
        return v

    def grid(self, v: Any) -> list[list[Any]]:
        if isinstance(v, Ref):
            return self.rows(v)
        return v if isinstance(v, Array) else [[v]]

    # Working out

    def eval(self, node: tuple[Any, ...], array: bool) -> Any:
        kind = node[0]
        if kind == "value" or kind == "array":
            return node[1]
        if kind == "blank":
            return None
        if kind == "ref":
            sheet = node[1] or (self.home if self.here[0] == _ASKED else self.here[0])
            return Ref(sheet or "", *node[2:])
        if kind == "op":
            sign = node[1]
            a, b = self.eval(node[2], array), self.eval(node[3], array)
            return self.each(lambda x, y: _clean(_operate(sign, x, y)), [a, b], array)
        if kind == "neg":
            return self.each(lambda x: -number(x), [self.eval(node[1], array)], array)
        if kind == "percent":
            return self.each(lambda x: number(x) / 100, [self.eval(node[1], array)], array)
        _, name, args = node
        if name in _PLAIN:
            f = _PLAIN[name]
            if name not in _TAKE_ERRORS:
                f = _checked(f)
            values = []
            for a in args:
                try:
                    values.append(self.eval(a, array))
                except ExcelError as exc:
                    values.append(exc)
            return self.each(f, values, array)
        if name in _MANY:
            return _MANY[name](list(self.numbers(args, array)))
        run = getattr(self, "f_" + name.lower().replace(".", "_"), None)
        if run is None:
            raise Unknown
        return run(args, array)

    def each(self, f: Callable[..., Any], values: list[Any], array: bool) -> Any:
        """f of the values; of every cell in turn where some are ranges and that is allowed."""
        if not array:
            return f(*(self.one(v) for v in values))
        grids = [self.grid(v) for v in values]
        height = max((len(g) for g in grids), default=1)
        width = max((len(g[0]) for g in grids), default=1)
        if height == width == 1:
            return f(*(g[0][0] for g in grids))
        if height * width > MAX_ARRAY:
            raise Unknown
        for g in grids:
            if len(g) not in (1, height) or len(g[0]) not in (1, width):
                raise Unknown
        out = Array()
        for r in range(height):
            self.tick()
            row = []
            for c in range(width):
                at = (g[r if len(g) > 1 else 0][c if len(g[0]) > 1 else 0] for g in grids)
                try:
                    row.append(f(*at))
                except ExcelError as exc:
                    row.append(exc)
            out.append(row)
        return out

    def value(self, args: list[Any], i: int, default: Any = None) -> Any:
        if i >= len(args) or args[i] == ("blank",):
            return default
        return _no_error(self.one(self.eval(args[i], False)))

    def need(self, args: list[Any], least: int, most: int) -> None:
        if not least <= len(args) <= most:
            raise Unknown

    def numbers(self, args: list[Any], array: bool = False) -> Iterator[float]:
        """The numbers in the arguments. In ranges, texts and TRUE don't count."""
        for a in args:
            v = self.eval(a, array)
            if isinstance(v, Ref | Array):
                for row in self.grid(v):
                    for x in row:
                        if isinstance(x, ExcelError):
                            raise x
                        if isinstance(x, int | float) and not isinstance(x, bool):
                            yield x
            else:
                yield number(v)

    def values(self, args: list[Any]) -> Iterator[Any]:
        for a in args:
            for row in self.grid(self.eval(a, False)):
                yield from row

    def ref(self, args: list[Any], i: int) -> Ref:
        v = self.eval(args[i], False)
        if not isinstance(v, Ref):
            raise Unknown
        return v

    # Counting and adding with conditions

    def f_count(self, args: list[Any], array: bool) -> float:
        n = 0
        for a in args:
            v = self.eval(a, False)
            if not isinstance(v, Ref | Array):
                raise Unknown
            n += sum(
                isinstance(x, int | float) and not isinstance(x, bool)
                for row in self.grid(v)
                for x in row
            )
        return float(n)

    def f_counta(self, args: list[Any], array: bool) -> float:
        return float(sum(v is not None for v in self.values(args)))

    def f_countblank(self, args: list[Any], array: bool) -> float:
        self.need(args, 1, 1)
        ref = self.ref(args, 0)
        full = sum(v is not None and v != "" for row in self.rows(ref) for v in row)
        return float((ref.r2 - ref.r1 + 1) * (ref.c2 - ref.c1 + 1) - full)

    def f_subtotal(self, args: list[Any], array: bool) -> float:
        kind = int(number(self.value(args, 0)))
        refs = [self.ref(args, i) for i in range(1, len(args))]
        for ref in refs:  # other subtotals are left out, which matters only if there are some
            cells = self.cells.get(ref.sheet, {})
            if any(
                isinstance(v, Formula)
                and "SUBTOTAL" in v.upper()
                and ref.r1 <= r <= ref.r2
                and ref.c1 <= c <= ref.c2
                for (r, c), v in cells.items()
            ):
                raise Unknown
        name = _SUBTOTALS.get(kind % 100)
        if name is None or kind not in (kind % 100, 100 + kind % 100):
            raise Unknown
        if name in _MANY:
            return _MANY[name](list(self.numbers(args[1:])))
        return self.f_count(args[1:], array) if name == "COUNT" else self.f_counta(args[1:], array)

    def matches(self, args: list[Any], target: Ref | None = None) -> tuple[Ref, Iterator[Cell]]:
        """The first range, and the places (from its corner) where every condition holds."""
        if not args or len(args) % 2:
            raise Unknown
        ranges, tests = [], []
        for i in range(0, len(args), 2):
            ranges.append(self.ref(args, i))
            v = self.one(self.eval(args[i + 1], False))
            tests.append(_criterion(v))
        shape = {(r.r2 - r.r1, r.c2 - r.c1) for r in ranges}
        if len(shape) > 1:
            raise ExcelError(VALUE)
        grids = [self.rows(r) for r in ranges]

        def found() -> Iterator[Cell]:
            height, width = max(len(g) for g in grids), max(len(g[0]) for g in grids)
            for r in range(height):
                if r % 500 == 0:
                    self.tick()
                for c in range(width):
                    if all(
                        t(g[r][c] if r < len(g) and c < len(g[0]) else None)
                        for g, t in zip(grids, tests, strict=True)
                    ):
                        yield r, c

        # Past a sheet's last used cell a range is empty, and an empty cell can meet a condition.
        # That adds nothing to a sum over the same sheet, but it does to a count.
        first = ranges[0]
        whole = first.r2 - first.r1 < len(grids[0]) and first.c2 - first.c1 < len(grids[0][0])
        same = target is not None and all(r.sheet == target.sheet for r in ranges)
        if not whole and not same and all(t(None) for t in tests):
            raise Unknown
        return ranges[0], found()

    def chosen(self, target: Ref, conditions: list[Any], same_shape: bool) -> list[float]:
        first, places = self.matches(conditions, target)
        if (first.r2 - first.r1, first.c2 - first.c1) != (
            target.r2 - target.r1,
            target.c2 - target.c1,
        ):
            if same_shape:
                raise ExcelError(VALUE)
            # SUMIF takes a range of the conditions' size from its corner.
            target = Ref(
                target.sheet,
                target.r1,
                target.c1,
                target.r1 + first.r2 - first.r1,
                target.c1 + first.c2 - first.c1,
            )
        grid = self.rows(target)
        out = []
        for r, c in places:
            v = grid[r][c] if r < len(grid) and c < len(grid[0]) else None
            if isinstance(v, ExcelError):
                raise v
            if isinstance(v, int | float) and not isinstance(v, bool):
                out.append(v)
        return out

    def f_countif(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 2)
        return float(sum(1 for _ in self.matches(args)[1]))

    def f_countifs(self, args: list[Any], array: bool) -> float:
        return float(sum(1 for _ in self.matches(args)[1]))

    def f_sumif(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 3)
        return math.fsum(self.chosen(self.ref(args, 2 if len(args) > 2 else 0), args[:2], False))

    def f_averageif(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 3)
        return _mean(self.chosen(self.ref(args, 2 if len(args) > 2 else 0), args[:2], False))

    def f_sumifs(self, args: list[Any], array: bool) -> float:
        return math.fsum(self.chosen(self.ref(args, 0), args[1:], True))

    def f_averageifs(self, args: list[Any], array: bool) -> float:
        return _mean(self.chosen(self.ref(args, 0), args[1:], True))

    def f_maxifs(self, args: list[Any], array: bool) -> float:
        return max(self.chosen(self.ref(args, 0), args[1:], True), default=0.0)

    def f_minifs(self, args: list[Any], array: bool) -> float:
        return min(self.chosen(self.ref(args, 0), args[1:], True), default=0.0)

    def f_sumproduct(self, args: list[Any], array: bool) -> float:
        grids = [self.grid(self.eval(a, True)) for a in args]
        if len({(len(g), len(g[0])) for g in grids}) != 1:
            raise ExcelError(VALUE)
        out = []
        for rows in zip(*grids, strict=True):
            for cells in zip(*rows, strict=True):
                n = 1.0
                for v in cells:
                    if isinstance(v, ExcelError):
                        raise v
                    n *= v if isinstance(v, int | float) and not isinstance(v, bool) else 0.0
                out.append(n)
        return math.fsum(out)

    # Order

    def f_large(self, args: list[Any], array: bool) -> float:
        return self.nth(args, True)

    def f_small(self, args: list[Any], array: bool) -> float:
        return self.nth(args, False)

    def nth(self, args: list[Any], largest: bool) -> float:
        self.need(args, 2, 2)
        xs = sorted(self.numbers(args[:1]), reverse=largest)
        k = math.ceil(number(self.value(args, 1)))
        if not 1 <= k <= len(xs):
            raise ExcelError(NUM)
        return xs[k - 1]

    def f_rank(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 3)
        x = _same(number(self.value(args, 0)))
        up = logical(self.value(args, 2, False))
        xs = [_same(v) for v in self.numbers(args[1:2])]
        if x not in xs:
            raise ExcelError(NA)
        return 1.0 + sum(v < x if up else v > x for v in xs)

    f_rank_eq = f_rank

    def f_percentile(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 2)
        return _percentile(list(self.numbers(args[:1])), number(self.value(args, 1)))

    f_percentile_inc = f_percentile

    def f_quartile(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 2)
        return _percentile(
            list(self.numbers(args[:1])), math.floor(number(self.value(args, 1))) / 4
        )

    f_quartile_inc = f_quartile

    # Conditions

    def f_if(self, args: list[Any], array: bool) -> Any:
        self.need(args, 2, 3)
        test = self.eval(args[0], array)
        if array and isinstance(test, Array | Ref):
            raise Unknown
        if logical(self.one(test)):
            return self.eval(args[1], array)
        return self.eval(args[2], array) if len(args) > 2 else False

    def f_ifs(self, args: list[Any], array: bool) -> Any:
        if len(args) % 2:
            raise Unknown
        for i in range(0, len(args), 2):
            if logical(self.value(args, i)):
                return self.value(args, i + 1)
        raise ExcelError(NA)

    def f_switch(self, args: list[Any], array: bool) -> Any:
        self.need(args, 3, 254)
        v = self.value(args, 0)
        for i in range(1, len(args) - 1, 2):
            if compare(v, self.value(args, i)) == 0:
                return self.value(args, i + 1)
        if len(args) % 2:
            raise ExcelError(NA)
        return self.value(args, len(args) - 1)

    def f_choose(self, args: list[Any], array: bool) -> Any:
        k = math.floor(number(self.value(args, 0)))
        if not 1 <= k < len(args):
            raise ExcelError(VALUE)
        return self.eval(args[k], array)

    def f_iferror(self, args: list[Any], array: bool) -> Any:
        self.need(args, 2, 2)
        return self.unless(args, None)

    def f_ifna(self, args: list[Any], array: bool) -> Any:
        self.need(args, 2, 2)
        return self.unless(args, NA)

    def unless(self, args: list[Any], code: str | None) -> Any:
        try:
            v = _clean(self.value(args, 0))
            return 0.0 if v is None else v
        except (OverflowError, ZeroDivisionError):
            if code:
                raise
        except ExcelError as exc:
            if code and exc.code != code:
                raise
        return self.value(args, 1)

    def truths(self, args: list[Any]) -> list[bool]:
        out = []
        for a in args:
            v = self.eval(a, False)
            if isinstance(v, Ref | Array):
                found = [x for row in self.grid(v) for x in row]
                out += [logical(x) for x in found if x is not None and not isinstance(x, str)]
            else:
                out.append(logical(v))
        if not out:
            raise ExcelError(VALUE)
        return out

    def f_and(self, args: list[Any], array: bool) -> bool:
        if array:
            raise Unknown
        return all(self.truths(args))

    def f_or(self, args: list[Any], array: bool) -> bool:
        if array:
            raise Unknown
        return any(self.truths(args))

    def f_xor(self, args: list[Any], array: bool) -> bool:
        return sum(self.truths(args)) % 2 == 1

    # Looking up

    def position(self, what: Any, line: list[Any], mode: int, wild: bool = True) -> int:
        """Where `what` is in a line of values: 0 exactly, 1 the last that isn't bigger (in a
        rising line), -1 the last that isn't smaller (in a falling one)."""
        if mode == 0:
            p = _pattern(what) if wild and isinstance(what, str) else None
            for i, v in enumerate(line):
                if v is None or isinstance(v, ExcelError):
                    continue
                if p.match(v.lower()) if p and isinstance(v, str) else _alike(v, what):
                    return i
            raise ExcelError(NA)
        best = None
        before = None
        for i, v in enumerate(line):
            if v is None or type(v) in (bool, str) or isinstance(v, ExcelError):
                if type(v) is type(what):
                    raise Unknown
                continue
            if isinstance(what, str | bool):
                continue
            if before is not None and (v < before if mode == 1 else v > before):
                raise Unknown  # not in order: what comes out depends on how it searches
            before = v
            if (compare(v, what) <= 0) if mode == 1 else (compare(v, what) >= 0):
                best = i
        if best is None:
            raise ExcelError(NA)
        return best

    def f_match(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 3)
        what = self.value(args, 0)
        grid = self.grid(self.eval(args[1], False))
        mode = number(self.value(args, 2, 1.0))
        if len(grid) > 1 and len(grid[0]) > 1:
            raise ExcelError(NA)
        line = grid[0] if len(grid) == 1 else [row[0] for row in grid]
        return float(self.position(what, line, (mode > 0) - (mode < 0)) + 1)

    def f_vlookup(self, args: list[Any], array: bool) -> Any:
        return self.table_lookup(args, False)

    def f_hlookup(self, args: list[Any], array: bool) -> Any:
        return self.table_lookup(args, True)

    def table_lookup(self, args: list[Any], across: bool) -> Any:
        self.need(args, 3, 4)
        what = self.value(args, 0)
        table = self.eval(args[1], False)
        grid = self.grid(table)
        if across:
            grid = [list(r) for r in zip(*grid, strict=True)]
        k = math.floor(number(self.value(args, 2)))
        near = logical(self.value(args, 3, len(args) < 4))
        size = len(grid[0])
        if isinstance(table, Ref):
            size = table.r2 - table.r1 + 1 if across else table.c2 - table.c1 + 1
        if k < 1:
            raise ExcelError(VALUE)
        if k > size:
            raise ExcelError(REF)
        row = grid[self.position(what, [r[0] for r in grid], int(near))]
        return row[k - 1] if k <= len(row) else None

    def f_xlookup(self, args: list[Any], array: bool) -> Any:
        self.need(args, 3, 5)
        if number(self.value(args, 4, 0.0)) != 0:
            raise Unknown
        what = self.value(args, 0)
        keys, found = self.ref(args, 1), self.ref(args, 2)
        down = keys.c1 == keys.c2
        if not down and keys.r1 != keys.r2:
            raise ExcelError(VALUE)
        if (keys.r2 - keys.r1, keys.c2 - keys.c1) != (found.r2 - found.r1, found.c2 - found.c1):
            raise Unknown
        grid = self.rows(keys)
        line = [r[0] for r in grid] if down else grid[0]
        try:
            i = self.position(what, line, 0, wild=False)
        except ExcelError:
            if len(args) > 3 and args[3] != ("blank",):
                return self.value(args, 3)
            raise
        r, c = (found.r1 + i, found.c1) if down else (found.r1, found.c1 + i)
        return Ref(found.sheet, r, c, r, c)

    def f_index(self, args: list[Any], array: bool) -> Any:
        self.need(args, 2, 3)
        where = self.ref(args, 0)
        height, width = where.r2 - where.r1 + 1, where.c2 - where.c1 + 1
        r = math.floor(number(self.value(args, 1, 0.0)))
        c = math.floor(number(self.value(args, 2, 0.0)))
        if len(args) == 2:
            if height == 1:
                r, c = 1, r
            elif width == 1:
                c = 1
        if r < 0 or c < 0:
            raise ExcelError(VALUE)
        if r > height or c > width:
            raise ExcelError(REF)
        return Ref(
            where.sheet,
            where.r1 + r - 1 if r else where.r1,
            where.c1 + c - 1 if c else where.c1,
            where.r1 + r - 1 if r else where.r2,
            where.c1 + c - 1 if c else where.c2,
        )

    def f_row(self, args: list[Any], array: bool) -> float:
        if array:
            raise Unknown
        return float(self.ref(args, 0).r1 if args else self.here[1])

    def f_column(self, args: list[Any], array: bool) -> float:
        if array:
            raise Unknown
        return float(self.ref(args, 0).c1 if args else self.here[2])

    def f_rows(self, args: list[Any], array: bool) -> float:
        ref = self.ref(args, 0)
        return float(ref.r2 - ref.r1 + 1)

    def f_columns(self, args: list[Any], array: bool) -> float:
        ref = self.ref(args, 0)
        return float(ref.c2 - ref.c1 + 1)

    # Text, dates and money

    def f_concat(self, args: list[Any], array: bool) -> str:
        return self.joined("", [text(v) for v in self.values(args)])

    def f_concatenate(self, args: list[Any], array: bool) -> str:
        return self.joined("", [text(self.value(args, i)) for i in range(len(args))])

    def f_textjoin(self, args: list[Any], array: bool) -> str:
        self.need(args, 3, 254)
        skip = logical(self.value(args, 1))
        parts = [text(v) for v in self.values(args[2:])]
        return self.joined(text(self.value(args, 0)), [p for p in parts if p or not skip])

    @staticmethod
    def joined(between: str, parts: list[str]) -> str:
        if sum(map(len, parts)) + len(between) * len(parts) > MAX_TEXT:
            raise Unknown
        return between.join(parts)

    def f_hyperlink(self, args: list[Any], array: bool) -> Any:
        self.need(args, 1, 2)
        return self.value(args, len(args) - 1)

    def days_off(self, args: list[Any], i: int) -> set[dt.date]:
        if i >= len(args):
            return set()
        return {to_date(n).date() for n in self.numbers(args[i : i + 1])}

    def f_networkdays(self, args: list[Any], array: bool) -> float:
        self.need(args, 2, 3)
        a, b = (to_date(number(self.value(args, i))).date() for i in (0, 1))
        off = self.days_off(args, 2)
        first, last = min(a, b), max(a, b)
        if (last - first).days > 100_000:
            raise Unknown
        days = (first + dt.timedelta(i) for i in range((last - first).days + 1))
        n = sum(d.weekday() < 5 and d not in off for d in days)
        return float(n if a <= b else -n)

    def f_workday(self, args: list[Any], array: bool) -> Day:
        self.need(args, 2, 3)
        d = to_date(number(self.value(args, 0))).date()
        n = math.trunc(number(self.value(args, 1)))
        off = self.days_off(args, 2)
        if abs(n) > 50_000:
            raise Unknown
        step = dt.timedelta(1 if n > 0 else -1)
        while n:
            d += step
            if d.weekday() < 5 and d not in off:
                n -= 1 if n > 0 else -1
        return serial(d)

    def f_npv(self, args: list[Any], array: bool) -> float:
        rate = number(self.value(args, 0))
        if rate == -1:
            raise ExcelError(DIV0)
        flows = self.numbers(args[1:])
        return math.fsum(v / (1 + rate) ** i for i, v in enumerate(flows, 1))


def _alike(a: Any, b: Any) -> bool:
    """Equal for a search: a number is never equal to a text that looks like it."""
    if isinstance(a, bool) != isinstance(b, bool) or isinstance(a, str) != isinstance(b, str):
        return False
    return compare(a, b) == 0


def _checked(f: Callable[..., Any]) -> Callable[..., Any]:
    def run(*args: Any) -> Any:
        for a in args:
            if isinstance(a, ExcelError):
                raise a
        out = f(*args)
        if isinstance(out, ExcelError):
            raise out
        return _clean(out)

    return run
