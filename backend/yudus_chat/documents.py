"""Text from PDF, Word, Excel and PowerPoint files, and a PDF's pages as pictures.

For `read_file` and `search_files` in a chat's folder, and for files attached to a message.
PDF text is pdf.py's job. Word and PowerPoint files are zips of XML, read here with lxml: what
a reader sees in reading order, plus comments, footnotes and speaker notes. Excel files go
through openpyxl.

The files can come from anywhere, so nothing in them is trusted: XML entities aren't resolved,
nothing is loaded from the network, and a zip that unpacks to far more than its size is refused.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import posixpath
import re
import struct
import threading
import time
import zipfile
import zlib
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from . import calc
from .pdf import MAX_PDF_BYTES, _clean, extract_pdf

KINDS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".docm": "docx",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".pptx": "pptx",
    ".pptm": "pptx",
}
# Formats from before 2007 are something else entirely.
OLD_KINDS = {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}

MAX_DOCUMENT_BYTES = MAX_PDF_BYTES
MAX_PART_BYTES = 60 * 1024 * 1024  # one XML file in the zip, unpacked
MAX_UNPACKED_BYTES = 400 * 1024 * 1024  # all of them; pictures count too
SHEET_SECONDS = 15.0
CALC_SECONDS = 5.0  # for reading the cells, and again for calculating
MAX_TEXT_CHARS = 5_000_000
MAX_FORMULAS = 40  # listed per sheet

MAX_PAGES = 4  # pictures of PDF pages per call
PAGE_PIXELS = 1500  # the longer side


class DocumentError(RuntimeError):
    """Nothing to read; the message is for the model or the user."""


def kind_of(name: str | Path) -> str | None:
    return KINDS.get(Path(name).suffix.lower())


def check(name: str, raw: bytes) -> str:
    """What kind of document it is, if it's one that can be opened. Raises DocumentError."""
    suffix = Path(name).suffix.lower()
    if suffix in OLD_KINDS:
        raise DocumentError(
            f"{suffix} is an old Office format that can't be read. Save it as "
            f"{OLD_KINDS[suffix]} in Office or LibreOffice first"
        )
    kind = KINDS.get(suffix)
    if kind is None:
        raise DocumentError("Only PDF, Word, Excel and PowerPoint files can be read")
    if kind == "pdf":
        return kind
    if raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise DocumentError("This file is protected with a password")
    try:
        with zipfile.ZipFile(BytesIO(raw)) as z:
            parts = z.infolist()
    except Exception as exc:
        raise DocumentError("This file is damaged and can't be read") from exc
    if sum(i.file_size for i in parts) > MAX_UNPACKED_BYTES:
        raise DocumentError("This file unpacks to too much data to read")
    # Read whole, unlike a workbook's sheets.
    if kind != "xlsx" and any(
        i.file_size > MAX_PART_BYTES for i in parts if i.filename.endswith((".xml", ".rels"))
    ):
        raise DocumentError("This file is too big to read")
    return kind


def is_scan(name: str | Path, exc: DocumentError) -> bool:
    """Whether `extract` failed because a PDF has only pictures."""
    return kind_of(name) == "pdf" and "no text" in str(exc)


def extract(name: str, raw: bytes) -> str:
    """A document's text. `name` says what kind it is. Raises DocumentError."""
    kind = check(name, raw)
    if kind == "pdf":
        try:
            return extract_pdf(raw)[1]
        except RuntimeError as exc:
            raise DocumentError(str(exc)) from exc
    read = {"docx": _word, "xlsx": _excel, "pptx": _slides}[kind]
    # Broken files raise all sorts of exceptions from deep inside, hence the broad except.
    try:
        with zipfile.ZipFile(BytesIO(raw)) as z:
            text = _clean(read(_Package(z), raw)).strip()
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("This file is damaged and can't be read") from exc
    if not text:
        raise DocumentError("This file has no text")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "\n\n[The rest was left out: the text is too long]"
    return text


# Texts of files read lately: reading on, or searching again, shouldn't parse them again.
_cache: OrderedDict[tuple[str, int, int], str | DocumentError] = OrderedDict()
_cache_lock = threading.Lock()
_CACHE_FILES = 200
_CACHE_CHARS = 20_000_000


