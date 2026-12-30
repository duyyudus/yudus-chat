import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from yudus_chat import db as dbmod
from yudus_chat.chat_store import Chat, Chats, MemoryChats, Message, new_id, now, path_to
from yudus_chat.endpoint_store import create as create_endpoint
from yudus_chat.generation import (
    Generation,
    Generations,
    clean_title,
    new_reply,
    provisional_title,
    run_reply,
)
from yudus_chat.main import create_app
from yudus_chat.settings_store import DEFAULTS

NO_TOOLS = [
    "web_search",
    "fetch_page",
    "browser_open",
    "browser_read",
    "browser_act",
    "diagram",
    "draw",
    "widget",
    "calculate",
]


LLM = "http://llm.test"
COMPLETIONS = f"{LLM}/v1/chat/completions"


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


def text_of(events: list[tuple[str, dict]], name: str) -> str:
    return "".join(d["text"] for e, d in events if e == name)


class FakeLLM:
    """Streams scripted replies in order; answers title requests (stream: false) with `title`."""

    def __init__(self) -> None:
        self.replies: list[list[dict] | int] = []
        self.title = "Greeting the model"
        self.titles: list[str] = []  # answers for the next title requests, before `title`
        self.requests: list[dict] = []
        self.title_requests: list[dict] = []

    def reply(self, *chunks: dict) -> None:
        self.replies.append(list(chunks))

    def say(self, text: str) -> None:
        self.reply(delta(content=text))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("stream"):
            self.title_requests.append(body)
            title = self.titles.pop(0) if self.titles else self.title
            return httpx.Response(200, json={"choices": [{"message": {"content": title}}]})
        self.requests.append(body)
        script = self.replies.pop(0) if self.replies else [delta(content="ok")]
        if isinstance(script, int):
            return httpx.Response(script, json={"error": {"message": "model not found"}})
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=sse_body(*script)
        )


@pytest.fixture
def llm() -> Iterator[FakeLLM]:
    fake = FakeLLM()
    with respx.mock:
        respx.post(COMPLETIONS).mock(side_effect=fake)
        # Model detection (/v1/models, /props…) finds nothing: capabilities as defaults.
        respx.route(host="llm.test").respond(404)
        yield fake


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(static_dir=None)) as c:
        yield c


@pytest.fixture
def ep(client: TestClient) -> dict:
    return client.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()


@pytest.fixture
def new_chat(client: TestClient, ep: dict) -> Callable[..., dict]:
    def make(**kw: object) -> dict:
        # Tools off unless a test turns them on: these tests check the plain conversation.
        kw.setdefault("tools", dict.fromkeys(NO_TOOLS, False))
        r = client.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m", **kw})
        assert r.status_code == 201
        return r.json()

    return make


def send(client: TestClient, chat_id: str, content: str, **kw: object) -> list[tuple[str, dict]]:
    r = client.post(f"/api/chats/{chat_id}/messages", json={"content": content, **kw})
    assert r.status_code == 200, r.text
    return parse_sse(r.text)


def sql(client: TestClient, query: str, *args: object) -> list[tuple]:
    async def run() -> list[tuple]:
        async with client.app.state.db.execute(query, args) as cur:
            return [tuple(r) for r in await cur.fetchall()]

    return client.portal.call(run)


# --- sending and the message tree ------------------------------------------------------


