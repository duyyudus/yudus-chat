"""Helper agents (tools/task.py, helper.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from test_git_read import make_repo
from test_more_tools import send_in_background
from test_tools import call_chunks, chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat import helper
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import default_registry
from yudus_chat.tools.registry import CallRunner, ToolContext

WITH_COMMANDS: dict[str, Any] = {"tools_enabled": {"run_command": True}}


def test_a_helper_can_only_look(tmp_path: Path) -> None:
    tools = default_registry().enabled(WITH_COMMANDS, None, folder=True)
    mine = helper.helper_tools(tools, WITH_COMMANDS)
    assert {t.name for t in mine} == {"run_command", *helper.READ_TOOLS}
    assert not any(t.needs_approval for t in mine)
    # The chat's own run_command still asks.
    assert next(t for t in tools if t.name == "run_command").needs_approval
    # Reading git without asking is off: no commands at all.
    asks = {**WITH_COMMANDS, "run_command": {"git_unasked": False}}
    assert "run_command" not in {t.name for t in helper.helper_tools(tools, asks)}
    # Nothing to read with: no helpers.
    lists = [t for t in tools if t.name in ("list_files", "run_command", "write_file")]
    assert helper.helper_tools(lists, WITH_COMMANDS) == []


async def test_a_helpers_commands(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "work")
    tools = default_registry().enabled(WITH_COMMANDS, None, folder=True)
    mine = helper.helper_tools(tools, WITH_COMMANDS)
    ctx = ToolContext(http=None, settings=WITH_COMMANDS, work_dir=repo)  # type: ignore[arg-type]
    runner = CallRunner(mine, ctx)
    log = (await runner.run("1", "run_command", {"command": "git log --oneline"})).result
    assert log.ok and "First commit" in log.text
    for command in ("echo hi > made.txt", "git commit -m x", "git log | cat"):
        r = (await runner.run("2", "run_command", {"command": command})).result
        assert not r.ok and "only run plain git" in r.text
    assert not (repo / "made.txt").exists()


def test_in_the_prompt(tmp_path: Path) -> None:
    tools = default_registry().enabled({}, None, folder=True)
    assert "give it to a helper" in tool_guidance(tools, work_dir=tmp_path)
    without = [t for t in tools if t.name != "task"]
    assert "to a helper" not in tool_guidance(without, work_dir=tmp_path)


def test_through_a_reply(client, llm, chat, tmp_path: Path) -> None:  # noqa: F811
    (tmp_path / "notes.txt").write_text("The port is 8123.\n")
    (tmp_path / "AGENTS.md").write_text("Say ports in full.\n")
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    job = {"description": "Find the port", "prompt": "Which port do the notes give?"}
    llm.reply(*call_chunks(("c1", "task", job)))
    llm.reply(*call_chunks(("h1", "read_file", {"path": "notes.txt"})))
    llm.say("8123 (notes.txt:1)")
    llm.say("It's port 8123.")
    t, box = send_in_background(client, chat["id"], "which port?")
    t.join(10)
    first, helper1, helper2, last = llm.requests
    assert "task" in {t["function"]["name"] for t in first["tools"]}
    # A conversation of its own, with the folder's instructions and only tools that read.
    system, user = helper1["messages"]
    assert "You are a helper agent" in system["content"]
    assert "Say ports in full." in system["content"]
    assert user == {"role": "user", "content": job["prompt"]}
    assert {t["function"]["name"] for t in helper1["tools"]} == set(helper.READ_TOOLS)
    assert "8123" in helper2["messages"][-1]["content"]
    # The chat gets the report, not what was read on the way.
    assert last["messages"][-1]["content"] == "8123 (notes.txt:1)"
    assert "The port is" not in str(last["messages"])
    progress = [d for e, d in box["events"] if e == "tool_progress"]
    assert progress[0] == {
        "call_id": "c1",
        "meta": {"steps": [{"name": "read_file", "target": "notes.txt"}]},
    }
    # The helper's text and calls don't show up as the reply's own.
    assert "".join(d["text"] for e, d in box["events"] if e == "content_delta") == (
        "It's port 8123."
    )
    assert [d["call_id"] for e, d in box["events"] if e == "tool_call"] == ["c1"]
    [call] = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]["tool_calls"][0]["calls"]
    assert (call["status"], call["summary"]) == ("done", "1 step")
    assert call["meta"]["report"] == "8123 (notes.txt:1)"
    assert call["meta"]["steps"][0]["ok"] is True


def test_a_failed_helper_doesnt_end_the_reply(client, llm, chat, tmp_path) -> None:  # noqa: F811
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look"})))
    llm.replies.append(500)
    llm.say("I'll look myself.")
    t, box = send_in_background(client, chat["id"], "look")
    t.join(10)
    result = next(d for e, d in box["events"] if e == "tool_result")
    assert not result["ok"] and result["summary"] == "Failed"
    assert "the helper failed" in llm.requests[-1]["messages"][-1]["content"]
    assert "I'll look myself." in str(box["events"])


def test_a_long_report_isnt_cut(client, llm, chat, tmp_path) -> None:  # noqa: F811
    # The limit in Settings is for web pages; a report that took minutes keeps its end.
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    client.put("/api/settings", json={"tool_result_limit": 1000})
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look"})))
    llm.say("x" * 5000 + " the end")
    llm.say("Right.")
    t, _ = send_in_background(client, chat["id"], "look")
    t.join(10)
    assert llm.requests[-1]["messages"][-1]["content"].endswith("x the end")


async def test_only_so_many_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    now = most = 0

    async def loop(emit: Any, *, state: Any, **_: Any) -> str:
        nonlocal now, most
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.01)
        now -= 1
        state.content.append("done")
        return "stop"

    monkeypatch.setattr(helper, "run_loop", loop)
    async with httpx.AsyncClient() as http:
        run = helper.make_runner(
            http=http,
            ep=None,  # type: ignore[arg-type]
            body={},
            tools=[],
            ctx=ToolContext(http=http, settings={}),
            work_dir=tmp_path,
        )
        results = await asyncio.gather(*(run("x", None) for _ in range(7)))
    assert most == helper.AT_ONCE and all(r.text == "done" for r in results)