def extract_file(path: Path) -> str:
    """A document's text, remembered while the file stays the same."""
    st = path.stat()
    if st.st_size > MAX_DOCUMENT_BYTES:
        raise DocumentError(f"This file is over {MAX_DOCUMENT_BYTES // 1024**2} MB")
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        found = _cache.get(key)
        if found is not None:
            _cache.move_to_end(key)
    if found is None:
        try:
            found = extract(path.name, path.read_bytes())
        except DocumentError as exc:
            found = exc
        with _cache_lock:
            _cache[key] = found
            while len(_cache) > 1 and (
                len(_cache) > _CACHE_FILES
                or sum(len(t) for t in _cache.values() if isinstance(t, str)) > _CACHE_CHARS
            ):
                _cache.popitem(last=False)
    if isinstance(found, DocumentError):
        raise DocumentError(str(found))
    return found


# --- Office files as zips of XML ---------------------------------------------------------


class _Package:
    def __init__(self, z: zipfile.ZipFile) -> None:
        self.z = z
        self.names = set(z.namelist())

    def xml(self, name: str) -> Any | None:
        """A part's root element, or None if there is no such part."""
        from lxml import etree

        if name not in self.names:
            return None
        if self.z.getinfo(name).file_size > MAX_PART_BYTES:
            raise DocumentError("This file is too big to read")
        parser = etree.XMLParser(
            resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True
        )
        return etree.fromstring(self.z.read(name), parser)

    def rels(self, name: str) -> dict[str, tuple[str, str]]:
        """What a part refers to: id → (kind, part)."""
        folder, _, file = name.rpartition("/")
        root = self.xml(f"{folder}/_rels/{file}.rels".lstrip("/"))
        out: dict[str, tuple[str, str]] = {}
        for r in root if root is not None else []:
            if r.get("TargetMode") == "External":
                continue
            target = r.get("Target") or ""
            part = (
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.normpath(posixpath.join(folder, target))
            )
            out[r.get("Id") or ""] = ((r.get("Type") or "").rpartition("/")[2], part)
        return out

    def main(self) -> str:
        """The document itself, which isn't always under its usual name."""
        for kind, part in self.rels("/").values():
            if kind == "officeDocument":
                return part
        raise DocumentError("This file is damaged and can't be read")


def _tag(e: Any) -> str:
    """An element's name without its namespace: the "strict" format has other namespaces."""
    return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""


def _attr(e: Any, name: str) -> str | None:
    """An attribute, whatever its namespace."""
    for k, v in e.attrib.items():
        if k.rpartition("}")[2] == name:
            return v
    return None


def _child(e: Any | None, *path: str) -> Any | None:
    for name in path:
        e = next((c for c in e if _tag(c) == name), None) if e is not None else None
    return e


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(" / ".join(c.split("\n")) for c in cells) + " |"


# --- Word --------------------------------------------------------------------------------


def _word(pkg: _Package, raw: bytes) -> str:
    main = pkg.main()
    root = pkg.xml(main)
    body = _child(root, "body")
    if body is None:
        raise DocumentError("This file is damaged and can't be read")
    parts = {kind: part for kind, part in pkg.rels(main).values()}
    styles: dict[str, str] = {}
    sheet = pkg.xml(parts.get("styles", ""))
    for s in sheet if sheet is not None else []:
        name = _child(s, "name")
        if _tag(s) == "style" and name is not None:
            styles[_attr(s, "styleId") or ""] = (_attr(name, "val") or "").lower()

    out: list[str] = []
    for block in _blocks(body, styles):
        if out and _is_item(block) and _is_item(out[-1].rpartition("\n")[2]):
            out[-1] += "\n" + block
        else:
            out.append(block)
    commented = _commented(body)
    for kind, title, one in (
        ("footnotes", "Footnotes", "footnote"),
        ("endnotes", "Endnotes", "endnote"),
        ("comments", "Comments", "comment"),
    ):
        notes = pkg.xml(parts.get(kind, ""))
        lines = []
        for n in notes if notes is not None else []:
            text = " ".join(" ".join(_blocks(n, styles)).split())
            # Notes with a type are the lines that separate notes from the text.
            if _tag(n) != one or _attr(n, "type") or not text:
                continue
            who = _attr(n, "author")
            about = commented.get(_attr(n, "id") or "") if one == "comment" else None
            if about:
                who = f'{who or "?"} on "{about}"'
            lines.append(f"[{who}] {text}" if who else f"[^{_attr(n, 'id')}] {text}")
        if lines:
            out.append(f"--- {title} ---\n" + "\n".join(lines))
    return "\n\n".join(out)


