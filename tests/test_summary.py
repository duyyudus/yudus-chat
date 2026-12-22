"""'Continue in a new chat': summarising a chat's active branch."""

import json
from collections.abc import Iterator

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from test_chats import COMPLETIONS, LLM, FakeLLM
from test_context import LLAMACPP
from yudus_chat.chat_store import Message
from yudus_chat.main import create_app
from yudus_chat.summary import clean_summary, fit_transcript, shorten, transcript_turns


def msg(role: str, content: object, **kw: object) -> Message:
    return Message(id="x", chat_id="c", parent_id=None, role=role, content=content,
                   created_at="", **kw)  # fmt: skip


def test_transcript_keeps_what_was_said() -> None:
    history = [
        msg(
            "user",
            [
                {"type": "text", "text": "Look at this"},
                {"type": "attachment", "id": "a", "name": "plot.png"},
            ],
        ),
        msg(
            "assistant",
            "It shows growth.",
            tool_calls=[{"content": "Let me search.", "calls": [{"result": "x" * 9000}]}],
        ),
        msg("user", "Retry"),
        msg("assistant", "half", stats={"status": "error"}),  # failed: left out
        msg("assistant", "x" * 7000),
    ]
    turns = transcript_turns(history)
    assert turns[0] == "User: [Attached: plot.png]\nLook at this"
    assert turns[1] == "Assistant: Let me search.\n\nIt shows growth."  # no tool result
    assert turns[2] == "User: Retry"
    assert len(turns) == 4 and "left out …]" in turns[3] and len(turns[3]) < 6100


def test_a_long_message_keeps_both_ends() -> None:
    text = "Here is the log.\n" + "x" * 50_000 + "\nWhat did entry 12 carry?"
    short = shorten(text, 6000)
    assert len(short) <= 6000
    assert short.startswith("Here is the log.") and short.endswith("What did entry 12 carry?")
    assert "characters of this message left out" in short
    assert shorten("short", 6000) == "short"


def test_fit_keeps_the_start_and_the_latest_turns() -> None:
    turns = [f"User: turn {i} " + "x" * 100 for i in range(20)]
    text = fit_transcript(turns, 1000)
    assert len(text) <= 1000
    assert text.startswith("User: turn 0 ")
    assert "messages left out to fit" in text
    assert text.endswith(turns[-1])
    assert fit_transcript(turns[:2], 10_000) == "\n\n".join(turns[:2])


def test_clean_summary() -> None:
    assert clean_summary("## Summary:\nThe user wants X.") == "The user wants X."
    assert clean_summary("  The user wants X.  ") == "The user wants X."


class SummaryLLM(FakeLLM):
    """Non-streamed requests longer than `limit` characters get llama.cpp's context error."""

    def __init__(self) -> None:
        super().__init__()
        self.limit = 10**9
        self.needs_tokens = 0  # with fewer it only thinks: an empty answer
        self.summary_bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("stream") and "summarise" in body["messages"][0]["content"]:
            self.summary_bodies.append(body)
            size = len(body["messages"][1]["content"])
            if size > self.limit:
                err = json.loads(LLAMACPP)
                # Like llama.cpp: the prompt's size and the context, in tokens (~3 chars each).
                err["error"].update(n_prompt_tokens=size // 3 + 600, n_ctx=self.limit // 3 + 2100)
                return httpx.Response(400, json=err)
            text = "" if body["max_tokens"] < self.needs_tokens else "Summary:\nTea talk so far."
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
        return super().__call__(request)


@pytest.fixture
def setup() -> Iterator[tuple[TestClient, SummaryLLM, str]]:
    llm = SummaryLLM()
    with respx.mock, TestClient(create_app(static_dir=None)) as client:
        respx.post(COMPLETIONS).mock(side_effect=llm)
        respx.route(host="llm.test").respond(404)
        ep = client.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
        chat = client.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}).json()
        yield client, llm, chat["id"]


def say(client: TestClient, chat_id: str, text: str) -> None:
    r = client.post(f"/api/chats/{chat_id}/messages", json={"content": text})
    assert r.status_code == 200


def test_summary_of_the_active_branch(setup: tuple[TestClient, SummaryLLM, str]) -> None:
    client, llm, chat_id = setup
    llm.say("Tea comes from China.")
    say(client, chat_id, "Where does tea come from?")
    res = client.post(f"/api/chats/{chat_id}/summary")
    assert res.status_code == 200, res.text
    assert res.json()["summary"] == "Tea talk so far."
    (body,) = llm.summary_bodies
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["max_tokens"] == 1500
    prompt = body["messages"][1]["content"]
    assert "User: Where does tea come from?\n\nAssistant: Tea comes from China." in prompt


def test_summary_shrinks_until_it_fits(setup: tuple[TestClient, SummaryLLM, str]) -> None:
    client, llm, chat_id = setup
    for i in range(6):
        llm.say("Reply " + "y" * 2000)
        say(client, chat_id, f"Question {i} " + "x" * 2000)
    llm.limit = 9000
    res = client.post(f"/api/chats/{chat_id}/summary")
    assert res.status_code == 200, res.text
    assert len(llm.summary_bodies) >= 2
    last = llm.summary_bodies[-1]["messages"][1]["content"]
    assert "Question 0" in last and "Question 5" in last and "left out to fit" in last


def test_a_model_that_only_thought_gets_more_room(
    setup: tuple[TestClient, SummaryLLM, str],
) -> None:
    """Some models think whatever they're told, and spend all of the summary's tokens on it."""
    client, llm, chat_id = setup
    llm.say("Tea comes from China.")
    say(client, chat_id, "Where does tea come from?")
    llm.needs_tokens = 5000
    res = client.post(f"/api/chats/{chat_id}/summary")
    assert res.status_code == 200, res.text
    assert res.json()["summary"] == "Tea talk so far."
    assert [b["max_tokens"] for b in llm.summary_bodies] == [1500, 8000]


def test_summary_errors(setup: tuple[TestClient, SummaryLLM, str]) -> None:
    client, llm, chat_id = setup
    assert client.post(f"/api/chats/{chat_id}/summary").status_code == 422  # nothing yet
    assert client.post("/api/chats/nope/summary").status_code == 404
    llm.say("Hi.")
    say(client, chat_id, "Hello")
    llm.limit = 0  # nothing ever fits
    res = client.post(f"/api/chats/{chat_id}/summary")
    assert res.status_code == 502
    assert res.json()["detail"].startswith("Couldn't write the summary:")