def test_send_streams_saves_and_titles(client: TestClient, llm: FakeLLM, new_chat) -> None:
    defaults = {"system_prompt": "Today is {date}.", "params": {"top_p": 0.9}}
    client.put("/api/settings", json=defaults)
    chat = new_chat(params={"temperature": 0.2, "bogus": 1})
    llm.reply(
        delta(role="assistant", content=None),
        delta(reasoning_content="Let me "),
        delta(reasoning_content="think."),
        delta(content="Hello"),
        delta(content=" world"),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}},
    )
    events = send(client, chat["id"], "hi there")
    names = [e for e, _ in events]
    assert names[:2] == ["user_message", "message_start"]
    assert names[-2:] == ["done", "title"]
    assert text_of(events, "reasoning_delta") == "Let me think."
    assert text_of(events, "content_delta") == "Hello world"
    user = events[0][1]
    start = events[1][1]
    assert user["content"] == "hi there"
    assert start["parent_id"] == user["id"]

    sent = llm.requests[0]
    assert sent["temperature"] == 0.2 and sent["top_p"] == 0.9 and "bogus" not in sent
    assert sent["messages"][0]["role"] == "system"
    assert "{date}" not in sent["messages"][0]["content"]
    assert sent["messages"][1:] == [{"role": "user", "content": "hi there"}]
    assert llm.title_requests[0]["max_tokens"] == 40

    full = client.get(f"/api/chats/{chat['id']}").json()
    assert full["title"] == "Greeting the model"
    assert full["active_leaf_id"] == start["message_id"]
    assert full["generating"] is False
    u, a = full["messages"]
    assert (u["role"], a["role"], a["parent_id"]) == ("user", "assistant", u["id"])
    assert a["content"] == "Hello world"
    assert a["reasoning"] == "Let me think."
    assert a["stats"]["status"] == "done"
    assert a["stats"]["completion_tokens"] == 4
    assert a["model_id"] == "m"
    assert [c["title"] for c in client.get("/api/chats").json()] == ["Greeting the model"]


def test_title_asked_again_when_thinking_used_up_the_budget(
    client: TestClient, llm: FakeLLM, new_chat
) -> None:
    # A server that ignores enable_thinking: the short request ends inside the thinking.
    llm.titles = ["<think>We need to produce a title. The user"]
    chat = new_chat()
    events = send(client, chat["id"], "hi there")
    assert events[-1] == ("title", {"chat_id": chat["id"], "title": "Greeting the model"})
    assert [r["max_tokens"] for r in llm.title_requests] == [40, 2048]


def test_conversation_history_and_think_tags(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat()
    llm.reply(delta(content="<thi"), delta(content="nk>hmm</th"), delta(content="ink>One"))
    events = send(client, chat["id"], "first")
    assert text_of(events, "reasoning_delta") == "hmm"
    assert text_of(events, "content_delta") == "One"
    llm.say("Two")
    send(client, chat["id"], "second")
    assert llm.requests[1]["messages"] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "One"},
        {"role": "user", "content": "second"},
    ]
    # Only the first exchange names the chat.
    assert len(llm.title_requests) == 1


def test_regenerate_edit_and_switch_branches(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat()
    cid = chat["id"]
    llm.say("A1")
    ev = send(client, cid, "Q1")
    q1, a1 = ev[0][1]["id"], ev[1][1]["message_id"]

    llm.say("A1 again")
    r = client.post(f"/api/chats/{cid}/regenerate", json={"message_id": a1})
    a1b = parse_sse(r.text)[0][1]
    assert a1b["parent_id"] == q1
    assert len(llm.requests[1]["messages"]) == 1  # just Q1

    # Edit Q1: a sibling user message with the same (root) parent.
    llm.say("A2")
    ev = send(client, cid, "Q1 edited", parent_id=None)
    q1b = ev[0][1]
    assert q1b["parent_id"] is None
    assert llm.requests[2]["messages"] == [{"role": "user", "content": "Q1 edited"}]

    full = client.get(f"/api/chats/{cid}").json()
    assert len(full["messages"]) == 5
    assert full["active_leaf_id"] == ev[1][1]["message_id"]

    # Switch back to the first branch, then continue there.
    r = client.patch(f"/api/chats/{cid}", json={"active_leaf_id": a1b["message_id"]})
    assert r.json()["active_leaf_id"] == a1b["message_id"]
    llm.say("A3")
    send(client, cid, "Q2")
    assert [m["content"] for m in llm.requests[3]["messages"]] == ["Q1", "A1 again", "Q2"]

    assert client.patch(f"/api/chats/{cid}", json={"active_leaf_id": "nope"}).status_code == 422
    r = client.post(f"/api/chats/{cid}/messages", json={"content": "x", "parent_id": "nope"})
    assert r.status_code == 422


def test_failed_reply_is_saved_and_left_out_of_history(
    client: TestClient, llm: FakeLLM, new_chat
) -> None:
    chat = new_chat()
    llm.replies.append(400)
    events = send(client, chat["id"], "one")
    assert llm.title_requests == []  # no title after a failed reply
    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][1]
    took = reply["stats"]["duration_ms"]
    assert events[-1] == ("error", {"message": "HTTP 400: model not found", "duration_ms": took})
    assert reply["stats"]["status"] == "error"
    assert reply["stats"]["error"] == "HTTP 400: model not found"

    send(client, chat["id"], "two")
    assert llm.requests[-1]["messages"] == [
        {"role": "user", "content": "one"},
        {"role": "user", "content": "two"},
    ]


