"""Changing a Word file through its text, for `edit_file`.

The model sees a document as documents.py writes it: paragraphs, `# headings`, `- list items` and
`| table | rows |`. An edit replaces a part of that text. Here the same text is built again, this
time knowing which paragraph, row and character of the file each piece is from. The lines before
and after the edit are compared: changed ones change only the words that differ, so the rest keeps
its formatting; new ones are made like their neighbours; missing ones are taken out.

Only the main text can be changed. Every other part of the file is copied as it is. At the end
the new file is read again, and refused unless it says what the edit meant.
"""

from __future__ import annotations

import copy
import io
import re
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from .. import documents
from ..documents import _attr, _child, _is_item, _tag, _through


class EditError(RuntimeError):
    """The edit can't be made; the message is for the model."""


@dataclass(slots=True)
class Atom:
    """A piece of a paragraph's text, and what it is in the file."""

    text: str
    owner: Any = None  # a `t` element, or one that stands for the text (a tab, a picture)
    index: int = -1  # the character in a `t`; -1: the whole element


@dataclass(slots=True)
class Unit:
    """A paragraph or a table row, as one stretch of the document's text."""

    element: Any
    prefix: str = ""  # "## ", "- "
    atoms: list[Atom] = field(default_factory=list)  # of a paragraph
    cells: list[tuple[Any, list[Atom]]] | None = None  # of a row
    start: int = 0

    @property
    def text(self) -> str:
        if self.cells is not None:
            return "| " + " | ".join(_join(a) for _, a in self.cells) + " |"
        return self.prefix + _join(self.atoms)


@dataclass(slots=True)
class Line:
    """What a unit should be, read from the edited text."""

    prefix: str = ""
    text: str = ""
    cells: list[str] | None = None

    @property
    def shown(self) -> str:
        if self.cells is not None:
            return "| " + " | ".join(self.cells) + " |"
        return self.prefix + self.text


def _join(atoms: list[Atom]) -> str:
    return "".join(a.text for a in atoms)


# --- the document's text, with where it is from -------------------------------------------


def _atoms(e: Any) -> Iterator[Atom]:
    """As documents._runs, with owners."""
    for c in e:
        tag = _tag(c)
        if tag == "t":
            if "/math" in c.tag:
                yield Atom(c.text or "")
            else:
                for i, ch in enumerate(c.text or ""):
                    yield Atom(ch, c, i)
        elif tag in ("tab", "ptab"):
            if _tag(e) != "tabs":
                yield Atom("\t", c)
        elif tag in ("br", "cr"):
            yield Atom("\n", c)
        elif tag == "noBreakHyphen":
            yield Atom("-", c)
        elif tag in ("footnoteReference", "endnoteReference"):
            yield Atom(f"[^{_attr(c, 'id')}]", c)
        elif tag == "docPr":
            what = " ".join((c.get("descr") or "").split())[:300]
            yield Atom(f"[picture: {what}]" if what else "[picture]", c)
        elif tag not in ("del", "moveFrom", "Fallback", "pPr", "rPr", "instrText"):
            yield from _atoms(c)
            if tag == "p":
                yield Atom("\n")


def _paragraph(p: Any, styles: dict[str, str]) -> Unit | None:
    atoms = [a for a in _atoms(p) if a.text]
    while atoms and not atoms[0].text.strip():
        atoms.pop(0)
    while atoms and not atoms[-1].text.strip():
        atoms.pop()
    if not atoms:
        return None
    # The marks before it come from the same place as in what the model has read.
    prefix = documents._paragraph(p, styles).removesuffix(_join(atoms))
    return Unit(p, prefix, atoms)


def _cell(e: Any, styles: dict[str, str]) -> list[Atom]:
    """A cell's text on one line, as documents._row has it."""
    out: list[Atom] = []
    for unit in _units(e, styles):
        if out:
            out.append(Atom(" / "))
        if unit.cells is not None:  # a table in a cell
            out.append(Atom(unit.text))
            continue
        if unit.prefix:
            out.append(Atom(unit.prefix))
        out += [Atom(" / ", a.owner, a.index) if a.text == "\n" else a for a in unit.atoms]
    return out


