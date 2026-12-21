"""The forgiving match behind edit_file (tools/edit_match.py), and edit_file using it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from yudus_chat.tools import edit_match as em
from yudus_chat.tools import files as ft
from yudus_chat.tools.registry import CallRunner, ToolContext, ToolResult


def edited(source: str, old: str, new: str, replace_all: bool = False) -> tuple[str, str]:
    found = em.find(source, old, new)
    assert found.matches, f"no match for {old!r}"
    return em.apply(source, found, replace_all), found.how


CODE = "def f():\n    x = 1\n    return x\n"


# --- tiers -----------------------------------------------------------------------------


def test_exact_comes_first() -> None:
    assert edited(CODE, "x = 1", "x = 2") == ("def f():\n    x = 2\n    return x\n", "exact")


def test_typographic_quotes_dashes_and_spaces_are_forgiven() -> None:
    src = 'say("it\'s fine") - ok\n'
    out, how = edited(src, "say(\u201cit\u2019s fine\u201d)\u00a0\u2014 ok", 'say("yes")')
    assert (out, how) == ('say("yes")\n', "typography")


def test_spaces_at_line_ends_are_forgiven() -> None:
    src = "a = 1   \nb = 2\n"
    out, how = edited(src, "a = 1\nb = 2", "a = 3\nb = 4")
    assert (out, how) == ("a = 3\nb = 4\n", "trailing spaces")


def test_indentation_off_by_the_same_amount_is_forgiven_and_new_text_follows() -> None:
    # The model dropped the 4 spaces of indentation from every line.
    out, how = edited(CODE, "x = 1\nreturn x", "x = 2\nif x:\n    return x")
    assert how == "indentation"
    assert out == "def f():\n    x = 2\n    if x:\n        return x\n"


def test_indentation_added_by_the_model_is_taken_off() -> None:
    out, how = edited("a\nb\n", "  a\n  b", "  a\n  c")
    assert (out, how) == ("a\nc\n", "indentation")


def test_uneven_indentation_is_not_guessed() -> None:
    # Line 1 is off by 4, line 2 by 8: that's a different passage, not a loose copy.
    assert not em.find("    a\n        b\n", "a\nb", "c").matches


def test_read_file_line_numbers_are_taken_off() -> None:
    old = "     2\t    x = 1\n     3\t    return x"
    new = "     2\t    x = 2\n     3\t    return x"
    out, how = edited(CODE, old, new)
    assert (out, how) == ("def f():\n    x = 2\n    return x\n", "exact, without line numbers")


def test_line_numbers_are_only_taken_off_when_every_line_has_one() -> None:
    assert em.strip_line_numbers("1\tok\nno number") is None
    assert em.strip_line_numbers("  12\tok\n\n  13\tok") == "ok\n\nok"


def test_matches_counted_on_the_tier_that_found_them() -> None:
    found = em.find("x = 1\nx = 1  \n", "x = 1", "x = 2")
    assert len(found.matches) == 2 and found.how == "exact"


# --- line ends -------------------------------------------------------------------------


def test_windows_line_ends_are_matched_and_kept() -> None:
    src = "a\r\nb\r\nc\r\n"
    out, _ = edited(src, "a\nb", "a\nB\nb2")
    assert out == "a\r\nB\r\nb2\r\nc\r\n"


def test_mixed_line_ends_keep_the_passage_own() -> None:
    src = "a\r\nb\r\nc\nd\n"
    assert edited(src, "c\nd", "C\nD")[0] == "a\r\nb\r\nC\nD\n"
    assert edited(src, "a\nb", "A\nB")[0] == "A\r\nB\r\nc\nd\n"


def test_changing_only_line_ends_works_on_the_bytes() -> None:
    assert edited("a\r\nb\n", "a\r\n", "a\n")[0] == "a\nb\n"


def test_positions_map_back_after_windows_line_ends() -> None:
    src = "one\r\ntwo\r\nthree\r\n"
    found = em.find(src, "three", "3")
    assert [(m.start, m.end) for m in found.matches] == [(10, 15)]


# --- hints -----------------------------------------------------------------------------


def test_the_hint_shows_the_closest_lines() -> None:
    src = "\n".join(f"line {i}" for i in range(1, 30)) + "\n"
    hint = em.miss_hint(src, "line 10\nline 11 changed\nline 12", "x")
    assert hint is not None
    assert hint.splitlines()[1:] == ["    10\tline 10", "    11\tline 11", "    12\tline 12"]


def test_the_hint_says_when_the_edit_is_made_already() -> None:
    src = "def greet(name):\n    return f'hello {name}'\n"
    hint = em.miss_hint(src, "def greet():", "def greet(name):\n    return f'hello {name}'")
    assert hint and "already" in hint


def test_no_hint_when_too_few_lines_agree() -> None:
    assert em.miss_hint("alpha\nbeta\n", "gamma\ndelta\nalpha", "x") is None


def test_the_hint_shows_no_lines_after_the_last_that_matched() -> None:
    src = "a1\nb2\nc3\nsecret4\n"
    hint = em.miss_hint(src, "a1\nb2\nzz\nqq", "x")
    assert hint and "secret4" not in hint and "c3" not in hint


# --- through edit_file -----------------------------------------------------------------


async def call(folder: Path, **args: Any) -> ToolResult:
    ctx = ToolContext(http=None, settings={}, work_dir=folder)  # type: ignore[arg-type]
    out = await CallRunner([ft.EDIT_FILE], ctx).run("c", "edit_file", args)
    return out.result


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_bytes(CODE.encode())
    return tmp_path


async def test_edit_file_says_when_it_matched_loosely(folder: Path) -> None:
    r = await call(folder, path="app.py", old_text="x = 1\nreturn x", new_text="return 1")
    assert r.ok and "different indentation" in r.text and r.meta["match"] == "indentation"
    assert (folder / "app.py").read_bytes() == b"def f():\n    return 1\n"


async def test_edit_file_takes_opencode_argument_names(folder: Path) -> None:
    r = await call(folder, path="app.py", oldString="x = 1", newString="x = 2", replaceAll=True)
    assert r.ok, r.text


async def test_edit_file_miss_gives_the_closest_lines(folder: Path) -> None:
    r = await call(folder, path="app.py", old_text="def f():\n    y = 1\n    return x", new_text="")
    assert not r.ok
    assert "closest lines" in r.text and "     1\tdef f():" in r.text
    assert (folder / "app.py").read_bytes() == CODE.encode()


async def test_edit_file_refuses_an_edit_that_changes_nothing(folder: Path) -> None:
    r = await call(folder, path="app.py", old_text="x = 1  ", new_text="x = 1")
    assert not r.ok and "leaves app.py as it is" in r.text


async def test_edit_file_says_when_only_the_indentation_is_wrong(folder: Path) -> None:
    # Every line flattened to no indentation: the lines are found, but new_text can't be
    # indented for sure, so the edit asks for the file's indentation and shows it.
    r = await call(folder, path="app.py", old_text="def f():\nx = 1", new_text="def f():\nx = 2")
    assert not r.ok
    assert "lines 1 to 2" in r.text and "     2\t    x = 1" in r.text
    assert (folder / "app.py").read_bytes() == CODE.encode()


def test_unindented_lines_must_be_found_once() -> None:
    assert em.unindented_lines("  a\n    b\n", "a\nb") == [1, 2]
    assert em.unindented_lines("  a\n    b\n a\n  b\n", "a\nb") == []
    assert em.unindented_lines("a\n", "zz") == []
