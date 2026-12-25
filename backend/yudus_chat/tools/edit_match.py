"""Finding the passage `edit_file` replaces, forgiving how loosely local models copy text.

Tried in order, each only if the ones before found nothing:

1. the text exactly;
2. the same text with typographic quotes, dashes and spaces made plain (each such character
   becomes one plain one, so positions don't move);
3. whole lines, ignoring spaces at their ends;
4. whole lines, ignoring indentation, when every line is off by the same amount: the
   replacement is then indented by that amount too;
5. all of the above again, with `read_file`'s line numbers taken off the start of each line,
   when every line of old_text starts with one.

Line ends: matching works on the file with Windows line ends made plain, which is how the model
sees it; positions are mapped back, and the replacement gets the line ends of the passage it
replaces. old_text and new_text that differ only in `\\r` change the line ends themselves, on
the exact bytes. When nothing matches, `miss_hint` says what's in the file near where the text
was meant to be, so the next try can succeed without reading the file again.

Tiers 1 to 3, the line ends and `miss_hint` are ported from opencode's edit tool
(https://github.com/anomalyco/opencode, packages/core/src/tool/plugin/edit.ts at d2942d9702).
Tiers 4 and 5 are this app's. opencode's licence:

    MIT License

    Copyright (c) 2025 opencode

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass

CRLF = "\r\n"

# One plain character for each typographic one, so positions in the text don't move.
_PLAIN = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **dict.fromkeys(
            "\u00a0\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000",
            " ",
        ),
    }
)

# read_file's line numbers: spaces, the number, a tab.
_LINE_NUMBER = re.compile(r"^ *\d+\t")

HINT_LINES = 12
HINT_LINE_CHARS = 200


def plain(text: str) -> str:
    return text.translate(_PLAIN)


@dataclass(frozen=True, slots=True)
class Match:
    start: int
    end: int
    # What goes in its place (LF line ends), when it isn't just new_text (tier 4 re-indents).
    replacement: str | None = None


@dataclass(slots=True)
class Found:
    """Where old_text is in the file, and how to replace it there."""

    matches: list[Match]
    replace: Callable[[Match], str]
    how: str  # which tier found it: exact, typography, trailing spaces, indentation…


# --- tiers (on text with LF line ends) -------------------------------------------------


def find_occurrences(content: str, search: str) -> list[Match]:
    """Every place `search` is, not overlapping."""
    out: list[Match] = []
    i = content.find(search)
    while i != -1 and search:
        out.append(Match(i, i + len(search)))
        i = content.find(search, i + len(search))
    return out


@dataclass(frozen=True, slots=True)
class _Line:
    start: int
    end: int  # after its line end
    text: str  # without its line end
    content_end: int  # before its line end (and a lone \r)
    newline: bool


def _lines(content: str) -> list[_Line]:
    out: list[_Line] = []
    for m in re.finditer(r"[^\n]*(?:\n|$)", content):
        if m.group() == "":
            continue
        newline = m.group().endswith("\n")
        text = m.group()[:-1] if newline else m.group()
        content_end = m.start() + len(text) - (1 if text.endswith("\r") else 0)
        out.append(_Line(m.start(), m.end(), text, content_end, newline))
    return out


def _non_overlapping(candidates: list[Match]) -> list[Match]:
    out: list[Match] = []
    for c in candidates:
        if not any(m.end > c.start and m.start < c.end for m in out):
            out.append(c)
    return out


def find_line_occurrences(content: str, search: str) -> list[Match]:
    """Runs of whole lines equal to `search`'s lines, ignoring spaces at their ends."""
    trailing_newline = search.endswith("\n")
    expected = search.split("\n")
    if trailing_newline:
        expected.pop()
    want = [plain(x.rstrip()) for x in expected]
    lines = _lines(content)
    candidates: list[Match] = []
    for i, line in enumerate(lines):
        actual = lines[i : i + len(expected)]
        if len(actual) != len(expected):
            continue
        if any(plain(a.text.rstrip()) != w for a, w in zip(actual, want, strict=True)):
            continue
        last = actual[-1]
        if trailing_newline and not last.newline:
            continue
        candidates.append(Match(line.start, last.end if trailing_newline else last.content_end))
    return _non_overlapping(candidates)


