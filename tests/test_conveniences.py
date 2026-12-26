"""Small features around a reply and the chat list, and what depends on the model server."""

import asyncio
import json
from collections.abc import Iterator

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from yudus_chat.generation import Generation, build_body
from yudus_chat.llm.client import prompt_progress
from yudus_chat.main import create_app
from yudus_chat.settings_store import DEFAULTS

LLM = "http://llm.test"


class Server:
    """A model server of some kind. Keeps the requests it got."""

    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.requests: list[dict] = []
        self.refuse: str | None = None

    def models(self, request: httpx.Request) -> httpx.Response:
        models = [{"id": i, "owned_by": self.owner} for i in ("m", "other")]
        return httpx.Response(200, json={"data": models})

    def chat(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("stream"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "Title"}}]})
        self.requests.append(body)
        if self.refuse and self.refuse in body:
            return httpx.Response(400, json={"error": {"message": f"unknown {self.refuse}"}})
        progress = {"total": 1000, "cache": 200, "processed": 600, "time_ms": 5}
        chunks = [
            {"choices": [{"delta": {"role": "assistant"}}], "prompt_progress": progress},
            {"choices": [{"delta": {"content": "Hi"}}]},
        ]
        text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(static_dir=None)) as c:
        yield c


def start(client: TestClient, server: Server, **chat: object) -> dict:
    respx.get(f"{LLM}/v1/models").mock(side_effect=server.models)
    respx.post(f"{LLM}/v1/chat/completions").mock(side_effect=server.chat)
    if server.owner == "ollama":
        respx.post(f"{LLM}/api/show").respond(json={"capabilities": ["thinking"]})
        respx.get(f"{LLM}/api/tags").respond(json={"models": []})
        respx.get(f"{LLM}/api/version").respond(json={"version": "1"})
        respx.get(f"{LLM}/api/ps").respond(json={"models": []})
    respx.route(host="llm.test").respond(404)
    kind = server.owner if server.owner in ("ollama", "vllm", "llamacpp") else "auto"
    ep = client.post("/api/endpoints", json={"name": "L", "base_url": LLM, "kind": kind}).json()
    body = {"endpoint_id": ep["id"], "model_id": "m", **chat}
    return client.post("/api/chats", json=body).json()


def events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_prompt_progress_leaves_out_the_cached_part() -> None:
    def read(**p: object) -> dict | None:
        return prompt_progress({"prompt_progress": p})

    assert read(total=1000, cache=200, processed=600) == {"processed": 400, "total": 800}
    assert read(total=100, processed=100) == {"processed": 100, "total": 100}
    assert read(total=100, cache=100, processed=100) is None  # all of it was cached
    assert read(total="x") is None
    assert prompt_progress({}) is None


@pytest.mark.parametrize("owner", ["llamacpp", "tabbyAPI"])
@respx.mock
def test_progress_is_asked_for(client: TestClient, owner: str) -> None:
    server = Server(owner)
    chat = start(client, server)
    r = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "x"})
    assert server.requests[0]["return_progress"] is True
    got = events(r.text)
    assert ("prompt_progress", {"processed": 400, "total": 800}) in got
    assert ("content_delta", {"text": "Hi"}) in got


@respx.mock
def test_progress_is_dropped_for_a_server_that_refuses_it(client: TestClient) -> None:
    server = Server("llamacpp")
    server.refuse = "return_progress"
    chat = start(client, server)
    r = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "x"})
    assert ("content_delta", {"text": "Hi"}) in events(r.text)
    assert ["return_progress" in q for q in server.requests] == [True, False]


@respx.mock
def test_other_servers_get_their_own_fields(client: TestClient) -> None:
    # The thinking switch depends on the server software, so a request has to know it.
    server = Server("ollama")
    chat = start(client, server, params={"think": "off"})
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "x"})
    assert server.requests[0]["reasoning_effort"] == "none"
    assert "return_progress" not in server.requests[0]


def test_extra_body_can_turn_progress_off() -> None:
    from yudus_chat.chat_store import Chat

    chat = Chat(id="c", title="", created_at="", updated_at="")
    info = {"kind": "llamacpp", "override": {"params": {"extra_body": {"return_progress": False}}}}
    assert build_body(chat, DEFAULTS, "m", [], model_info=info)["return_progress"] is False


@respx.mock
def test_regenerate_once_keeps_the_chats_model(client: TestClient) -> None:
    server = Server("vllm")
    chat = start(client, server)
    url = f"/api/chats/{chat['id']}"
    client.post(f"{url}/messages", json={"content": "x"})
    reply = client.get(url).json()["active_leaf_id"]
    client.post(f"{url}/regenerate", json={"message_id": reply, "model": "other", "once": True})
    full = client.get(url).json()
    assert [q["model"] for q in server.requests] == ["m", "other"]
    assert [m["model_id"] for m in full["messages"]] == [None, "m", "other"]
    assert full["model_id"] == "m"
    client.post(f"{url}/regenerate", json={"message_id": reply, "model": "other"})
    assert client.get(url).json()["model_id"] == "other"


def test_pinned_chats_come_first_and_survive_a_backup(client: TestClient) -> None:
    a, b, c = (client.post("/api/chats", json={"title": t}).json()["id"] for t in "abc")

    def order() -> list[str]:
        return [x["id"] for x in client.get("/api/chats").json()]

    assert order() == [c, b, a]
    before = client.get(f"/api/chats/{a}").json()["updated_at"]
    pinned = client.patch(f"/api/chats/{a}", json={"pinned": True}).json()
    assert pinned["pinned"] is True and pinned["updated_at"] == before
    assert order() == [a, c, b]
    assert client.patch(f"/api/chats/{a}", json={"pinned": None}).json()["pinned"] is True

    backup = client.get("/api/export").json()
    client.delete(f"/api/chats/{a}")
    assert client.post("/api/import", json=backup).json()["chats"] == 1
    assert order() == [a, c, b]
    client.patch(f"/api/chats/{a}", json={"pinned": False})
    assert order() == [c, b, a]


def test_list_says_which_chats_are_writing(client: TestClient) -> None:
    chat_id = client.post("/api/chats", json={"title": "t"}).json()["id"]

    def state() -> tuple[bool, bool]:
        row = client.get("/api/chats").json()[0]
        assert row["generating_id"] == ("m" if row["generating"] else None)
        return row["generating"], row["needs_approval"]

    async def waits(gen: Generation) -> None:
        await gen.approvals.wait("call", "run_python")
        gen.title_from = "Hello"
        gen.over()
        await asyncio.Event().wait()  # writing the title

    assert state() == (False, False)
    gen = Generation(chat_id, "m")
    gens = client.app.state.generations

    async def begin() -> None:
        gens.start(gen, waits)
        await asyncio.sleep(0)

    async def answer() -> None:
        gen.approvals.answer("call", True)
        await asyncio.sleep(0.01)

    client.portal.call(begin)
    assert state() == (True, True)
    client.portal.call(answer)
    assert state() == (False, False)  # the reply is ready, even if its title isn't
    client.portal.call(gens.stop, chat_id)
