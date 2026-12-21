"""The model's task list (tools/todo.py)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from test_more_tools import send_in_background
from test_tools import call_chunks, chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import default_registry, todo
from yudus_chat.tools.registry import CallRunner, ToolContext


async def run(**args: object):
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    return (await CallRunner([todo.TOOL], ctx).run("c", "todo_write", args)).result


async def test_a_list_and_its_summary() -> None:
    todos = [
        {"content": "Read the code", "status": "completed"},
        {"content": "Fix the  bug", "status": "in_progress"},
        {"content": "Run the tests", "status": "pending"},
        {"content": "Docs", "status": "cancelled"},
    ]
    r = await run(todos=todos)
    assert r.ok
    assert r.text == (
        "Task list updated: 1/4 completed, 1 in progress, 1 pending, 1 cancelled. "
        'In progress: "Fix the bug".'
    )
    assert r.summary == "1 of 4 done"
    assert r.meta["todos"][1] == {"content": "Fix the bug", "status": "in_progress"}
    cleared = await run(todos=[])
    assert (cleared.text, cleared.summary) == ("Task list cleared.", "Cleared")


async def test_loose_lists_from_local_models() -> None:
    r = await run(
        tasks='[{"task": "a", "status": "done"}, {"content": "b", "status": "In Progress"}, "c"]'
    )
    assert r.meta["todos"] == [
        {"content": "a", "status": "completed"},
        {"content": "b", "status": "in_progress"},
        {"content": "c", "status": "pending"},
    ]
    bad = await run(todos=[{"content": "a", "status": "someday"}])
    assert not bad.ok and "status must be one of" in bad.text
    empty = await run(todos=[{"status": "pending"}])
    assert not empty.ok and "needs content" in empty.text
    many = await run(todos=["x"] * 51)
    assert not many.ok and "50 items" in many.text


def test_only_in_folders_and_in_the_prompt(tmp_path: Path) -> None:
    registry = default_registry()
    assert "todo_write" not in {t.name for t in registry.enabled({}, None)}
    tools = registry.enabled({}, None, folder=True)
    t = next(t for t in tools if t.name == "todo_write")
    assert not t.needs_approval and not t.cache
    text = tool_guidance(tools, work_dir=tmp_path)
    assert "start by writing them as a task list with todo_write" in text
    no_todo = [t for t in tools if t.name != "todo_write"]
    assert "todo_write" not in tool_guidance(no_todo, work_dir=tmp_path)


def test_through_a_reply(
    client: TestClient,  # noqa: F811
    llm,  # noqa: F811
    chat: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    plan = {"todos": [{"content": "Look", "status": "in_progress"}]}
    llm.reply(*call_chunks(("c1", "todo_write", plan)))
    llm.say("On it.")
    t, box = send_in_background(client, chat["id"], "do three things")
    t.join(10)
    # Ran by itself, and the list is saved with the reply.
    statuses = [d["status"] for e, d in box["events"] if e == "tool_status"]
    assert "needs_approval" not in statuses
    messages = client.get(f"/api/chats/{chat['id']}").json()["messages"]
    [call] = messages[-1]["tool_calls"][0]["calls"]
    assert call["meta"]["todos"] == [{"content": "Look", "status": "in_progress"}]
