"""A conversation that no longer fits the model's context."""

import json
from collections.abc import Iterator

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from test_chats import COMPLETIONS, LLM, FakeLLM, delta, parse_sse
from test_tools import call_chunks
from yudus_chat.agent_loop import TRIMMED_RESULT, trim_tool_results
from yudus_chat.llm.client import ContextFullError, context_full_error
from yudus_chat.main import create_app
from yudus_chat.tools import web_search as ws

LLAMACPP = json.dumps(
    {
        "error": {
            "code": 400,
            "message": "the request exceeds the available context size, try increasing it",
            "type": "exceed_context_size_error",
            "n_prompt_tokens": 33012,
            "n_ctx": 32768,
        }
    }
)
VLLM = json.dumps(
    {
        "object": "error",
        "message": "This model's maximum context length is 32768 tokens. However, you requested "
        "33012 tokens (32000 in the messages, 1012 in the completion). Please reduce the length.",
        "type": "BadRequestError",
        "code": 400,
    }
)
LMSTUDIO = json.dumps(
    {
        "error": "Trying to keep the first 33012 tokens when context the overflows. However, the "
        "model is loaded with context length of only 32768 tokens, which is not enough."
    }
)


@pytest.mark.parametrize("body", [LLAMACPP, VLLM, LMSTUDIO])
def test_each_server_is_recognised(body: str) -> None:
    err = context_full_error(body)
    assert isinstance(err, ContextFullError)
    assert (err.prompt_tokens, err.n_ctx) == (33012, 32768)
    assert "(33,012 tokens; the server allows 32,768)" in str(err)
    assert "Start a new chat" in str(err)


def test_other_errors_are_not_context_errors() -> None:
    assert context_full_error('{"error": {"message": "model not found"}}') is None
    # Recognised without numbers.
    err = context_full_error('{"error": {"code": "context_length_exceeded"}}')
    assert err is not None and err.n_ctx is None
    assert "fits in the model's context. Start" in str(err)


def test_trim_keeps_the_latest_round_and_short_results() -> None:
    big = "x" * 5000
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "", "tool_calls": []},
        {"role": "tool", "tool_call_id": "a", "content": big},
        {"role": "tool", "tool_call_id": "b", "content": "short"},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "", "tool_calls": []},
        {"role": "tool", "tool_call_id": "c", "content": big},  # the round being answered
    ]
    out, count = trim_tool_results(messages)
    assert count == 1
    assert [m["content"] for m in out if m["role"] == "tool"] == [TRIMMED_RESULT, "short", big]
    assert messages[3]["content"] == big  # the input is left alone


class ContextLLM(FakeLLM):
    """Refuses any request whose messages are longer than `limit` characters (llama.cpp style)."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit
        self.refused = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("stream") and len(json.dumps(body["messages"])) > self.limit:
            self.refused += 1
            return httpx.Response(400, json=json.loads(LLAMACPP))
        return super().__call__(request)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(static_dir=None)) as c:
        yield c


def start(client: TestClient, llm: FakeLLM) -> str:
    respx.post(COMPLETIONS).mock(side_effect=llm)
    respx.route(host="llm.test").respond(404)
    ep = client.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    return client.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}).json()["id"]


def send(client: TestClient, chat_id: str, content: str) -> list[tuple[str, dict]]:
    r = client.post(f"/api/chats/{chat_id}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return parse_sse(r.text)


@respx.mock
def test_old_tool_results_are_left_out_and_the_reply_goes_on(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def search(query: str, settings: dict, http: httpx.AsyncClient) -> ws.Found:
        return ws.Found([{"title": "T", "url": "https://a.org", "snippet": "s" * 6000}])

    monkeypatch.setattr(ws, "search", search)
    llm = ContextLLM(limit=1_000_000)
    chat_id = start(client, llm)
    llm.reply(*call_chunks(("c1", "web_search", {"query": "tea"})))
    llm.say("Tea is old [1].")
    send(client, chat_id, "history of tea")

    # The next question no longer fits with the old search result in it.
    llm.limit = 4000
    llm.say("Green tea is unoxidised.")
    events = send(client, chat_id, "and green tea?")
    assert llm.refused == 1
    assert ("context_trimmed", {"count": 1}) in events
    assert events[-1][0] == "done" or events[-2][0] == "done"
    sent = llm.requests[-1]["messages"]
    assert [m["content"] for m in sent if m["role"] == "tool"] == [TRIMMED_RESULT]

    reply = client.get(f"/api/chats/{chat_id}").json()["messages"][-1]
    assert reply["content"] == "Green tea is unoxidised."
    assert reply["stats"]["context_trimmed"] == 1
    assert reply["stats"]["status"] == "done"


@respx.mock
def test_still_too_long_fails_with_a_clear_message(client: TestClient) -> None:
    llm = ContextLLM(limit=10)  # nothing fits, and there are no tool results to drop
    chat_id = start(client, llm)
    events = send(client, chat_id, "hello")
    assert llm.refused == 1  # no retry: trimming wouldn't change anything
    err = next(d for e, d in events if e == "error")
    assert err["message"].startswith("This conversation no longer fits in the model's context")
    reply = client.get(f"/api/chats/{chat_id}").json()["messages"][-1]
    assert reply["stats"]["status"] == "error"


@respx.mock
def test_context_error_in_the_stream(client: TestClient) -> None:
    llm = FakeLLM()
    chat_id = start(client, llm)
    llm.reply(delta(content="Par"), json.loads(LLAMACPP))
    events = send(client, chat_id, "hello")
    err = next(d for e, d in events if e == "error")
    assert "no longer fits" in err["message"]