def _lead(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _shift(file_lines: list[str], old_lines: list[str]) -> tuple[str, str] | None:
    """How old_text's indentation differs from the file's, if by the same amount on every line:
    (added, removed): the file's lines start with `added` more, or `removed` less."""
    pairs = [(_lead(f), _lead(o)) for f, o in zip(file_lines, old_lines, strict=True) if o.strip()]
    if not pairs:
        return None
    if all(f.endswith(o) for f, o in pairs):
        added = {f[: len(f) - len(o)] for f, o in pairs}
        if len(added) == 1:
            return added.pop(), ""
    if all(o.endswith(f) for f, o in pairs):
        removed = {o[: len(o) - len(f)] for f, o in pairs}
        if len(removed) == 1:
            return "", removed.pop()
    return None


def _reindent(text: str, added: str, removed: str) -> str:
    out = []
    for line in text.split("\n"):
        if not line.strip():
            out.append(line)
        elif removed and line.startswith(removed):
            out.append(added + line[len(removed) :])
        else:
            out.append(added + line)
    return "\n".join(out)


def find_indented_occurrences(content: str, search: str, replacement: str) -> list[Match]:
    """Runs of whole lines equal to `search`'s lines but for indentation that is off by the same
    amount on every line. Each match carries `replacement` indented the way the file is."""
    trailing_newline = search.endswith("\n")
    expected = search.split("\n")
    if trailing_newline:
        expected.pop()
    want = [plain(x.strip()) for x in expected]
    if not any(want):
        return []
    lines = _lines(content)
    candidates: list[Match] = []
    for i, line in enumerate(lines):
        actual = lines[i : i + len(expected)]
        if len(actual) != len(expected):
            continue
        if any(plain(a.text.strip()) != w for a, w in zip(actual, want, strict=True)):
            continue
        last = actual[-1]
        if trailing_newline and not last.newline:
            continue
        shift = _shift([a.text for a in actual], expected)
        if shift is None:
            continue
        end = last.end if trailing_newline else last.content_end
        candidates.append(Match(line.start, end, _reindent(replacement, *shift)))
    return _non_overlapping(candidates)


def _tiers(view: str, search: str, replacement: str) -> tuple[list[Match], str]:
    found = find_occurrences(view, search)
    if found:
        return found, "exact"
    # plain() maps one character to one, so these positions hold in `view` too.
    found = find_occurrences(plain(view), plain(search))
    if found:
        return found, "typography"
    found = find_line_occurrences(view, search)
    if found:
        return found, "trailing spaces"
    found = find_indented_occurrences(view, search, replacement)
    if found:
        return found, "indentation"
    return [], ""


def strip_line_numbers(text: str) -> str | None:
    """`text` without read_file's line numbers, if every line that isn't empty has one."""
    lines = text.split("\n")
    filled = [x for x in lines if x.strip()]
    if not filled or not all(_LINE_NUMBER.match(x) for x in filled):
        return None
    return "\n".join(_LINE_NUMBER.sub("", x, count=1) for x in lines)


# --- line ends -------------------------------------------------------------------------


def line_ending(text: str, fallback: str) -> str:
    """The line end most of `text` uses, or `fallback` if it has none or it's a tie."""
    if CRLF not in text:
        return "\n" if "\n" in text else fallback
    crlf = text.count(CRLF)
    lf = text.count("\n") - crlf
    if crlf == lf:
        return fallback
    return CRLF if crlf > lf else "\n"


def find(source: str, old: str, new: str) -> Found:
    """Where `old` is in `source` and what replaces it there. `matches` is empty if nowhere."""
    if old.replace("\r", "") == new.replace("\r", ""):
        # Only the line ends differ: that's the change, so it applies to the exact bytes.
        return Found(find_occurrences(source, old), lambda m: new, "exact")

    has_cr = "\r" in source
    view = source.replace(CRLF, "\n") if has_cr else source
    search = old.replace(CRLF, "\n")
    replacement = new.replace(CRLF, "\n")
    found, how = _tiers(view, search, replacement)
    if not found:
        bare_search = strip_line_numbers(search)
        if bare_search is not None:
            bare_new = strip_line_numbers(replacement)
            replacement = bare_new if bare_new is not None else replacement
            found, how = _tiers(view, bare_search, replacement)
            how = f"{how}, without line numbers" if found else ""

    def text_for(m: Match) -> str:
        return m.replacement if m.replacement is not None else replacement

    if not has_cr:
        return Found(found, text_for, how)

    # Map positions in the LF view back to the file, and give the replacement the line ends
    # of the passage it replaces.
    removed = [m.start() - i for i, m in enumerate(re.finditer(CRLF, source))]
    file_ending = line_ending(source, "\n")
    mapped = [
        Match(
            m.start + bisect_left(removed, m.start),
            m.end + bisect_left(removed, m.end),
            m.replacement,
        )
        for m in found
    ]
    view_text = {(mm.start, mm.end): text_for(m) for mm, m in zip(mapped, found, strict=True)}

    def with_endings(m: Match) -> str:
        text = view_text[(m.start, m.end)]
        ending = line_ending(source[m.start : m.end], file_ending)
        return text.replace("\n", ending) if ending == CRLF else text

    return Found(mapped, with_endings, how)


def apply(source: str, found: Found, replace_all: bool) -> str:
    """`source` with the first match (or every one) replaced."""
    chosen = found.matches if replace_all else found.matches[:1]
    parts: list[str] = []
    at = 0
    for m in chosen:
        parts.append(source[at : m.start])
        parts.append(found.replace(m))
        at = m.end
    parts.append(source[at:])
    return "".join(parts)


# --- when nothing matches --------------------------------------------------------------


def unindented_lines(source: str, old: str) -> list[int]:
    """The line numbers (from 1) where old_text's lines are, all indentation aside, when that
    is the only way they match: the indentation is off by different amounts on different lines,
    so new_text can't be indented for sure. Empty if they aren't there, or are there twice."""
    view = source.replace(CRLF, "\n")
    expected = old.replace(CRLF, "\n").split("\n")
    if expected[-1] == "":
        expected.pop()
    want = [plain(x.strip()) for x in expected]
    if not any(want):
        return []
    lines = view.split("\n")
    starts = [
        i
        for i in range(len(lines) - len(want) + 1)
        if all(plain(lines[i + k].strip()) == w for k, w in enumerate(want))
    ]
    if len(starts) != 1:
        return []
    return list(range(starts[0] + 1, starts[0] + len(want) + 1))


def miss_hint(source: str, old: str, new: str, drawing: bool = False) -> str | None:
    """What's in the file where `old` was probably meant to be, numbered like read_file; or that
    `new` is in the file already (often an edit that was made before). None if unclear.

    Lines of `old` vote for where it starts when they match a line of the file, all spaces
    aside; at least half must agree. Only the lines from the first to the last that matched are
    shown, so a padded old_text can't reveal what comes after it."""
    view = source.replace(CRLF, "\n")
    replacement = new.replace(CRLF, "\n")
    if len(replacement.strip()) >= 20 and plain(replacement) in plain(view):
        where = "drawing" if drawing else "file"
        return f"new_text is already in the {where}, so this edit may have been made already."

    def key(line: str) -> str:
        return re.sub(r"\s+", " ", plain(line)).strip()

    def distinct(value: str) -> bool:
        return any(ch.isalnum() for ch in value)

    lines = view.split("\n")
    search = old.replace(CRLF, "\n").split("\n")
    positions: dict[str, list[int]] = {}
    for i, line in enumerate(lines):
        value = key(line)
        if distinct(value):
            positions.setdefault(value, []).append(i)
    votes: dict[int, int] = {}
    wanted = 0
    for offset, line in enumerate(search):
        value = key(line)
        if not distinct(value):
            continue
        wanted += 1
        for i in positions.get(value, []):
            votes[i - offset] = votes.get(i - offset, 0) + 1
    if not votes:
        return None
    start, count = max(votes.items(), key=lambda kv: (kv[1], -kv[0]))
    if count * 2 < wanted:
        return None
    matched = [
        start + offset
        for offset, line in enumerate(search)
        if key(line)
        and 0 <= start + offset < len(lines)
        and key(lines[start + offset]) == key(line)
    ]
    if not matched:
        return None
    first = matched[0]
    last = min(matched[-1] + 1, first + HINT_LINES)
    shown = []
    for n in range(first, last):
        line = lines[n]
        if len(line) > HINT_LINE_CHARS:
            line = line[:HINT_LINE_CHARS] + "…"
        shown.append(f"{n + 1:>6}\t{line}")
    where = "drawing, numbered" if drawing else "file (numbered as read_file shows them)"
    return f"The closest lines in the {where}:\n" + "\n".join(shown)