def _units(e: Any, styles: dict[str, str]) -> Iterator[Unit]:
    for c in e:
        tag = _tag(c)
        if tag == "p":
            if unit := _paragraph(c, styles):
                yield unit
        elif tag == "tbl":
            for tr in _through(c, "tr"):
                cells = [(tc, _cell(tc, styles)) for tc in _through(tr, "tc")]
                if any(a for _, a in cells):
                    yield Unit(tr, cells=cells)
        elif tag in documents._WRAPPERS:
            yield from _units(c, styles)


def _table(e: Any) -> Any | None:
    while e is not None and _tag(e) != "tbl":
        e = e.getparent()
    return e


def _between(before: Unit, after: Unit) -> str:
    """What is between two units in the text."""
    if before.cells is not None and after.cells is not None:
        return "\n" if _table(before.element) is _table(after.element) else "\n\n"
    listed = _is_item(before.text.rpartition("\n")[2]) and _is_item(after.text)
    return "\n" if listed else "\n\n"


# --- the edited text ----------------------------------------------------------------------

_HEADING = re.compile(r"(#{1,6} )(.+)", re.S)
_ITEM = re.compile(r"( *- )(.+)", re.S)
_ROW = re.compile(r"\s*\|.*\|\s*")
_RULE = re.compile(r"[\s|:-]*-{3}[\s|:-]*")


def _lines(text: str) -> list[Line]:
    out: list[Line] = []
    going_on = False  # a line right below continues the paragraph
    for line in text.split("\n"):
        if not line.strip():
            going_on = False
        elif _ROW.fullmatch(line):
            if not _RULE.fullmatch(line):  # the line below a header in Markdown
                out.append(Line(cells=[c.strip() for c in line.strip()[1:-1].split("|")]))
            going_on = False
        elif m := _HEADING.fullmatch(line) or _ITEM.fullmatch(line):
            out.append(Line(m[1], m[2].strip()))
            going_on = True
        elif going_on:
            out[-1].text += "\n" + line.rstrip()
        else:
            out.append(Line(text=line.strip()))
            going_on = True
    return out


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _pairs(old: list[Unit], new: list[Line]) -> list[tuple[int | None, int | None]]:
    """Which new line is which old one, in order; None for one that is new or gone."""

    def fits(u: Unit, n: Line) -> bool:
        if u.cells is None or n.cells is None:
            return u.cells is None and n.cells is None
        return len(u.cells) == len(n.cells)

    if len(old) == len(new) and all(fits(u, n) for u, n in zip(old, new, strict=True)):
        return [(i, i) for i in range(len(old))]
    if len(old) * len(new) > 2500:
        raise EditError("That is too much text for one edit: change it in parts.")
    # The best total likeness, keeping the order.
    score = [[_alike(u.text, n.shown) if fits(u, n) else 0.0 for n in new] for u in old]
    best = [[0.0] * (len(new) + 1) for _ in range(len(old) + 1)]
    for i in reversed(range(len(old))):
        for j in reversed(range(len(new))):
            both = score[i][j] + best[i + 1][j + 1] if score[i][j] > 0.3 else 0.0
            best[i][j] = max(both, best[i + 1][j], best[i][j + 1])
    out: list[tuple[int | None, int | None]] = []
    i = j = 0
    while i < len(old) or j < len(new):
        if i < len(old) and j < len(new):
            s = score[i][j]
            if s > 0.3 and best[i][j] == s + best[i + 1][j + 1]:
                out.append((i, j))
                i, j = i + 1, j + 1
                continue
            down = best[i][j] == best[i + 1][j]
        else:
            down = i < len(old)
        if down:
            out.append((i, None))
            i += 1
        else:
            out.append((None, j))
            j += 1
    return out


# --- changing a paragraph's text ----------------------------------------------------------