def _commented(body: Any) -> dict[str, str]:
    """The text each comment is about, by the comment's id."""
    open_: dict[str, list[str]] = {}
    done: dict[str, str] = {}
    for e in body.iter("{*}commentRangeStart", "{*}commentRangeEnd", "{*}t", "{*}p"):
        tag, key = _tag(e), _attr(e, "id") or ""
        if tag == "commentRangeStart":
            open_[key] = []
        elif tag == "commentRangeEnd":
            text = " ".join("".join(open_.pop(key, [])).split())
            done[key] = text if len(text) <= 100 else text[:100] + "…"
        else:
            for texts in open_.values():
                texts.append(" " if tag == "p" else e.text or "")
    return done


def _is_item(text: str) -> bool:
    return text.lstrip(" ").startswith("- ")


# Holders around paragraphs: content controls, inserted text (tracked), custom XML.
_WRAPPERS = {"sdt", "sdtContent", "ins", "moveTo", "customXml", "smartTag"}


def _blocks(e: Any, styles: dict[str, str]) -> Iterator[str]:
    for c in e:
        tag = _tag(c)
        if tag == "p":
            text = _paragraph(c, styles)
            if text:
                yield text
        elif tag == "tbl":
            rows = []
            for tr in _through(c, "tr"):
                cells = [
                    "\n".join(_blocks(tc, styles)) for tc in _through(tr, "tc")
                ]  # a table in a cell becomes lines of it
                if any(cells):
                    rows.append(_row(cells))
            if rows:
                yield "\n".join(rows)
        elif tag in _WRAPPERS:
            yield from _blocks(c, styles)


def _through(e: Any, name: str) -> Iterator[Any]:
    """Children with that name, also inside wrappers."""
    for c in e:
        if _tag(c) == name:
            yield c
        elif _tag(c) in _WRAPPERS:
            yield from _through(c, name)


def _paragraph(p: Any, styles: dict[str, str]) -> str:
    text = "".join(_runs(p)).strip()
    if not text:
        return ""
    props = _child(p, "pPr")
    style = _child(props, "pStyle")
    name = styles.get(_attr(style, "val") or "", "") if style is not None else ""
    if name == "title":
        return f"# {text}"
    if name.startswith("heading ") and name[8:].isdigit():
        return f"{'#' * min(int(name[8:]), 6)} {text}"
    if _child(props, "numPr") is not None or name.startswith("list "):
        level = _child(props, "numPr", "ilvl")
        depth = int((_attr(level, "val") or "0") if level is not None else "0")
        return "  " * min(depth, 8) + f"- {text}"
    return text


def _runs(e: Any) -> Iterator[str]:
    for c in e:
        tag = _tag(c)
        if tag == "t":
            yield c.text or ""
        elif tag in ("tab", "ptab"):
            if _tag(e) != "tabs":  # there it is a tab stop, not a tab
                yield "\t"
        elif tag in ("br", "cr"):
            yield "\n"
        elif tag == "noBreakHyphen":
            yield "-"
        elif tag in ("footnoteReference", "endnoteReference"):
            yield f"[^{_attr(c, 'id')}]"
        elif tag == "docPr":
            what = " ".join((c.get("descr") or "").split())[:300]
            yield f"[picture: {what}]" if what else "[picture]"
        # Deleted text (tracked), and the older copy of a drawing or text box.
        elif tag not in ("del", "moveFrom", "Fallback", "pPr", "rPr", "instrText"):
            yield from _runs(c)
            if tag == "p":  # in a text box
                yield "\n"


# --- PowerPoint --------------------------------------------------------------------------


@dataclass(slots=True)
class Item:
    """One thing on a slide."""

    text: str  # a title as "# …", a table as rows, a picture as "[picture: …]"
    picture: tuple[str, bytes] | None = None  # file name and data


@dataclass(slots=True)
class Slide:
    number: int
    total: int
    hidden: bool
    items: list[Item]
    notes: str


def slides(raw: bytes) -> Iterator[Slide]:
    """A presentation's slides, with their pictures."""
    with zipfile.ZipFile(BytesIO(raw)) as z:
        yield from _read_slides(_Package(z), pictures=True)