def test_send_needs_a_model_and_an_existing_chat(client: TestClient, ep: dict) -> None:
    chat = client.post("/api/chats", json={}).json()
    r = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "x"})
    assert r.status_code == 422
    assert r.json()["detail"] == "Choose a model first"
    r = client.post("/api/chats/nope/messages", json={"content": "x"})
    assert r.status_code == 404
    r = client.post(
        f"/api/chats/{chat['id']}/messages",
        json={"content": "x", "endpoint_id": "nope", "model": "m"},
    )
    assert r.status_code == 404


def test_model_can_change_per_message(client: TestClient, llm: FakeLLM, new_chat, ep) -> None:
    chat = new_chat()
    send(client, chat["id"], "x", endpoint_id=ep["id"], model="other")
    assert llm.requests[0]["model"] == "other"
    assert client.get(f"/api/chats/{chat['id']}").json()["model_id"] == "other"


def test_attach_without_a_running_reply_is_204(client: TestClient, new_chat) -> None:
    chat = new_chat()
    assert client.get(f"/api/chats/{chat['id']}/stream").status_code == 204
    assert client.post(f"/api/chats/{chat['id']}/stop").json() == {
        "stopped": False,
        "stopping": False,
    }


def test_interrupted_reply_reports_an_error(client: TestClient, new_chat) -> None:
    chat = new_chat()

    async def add() -> None:
        store = client.app.state.chats.saved
        user = Message(new_id(), chat["id"], None, "user", "hi", now())
        await store.add_message(user)
        await store.add_message(new_reply(chat["id"], user.id, "m"))

    client.portal.call(add)
    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][1]
    assert reply["stats"]["status"] == "error"
    assert "interrupted" in reply["stats"]["error"]


# --- list, rename, search --------------------------------------------------------------


def test_rename_and_settings(client: TestClient, new_chat) -> None:
    chat = new_chat()
    r = client.patch(
        f"/api/chats/{chat['id']}",
        json={"title": "  Mine ", "system_prompt": "Be brief.", "params": {"temperature": 1}},
    )
    assert r.json()["title"] == "Mine"
    assert r.json()["system_prompt"] == "Be brief."
    assert r.json()["params"] == {"temperature": 1}
    r = client.patch(f"/api/chats/{chat['id']}", json={"system_prompt": None, "params": None})
    assert r.json()["system_prompt"] is None
    assert r.json()["params"] == {}
    assert client.patch(f"/api/chats/{chat['id']}", json={"title": " "}).status_code == 422