_WORD = re.compile(r"\w+|\s|[^\w\s]")
_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _make(like: Any, tag: str) -> Any:
    ns = like.tag.rpartition("}")[0]
    return like.makeelement(f"{ns}}}{tag}", {})


def _set(e: Any, name: str, value: str) -> None:
    e.set(f"{e.tag.rpartition('}')[0]}}}{name}", value)


def _up(e: Any, *tags: str) -> Any | None:
    e = e.getparent()
    while e is not None and _tag(e) not in tags:
        if _tag(e) == "p":
            return None
        e = e.getparent()
    return e


def _write(t: Any, text: str) -> None:
    """Text into a `t`, with line breaks and tabs as elements after it."""
    parts = re.split(r"([\n\t])", text)
    t.text = parts[0]
    t.set(_SPACE, "preserve")
    at = t
    for mark, rest in zip(parts[1::2], parts[2::2], strict=True):
        for e in (_make(t, "br" if mark == "\n" else "tab"), _make(t, "t")):
            at.addnext(e)
            at = e
        at.text = rest
        at.set(_SPACE, "preserve")


def _run_like(p: Any, look: Any | None) -> Any:
    """A new run, not yet in the paragraph, with an empty `t`. Gives the `t`."""
    run = _make(p, "r")
    if look is not None:
        run.append(copy.deepcopy(look))
    t = _make(p, "t")
    run.append(t)
    return t


def _replace(p: Any, atoms: list[Atom], a: int, b: int, text: str) -> None:
    """Atoms a to b become `text`, which looks like what it replaces, or like what is before."""
    gone = atoms[a:b]
    if any(x.owner is None for x in gone):
        raise EditError(
            "The change goes over paragraphs inside one table cell, or an equation. Change one "
            "paragraph of the cell at a time."
        )
    if text:
        letters = Counter(x.owner for x in gone if x.index >= 0)
        before = atoms[a - 1] if a else None
        after = atoms[b] if b < len(atoms) else None
        if before is not None and after is not None and before.owner is not None:
            link = _up(before.owner, "hyperlink")
            if link is not None and (
                after.owner is None or _up(after.owner, "hyperlink") is not link
            ):
                before = None if after.index >= 0 else before  # don't write on in a link
        if letters:
            t = letters.most_common(1)[0][0]
            k = min(x.index for x in gone if x.owner is t)
        elif before is not None and before.index >= 0:
            t, k = before.owner, before.index + 1
        elif after is not None and after.index >= 0:
            t, k = after.owner, after.index
        elif before is not None and before.owner is not None and _tag(before.owner) != "docPr":
            t, k = _make(p, "t"), 0
            before.owner.addnext(t)
        elif before is None and after is None:
            # Nothing in it: as its first run, or as the paragraph's mark says.
            run = next(iter(p.iter("{*}r")), None)
            look = _child(run, "rPr") if run is not None else _child(p, "pPr", "rPr")
            t, k = _run_like(p, look), 0
            if look is not None and run is None:
                _no_tracking(_child(t.getparent(), "rPr"))
            p.append(t.getparent())
        else:
            t, k = _run_like(p, None), 0
            place = before or after
            run = _up(place.owner, "r") if place and place.owner is not None else None
            if run is None:
                raise EditError("There is no place for this text next to an equation or a cell.")
            (run.addnext if before is not None else run.addprevious)(t.getparent())
        old = t.text or ""
        cut = {x.index for x in gone if x.owner is t}
        _write(
            t,
            old[:k] + text + "".join(ch for i, ch in enumerate(old[k:], k) if i not in cut),
        )
        gone = [x for x in gone if x.owner is not t]
    for x in reversed(gone):
        if x.index >= 0:
            old = x.owner.text or ""
            x.owner.text = old[: x.index] + old[x.index + 1 :]
            x.owner.set(_SPACE, "preserve")
        else:
            e = x.owner
            if _tag(e) == "docPr":
                e = _up(e, "AlternateContent", "drawing", "pict", "object")
            if e is not None and e.getparent() is not None:
                e.getparent().remove(e)