def _slides(pkg: _Package, raw: bytes) -> str:
    out = []
    for s in _read_slides(pkg):
        lines = [f"## Slide {s.number} of {s.total}{' (hidden)' if s.hidden else ''}"]
        lines += [i.text for i in s.items]
        if s.notes:
            lines.append(f"Speaker notes: {s.notes}")
        out.append("\n\n".join(lines))
    return "\n\n".join(out)


def _read_slides(pkg: _Package, pictures: bool = False) -> Iterator[Slide]:
    main = pkg.main()
    root = pkg.xml(main)
    rels = pkg.rels(main)
    listed = _child(root, "sldIdLst")
    ids = [_attr_r(s) for s in listed] if listed is not None else []
    parts = [rels[i][1] for i in ids if i in rels]
    for n, part in enumerate(parts, 1):
        slide = pkg.xml(part)
        if slide is None:
            continue
        own = pkg.rels(part)
        notes = ""
        for kind, target in own.values():
            if kind == "notesSlide":
                notes = "\n".join(_notes(_child(pkg.xml(target), "cSld", "spTree")))
        items = list(_shapes(_child(slide, "cSld", "spTree"), pkg, own, pictures))
        yield Slide(n, len(parts), slide.get("show") in ("0", "false"), items, notes)


def _attr_r(e: Any) -> str:
    """`r:id`, not the plain `id` a slide also has."""
    return next((v for k, v in e.attrib.items() if k.startswith("{") and k.endswith("}id")), "")


def _placeholder(shape: Any) -> str | None:
    for props in shape:
        ph = _child(props, "nvPr", "ph")
        if ph is not None:
            return ph.get("type") or "body"
    return None


def _notes(tree: Any | None) -> Iterator[str]:
    for shape in tree if tree is not None else []:
        if _tag(shape) == "sp" and _placeholder(shape) == "body":
            yield from _paragraphs(_child(shape, "txBody"))


def _shapes(
    tree: Any | None, pkg: _Package, rels: dict[str, tuple[str, str]], pictures: bool
) -> Iterator[Item]:
    for shape in tree if tree is not None else []:
        tag = _tag(shape)
        if tag == "grpSp":
            yield from _shapes(shape, pkg, rels, pictures)
        elif tag == "AlternateContent":
            yield from _shapes(_child(shape, "Choice"), pkg, rels, pictures)
        elif tag == "sp":
            kind = _placeholder(shape)
            if kind in ("sldNum", "dt", "ftr"):
                continue
            text = "\n".join(_paragraphs(_child(shape, "txBody")))
            if text:
                yield Item(f"# {text}" if kind in ("title", "ctrTitle") else text)
        elif tag == "pic":
            what = _child(shape, "nvPicPr", "cNvPr")
            descr = " ".join((what.get("descr") or "").split())[:300] if what is not None else ""
            picture = None
            if pictures:
                blip = _child(shape, "blipFill", "blip")
                part = rels.get(_attr(blip, "embed") or "", ("", ""))[1] if blip is not None else ""
                if part in pkg.names and pkg.z.getinfo(part).file_size <= MAX_PART_BYTES:
                    picture = (part, pkg.z.read(part))
            yield Item(f"[picture: {descr}]" if descr else "[picture]", picture)
        elif tag == "graphicFrame":
            data = _child(shape, "graphic", "graphicData")
            for c in data if data is not None else []:
                if _tag(c) == "tbl":
                    rows = [
                        _row(
                            ["\n".join(_paragraphs(_child(tc, "txBody"))) for tc in _all(tr, "tc")]
                        )
                        for tr in _all(c, "tr")
                    ]
                    yield Item("\n".join(rows))
                elif _tag(c) == "chart":
                    chart = pkg.xml(rels.get(_attr_r(c), ("", ""))[1])
                    if chart is not None:
                        yield Item(_chart(chart))
                elif _tag(c) == "relIds":  # SmartArt
                    part = rels.get(_attr(c, "dm") or "", ("", ""))[1]
                    diagram = pkg.xml(part)
                    if diagram is not None:
                        texts = [t for t in (_text(p) for p in diagram.iter("{*}p")) if t]
                        yield Item("[diagram]\n" + "\n".join(f"- {t}" for t in texts))


def _all(e: Any, name: str) -> list[Any]:
    return [c for c in e if _tag(c) == name]