def test_renamed_chat_keeps_its_name(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat(title="My name")
    send(client, chat["id"], "hello")
    assert llm.title_requests == []
    assert client.get(f"/api/chats/{chat['id']}").json()["title"] == "My name"


def test_search_titles_and_message_text(client: TestClient, llm: FakeLLM, new_chat) -> None:
    llm.title = "Python packaging"
    a = new_chat()
    llm.say("Use uv for project dependencies.")
    send(client, a["id"], "Should I move from pip?")
    llm.title = "Regex for dates"
    b = new_chat()
    send(client, b["id"], "ISO 8601 pattern please")

    def ids(q: str) -> list[str]:
        return [c["id"] for c in client.get("/api/chats", params={"q": q}).json()]

    assert ids("packag") == [a["id"]]  # title, substring
    assert ids("depend") == [a["id"]]  # reply text, prefix
    assert ids("iso pattern") == [b["id"]]  # every word
    assert ids("nothing here") == []
    assert ids('100%_"') == []
    assert set(ids("")) == {a["id"], b["id"]}


# --- delete ----------------------------------------------------------------------------


def test_delete_one_many_and_all(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chats = [new_chat() for _ in range(4)]
    for c in chats:
        send(client, c["id"], "secret words")
    assert sql(client, "SELECT COUNT(*) FROM messages_fts")[0][0] == 8

    assert client.delete(f"/api/chats/{chats[0]['id']}").status_code == 204
    assert client.delete(f"/api/chats/{chats[0]['id']}").status_code == 404
    r = client.post("/api/chats/delete", json={"ids": [chats[1]["id"], chats[2]["id"], "nope"]})
    assert sorted(r.json()["deleted"]) == sorted([chats[1]["id"], chats[2]["id"]])
    assert [c["id"] for c in client.get("/api/chats").json()] == [chats[3]["id"]]
    assert sql(client, "SELECT COUNT(*) FROM messages")[0][0] == 2

    assert client.request("DELETE", "/api/chats", json={"confirm": "yes"}).status_code == 422
    r = client.request("DELETE", "/api/chats", json={"confirm": "delete all"})
    assert r.json() == {"deleted": 1}
    for table in ("chats", "messages", "messages_fts"):
        assert sql(client, f"SELECT COUNT(*) FROM {table}")[0][0] == 0
    assert client.get("/api/chats?q=secret").json() == []


def test_secure_delete_is_on(client: TestClient) -> None:
    assert sql(client, "PRAGMA secure_delete")[0][0] == 1


def test_deleted_text_leaves_the_file(tmp_path: Path, llm: FakeLLM) -> None:
    llm.say("zebracornflake")
    with TestClient(create_app(static_dir=None, data_dir=tmp_path)) as c:
        ep = c.post("/api/endpoints", json={"name": "L", "base_url": LLM}).json()
        chat = c.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}).json()
        send(c, chat["id"], "platypusmarmalade")
        c.delete(f"/api/chats/{chat['id']}")
        sql(c, "PRAGMA wal_checkpoint(TRUNCATE)")
    data = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    assert b"platypusmarmalade" not in data
    assert b"zebracornflake" not in data


# --- temporary chats -------------------------------------------------------------------


def db_snapshot(client: TestClient) -> list:
    return [
        sql(client, f"SELECT * FROM {t}") for t in ("chats", "messages", "messages_fts", "settings")
    ]


def test_temporary_chat_never_touches_sqlite(client: TestClient, llm: FakeLLM, new_chat) -> None:
    before = db_snapshot(client)
    chat = new_chat(temporary=True)
    assert chat["temporary"] is True
    llm.say("A1")
    ev = send(client, chat["id"], "Q1 private")
    a1 = ev[1][1]["message_id"]
    llm.say("A1b")
    client.post(f"/api/chats/{chat['id']}/regenerate", json={"message_id": a1})
    client.patch(f"/api/chats/{chat['id']}", json={"title": "x", "active_leaf_id": a1})
    assert db_snapshot(client) == before
    assert llm.title_requests == []  # not named by the model
    assert client.get("/api/chats").json() == []
    assert client.get("/api/chats?q=private").json() == []

    full = client.get(f"/api/chats/{chat['id']}").json()
    assert full["temporary"] is True
    assert len(full["messages"]) == 3

    assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
    assert client.get(f"/api/chats/{chat['id']}").status_code == 404
    assert db_snapshot(client) == before