def _no_tracking(look: Any | None) -> None:
    for e in list(look) if look is not None else []:
        if _tag(e) in ("ins", "del", "moveFrom", "moveTo", "rPrChange"):
            look.remove(e)


def _tidy(p: Any) -> None:
    """Take out what an edit has emptied, and older copies of text boxes, which are now wrong."""
    for t in list(p.iter("{*}t")):
        if not t.text and "/math" not in t.tag:
            t.getparent().remove(t)
    for run in list(p.iter("{*}r")):
        if not any(_tag(c) != "rPr" for c in run) and "/math" not in run.tag:
            run.getparent().remove(run)
    for link in list(p.iter("{*}hyperlink")):
        if not len(link):
            link.getparent().remove(link)


def _update(p: Any, atoms: list[Atom], new: str) -> None:
    """Change a text to `new`, touching only the words that differ."""
    old = _join(atoms)
    marked = "**" in new and "**" not in old
    bold: list[tuple[int, int]] = []
    if marked:
        plain = ""
        for i, part in enumerate(re.split(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", new)):
            if i % 2:
                bold.append((len(plain), len(plain) + len(part)))
            plain += part
        new = plain
    if new != old:
        for kind in (r"\[\^[^\]]+\]", r"\[picture"):
            if len(re.findall(kind, new)) > len(re.findall(kind, old)):
                raise EditError(
                    "New footnotes and pictures can't be put in this way, only text around them."
                )
        for box in p.iter("{*}Fallback"):
            if any(
                a.owner is not None and _up(a.owner, "AlternateContent") is not None for a in atoms
            ):
                box.getparent().remove(box)
        a = [m[0] for m in _WORD.finditer(old)]
        b = [m[0] for m in _WORD.finditer(new)]
        steps = SequenceMatcher(None, a, b, autojunk=False)
        if steps.ratio() < 0.4:  # another sentence: what stays the same is only chance
            n = _same(old, new)
            m = _same(old[n:][::-1], new[n:][::-1])
            changes = [(n, len(old) - m, new[n : len(new) - m])]
        else:
            at = [0]
            for w in a:
                at.append(at[-1] + len(w))
            changes = [
                (at[i1], at[i2], "".join(b[j1:j2]))
                for what, i1, i2, j1, j2 in steps.get_opcodes()
                if what != "equal"
            ]
        starts = {0: 0}
        n = 0
        for i, x in enumerate(atoms, 1):
            n += len(x.text)
            starts[n] = i
        for i, j, text in reversed(changes):
            if i not in starts or j not in starts:
                raise EditError(
                    "The change goes through a footnote mark, a picture or a line break in a "
                    "cell. Leave those as they are, or take them out whole."
                )
            _replace(p, atoms, starts[i], starts[j], text)
        if len(atoms):
            _tidy(p)
    for i, j in bold:
        _embolden(p, i, j)


def _same(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def _embolden(p: Any, a: int, b: int) -> None:
    """Make the characters a to b of a paragraph's text bold."""
    atoms = [x for x in _atoms(p) if x.text]
    while atoms and not atoms[0].text.strip():
        atoms.pop(0)
    n = 0
    chosen: dict[Any, list[int]] = {}
    for x in atoms:
        if a <= n < b and x.index >= 0:
            chosen.setdefault(x.owner, []).append(x.index)
        n += len(x.text)
    for t, at in chosen.items():
        run = t.getparent()
        if _tag(run) != "r":
            continue
        # The run becomes up to three: what is before, the bold part, and the rest.
        i, j, text = at[0], at[-1] + 1, t.text
        rest = copy.deepcopy(run)
        k = run.index(t)
        middle = _run_like(p, _child(run, "rPr"))
        middle.text = text[i:j]
        middle.set(_SPACE, "preserve")
        look = _child(middle.getparent(), "rPr")
        if look is None:
            look = _make(p, "rPr")
            middle.getparent().insert(0, look)
        if (b_ := _child(look, "b")) is not None:
            look.remove(b_)
        ahead = [c for c in look if _tag(c) in ("rStyle", "rFonts")]
        look.insert(len(ahead), _make(p, "b"))
        for c in list(run)[k + 1 :]:
            run.remove(c)
        t.text = text[:i]
        t.set(_SPACE, "preserve")
        for c in [c for c in rest[:k] if _tag(c) != "rPr"]:
            rest.remove(c)
        first = next(c for c in rest if _tag(c) != "rPr")
        first.text = text[j:]
        first.set(_SPACE, "preserve")
        run.addnext(middle.getparent())
        middle.getparent().addnext(rest)
    _tidy(p)


# --- new paragraphs and rows, and taking them out -----------------------------------------


def _is_empty(p: Any) -> bool:
    """A paragraph that is only there as space."""
    return (
        _tag(p) == "p"
        and not any(a.text.strip() for a in _atoms(p))
        and _child(p, "pPr", "sectPr") is None
        and not any(_tag(e) in ("br", "drawing", "pict", "object", "fldChar") for e in p.iter())
    )


class _Document:
    def __init__(self, raw: bytes) -> None:
        self.z = zipfile.ZipFile(io.BytesIO(raw))
        pkg = documents._Package(self.z)
        self.part = pkg.main()
        self.root = _parse(self.z.read(self.part))
        self.body = _child(self.root, "body")
        if self.body is None:
            raise EditError("This file is damaged and can't be changed.")
        self.styles: dict[str, str] = {}
        sheet = pkg.xml(next((p for k, p in pkg.rels(self.part).values() if k == "styles"), ""))
        for s in sheet if sheet is not None else []:
            name = _child(s, "name")
            if _tag(s) == "style" and name is not None:
                self.styles[_attr(s, "styleId") or ""] = (_attr(name, "val") or "").lower()
        settings = pkg.xml(
            next((p for k, p in pkg.rels(self.part).values() if k == "settings"), "")
        )
        track = _child(settings, "trackRevisions")
        self.tracked = track is not None and _attr(track, "val") not in ("0", "false", "off")
        self.units = list(_units(self.body, self.styles))
        text = ""
        for i, u in enumerate(self.units):
            if i:
                text += _between(self.units[i - 1], u)
            u.start = len(text)
            text += u.text
        self.text = text

    def look_for(self, prefix: str, near: int) -> tuple[Any | None, Any | None]:
        """A paragraph's and a run's settings for a kind of paragraph: from the nearest such."""
        kinds = [i for i, u in enumerate(self.units) if u.cells is None and u.prefix == prefix]
        if prefix.lstrip().startswith("-") and not kinds:
            kinds = [i for i, u in enumerate(self.units) if u.cells is None and "-" in u.prefix]
        if kinds:
            # Of two as near, the one before.
            p = self.units[min(kinds, key=lambda i: (abs(i - near + 0.5), i))].element
            props = copy.deepcopy(_child(p, "pPr"))
            if props is not None:
                for e in list(props):
                    if _tag(e) in ("sectPr", "pPrChange"):
                        props.remove(e)
                _no_tracking(_child(props, "rPr"))
                level = _child(props, "numPr", "ilvl")
                if level is not None and prefix.strip() == "-":
                    _set(level, "val", str((len(prefix) - 2) // 2))
            runs = Counter()
            for a in _atoms(p):
                run = a.owner.getparent() if a.index >= 0 else None
                if run is not None and _up(a.owner, "hyperlink") is None:
                    runs[run] += 1
            look = _child(runs.most_common(1)[0][0], "rPr") if runs else None
            return props, look
        name = f"heading {len(prefix) - 1}" if prefix.startswith("#") else "list bullet"
        style = next((k for k, v in self.styles.items() if v == name), None) if prefix else None
        if prefix and style is None:
            what = "headings of this level" if prefix.startswith("#") else "lists"
            raise EditError(f"This document has no {what} to make the new one like.")
        if style is None:
            return None, None
        props = _make(self.body, "pPr")
        e = _make(self.body, "pStyle")
        _set(e, "val", style)
        props.append(e)
        return props, None

    def paragraph(self, line: Line, near: int) -> Any:
        props, look = self.look_for(line.prefix, near)
        p = _make(self.body, "p")
        if props is not None:
            p.append(props)
        t = _run_like(p, look)
        p.append(t.getparent())
        bold = "**" in line.text
        if bold:
            _update(p, [], line.text)
        else:
            if re.search(r"\[\^[^\]]+\]|\[picture", line.text):
                raise EditError("New footnotes and pictures can't be put in this way.")
            _write(t, line.text)
        _tidy(p)
        return p

    def row(self, line: Line, like: Unit) -> Any:
        """A row like another, with other text."""
        tr = copy.deepcopy(like.element)
        if any(_tag(e) == "vMerge" for e in tr.iter()):
            raise EditError("The rows here have cells merged over several rows: none can be added.")
        for e in list(tr.iter("{*}tblHeader", "{*}bookmarkStart", "{*}bookmarkEnd")):
            e.getparent().remove(e)
        for tc, text in zip(_through(tr, "tc"), line.cells or [], strict=True):
            kept = None
            for c in list(tc):
                if _tag(c) == "p" and kept is None:
                    kept = c
                elif _tag(c) != "tcPr":
                    tc.remove(c)
            if kept is None:
                kept = _make(tr, "p")
                tc.append(kept)
            atoms = [a for a in _atoms(kept) if a.text]
            letters = [a for a in atoms if a.index >= 0]
            for a in reversed([a for a in atoms if a.index < 0]):  # pictures, footnotes, breaks
                if a.owner is not None:
                    _replace(kept, [a], 0, 1, "")
            if letters:
                _replace(kept, letters, 0, len(letters), "")
                if text:
                    first = Counter(a.owner for a in letters).most_common(1)[0][0]
                    _write(first, "\n".join(text.split(" / ")))
            elif text:
                _replace(kept, [], 0, 0, text)
            _tidy(kept)
        return tr

    def restyle(self, unit: Unit, line: Line, near: int) -> None:
        """Another kind of paragraph: a heading of another level, an item instead of text."""
        props, _ = self.look_for(line.prefix, near)
        old = _child(unit.element, "pPr")
        end = _child(old, "sectPr")
        if props is None:
            props = _make(unit.element, "pPr")
        if end is not None:
            props.append(end)
        if old is not None:
            unit.element.remove(old)
        unit.element.insert(0, props)

    def take_out(self, unit: Unit) -> None:
        e = unit.element
        parent = e.getparent()
        if unit.cells is not None:
            if any(_tag(x) == "vMerge" for x in e.iter()):
                raise EditError("This row has cells merged with other rows: it can't be deleted.")
            table = _table(e)
            parent.remove(e)
            if not any(True for _ in _through(table, "tr")):
                table.getparent().remove(table)
            return
        marks = [(_attr(x, "fldCharType") or "") for x in e.iter("{*}fldChar")]
        if marks.count("begin") != marks.count("end"):
            raise EditError(
                f"“{unit.text[:60]}” is the start or end of something Word fills in itself, like "
                "a table of contents, so it can't be deleted."
            )
        if _child(e, "pPr", "sectPr") is not None:  # it holds the page settings before it
            for a in reversed(unit.atoms):
                if a.owner is not None:
                    _replace(e, [a], 0, 1, "")
            _tidy(e)
            return
        before, after = e.getprevious(), e.getnext()
        # Marks that reach into other paragraphs stay: the end of a comment, a bookmark.
        ids = Counter(
            (_tag(x)[:8], _attr(x, "id"))
            for x in e.iter()
            if _tag(x).endswith(("RangeStart", "RangeEnd", "bookmarkStart", "bookmarkEnd"))
        )
        for x in list(e):
            mark = _tag(x).endswith(("RangeStart", "RangeEnd", "bookmarkStart", "bookmarkEnd"))
            if mark and ids[_tag(x)[:8], _attr(x, "id")] == 1:
                if after is not None and _tag(after) == "p":
                    after.insert(1 if _child(after, "pPr") is not None else 0, x)
                elif before is not None and _tag(before) == "p":
                    before.append(x)
        parent.remove(e)
        # Not twice the space where it was.
        if after is not None and _is_empty(after) and (before is None or _is_empty(before)):
            parent.remove(after)

    def change(self, first: int, last: int, new: str) -> None:
        """The units first to last become the text `new`."""
        units = self.units[first : last + 1]
        whole = self.text[units[0].start : units[-1].start + len(units[-1].text)]
        lines = _lines(whole)
        if [n.shown for n in lines] != [u.text for u in units]:
            # Its own text looks like the marks for lists or tables.
            if len(units) > 1:
                raise EditError(
                    "This part has text that can't be told from the marks for lists and tables. "
                    "Change one paragraph or cell at a time."
                )
            self.change_one(units[0], whole, new)
            return
        wanted = _lines(new)
        pairs = _pairs(units, wanted)
        last_done: Any = None
        gone: list[Unit] = []
        for n, (i, j) in enumerate(pairs):
            if j is None:
                gone.append(units[i or 0])
                last_done = units[i or 0].element
                continue
            line = wanted[j]
            if i is not None:
                unit = units[i]
                last_done = unit.element
                if unit.cells is not None:
                    for (tc, atoms), text in zip(unit.cells, line.cells or [], strict=True):
                        self.change_cell(tc, atoms, text)
                    continue
                if line.prefix != unit.prefix:
                    self.restyle(unit, line, first + i)
                _update(unit.element, unit.atoms, line.text)
                continue
            follows = next((units[x] for x, _ in pairs[n:] if x is not None), None)
            if follows is None and last + 1 < len(self.units):
                follows = self.units[last + 1]
            if last_done is None and first:
                last_done = self.units[first - 1].element
            near = first + sum(x is not None for x, _ in pairs[:n])
            last_done = self.put(line, last_done, follows, near)
        for unit in gone:
            self.take_out(unit)

    def put(self, line: Line, before: Any | None, follows: Unit | None, near: int) -> Any:
        if line.cells is not None:
            rows = [
                u for u in self.units if u.cells is not None and len(u.cells) == len(line.cells)
            ]
            is_row = before is not None and _tag(before) == "tr"
            table = _table(before if is_row else follows.element) if is_row or follows else None
            rows = [u for u in rows if _table(u.element) is table]
            if table is None or not rows:
                raise EditError(
                    "A new table can't be made this way, and a new row needs as many cells as the "
                    "others in its table. Write a new file with write_document if the user agrees."
                )
            # Like the row before it, but not like the header.
            i = next((i for i, u in enumerate(rows) if u.element is before), -1)
            if i < 0 and is_row:  # another new row
                i = len(rows) - 1
            like = rows[max(i, min(1, len(rows) - 1))]
            tr = self.row(line, like)
            if is_row:
                before.addnext(tr)
            else:
                assert follows is not None
                follows.element.addprevious(tr)
            return tr
        p = self.paragraph(line, near)
        if before is not None and _tag(before) == "tr":
            if follows is not None and _table(follows.element) is _table(before):
                raise EditError("A paragraph can't go between two rows of a table.")
            before = _table(before)
        if before is None:
            if follows is None:
                self.body.insert(0, p)
            else:
                at = follows.element
                (_table(at) if follows.cells is not None else at).addprevious(p)
            return p
        space = before.getnext()
        before.addnext(p)
        if not line.prefix and _tag(before) == "p" and space is not None and _is_empty(space):
            before.addnext(copy.deepcopy(space))  # empty lines are how this document has space
        return p

    def change_cell(self, tc: Any, atoms: list[Atom], text: str) -> None:
        if _join(atoms) == text:
            return
        holder = next((p for p in tc.iter("{*}p")), None)
        if holder is None:
            raise EditError("This table has a cell that can't be changed.")
        own = [a.owner for a in atoms if a.owner is not None]
        if own:
            holder = _up_paragraph(own[0])
        _update(holder, atoms, text)
        for p in tc.iter("{*}p"):
            _tidy(p)

    def change_one(self, unit: Unit, whole: str, new: str) -> None:
        if unit.cells is not None:
            at = 2
            n = _same(whole, new)
            for tc, atoms in unit.cells:
                size = len(_join(atoms))
                tail = whole[at + size :]
                if at <= n and new.endswith(tail):
                    self.change_cell(tc, atoms, new[at : len(new) - len(tail)])
                    return
                at += size + 3
            raise EditError("Change one cell of this row at a time.")
        if not new.strip():
            self.take_out(unit)
            return
        if not new.startswith(unit.prefix) or "\n\n" in new:
            raise EditError("Change only the words of this paragraph.")
        _update(unit.element, unit.atoms, new[len(unit.prefix) :])

    def save(self) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
            for item in self.z.infolist():
                own = item.filename == self.part
                new.writestr(copy.copy(item), _xml(self.root) if own else self.z.read(item))
        return out.getvalue()


def _up_paragraph(e: Any) -> Any:
    while _tag(e) != "p":
        e = e.getparent()
    return e


def _parse(raw: bytes) -> Any:
    from lxml import etree

    return etree.fromstring(
        raw, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    )


def _xml(root: Any) -> bytes:
    from lxml import etree

    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)


_MARKS = re.compile(r"(?m)^\s*(?:#{1,6}|-) ")


def _gist(text: str) -> str:
    """A text without what differs between ways to write the same document."""
    lines = [x for x in text.split("\n") if not _RULE.fullmatch(x)]
    return re.sub(r"[\s|]+|\*\*", "", _MARKS.sub("", "\n".join(lines)))


def apply(name: str, raw: bytes, text: str, edits: list[tuple[int, int, str]]) -> tuple[bytes, str]:
    """The file with parts of its `text` (as documents.extract gives it) replaced, and a note."""
    doc = _Document(raw)
    body = doc.text
    if not text.startswith(body):
        raise EditError("This document is built in a way that can't be changed with this tool.")
    if any(b > len(body) for _, b, _ in edits):
        raise EditError(
            "Footnotes, endnotes and comments can't be changed with this tool, only the main text."
        )
    # Edits that touch the same paragraphs are made together, and the last ones first: that
    # leaves the places of the others as they are.
    groups: list[tuple[int, int, list[tuple[int, int, str]]]] = []
    for a, b, new in sorted(edits):
        ends = [u.start + len(u.text) for u in doc.units]
        first = next((i for i, end in enumerate(ends) if end >= a), len(ends) - 1)
        last = max((i for i, u in enumerate(doc.units) if u.start <= b), default=0)
        last = max(first, last)
        if groups and first <= groups[-1][1]:
            f, end, some = groups[-1]
            groups[-1] = (f, max(end, last), [*some, (a, b, new)])
        else:
            groups.append((first, last, [(a, b, new)]))
    wanted = body
    for a, b, new in sorted(edits, reverse=True):
        wanted = wanted[:a] + new + wanted[b:]
    for first, last, some in reversed(groups):
        start = doc.units[first].start
        end = doc.units[last].start + len(doc.units[last].text)
        start, end = min(start, some[0][0]), max(end, some[-1][1])
        part = body[start:end]
        for a, b, new in reversed(some):
            part = part[: a - start] + new + part[b - start :]
        doc.change(first, last, part)
    if not any(_tag(e) != "sectPr" for e in doc.body):
        doc.body.insert(0, _make(doc.body, "p"))
    data = doc.save()
    if _gist(_Document(data).text) != _gist(wanted):
        raise EditError(
            "This change can't be made here without harming the document. Try it in smaller "
            "parts, one paragraph or table row at a time."
        )
    return (
        data,
        " Word is set to track changes in this file, but this change isn't marked as one."
        * (doc.tracked),
    )
