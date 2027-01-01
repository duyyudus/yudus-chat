"""The model asks the user something in the middle of its work (tools/question.py)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_more_tools import asked, send_in_background
from test_tools import call_chunks, chat, client, llm, unasked  # noqa: F401 (fixtures)
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import default_registry, question
from yudus_chat.tools.registry import ArgumentError, CallRunner, ToolContext

ASK = {"question": "Which database?", "options": [{"label": "SQLite"}, {"label": "Postgres"}]}


def test_loose_questions_from_local_models() -> None:
    assert question.clean({"question": " Go on? "}) == {
        "question": "Go on?",
        "options": [],
        "multiple": False,
    }
    loose = question.clean(
        {
            "question": "Which?",
            "options": '["a", {"title": "b", "description": "second"}, "a", ""]',
            "multiple": True,
        }
    )
    assert loose["options"] == [
        {"label": "a", "description": ""},
        {"label": "b", "description": "second"},
    ]
    assert loose["multiple"]
    lines = question.clean({"question": "Which?", "options": "- a\n- b"})
    assert [o["label"] for o in lines["options"]] == ["a", "b"]
    # Several answers from one option or none make no sense.
    assert not question.clean({"question": "Which?", "options": ["a"], "multiple": True})[
        "multiple"
    ]
    for bad in (
        {"question": " "},
        {"question": "q", "options": 5},
        {"question": "q"} | {"options": [str(i) for i in range(7)]},
    ):
        with pytest.raises(ArgumentError):
            question.clean(bad)


async def test_nobody_to_ask() -> None:
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    r = (await CallRunner([question.TOOL], ctx).run("c", "question", ASK)).result
    assert not r.ok and "can't be asked" in r.text


def test_only_in_folders_and_in_the_prompt(tmp_path: Path) -> None:
    registry = default_registry()
    assert "question" not in {t.name for t in registry.enabled({}, None)}
    tools = registry.enabled({}, None, folder=True)
    assert "ask with question" in tool_guidance(tools, work_dir=tmp_path)
    without = [t for t in tools if t.name != "question"]
    assert "ask with question" not in tool_guidance(without, work_dir=tmp_path)


def wait_until_asked(client: TestClient, chat_id: str) -> None:  # noqa: F811
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        chats = client.get("/api/chats").json()
        if next(c for c in chats if c["id"] == chat_id)["needs_approval"]:
            return
        time.sleep(0.02)
    raise AssertionError("never asked")


def ask(client: TestClient, llm, chat: dict, folder: Path):  # noqa: F811
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(folder)})
    llm.reply(*call_chunks(("c1", "question", ASK)))
    llm.say("Right.")
    started = send_in_background(client, chat["id"], "set up a database")
    wait_until_asked(client, chat["id"])
    return started


def saved_call(client: TestClient, chat: dict) -> dict:  # noqa: F811
    messages = client.get(f"/api/chats/{chat['id']}").json()["messages"]
    return messages[-1]["tool_calls"][0]["calls"][0]


def test_an_answer_goes_to_the_model(client, llm, chat, tmp_path: Path) -> None:  # noqa: F811
    t, box = ask(client, llm, chat, tmp_path)
    url = f"/api/chats/{chat['id']}/tool-approval"
    # A Run without an answer says nothing: the question stays open.
    body = {**asked(client, chat["id"], "c1"), "approve": True}
    assert client.post(url, json=body).status_code == 422
    body = {
        **asked(client, chat["id"], "c1"),
        "approve": True,
        "always": True,
        "answer": " Postgres ",
    }
    assert client.post(url, json=body).json() == {"ok": True, "tool": "question"}
    t.join(10)
    waiting = next(d for e, d in box["events"] if d.get("status") == "needs_approval")
    assert [o["label"] for o in waiting["meta"]["options"]] == ["SQLite", "Postgres"]
    assert llm.requests[-1]["messages"][-1]["content"] == "The user answered: Postgres"
    call = saved_call(client, chat)
    assert (call["status"], call["meta"]["answer"]) == ("done", "Postgres")
    assert call["meta"]["question"] == "Which database?"
    # Questions are never answered by "always".
    assert unasked(client.get(f"/api/chats/{chat['id']}").json()) == []


def test_a_skipped_question(client, llm, chat, tmp_path: Path) -> None:  # noqa: F811
    t, _ = ask(client, llm, chat, tmp_path)
    url = f"/api/chats/{chat['id']}/tool-approval"
    assert (
        client.post(url, json={**asked(client, chat["id"], "c1"), "approve": False}).status_code
        == 200
    )
    t.join(10)
    assert "chose not to answer" in llm.requests[-1]["messages"][-1]["content"]
    call = saved_call(client, chat)
    # The card still shows what was asked.
    assert (call["status"], call["meta"]["question"]) == ("skipped", "Which database?")


def test_stop_while_it_asks(client, llm, chat, tmp_path: Path) -> None:  # noqa: F811
    t, _ = ask(client, llm, chat, tmp_path)
    assert client.post(f"/api/chats/{chat['id']}/stop").json()["stopped"]
    t.join(10)
    call = saved_call(client, chat)
    assert (call["status"], call["meta"]["question"]) == ("cancelled", "Which database?")
