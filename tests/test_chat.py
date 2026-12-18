import json
from collections.abc import Iterator

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from yudus_chat.llm.discovery import api_base, parse_model
from yudus_chat.llm.reasoning import ThinkSplitter
from yudus_chat.main import create_app

LLM = "http://llm.test"


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(static_dir=None)) as c:
        yield c


@pytest.fixture
def endpoint(client: TestClient) -> dict:
    r = client.post("/api/endpoints", json={"name": "Local", "base_url": LLM})
    assert r.status_code == 201
    return r.json()


def sse_body(*chunks: dict) -> bytes:
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
    return "".join(lines).encode()


def delta(**d: object) -> dict:
    return {"choices": [{"index": 0, "delta": d, "finish_reason": None}]}


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


# --- endpoints -------------------------------------------------------------------------


def test_endpoint_crud_never_returns_the_key(client: TestClient) -> None:
    r = client.post(
        "/api/endpoints", json={"name": "A", "base_url": "http://a.test/v1/", "api_key": "sk-1"}
    )
    ep = r.json()
    assert ep["base_url"] == "http://a.test/v1"
    assert ep["has_api_key"] is True
    assert "sk-1" not in r.text

    r = client.patch(f"/api/endpoints/{ep['id']}", json={"name": "B"})
    assert r.json()["name"] == "B"
    assert r.json()["has_api_key"] is True  # omitted key is kept

    r = client.patch(f"/api/endpoints/{ep['id']}", json={"api_key": ""})
    assert r.json()["has_api_key"] is False

    assert [e["name"] for e in client.get("/api/endpoints").json()] == ["B"]
    assert client.delete(f"/api/endpoints/{ep['id']}").status_code == 204
    assert client.get("/api/endpoints").json() == []
    assert client.delete(f"/api/endpoints/{ep['id']}").status_code == 404


def test_endpoint_rejects_bad_url(client: TestClient) -> None:
    r = client.post("/api/endpoints", json={"name": "A", "base_url": "localhost:8080"})
    assert r.status_code == 422


def test_endpoints_persist_on_disk(tmp_path) -> None:
    with TestClient(create_app(static_dir=None, data_dir=tmp_path)) as c:
        c.post("/api/endpoints", json={"name": "A", "base_url": LLM})
    with TestClient(create_app(static_dir=None, data_dir=tmp_path)) as c:
        assert [e["name"] for e in c.get("/api/endpoints").json()] == ["A"]


# --- model detection -------------------------------------------------------------------


def test_api_base() -> None:
    assert api_base("http://h:8080") == "http://h:8080/v1"
    assert api_base("http://h:8080/") == "http://h:8080/v1"
    assert api_base("http://h:8080/v1/") == "http://h:8080/v1"
    assert api_base("http://h/api/openai/v1") == "http://h/api/openai/v1"


def test_parse_model_reads_server_extras() -> None:
    llamacpp = parse_model(
        {
            "id": "qwen",
            "owned_by": "llamacpp",
            "meta": {"n_ctx": 32768},
            "architecture": {"input_modalities": ["text", "image"]},
        }
    )
    assert (llamacpp.context_len, llamacpp.vision, llamacpp.hidden) == (32768, True, False)
    assert parse_model({"id": "m", "max_model_len": 8192}).context_len == 8192
    assert parse_model({"id": "nomic-embed-text"}).hidden is True
    assert parse_model({"id": "x", "type": "embeddings"}).hidden is True


@respx.mock
def test_models_lists_and_caches(client: TestClient, endpoint: dict) -> None:
    route = respx.get(f"{LLM}/v1/models").respond(
        json={"data": [{"id": "a", "owned_by": "vllm", "max_model_len": 4096}, {"id": "b"}]}
    )
    [entry] = client.get("/api/models").json()
    assert entry["status"] == "online"
    assert entry["server"] == "vLLM"
    assert [m["id"] for m in entry["models"]] == ["a", "b"]
    assert entry["models"][0]["context_len"] == 4096

    client.get("/api/models")
    assert route.call_count == 1  # cached
    client.get("/api/models?refresh=1")
    assert route.call_count == 2


@respx.mock
def test_models_reports_offline_and_disabled(client: TestClient, endpoint: dict) -> None:
    respx.get(f"{LLM}/v1/models").mock(side_effect=httpx.ConnectError("refused"))
    [entry] = client.get("/api/models").json()
    assert entry["status"] == "offline"
    assert "refused" in entry["error"].lower()

    client.patch(f"/api/endpoints/{endpoint['id']}", json={"enabled": False})
    [entry] = client.get("/api/models").json()
    assert entry["status"] == "disabled"