def _text(p: Any) -> str:
    """A DrawingML paragraph's text."""
    return "".join(
        "\n" if _tag(c) == "br" else (c.text or "") for c in p.iter("{*}t", "{*}br")
    ).strip()


def _paragraphs(body: Any | None) -> Iterator[str]:
    for p in _all(body, "p") if body is not None else []:
        text = _text(p)
        if text:
            props = _child(p, "pPr")
            level = int(props.get("lvl") or 0) if props is not None else 0
            yield "  " * min(level, 8) + ("- " if level else "") + text


def _chart(root: Any) -> str:
    """A chart as the numbers it was drawn from."""

    def cached(e: Any | None) -> list[str]:
        """The values saved with the chart, by position: missing ones aren't written."""
        if e is None:
            return []
        points = {int(p.get("idx") or 0): p for p in e.iter("{*}pt")}
        if not points or max(points) > 2000:
            return []
        out = []
        for i in range(max(points) + 1):
            v = _child(points.get(i), "v")
            out.append(_number(v.text) if v is not None and v.text else "")
        return out

    title = _child(root, "chart", "title")
    name = (
        " ".join(t for t in (_text(p) for p in title.iter("{*}p")) if t)
        if title is not None
        else ""
    )
    lines = [f"[chart: {name}]" if name else "[chart]"]
    labels: list[str] = []
    series: list[tuple[str, list[str]]] = []
    for ser in root.iter("{*}ser"):
        cat = _child(ser, "cat")
        labels = labels or cached(cat if cat is not None else _child(ser, "xVal"))
        val = _child(ser, "val")
        values = cached(val if val is not None else _child(ser, "yVal"))
        label = " ".join(cached(_child(ser, "tx"))) or f"Series {len(series) + 1}"
        series.append((label, values))
    if series:
        lines.append(_row(["", *(s[0] for s in series)]))
        for i in range(max(len(s[1]) for s in series)):
            label = labels[i] if i < len(labels) else str(i + 1)
            lines.append(_row([label, *(s[1][i] if i < len(s[1]) else "" for s in series)]))
    return "\n".join(lines)


def _number(text: str) -> str:
    """Without the noise of binary fractions: 0.30000000000000004."""
    try:
        return f"{float(text):.12g}" if "." in text else text
    except ValueError:
        return text


# --- Excel -------------------------------------------------------------------------------


@dataclass(slots=True)
class Sheet:
    name: str
    hidden: bool
    rows: list[tuple[int, list[str]]]  # the number and cells of each row that isn't empty
    width: int
    formulas: list[str]  # "B8 =SUM(B2:B7)", the first MAX_FORMULAS
    more_formulas: int
    cut: bool  # there are more rows
    # How cells look, as CSS, for the preview: only with `looks`.
    looks: dict[tuple[int, int], str] = field(default_factory=dict)


def workbook(raw: bytes, max_rows: int | None = None, looks: bool = False) -> Iterator[Sheet]:
    """An Excel file's sheets. After SHEET_SECONDS the rest come without rows, as `cut`."""
    import warnings

    from openpyxl import load_workbook

    deadline = time.monotonic() + SHEET_SECONDS
    room = MAX_TEXT_CHARS
    missing = _Missing(raw)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # about parts it can't keep, which only matter for saving
        values = load_workbook(BytesIO(raw), read_only=True, data_only=True)
        formulas = load_workbook(BytesIO(raw), read_only=True, data_only=False)
        for ws in values.worksheets:
            if room < 0 or time.monotonic() > deadline:
                yield Sheet(ws.title, ws.sheet_state != "visible", [], 0, [], 0, True)
                continue
            sheet = _sheet(ws, formulas[ws.title], deadline, room, max_rows, missing, looks)
            room -= sum(len(c) + 3 for _, cells in sheet.rows for c in cells)
            yield sheet


_CHART_KINDS = {"barChart": "bar", "pieChart": "pie", "scatterChart": "scatter"}


def chart_anchors(drawing: Any) -> Iterator[tuple[Any, str]]:
    """Where a sheet's charts are, each with the id of its part."""
    for anchor in drawing:
        for chart in anchor.iter("{http://schemas.openxmlformats.org/drawingml/2006/chart}chart"):
            yield anchor, _attr_r(chart)


def chart_title(root: Any) -> str:
    title = _child(root, "chart", "title")
    if title is None:
        return ""
    text = " ".join(t for t in (_text(p) for p in title.iter("{*}p")) if t)
    return text or " ".join(v.text or "" for v in title.iter("{*}v"))


