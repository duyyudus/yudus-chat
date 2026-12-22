"""Private files always ask, and a file that changed is read again before it is changed."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_file_tools import ctx_for
from test_more_tools import answer, send_in_background
from test_tools import call_chunks, chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat.agent_loop import Approvals
from yudus_chat.tools import default_registry
from yudus_chat.tools import files as ft
from yudus_chat.tools.registry import CallRunner


@pytest.mark.parametrize(
    ("name", "private"),
    [
        (".env", True),
        ("web/.ENV.local", True),
        ("prod.env", True),
        (".env.example", False),
        ("credentials.json.sample", False),
        ("certs/server.pem", True),
        ("id_ed25519", True),
        ("id_ed25519.pub", False),
        (".ssh/config", True),
        ("config/secrets.yaml", True),
        (".npmrc", True),
        (".env.", True),
        (".env::$DATA", True),
        ("environment.py", False),
        ("secrets.py", False),
        ("keys.md", False),
    ],
)
def test_private_names(name: str, private: bool) -> None:
    assert ft.is_private(Path(name)) is private


async def test_a_link_to_a_private_file_is_private(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("A=1")
    try:
        os.symlink(tmp_path / ".env", tmp_path / "notes.txt")
    except OSError:
        pytest.skip("links need rights here")
    assert ft.is_private_change({"path": "notes.txt"}, ctx_for(tmp_path))


def test_every_file_writer_has_the_check() -> None:
    names = {"write_file", "edit_file", "write_workbook", "edit_workbook", "write_document"}
    names.add("format_workbook")
    tools = {t.name: t for t in default_registry().all()}
    assert all(tools[n].always_ask is ft.is_private_change for n in names)


async def test_asks_even_when_settings_say_not_to(tmp_path: Path) -> None:
    from dataclasses import replace

    asked: list[dict[str, Any]] = []

    async def no(call_id, tool, args, preview) -> bool:
        asked.append(preview)
        return False

    tools = [replace(t, needs_approval=False) for t in ft.TOOLS]
    runner = CallRunner(tools, ctx_for(tmp_path), no)
    out = await runner.run("a", "write_file", {"path": "a.txt", "content": "x"})
    assert out.result.ok and not asked
    out = await runner.run("b", "write_file", {"path": ".env", "content": "x"})
    assert out.status == "skipped" and asked[0]["always_asks"] and asked[0]["diff"]
    assert not (tmp_path / ".env").exists()


async def test_always_doesnt_answer_a_private_call() -> None:
    import asyncio

    a = Approvals()
    plain = asyncio.create_task(a.wait("c1", "write_file"))
    private = asyncio.create_task(a.wait("c2", "write_file", True))
    await asyncio.sleep(0)
    a.answer("c1", True, always=True)
    await asyncio.sleep(0)
    assert plain.done() and not private.done() and a.pending() == ["c2"]
    a.answer("c2", True)
    assert await private is True


def test_private_files_through_a_reply(
    client: TestClient,  # noqa: F811
    llm,  # noqa: F811
    chat: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    url = f"/api/chats/{chat['id']}"
    client.patch(url, json={"work_dir": str(tmp_path), "allow_tools": ["write_file"]})
    llm.reply(
        *call_chunks(
            ("c1", "write_file", {"path": "a.txt", "content": "x"}),
            ("c2", "write_file", {"path": ".env", "content": "A=1"}),
        )
    )
    llm.say("Done.")
    t, box = send_in_background(client, chat["id"], "go")
    answer(client, chat["id"], "c2", always=True)
    t.join(10)
    asked = [d for e, d in box["events"] if e == "tool_status" and d["status"] == "needs_approval"]
    assert [d["call_id"] for d in asked] == ["c2"] and asked[0]["meta"]["always_asks"]
    assert (tmp_path / ".env").read_text() == "A=1"
    assert client.get(url).json()["allow_tools"] == ["write_file"]
    # "Always" on a private file doesn't allow the tool for the rest of the chat.
    client.patch(url, json={"allow_tools": []})
    llm.reply(*call_chunks(("c3", "write_file", {"path": ".env", "content": "A=2"})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "go")
    answer(client, chat["id"], "c3", always=True)
    t.join(10)
    assert client.get(url).json()["allow_tools"] == []


# --- files that changed since they were read ----------------------------------------------


async def test_a_changed_file_is_read_again_first(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("one\ntwo\n")
    ctx = ctx_for(tmp_path)
    runner = CallRunner(ft.TOOLS, ctx)
    edit = {"path": "a.txt", "old_text": "one", "new_text": "1"}
    await runner.run("a", "read_file", {"path": "a.txt"})
    path.write_text("one\ntwo\nthree\n")
    for name, args in (("edit_file", edit), ("write_file", {"path": "a.txt", "content": "x"})):
        out = await runner.run("b", name, args)
        assert not out.result.ok and "changed since you last read" in out.result.text
    with pytest.raises(ft.FileToolError, match="changed since"):
        await ft.preview_edit(edit, ctx)
    assert path.read_text() == "one\ntwo\nthree\n"
    await runner.run("c", "read_file", {"path": "a.txt"})
    # Its own changes don't count, and a deleted file can be written again.
    assert (await runner.run("d", "edit_file", edit)).result.ok
    more = {"path": "a.txt", "old_text": "two", "new_text": "2"}
    assert (await runner.run("e", "edit_file", more)).result.ok
    assert path.read_text() == "1\n2\nthree\n"
    path.unlink()
    out = await runner.run("f", "write_file", {"path": "a.txt", "content": "new"})
    assert out.result.ok
    # A file it never read has nothing to compare with.
    (tmp_path / "b.txt").write_text("b")
    out = await runner.run("g", "edit_file", {"path": "b.txt", "old_text": "b", "new_text": "c"})
    assert out.result.ok


def test_a_file_the_user_changed_between_replies(
    client: TestClient,  # noqa: F811
    llm,  # noqa: F811
    chat: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    path = tmp_path / "a.txt"
    path.write_text("one\n")
    url = f"/api/chats/{chat['id']}"
    client.patch(url, json={"work_dir": str(tmp_path), "allow_tools": ["edit_file", "write_file"]})
    llm.reply(*call_chunks(("c1", "read_file", {"path": "a.txt"})))
    llm.say("Read.")
    send_in_background(client, chat["id"], "read it")[0].join(10)
    path.write_text("one\nmine\n")
    write = {"path": "a.txt", "content": "two\n"}
    llm.reply(*call_chunks(("c2", "write_file", write)))
    llm.reply(*call_chunks(("c3", "read_file", {"path": "a.txt"})))
    llm.reply(*call_chunks(("c4", "write_file", {**write, "content": "two\nmine\n"})))
    llm.say("Done.")
    t, box = send_in_background(client, chat["id"], "make it two")
    t.join(10)
    ok = {d["call_id"]: d["ok"] for e, d in box["events"] if e == "tool_result"}
    assert ok == {"c2": False, "c3": True, "c4": True}
    assert path.read_text() == "two\nmine\n"
