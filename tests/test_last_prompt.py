"""The latest request of a chat, kept for "Inspect prompt"."""

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_chats import LLM, FakeLLM, delta, llm, send
from test_tools import call_chunks
from yudus_chat import last_prompt
from yudus_chat.main import create_app

__all__ = ["llm"]


def test_the_latest_request_is_kept_as_it_was_sent(tmp_path: Path, llm: FakeLLM) -> None:
    with TestClient(create_app(static_dir=None, data_dir=tmp_path)) as c:
        ep = c.post("/api/endpoints", json={"name": "L", "base_url": LLM}).json()

        def make(**kw: object) -> str:
            body = {"endpoint_id": ep["id"], "model_id": "m", "system_prompt": "Be kind.", **kw}
            return c.post("/api/chats", json=body).json()["id"]

        def prompt(chat_id: str) -> dict | None:
            r = c.get(f"/api/chats/{chat_id}/prompt")
            assert r.status_code == 200
            return r.json()["prompt"]

        chat = make()
        assert prompt(chat) is None
        # With a tool round: the request that has its result is the latest.
        llm.reply(*call_chunks(("a", "calculate", {"expression": "1+1"})))
        answer = {"choices": [], "usage": {"prompt_tokens": 9000, "completion_tokens": 1}}
        llm.reply(delta(content="2"), answer)
        send(c, chat, "Sum?")
        assert len(llm.requests) == 2
        kept = prompt(chat)
        assert kept is not None
        assert kept["request"] == llm.requests[-1]
        assert kept["request"]["messages"][0]["content"].startswith("Be kind.")
        assert kept["request"]["messages"][-1]["role"] == "tool"
        assert kept["message_id"] == c.get(f"/api/chats/{chat}").json()["active_leaf_id"]

        # The tokens the server counted, shared out.
        tokens = kept["tokens"]
        assert tokens["total"] == pytest.approx(9000, rel=0.01)
        assert len(tokens["messages"]) == len(kept["request"]["messages"])
        assert len(tokens["tools"]) == len(kept["request"]["tools"])
        shared = sum(tokens["messages"]) + sum(tokens["tools"])
        assert shared == pytest.approx(9000, rel=0.02)

        # Also of a reply that failed.
        llm.replies.append(500)
        send(c, chat, "Again")
        kept = prompt(chat)
        assert kept is not None and kept["request"] == llm.requests[-1]

        # Nothing of a temporary chat is stored.
        temporary = make(temporary=True)
        send(c, temporary, "Secret")
        assert prompt(temporary) is None
        assert len(list(tmp_path.rglob(last_prompt.SAVED))) == 1

        c.delete(f"/api/chats/{chat}")
        assert c.get(f"/api/chats/{chat}/prompt").status_code == 404
        assert not list(tmp_path.rglob(last_prompt.SAVED))


def test_pictures_are_only_named(tmp_path: Path) -> None:
    url = "data:image/png;base64," + base64.b64encode(b"x" * 3072).decode()
    picture = {"type": "image_url", "image_url": {"url": url}}
    request = {"messages": [{"role": "user", "content": [picture]}]}
    last_prompt.save(tmp_path, "r", "now", request)
    kept = last_prompt.load(tmp_path)
    assert kept is not None
    part = kept["request"]["messages"][0]["content"][0]
    assert part["image_url"]["url"] == "[image/png, 3 KB, not shown here]"
    assert picture["image_url"]["url"] == url  # what is sent stays as it is


def test_a_request_that_cannot_be_kept_does_not_matter(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    last_prompt.save(tmp_path / "file", "r", "now", {"messages": []})
    assert last_prompt.load(tmp_path / "file") is None


@pytest.mark.parametrize(
    "text", ["", "[]", "{}", '{"request": []}', '{"request": {"messages": [1]}}']
)
def test_a_damaged_file_counts_as_none(tmp_path: Path, text: str) -> None:
    (tmp_path / last_prompt.SAVED).write_text(text)
    assert last_prompt.load(tmp_path) is None
