"""Replies cut short by the round limit, an error or Stop: the model still learns what they did."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_more_tools import answer, send_in_background
from test_tools import LLM, call_chunks, llm  # noqa: F401 (fixtures)
from yudus_chat import main
from yudus_chat.agent_loop import (
    UNFINISHED_RESULT,
    round_messages,
)
from yudus_chat.chat_store import Message
from yudus_chat.context_fit import TRIMMED_RESULT
from yudus_chat.generation import FAILED_NOTE, UNFINISHED_NOTE, build_messages
from yudus_chat.routes.chats import _message_json
from yudus_chat.summary import transcript_turns


@pytest.fixture
def app(tmp_path: Path) -> Iterator[TestClient]:
    data = tmp_path / "data"
    data.mkdir()
    with TestClient(main.create_app(static_dir=None, data_dir=data)) as c:
        c.put("/api/settings", json={"tool_approval": {"write_file": "auto"}})
        yield c


def folder_chat(app: TestClient, tmp_path: Path) -> str:
    work = tmp_path / "work"
    work.mkdir()
    ep = app.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    body = {"endpoint_id": ep["id"], "model_id": "m", "work_dir": str(work)}
    return app.post("/api/chats", json=body).json()["id"]


def ask(app: TestClient, cid: str, text: str) -> list:
    t, box = send_in_background(app, cid, text)
    t.join(20)
    return box["events"]


def write(i: int) -> list:
    return call_chunks((f"c{i}", "write_file", {"path": f"f{i}.txt", "content": str(i)}))


def test_a_folder_chat_has_its_own_limit(app: TestClient, llm, tmp_path: Path) -> None:  # noqa: F811
    app.put("/api/settings", json={"max_tool_rounds": 1, "max_folder_rounds": 3})
    cid = folder_chat(app, tmp_path)
    for i in range(3):
        llm.reply(*write(i))
    llm.say("Two are left.")
    ask(app, cid, "make files")
    assert (tmp_path / "work" / "f2.txt").exists()
    assert [r.get("tool_choice") for r in llm.requests] == [None, None, None, "none"]
    # The model is told why it can't go on, only in that request.
    assert "used all its 3 tool rounds" in llm.requests[-1]["messages"][-1]["content"]
    llm.say("Ok.")
    ask(app, cid, "go on")
    assert not any("tool rounds" in str(m["content"]) for m in llm.requests[-1]["messages"][1:])


def test_a_failed_reply_keeps_what_its_tools_did(app: TestClient, llm, tmp_path: Path) -> None:  # noqa: F811
    cid = folder_chat(app, tmp_path)
    llm.reply(*write(1))
    llm.replies.append(400)
    assert ask(app, cid, "make a file")[-1][0] == "error"
    llm.say("Ok.")
    ask(app, cid, "go on")
    sent = llm.requests[-1]["messages"][1:]
    assert [m["role"] for m in sent] == ["user", "assistant", "tool", "assistant", "user"]
    assert sent[1]["tool_calls"][0]["function"]["name"] == "write_file"
    assert sent[3]["content"] == FAILED_NOTE


def test_a_stopped_round_is_told_with_its_finished_calls() -> None:
    call = {"name": "write_file", "arguments": {"path": "a"}}
    rounds = [{"calls": [{"id": "1", **call, "result": "Wrote a."}, {"id": "2", **call}]}]
    assert [m["content"] for m in round_messages(rounds)[1:]] == ["Wrote a.", UNFINISHED_RESULT]


def test_a_failed_reply_that_did_something_is_in_the_summary() -> None:
    def reply(calls: list | None) -> Message:
        rounds = [{"content": "Fixing it.", "calls": calls}] if calls else None
        return Message("r", "c", None, "assistant", "", "", tool_calls=rounds,
                       stats={"status": "error"})  # fmt: skip

    assert transcript_turns([reply(None)]) == []
    assert transcript_turns([reply([{"result": "x"}])]) == ["Assistant: Fixing it."]


def test_trimming_keeps_the_latest_results(app: TestClient, llm, tmp_path: Path) -> None:  # noqa: F811
    """Also in the last request, which ends with the note on the limit, not with the result."""
    app.put("/api/settings", json={"max_folder_rounds": 2})
    cid = folder_chat(app, tmp_path)
    for name in ("one", "two"):
        (tmp_path / "work" / f"{name}.txt").write_text(f"{name} " * 100)
        llm.reply(*call_chunks((name, "read_file", {"path": f"{name}.txt"})))
    llm.reply({"error": {"type": "exceed_context_size_error", "message": "too long"}})
    llm.say("Done.")
    ask(app, cid, "read both")
    first, second = [m["content"] for m in llm.requests[-1]["messages"] if m["role"] == "tool"]
    assert first == TRIMMED_RESULT and "two two" in second


def test_a_reply_is_saved_as_it_goes(app: TestClient, llm, tmp_path: Path) -> None:  # noqa: F811
    """If the app is closed in the middle, the chat still shows and tells what was done."""
    app.put("/api/settings", json={"tool_approval": {}})
    cid = folder_chat(app, tmp_path)
    llm.reply(*write(1))
    llm.reply(*write(2))
    t, _ = send_in_background(app, cid, "make two files")
    answer(app, cid, "c1")
    wait_for(lambda: len(llm.requests) == 2)
    wait_for(lambda: "c2" in pending(app, cid))
    # As the next start finds it: saved, and no reply running.
    messages = app.portal.call(app.app.state.chats.saved.messages, cid)
    shown = _message_json(messages[1], None)
    assert shown["stats"]["error"] == "The reply was interrupted"
    calls = [c for r in shown["tool_calls"] for c in r["calls"]]
    assert [c["status"] for c in calls] == ["done", "cancelled"]
    sent = build_messages("", messages)
    assert [m["role"] for m in sent] == ["user"] + ["assistant", "tool"] * 2 + ["assistant"]
    assert sent[-1]["content"] == UNFINISHED_NOTE
    app.post(f"/api/chats/{cid}/stop")
    t.join(10)


def wait_for(ready) -> None:
    for _ in range(200):
        if ready():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def pending(app: TestClient, cid: str) -> list[str]:
    return app.app.state.generations.get(cid).approvals.pending()