@respx.mock
def test_endpoint_test_sends_api_key(client: TestClient) -> None:
    ep = client.post(
        "/api/endpoints", json={"name": "A", "base_url": f"{LLM}/v1", "api_key": "sk-9"}
    ).json()
    route = respx.get(f"{LLM}/v1/models").respond(json={"data": [{"id": "m"}]})
    r = client.post(f"/api/endpoints/{ep['id']}/test").json()
    assert r["ok"] is True
    assert len(r["models"]) == 1
    assert route.calls.last.request.headers["authorization"] == "Bearer sk-9"


# --- streaming chat --------------------------------------------------------------------


@respx.mock
def test_chat_streams_reasoning_content_and_usage(client: TestClient, endpoint: dict) -> None:
    route = respx.post(f"{LLM}/v1/chat/completions").respond(
        headers={"content-type": "text/event-stream"},
        content=sse_body(
            delta(role="assistant", content=None),
            delta(reasoning_content="Let me "),
            delta(reasoning_content="think."),
            delta(content="Hello"),
            delta(content=" world"),
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}},
        ),
    )
    r = client.post(
        "/api/chat",
        json={
            "endpoint_id": endpoint["id"],
            "model": "m",
            "system_prompt": "Today is {date}.",
            "messages": [{"role": "user", "content": "hi"}],
            "params": {"temperature": 0.2, "bogus": 1},
        },
    )
    events = parse_sse(r.text)
    names = [e for e, _ in events]
    assert names[0] == "message_start"
    assert names[-1] == "done"
    assert "".join(d["text"] for e, d in events if e == "reasoning_delta") == "Let me think."
    assert "".join(d["text"] for e, d in events if e == "content_delta") == "Hello world"
    usage = next(d for e, d in events if e == "usage")
    assert usage["completion_tokens"] == 4
    assert events[-1][1] == {"finish_reason": "stop"}

    sent = json.loads(route.calls.last.request.content)
    assert sent["stream"] is True
    assert sent["temperature"] == 0.2
    assert "bogus" not in sent
    assert sent["messages"][0]["role"] == "system"
    assert "{date}" not in sent["messages"][0]["content"]


@respx.mock
def test_chat_splits_think_tags_across_chunks(client: TestClient, endpoint: dict) -> None:
    respx.post(f"{LLM}/v1/chat/completions").respond(
        headers={"content-type": "text/event-stream"},
        content=sse_body(
            delta(content="<thi"), delta(content="nk>hmm</th"), delta(content="ink>Hi")
        ),
    )
    r = client.post(
        "/api/chat",
        json={
            "endpoint_id": endpoint["id"],
            "model": "m",
            "messages": [{"role": "user", "content": "x"}],
        },
    )
    events = parse_sse(r.text)
    assert "".join(d["text"] for e, d in events if e == "reasoning_delta") == "hmm"
    assert "".join(d["text"] for e, d in events if e == "content_delta") == "Hi"


@respx.mock
def test_chat_reports_upstream_errors(client: TestClient, endpoint: dict) -> None:
    respx.post(f"{LLM}/v1/chat/completions").respond(
        400, json={"error": {"message": "model not found"}}
    )
    r = client.post(
        "/api/chat",
        json={
            "endpoint_id": endpoint["id"],
            "model": "m",
            "messages": [{"role": "user", "content": "x"}],
        },
    )
    events = parse_sse(r.text)
    assert events[-1] == ("error", {"message": "HTTP 400: model not found"})


def test_chat_unknown_endpoint_is_404(client: TestClient) -> None:
    r = client.post(
        "/api/chat",
        json={"endpoint_id": "nope", "model": "m", "messages": [{"role": "user", "content": "x"}]},
    )
    assert r.status_code == 404


# --- <think> splitter ------------------------------------------------------------------


def run_splitter(chunks: list[str]) -> list[tuple[str, str]]:
    s = ThinkSplitter()
    out = [p for c in chunks for p in s.feed(c)] + s.flush()
    merged: list[tuple[str, str]] = []
    for kind, text in out:
        if merged and merged[-1][0] == kind:
            merged[-1] = (kind, merged[-1][1] + text)
        else:
            merged.append((kind, text))
    return merged


def test_splitter_plain_content() -> None:
    assert run_splitter(["a < b", " and c"]) == [("content", "a < b and c")]


def test_splitter_every_split_point() -> None:
    text = "<think>plan</think>answer"
    for i in range(len(text) + 1):
        assert run_splitter([text[:i], text[i:]]) == [("reasoning", "plan"), ("content", "answer")]


def test_splitter_unclosed_think_flushes_as_reasoning() -> None:
    assert run_splitter(["<think>still going <"]) == [("reasoning", "still going <")]
