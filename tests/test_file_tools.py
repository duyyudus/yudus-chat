"""The file tools for a chat's folder (tools/files.py), and how they fit into replies."""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_more_tools import answer, send_in_background
from test_tools import call_chunks, chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import default_registry
from yudus_chat.tools import files as ft
from yudus_chat.tools.registry import LEFT_OUT_TEXT, CallRunner, ToolContext, ToolResult, error_text

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


def ctx_for(folder: Path, data_dir: Path | None = None) -> ToolContext:
    return ToolContext(http=None, settings={}, work_dir=folder, data_dir=data_dir)  # type: ignore[arg-type]


async def call(tool: str, folder: Path, **args: Any) -> ToolResult:
    """Run a tool as a reply would: arguments cleaned up, errors turned into results."""
    tools = [t for t in ft.TOOLS if t.name == tool]
    out = await CallRunner(tools, ctx_for(folder)).run("c", tool, args)
    return out.result


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src" / "app").mkdir(parents=True)
    (root / "src" / "app" / "main.py").write_text("def main():\n    print('hi')\n")
    (root / "src" / "util.py").write_text("X = 1\n")
    (root / "README.md").write_text("# Project\n")
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "index.js").write_text("x")
    (root / "build").mkdir()
    (root / "build" / "out.js").write_text("compiled")
    (root / "logs").mkdir()
    (root / "logs" / "a.log").write_text("noise")
    (root / "logs" / "keep.log").write_text("kept")
    (root / ".gitignore").write_text("build/\n*.log\n")
    (root / "logs" / ".gitignore").write_text("!keep.log\n")
    return root


# --- paths -----------------------------------------------------------------------------