def test_keep_temporary_chat(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat(temporary=True)
    send(client, chat["id"], "remember the milk")
    kept = client.post(f"/api/chats/{chat['id']}/keep").json()
    assert kept["temporary"] is False
    assert kept["title"] == "remember the milk"
    assert [c["id"] for c in client.get("/api/chats").json()] == [chat["id"]]
    assert len(client.get(f"/api/chats/{chat['id']}").json()["messages"]) == 2
    assert client.get("/api/chats?q=milk").json()[0]["id"] == chat["id"]
    assert client.post(f"/api/chats/{chat['id']}/keep").json()["temporary"] is False


async def test_temporary_chats_expire_when_idle() -> None:
    store = MemoryChats(idle_seconds=0.05)
    chat = await store.create(Chat(id=new_id(), title="", created_at=now(), updated_at=now()))
    assert chat.temporary is True
    assert chat.id in store
    await asyncio.sleep(0.1)
    assert chat.id not in store


# --- stop ------------------------------------------------------------------------------


async def test_stop_saves_the_partial_reply() -> None:
    db = await dbmod.connect(None)
    chats = Chats(db)
    gens = Generations()
    ep = await create_endpoint(db, name="L", base_url=LLM)
    chat = await chats.create(endpoint_id=ep.id, model_id="m")
    user = Message(new_id(), chat.id, None, "user", "go", now())
    await chats.saved.add_message(user)
    reply = new_reply(chat.id, user.id, "m")
    await chats.saved.add_message(reply)

    release = asyncio.Event()

    async def body():
        yield f"data: {json.dumps(delta(content='partial'))}\n\n".encode()
        await release.wait()  # never set: the model "keeps thinking"

    async with httpx.AsyncClient() as http:
        with respx.mock:
            respx.post(COMPLETIONS).respond(
                headers={"content-type": "text/event-stream"}, stream=body()
            )
            gen = Generation(chat.id, reply.id)

            async def run(g: Generation) -> None:
                await run_reply(
                    g,
                    store=chats.saved,
                    chat=chat,
                    reply=reply,
                    history=[user],
                    ep=ep,
                    model="m",
                    http=http,
                    settings=dict(DEFAULTS),
                    title_from="go",
                )

            gens.start(gen, run)
            seen: list[str] = []

            async def read() -> None:
                async for e in gen.subscribe():
                    seen.append(e)

            reader = asyncio.create_task(read())
            for _ in range(100):
                if any("partial" in e for e in seen):
                    break
                await asyncio.sleep(0.01)
            assert await gens.stop(chat.id) is True
            await asyncio.wait_for(reader, 2)

    assert gens.get(chat.id) is None
    assert 'event: done\ndata: {"finish_reason": "cancelled"' in seen[-1]
    saved = await chats.saved.message(chat.id, reply.id)
    assert saved is not None
    assert saved.content == "partial"
    assert saved.stats is not None and saved.stats["status"] == "stopped"
    await db.close()


async def test_late_subscriber_gets_every_event() -> None:
    gen = Generation("c", "m")
    await gen.emit("content_delta", {"text": "a"})
    await gen.emit("content_delta", {"text": "b"})
    await gen.close()
    assert len([e async for e in gen.subscribe()]) == 2


# --- helpers ---------------------------------------------------------------------------


def test_path_to_follows_parents() -> None:
    def m(i: str, parent: str | None) -> Message:
        return Message(i, "c", parent, "user", i, now())

    msgs = [m("a", None), m("b", "a"), m("c", "a"), m("d", "c")]
    assert [x.id for x in path_to(msgs, "d")] == ["a", "c", "d"]
    assert [x.id for x in path_to(msgs, "b")] == ["a", "b"]
    assert path_to(msgs, None) == []


def test_provisional_title() -> None:
    assert provisional_title("\n  Hello   world \nmore") == "Hello world"
    long = "Explain the difference between processes and threads in operating systems please"
    t = provisional_title(long)
    assert t.endswith("…") and len(t) <= 49 and t.startswith("Explain the difference")
    assert provisional_title("   ") == "New chat"


def test_clean_title() -> None:
    assert clean_title('"Python Packaging with uv."\nextra') == "Python Packaging with uv"
    assert clean_title("Title: **Regex dates**") == "Regex dates"
    assert clean_title("\u201cHello\u201d") == "Hello"
    assert len(clean_title("x" * 200)) == 60