def about_chart(anchor: Any, root: Any) -> str:
    """A chart in one line: 'column chart "Costs" at G2, from Costs!$B$2:$B$7'."""
    from openpyxl.utils import get_column_letter

    kinds, places = [], []
    plot = _child(root, "chart", "plotArea")
    for e in plot if plot is not None else []:
        if not _tag(e).endswith("Chart"):
            continue
        kind = _CHART_KINDS.get(_tag(e), _tag(e).removesuffix("Chart"))
        way = _child(e, "barDir")
        if way is not None and _attr(way, "val") == "col":
            kind = "column"
        if (_attr(g, "val") if (g := _child(e, "grouping")) is not None else "") == "stacked":
            kind = f"stacked {kind}"
        kinds.append(kind)
        for s in e:
            values = _child(s, "val") if _child(s, "val") is not None else _child(s, "yVal")
            places += [f.text or "" for f in (values.iter("{*}f") if values is not None else [])]
    title = chart_title(root)
    text = f"{' and '.join(dict.fromkeys(kinds)) or 'a'} chart" + (f' "{title}"' if title else "")
    start = _child(anchor, "from")
    if start is not None:
        col, row = _child(start, "col"), _child(start, "row")
        text += f" at {get_column_letter(int(col.text) + 1)}{int(row.text) + 1}"
    return text + (f", from {', '.join(places[:8])}" if places else "")


def _charts(pkg: _Package) -> dict[str, list[str]]:
    """What charts each sheet has. Never a reason not to show the cells."""
    out: dict[str, list[str]] = {}
    try:
        main = pkg.main()
        rels = pkg.rels(main)
        for s in _child(pkg.xml(main), "sheets"):
            for kind, part in pkg.rels(rels.get(_attr_r(s), ("", ""))[1]).values():
                if kind != "drawing":
                    continue
                links = pkg.rels(part)
                for anchor, i in chart_anchors(pkg.xml(part)):
                    chart = pkg.xml(links.get(i, ("", ""))[1])
                    if chart is not None:
                        out.setdefault(s.get("name"), []).append(about_chart(anchor, chart))
    except Exception:
        return out
    return out


def _excel(pkg: _Package, raw: bytes) -> str:
    from openpyxl.utils import get_column_letter

    charts = _charts(pkg)
    out = []
    for s in workbook(raw):
        lines = [f"## Sheet: {s.name}{' (hidden)' if s.hidden else ''}"]
        if s.rows:
            lines.append(_row(["row", *(get_column_letter(i) for i in range(1, s.width + 1))]))
            lines += [_row([str(n), *cells]) for n, cells in s.rows]
            if s.cut:
                last = s.rows[-1][0]
                lines.append(f"[Only the rows up to {last} were read: the sheet is too big]")
        else:
            lines.append("[Not read: it would take too long]" if s.cut else "(empty)")
        if s.formulas:
            lines += ["Formulas:", *s.formulas]
            if s.more_formulas:
                lines.append(f"(and {s.more_formulas} more)")
        if own := charts.get(s.name):
            lines += ["Charts:", *(f"{n}. {text}" for n, text in enumerate(own, 1))]
        out.append("\n".join(lines))
    return "\n\n".join(out)