async def test_paths_stay_in_the_folder(project: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("no")
    for path in ("../secret.txt", str(tmp_path / "secret.txt"), "src/../../secret.txt"):
        r = await call("read_file", project, path=path)
        assert not r.ok and "outside the chat's folder" in r.text, path
    r = await call("write_file", project, path="../evil.txt", content="x")
    assert not r.ok and not (tmp_path / "evil.txt").exists()
    # An absolute path inside the folder is fine.
    r = await call("read_file", project, path=str(project / "README.md"))
    assert r.ok and "# Project" in r.text


async def test_the_data_folder_is_off_limits(tmp_path: Path) -> None:
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    (data / "yudus-chat.sqlite3").write_text("db")
    runner = CallRunner(ft.TOOLS, ctx_for(tmp_path, data_dir=data))
    out = await runner.run("c", "read_file", {"path": "data/yudus-chat.sqlite3"})
    assert not out.result.ok and "data folder" in out.result.text


async def test_no_folder_or_a_missing_one(tmp_path: Path) -> None:
    out = await CallRunner(ft.TOOLS, ToolContext(http=None, settings={})).run(  # type: ignore[arg-type]
        "c", "list_files", {}
    )
    assert not out.result.ok and "no folder" in out.result.text
    r = await call("list_files", tmp_path / "gone")
    assert not r.ok and "isn't there anymore" in r.text


# --- list_files ------------------------------------------------------------------------


async def test_list_is_a_tree_without_ignored_files(project: Path) -> None:
    r = await call("list_files", project)
    assert r.ok, r.text
    tree = r.text.split(":\n", 1)[1].split("\n\n")[0]
    # Sizes depend on the system's line ends.
    assert re.sub(r" \(\d+ B\)", "", tree).splitlines() == [
        "./",
        "  .gitignore",
        "  logs/",
        "    .gitignore",
        "    keep.log",
        "  README.md",
        "  src/",
        "    app/",
        "      main.py",
        "    util.py",
    ]
    assert "keep.log (4 B)" in tree
    assert r.meta["files"] == 6 and "preview" in r.meta
    # Asking for a skipped folder by name lists it.
    r = await call("list_files", project, path="node_modules")
    assert "index.js" in r.text


async def test_big_folders_are_folded(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ft, "MAX_LIST", 6)
    r = await call("list_files", project)
    assert "  src/ (2 files not shown)" in r.text and "main.py" not in r.text
    assert "list them with path" in r.text
    r = await call("list_files", project, path="src", depth=1)
    assert "  app/ (1 file not shown)" in r.text and "util.py" in r.text
    r = await call("list_files", project, path="README.md")
    assert not r.ok and "read_file" in r.text


# --- read_file -------------------------------------------------------------------------


async def test_read_numbers_lines_and_reads_on(project: Path) -> None:
    (project / "long.txt").write_text("".join(f"line {i}\n" for i in range(1, 11)))
    r = await call("read_file", project, path="long.txt", offset=3, limit=2)
    assert r.text.splitlines() == [
        "     3\tline 3",
        "     4\tline 4",
        "(Lines 3 to 4 of 10. Read on with offset=5.)",
    ]
    assert r.summary == "Lines 3-4 of 10" and r.meta["lines"] == [3, 4]
    r = await call("read_file", project, path="long.txt", offset="9")
    assert r.text.endswith("(Lines 9 to 10: the end of the file.)")
    r = await call("read_file", project, file_path="long.txt")
    assert r.text.endswith("(End of file: 10 lines.)")
    r = await call("read_file", project, path="long.txt", offset=50)
    assert not r.ok and "past its end" in r.text


async def test_read_cuts_long_lines_and_keeps_to_its_size(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "wide.txt").write_text("a" * 5000 + "\nshort\n")
    r = await call("read_file", project, path="wide.txt")
    assert "[line cut at 2000 characters]" in r.text and "short" in r.text
    # Bigger than the app-wide result limit (12,000), and not cut by it.
    (project / "big.txt").write_text("x" * 100 + "\n" * 0 + ("y" * 100 + "\n") * 300)
    r = await call("read_file", project, path="big.txt")
    assert len(r.text) > 30_000 and "Result cut off" not in r.text
    monkeypatch.setattr(ft, "READ_CHARS", 1000)
    r = await call("read_file", project, path="big.txt")
    assert "Read on with offset=" in r.text and len(r.text) < 1200


async def test_read_refuses_what_it_cant_show(project: Path) -> None:
    (project / "blob.bin").write_bytes(b"\x00\x01\x02" * 10)
    r = await call("read_file", project, path="blob.bin")
    assert not r.ok and "binary" in r.text
    r = await call("read_file", project, path="src")
    assert not r.ok and "list_files" in r.text
    r = await call("read_file", project, path="nope.txt")
    assert not r.ok and "There's no file nope.txt" in r.text
    (project / "empty.txt").write_text("")
    r = await call("read_file", project, path="empty.txt")
    assert r.ok and r.text == "empty.txt is empty."


async def test_read_shows_images_to_the_model(project: Path) -> None:
    (project / "dot.png").write_bytes(PNG)
    r = await call("read_file", project, path="dot.png")
    assert r.ok and r.summary == "Image"
    assert r.model_images == ["data:image/png;base64," + base64.b64encode(PNG).decode()]


# --- search_files ----------------------------------------------------------------------


async def test_search_text_regex_and_names(project: Path) -> None:
    r = await call("search_files", project, query="print(")
    assert r.text.splitlines()[1:] == ["src/app/main.py:2: print('hi')"]
    assert r.summary == "1 match" and r.meta == {
        "matches": 1,
        "files": 1,
        "preview": r.text,
    }
    r = await call("search_files", project, query=r"^def \w+")
    assert "src/app/main.py:1: def main():" in r.text
    # Patterns and plain text both work without saying which it is.
    r = await call("search_files", project, query="def main|x = 1")
    assert r.meta == {"matches": 2, "files": 2, "preview": r.text}
    r = await call("search_files", project, query="print('hi')")  # as a pattern: print'hi'
    assert r.meta["matches"] == 1
    r = await call("search_files", project, query="(?i)DEF MAIN")
    assert r.meta["matches"] == 1
    r = await call("search_files", project, query="X = 1", case_sensitive=False)
    assert "src/util.py:1" in r.text
    r = await call("search_files", project, query="x = 1", case_sensitive="true")
    assert r.meta["matches"] == 0
    # Names only, and both together.
    r = await call("search_files", project, glob="*.py")
    assert r.text.splitlines()[1:] == ["src/app/main.py", "src/util.py"]
    r = await call("search_files", project, query="1", glob="src/*.py")
    assert r.meta["matches"] == 1
    # Ignored files aren't searched.
    r = await call("search_files", project, query="compiled")
    assert r.meta["matches"] == 0
    r = await call("search_files", project, query="kept", path="logs")
    assert r.meta["matches"] == 1


async def test_search_errors_and_caps(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = await call("search_files", project)
    assert not r.ok and "Give a query" in r.text
    r = await call("search_files", project, query="(unclosed")
    assert r.ok and r.meta["matches"] == 0  # not a pattern: searched as text
    (project / "many.txt").write_text("hit\n" * 10)
    monkeypatch.setattr(ft, "MAX_MATCHES", 3)
    r = await call("search_files", project, query="hit")
    assert r.meta["matches"] == 3 and "Stopped at 3 matches" in r.text


# --- write_file / edit_file ------------------------------------------------------------


async def test_write_creates_and_replaces(project: Path) -> None:
    r = await call("write_file", project, path="docs/new/notes.md", content="a\nb\n")
    assert r.ok and r.summary == "Created" and r.meta["lines"] == 2
    assert (project / "docs" / "new" / "notes.md").read_bytes() == b"a\nb\n"
    r = await call("write_file", project, path="docs/new/notes.md", content="c")
    assert r.ok and r.summary == "Replaced"
    assert (project / "docs" / "new" / "notes.md").read_text() == "c"
    r = await call("write_file", project, path="src", content="x")
    assert not r.ok and "is a folder" in r.text
    (project / ".git").mkdir()
    r = await call("write_file", project, path=".git/config", content="x")
    assert not r.ok and ".git" in r.text


async def test_the_note_for_left_out_text_is_never_written(project: Path) -> None:
    ctx = ctx_for(project)
    (project / "keep.txt").write_text("one\ntwo\n")
    note = f"a\n{LEFT_OUT_TEXT}\n"
    for run, args in (
        (ft.write_file, {"content": note}),
        (ft.edit_file, {"old_text": "one", "new_text": note}),
        (ft.edit_file, {"old_text": LEFT_OUT_TEXT, "new_text": "x"}),
    ):
        with pytest.raises(ft.FileToolError, match="Read the file"):
            await run({"path": "keep.txt", **args}, ctx)
    assert (project / "keep.txt").read_text() == "one\ntwo\n"


async def test_edit_replaces_one_exact_match(project: Path) -> None:
    r = await call(
        "edit_file",
        project,
        path="src/app/main.py",
        old_text="print('hi')",
        new_text="print('bye')",
    )
    assert r.ok and r.meta.pop("seen")
    assert r.meta == {
        "path": "src/app/main.py",
        "replacements": 1,
        "line": 2,
        "match": "exact",
        "diff": "@@ -1,2 +1,2 @@\n def main():\n-    print('hi')\n+    print('bye')",
        "added": 1,
        "removed": 1,
    }
    assert (project / "src" / "app" / "main.py").read_text() == "def main():\n    print('bye')\n"
    r = await call("edit_file", project, path="src/app/main.py", old="nope", new="x")
    assert not r.ok and "wasn't found" in r.text
    r = await call("edit_file", project, path="src/app/main.py", old_text="x", new_text="x")
    assert not r.ok and "the same" in r.text
    r = await call("edit_file", project, path="missing.py", old_text="a", new_text="b")
    assert not r.ok and "write_file" in r.text


async def test_edit_many_matches(project: Path) -> None:
    (project / "dup.txt").write_text("a\nb\na\nc\na\n")
    r = await call("edit_file", project, path="dup.txt", old_text="a", new_text="z")
    assert not r.ok and "3 times (lines 1, 3, 5)" in r.text
    assert (project / "dup.txt").read_text() == "a\nb\na\nc\na\n"
    r = await call(
        "edit_file", project, path="dup.txt", old_text="a", new_text="z", replace_all="yes"
    )
    assert r.ok and r.meta["replacements"] == 3
    assert (project / "dup.txt").read_text() == "z\nb\nz\nc\nz\n"
    r = await call("edit_file", project, path="dup.txt", old_text="z\nb", new_text="q", all="false")
    assert r.ok and (project / "dup.txt").read_text() == "q\nz\nc\nz\n"


async def test_edit_keeps_windows_line_ends_and_bom(project: Path) -> None:
    f = project / "win.txt"
    f.write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\nthree\r\n")
    r = await call("edit_file", project, path="win.txt", old_text="one\ntwo", new_text="1\n2")
    assert r.ok, r.text
    assert f.read_bytes() == b"\xef\xbb\xbf1\r\n2\r\nthree\r\n"


@pytest.mark.parametrize(
    ("was", "content", "now"),
    [
        (b"a\r\nb\r\n", "a\nc\n", b"a\r\nc\r\n"),
        (b"a\r\nb\r\n", "a\r\nc\n", b"a\r\nc\r\n"),  # not doubled
        (b"\xef\xbb\xbfa\r\nb", "a\nc", b"\xef\xbb\xbfa\r\nc"),
        (b"\xef\xbb\xbfa\n", "\ufeffc\n", b"\xef\xbb\xbfc\n"),
        (b"a\nb\n", "a\nc\n", b"a\nc\n"),
        (b"a\r\nb\n", "a\nc\n", b"a\nc\n"),  # both kinds: none to keep
        (b"a", "a\nc\n", b"a\nc\n"),
    ],
)
async def test_write_keeps_line_ends_and_bom(
    project: Path, was: bytes, content: str, now: bytes
) -> None:
    f = project / "win.txt"
    f.write_bytes(was)
    r = await call("write_file", project, path="win.txt", content=content)
    assert r.ok, r.text
    assert f.read_bytes() == now and r.meta["bytes"] == len(now)


# --- in the registry and replies -------------------------------------------------------


async def test_reads_aren_t_reused_after_an_edit(project: Path) -> None:
    runner = CallRunner(ft.TOOLS, ctx_for(project))
    first = await runner.run("1", "read_file", {"path": "src/util.py"})
    await runner.run("2", "edit_file", {"path": "src/util.py", "old_text": "1", "new_text": "2"})
    again = await runner.run("3", "read_file", {"path": "src/util.py"})
    assert "X = 1" in first.result.text and "X = 2" in again.result.text and not again.cached


def test_file_tools_only_with_a_folder() -> None:
    registry = default_registry()
    names = {t.name for t in registry.enabled({}, None)}
    assert "read_file" not in names and "web_search" in names
    tools = {t.name: t for t in registry.enabled({}, None, folder=True)}
    assert {"list_files", "read_file", "search_files", "write_file", "edit_file"} <= set(tools)
    assert tools["write_file"].needs_approval and tools["edit_file"].needs_approval
    assert not tools["read_file"].needs_approval
    # Settings can turn them off, or change who asks.
    off = registry.enabled({"tools_enabled": {"read_file": False}}, None, folder=True)
    assert "read_file" not in {t.name for t in off}
    auto = registry.enabled({"tool_approval": {"edit_file": "auto"}}, None, folder=True)
    assert not next(t for t in auto if t.name == "edit_file").needs_approval


def test_guidance_for_the_file_tools(tmp_path: Path) -> None:
    text = tool_guidance(ft.TOOLS, work_dir=tmp_path)
    assert "working in a folder" in text and "edit_file" in text
    assert "run_python starts" not in text


def test_editing_a_file_through_a_reply(
    client: TestClient,  # noqa: F811
    llm,  # noqa: F811
    chat: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    (tmp_path / "notes.txt").write_text("colour\n")
    # Without a folder the model isn't offered the file tools.
    llm.say("Hi.")
    send_in_background(client, chat["id"], "hello")[0].join(10)
    offered = [t["function"]["name"] for t in llm.requests[-1].get("tools") or []]
    assert "read_file" not in offered

    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    edit = {"path": "notes.txt", "old_text": "colour", "new_text": "color"}
    llm.reply(*call_chunks(("c1", "read_file", {"path": "notes.txt"}), ("c2", "edit_file", edit)))
    llm.say("Fixed the spelling.")
    t, box = send_in_background(client, chat["id"], "use US spelling")
    answer(client, chat["id"], "c2")  # reading ran by itself; the edit asks
    t.join(10)
    assert (tmp_path / "notes.txt").read_text() == "color\n"
    request = llm.requests[-2]
    offered = [x["function"]["name"] for x in request["tools"]]
    assert {"list_files", "read_file", "edit_file"} <= set(offered)
    assert "edit_file" in request["messages"][0]["content"]
    statuses = [(d["call_id"], d["status"]) for e, d in box["events"] if e == "tool_status"]
    assert ("c2", "needs_approval") in statuses and ("c1", "needs_approval") not in statuses
    # The question comes with the change's diff, and the card keeps it afterwards.
    [asked] = [
        d for e, d in box["events"] if e == "tool_status" and d["status"] == "needs_approval"
    ]
    assert asked["meta"]["diff"] == "@@ -1 +1 @@\n-colour\n+color"
    [result] = [d for e, d in box["events"] if e == "tool_result" and d["call_id"] == "c2"]
    assert (result["meta"]["added"], result["meta"]["removed"]) == (1, 1)

    # An edit that can't be made fails at once: nobody is asked to allow it.
    bad = {"path": "notes.txt", "old_text": "colour", "new_text": "x"}
    llm.reply(*call_chunks(("c3", "edit_file", bad)))
    llm.say("It's spelled that way already.")
    t, box = send_in_background(client, chat["id"], "again")
    t.join(10)
    assert (tmp_path / "notes.txt").read_text() == "color\n"
    asked = [(d["call_id"], d["status"]) for e, d in box["events"] if e == "tool_status"]
    assert ("c3", "needs_approval") not in asked
    [result] = [d for e, d in box["events"] if e == "tool_result" and d["call_id"] == "c3"]
    assert result["status"] == "error" and "wasn't found" in result["summary"]


def test_diffs_of_writes(project: Path) -> None:
    folder = ft.Folder(project, None)
    new = ft.plan_write(folder, project / "new.txt", "a\nb\n")
    assert new.meta["diff"] == "@@ -0,0 +1,2 @@\n+a\n+b" and new.meta["added"] == 2
    assert not (project / "new.txt").exists()  # planning writes nothing

    same = ft.plan_write(folder, project / "README.md", "# Project\n")
    assert (same.meta["diff"], same.meta["added"], same.meta["removed"]) == ("", 0, 0)

    (project / "logo.png").write_bytes(b"\x89PNG\x00\x00")
    binary = ft.plan_write(folder, project / "logo.png", "text\n")
    assert binary.meta["replaces_binary"] and binary.meta["diff"] == "@@ -0,0 +1 @@\n+text"


def test_long_diffs_are_cut() -> None:
    d = ft.file_diff(None, "".join(f"line {i}\n" for i in range(1000)))
    shown = d["diff"].splitlines()
    assert d["added"] == 1000 and len(shown) == ft.MAX_DIFF_LINES + 1
    assert shown[-1] == f"… {1001 - ft.MAX_DIFF_LINES} more lines of the diff not shown"


# --- links -----------------------------------------------------------------------------


def make_link(link: Path, target: Path, junction: bool = False) -> None:
    """A symlink (or a Windows junction) at `link`, or skip the test where it can't be made."""
    try:
        if junction:
            import _winapi  # Windows only

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=target.is_dir())
    except (ImportError, OSError, NotImplementedError) as exc:
        pytest.skip(f"can't make a link here: {exc}")


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    away = tmp_path / "outside"
    away.mkdir()
    (away / "secret.txt").write_text("TOP SECRET\n")
    return away


async def _hidden_everywhere(project: Path, path: str) -> None:
    r = await call("search_files", project, query="SECRET")
    assert r.ok and r.meta["matches"] == 0, r.text
    r = await call("search_files", project, glob="secret.txt")
    assert r.meta["files"] == 0, r.text
    r = await call("list_files", project)
    assert "secret" not in r.text
    r = await call("read_file", project, path=path)
    assert not r.ok and "outside the chat's folder" in r.text


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows thing")
async def test_a_junction_out_of_the_folder_is_not_followed(project: Path, outside: Path) -> None:
    make_link(project / "linked", outside, junction=True)
    await _hidden_everywhere(project, "linked/secret.txt")


async def test_a_linked_folder_out_of_the_folder_is_not_followed(
    project: Path, outside: Path
) -> None:
    make_link(project / "linked", outside)
    await _hidden_everywhere(project, "linked/secret.txt")


async def test_a_linked_file_out_of_the_folder_is_left_out(project: Path, outside: Path) -> None:
    make_link(project / "key.txt", outside / "secret.txt")
    await _hidden_everywhere(project, "key.txt")
    r = await call("edit_file", project, path="key.txt", old_text="TOP", new_text="NO")
    assert not r.ok and (outside / "secret.txt").read_text() == "TOP SECRET\n"


async def test_links_that_stay_inside_work(project: Path) -> None:
    make_link(project / "main_link.py", project / "src" / "app" / "main.py")
    make_link(project / "app_link", project / "src" / "app")
    r = await call("search_files", project, query="print(")
    # Found through the linked file, but not twice through the linked folder.
    assert sorted(r.text.splitlines()[1:]) == [
        "main_link.py:2: print('hi')",
        "src/app/main.py:2: print('hi')",
    ]
    r = await call("read_file", project, path="app_link/main.py")
    assert r.ok


async def test_the_systems_errors_dont_tell_the_full_path(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_: object) -> None:
        raise PermissionError(13, "Permission denied", str(project / "README.md"))

    monkeypatch.setattr(ft, "read_text", locked)
    r = await call("read_file", project, path="README.md")
    assert not r.ok and r.text == "Error: Permission denied: README.md"
    both = PermissionError(13, "Permission denied", str(project / ".x.tmp"), None, "C:/a/b.txt")
    assert error_text(both) == "Permission denied: b.txt"