class _Missing:
    """Results of formulas the file has none for: the program that wrote it doesn't calculate.
    Worked out (calc.py) when the first one is asked for."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.found: dict[tuple[str, int, int], Any] | None = None

    def get(self, sheet: str, row: int, column: int) -> Any:
        if self.found is None:
            self.found = {}
            with contextlib.suppress(Exception):  # then they stay without a result
                self.found = self._calculate()
        return self.found.get((sheet, row, column))

    def _calculate(self) -> dict[tuple[str, int, int], Any]:
        cells, known = workbook_cells(self.raw, CALC_SECONDS)
        return calc.calculate(cells, CALC_SECONDS, known)


def workbook_cells(
    raw: bytes, seconds: float
) -> tuple[dict[str, dict[calc.Cell, Any]], dict[tuple[str, int, int], Any]]:
    """An Excel file's cells as calc.py takes them, by sheet, and the results the file has.
    Raises DocumentError."""
    try:
        return _workbook_cells(raw, time.monotonic() + seconds)
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("This file is damaged and can't be read") from exc


def _workbook_cells(
    raw: bytes, deadline: float
) -> tuple[dict[str, dict[calc.Cell, Any]], dict[tuple[str, int, int], Any]]:
    import warnings

    from openpyxl import load_workbook
    from openpyxl.worksheet.formula import ArrayFormula

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        values = load_workbook(BytesIO(raw), read_only=True, data_only=True)
        formulas = load_workbook(BytesIO(raw), read_only=True)
        if formulas.epoch.year != 1899:
            raise DocumentError("This workbook counts dates from 1904, which isn't supported")
        sheets: dict[str, dict[calc.Cell, Any]] = {}
        known: dict[tuple[str, int, int], Any] = {}
        for ws, with_formulas in zip(values.worksheets, formulas.worksheets, strict=True):
            cells = sheets[ws.title] = {}
            for s in (ws, with_formulas):
                s.reset_dimensions()
            for n, (row, frow) in enumerate(
                zip(ws.iter_rows(), with_formulas.iter_rows(), strict=False), 1
            ):
                if time.monotonic() > deadline:
                    raise DocumentError("This workbook is too big to calculate with")
                for i, (c, f) in enumerate(zip(row, frow, strict=False), 1):
                    v = f.value
                    if v is None:
                        continue
                    if f.data_type == "e":
                        v = calc.ExcelError(v)
                    elif f.data_type == "f":
                        array = isinstance(v, ArrayFormula)
                        one = ":" not in v.ref if array else isinstance(v, str)
                        # What it can't be asked for (a data table) is a formula it can't read.
                        v = calc.Formula((v.text if array else v) if one else "=?", array)
                        if c.value is not None:
                            error = c.data_type == "e"
                            known[ws.title, n, i] = calc.ExcelError(c.value) if error else c.value
                    cells[n, i] = v
        return sheets, known


def _sheet(
    ws: Any,
    with_formulas: Any,
    deadline: float,
    room: int,
    max_rows: int | None,
    missing: _Missing,
    looks: bool = False,
) -> Sheet:
    from openpyxl.utils import get_column_letter

    for s in (ws, with_formulas):
        s.reset_dimensions()  # some programs write a wrong size, and cells past it would be lost
    out = Sheet(ws.title, ws.sheet_state != "visible", [], 0, [], 0, False)
    known: dict[Any, str] = {}
    for n, (row, frow) in enumerate(
        zip(ws.iter_rows(), with_formulas.iter_rows(), strict=False), 1
    ):
        if n % 200 == 0 and (time.monotonic() > deadline or room < 0):
            out.cut = True
            break
        cells = []
        for i, (c, f) in enumerate(zip(row, frow, strict=False), 1):
            value = f.value
            if looks and getattr(c, "has_style", False) and (css := _look(c, known)):
                out.looks[n, i] = css
            formula = getattr(value, "text", None) or value  # an array formula is an object
            if f.data_type == "f" and isinstance(formula, str):
                if len(out.formulas) < MAX_FORMULAS:
                    out.formulas.append(f"{get_column_letter(i)}{n} {formula}")
                else:
                    out.more_formulas += 1
                if c.value is not None:
                    cells.append(_cell(c))
                else:
                    result = missing.get(ws.title, n, i)
                    shown = None if result is None else show_result(result, f.number_format)
                    cells.append(formula if shown is None else shown)
            else:
                cells.append(_cell(c))
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            if max_rows is not None and len(out.rows) >= max_rows:
                out.cut = True
                break
            out.rows.append((n, cells))
            out.width = max(out.width, len(cells))
            room -= sum(map(len, cells)) + 3 * len(cells)
    return out


def _look(c: Any, known: dict[Any, str]) -> str:
    """A cell's own font, colors and alignment as CSS. Colors of the theme are left out."""
    key = c._style_id
    if key in known:
        return known[key]
    font, fill, align = c.font, c.fill, c.alignment
    css = []
    if font.b:
        css.append("font-weight:600")
    if font.i:
        css.append("font-style:italic")
    if font.u and font.u != "none":
        css.append("text-decoration:underline")

    def rgb(color: Any) -> str | None:
        value = color.rgb if color is not None and color.type == "rgb" else None
        ok = isinstance(value, str) and re.fullmatch(r"[0-9A-Fa-f]{8}", value)
        return f"#{value[2:]}" if ok and value else None

    if text := rgb(font.color):
        css.append(f"color:{text}")
    if fill.fill_type == "solid" and (back := rgb(fill.fgColor)):
        # Without a text color of its own it is black, also in the app's dark theme.
        css.append(f"background:{back}" + ("" if text else ";color:#000"))
    if align.horizontal in ("left", "center", "right"):
        css.append(f"text-align:{align.horizontal}")
    known[key] = ";".join(css)
    return known[key]


def show_result(v: Any, number_format: str | None) -> str | None:
    """A calculated value as it would be read from the file; None if it can't be shown."""
    from openpyxl.styles.numbers import is_date_format

    if isinstance(v, calc.ExcelError):
        return v.code
    plain = number_format in (None, "General")
    if (is_date_format(number_format or "") and isinstance(v, float)) or (
        isinstance(v, calc.Day) and plain
    ):
        try:
            v = calc.to_date(v)
        except (calc.Unknown, calc.ExcelError):
            return None
    return _shown(v, number_format)


def _cell(c: Any) -> str:
    return _shown(c.value, c.number_format)


def _shown(v: Any, number_format: str | None) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time() else v.isoformat(" ", "seconds")
    if isinstance(v, int | float):
        if "%" in (number_format or ""):
            return f"{v * 100:.12g}%"
        return f"{v:.15g}" if isinstance(v, float) else str(v)
    return str(v).strip()


# --- pictures of PDF pages ---------------------------------------------------------------

_pdfium = threading.Lock()  # PDFium does one thing at a time


def page_numbers(spec: str, total: int) -> list[int]:
    """`3`, `2-4` or `1, 5` as page numbers. Raises DocumentError."""
    out: list[int] = []
    for part in spec.strip("[] ").replace("\u2013", "-").split(","):
        first, dash, last = part.strip().partition("-")
        try:
            a = int(first)
            b = int(last) if dash else a
        except ValueError:
            raise DocumentError(f'pages must be like "3", "2-4" or "1,5", not "{spec}"') from None
        if not 1 <= a <= min(b, total):
            has = f"{total} page{'s' if total != 1 else ''}"
            raise DocumentError(f"There's no page {part.strip()}: the PDF has {has}")
        b = min(b, total)
        out += [n for n in range(a, min(b, a + MAX_PAGES) + 1) if n not in out]
    if len(out) > MAX_PAGES:
        raise DocumentError(f"At most {MAX_PAGES} pages can be shown at a time")
    return out


@contextmanager
def _open_pdf(raw: bytes) -> Iterator[Any]:
    import pypdfium2 as pdfium

    with _pdfium:
        try:
            pdf = pdfium.PdfDocument(raw)
        except pdfium.PdfiumError as exc:
            raise DocumentError(
                "This PDF is protected with a password"
                if "password" in str(exc).lower()
                else "This PDF is damaged and can't be read"
            ) from exc
        try:
            yield pdf
        except pdfium.PdfiumError as exc:
            raise DocumentError("This PDF is damaged and can't be read") from exc
        finally:
            pdf.close()


def pdf_sizes(raw: bytes) -> list[tuple[float, float]]:
    """Each page's width and height, in points."""
    with _open_pdf(raw) as pdf:
        return [pdf.get_page_size(i) for i in range(len(pdf))]


def pdf_pages(raw: bytes, spec: str | None) -> tuple[list[int], int, list[bytes]]:
    """Pages as PNGs: (their numbers, the PDF's page count, the pictures). Without `spec`, the
    first ones."""
    with _open_pdf(raw) as pdf:
        total = len(pdf)
        pages = page_numbers(spec, total) if spec else list(range(1, min(total, MAX_PAGES) + 1))
        out = []
        for n in pages:
            page = pdf[n - 1]
            scale = PAGE_PIXELS / max(*page.get_size(), 1)
            b = page.render(scale=scale, rev_byteorder=True, prefer_bgrx=False)
            out.append(_png(b.width, b.height, b.stride, b.n_channels, b.buffer))
            b.close()
            page.close()
        return pages, total, out


def _png(width: int, height: int, stride: int, channels: int, data: Any) -> bytes:
    """A PNG from RGB or grey pixels, so that Pillow isn't needed for this alone."""
    view = memoryview(data).cast("B")
    size = width * channels
    raw = b"".join(b"\0" + bytes(view[y * stride : y * stride + size]) for y in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    color = {1: 0, 3: 2, 4: 6}[channels]
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
