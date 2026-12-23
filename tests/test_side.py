"""Side chats: a question about a passage, next to the chat it is from."""

import base64
from collections.abc import Callable

from fastapi.testclient import TestClient

from test_chats import FakeLLM, client, delta, ep, llm, new_chat, parse_sse, text_of  # noqa: F401
from yudus_chat.chat_store import Chat, MemoryChats, Message, SideOf
from yudus_chat.side import join_history

# ruff: noqa: F811


def msg(role: str, content: object, **kw: object) -> Message:
    return Message(
        id="x", chat_id="c", parent_id=None, role=role, content=content, created_at="", **kw
    )


def test_the_first_message_gets_the_passage() -> None:
    before = [msg("user", "Hi"), msg("assistant", "Hello {you}")]
    side = [msg("user", "Why?"), msg("assistant", "Because."), msg("user", "Really?")]
    out = join_history(before, "Hello {you}", side)
    assert [m.role for m in out] == ["user", "assistant", "user", "assistant", "user"]
    assert "<passage>\nHello {you}\n</passage>" in out[2].text()
    assert out[2].text().endswith("Why?")
    assert out[4].content == "Really?"
    assert side[0].content == "Why?"


def test_roles_keep_alternating() -> None:
    image = {"type": "attachment", "id": "a", "name": "a.png"}
    for after in ([], [msg("assistant", "")], [msg("assistant", "x", stats={"status": "error"})]):
        out = join_history([msg("user", [image]), *after], "coffee", [msg("user", "Why?")])
        assert len(out) == 1
        assert out[0].content[0] == image and out[0].text().endswith("Why?")


def test_side_chat(client: TestClient, llm: FakeLLM, new_chat: Callable[..., dict]) -> None:
    main = new_chat()
    url = f"/api/chats/{main['id']}"
    client.patch(url, json={"allow_tools": ["run_python"]})
    data = base64.b64encode(b"tea notes").decode()
    up = client.post(f"{url}/attachments", json={"name": "n.txt", "data": data}).json()
    llm.say("From China.")
    client.post(f"{url}/messages", json={"content": "Tea?", "attachments": [up["id"]]})
    llm.say("Ethiopia.")
    client.post(f"{url}/messages", json={"content": "And coffee?"})
    before = client.get(url).json()
    passage = {"chat_id": main["id"], "message_id": before["messages"][1]["id"], "quote": "China"}

    made = new_chat(side=passage)
    assert made["temporary"] is True and made["allow_tools"] == ["run_python"]
    side = f"/api/chats/{made['id']}"
    llm.say("Yunnan.")
    events = parse_sse(client.post(f"{side}/messages", json={"content": "Which part?"}).text)
    assert text_of(events, "content_delta") == "Yunnan."
    sent = llm.requests[-1]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert "tea notes" in sent[0]["content"]  # the main chat's file
    assert "<passage>\nChina\n</passage>" in sent[2]["content"]
    assert "coffee" not in str(sent)  # only up to the passage's message

    client.post(f"{side}/messages", json={"content": "Why there?"})
    sent = llm.requests[-1]["messages"]
    assert "<passage>" in sent[2]["content"]
    assert [m["content"] for m in sent[3:]] == ["Yunnan.", "Why there?"]

    # Stored without the passage; the main chat as it was; not in the sidebar.
    assert client.get(side).json()["messages"][0]["content"] == "Which part?"
    assert {**client.get(url).json(), "as_of": before["as_of"]} == before
    assert [c["id"] for c in client.get("/api/chats").json()] == [main["id"]]
    assert client.post(f"{side}/keep").status_code == 422

    nested = {**passage, "chat_id": made["id"]}
    assert client.post("/api/chats", json={"side": nested}).status_code == 422
    missing = {**passage, "message_id": "nope"}
    assert client.post("/api/chats", json={"side": missing}).status_code == 404


def test_side_chat_uses_tools(
    client: TestClient, llm: FakeLLM, new_chat: Callable[..., dict], monkeypatch
) -> None:
    from yudus_chat.tools import web_search as ws

    async def search(query: str, settings: dict, http: object) -> ws.Found:
        return ws.Found([{"title": "Tea", "url": "https://tea.example/", "snippet": "Yunnan"}])

    def ask_search() -> None:
        fn = {"name": "web_search", "arguments": '{"query": "tea"}'}
        llm.reply(delta(tool_calls=[{"index": 0, "id": "c1", "type": "function", "function": fn}]))

    monkeypatch.setattr(ws, "search", search)
    main = new_chat(tools={"web_search": True})
    ask_search()
    llm.say("China [1].")
    client.post(f"/api/chats/{main['id']}/messages", json={"content": "Tea?"})
    reply = client.get(f"/api/chats/{main['id']}").json()["messages"][1]
    passage = {"chat_id": main["id"], "message_id": reply["id"], "quote": "China"}
    made = new_chat(side=passage, tools={"web_search": True})
    ask_search()
    llm.say("Yunnan [2].")
    r = client.post(f"/api/chats/{made['id']}/messages", json={"content": "Where?"})
    results = [d for e, d in parse_sse(r.text) if e == "tool_result"]
    # Numbered on from the main chat's results.
    assert results[0]["ok"] and results[0]["meta"]["results"][0]["n"] == 2
    assert llm.requests[-1]["messages"][-1]["role"] == "tool"


def test_side_chats_go_with_their_chat(client: TestClient, new_chat: Callable[..., dict]) -> None:
    def pair(**kw: object) -> tuple[str, str]:
        main = new_chat(**kw)["id"]
        client.post(f"/api/chats/{main}/messages", json={"content": "Hi"})
        reply = client.get(f"/api/chats/{main}").json()["active_leaf_id"]
        side = new_chat(side={"chat_id": main, "message_id": reply, "quote": "ok"})["id"]
        return main, side

    def exists(chat_id: str) -> bool:
        return client.get(f"/api/chats/{chat_id}").status_code == 200

    main, side = pair(temporary=True)
    client.delete(f"/api/chats/{side}")
    assert exists(main) and not exists(side)
    main, side = pair(temporary=True)
    client.delete(f"/api/chats/{main}")
    assert not exists(side)
    main, side = pair()
    assert client.post("/api/chats/delete", json={"ids": [main]}).json()["deleted"] == [main]
    assert not exists(side)
    main, side = pair()
    client.request("DELETE", "/api/chats", json={"confirm": "delete all"})
    assert not exists(side)


async def _expiry() -> tuple[bool, bool, bool]:
    store = MemoryChats(idle_seconds=-1)
    about_saved = Chat("s1", "", "", "", side=SideOf("saved", "m", "q"))
    about_temp = Chat("s2", "", "", "", side=SideOf("t", "m", "q"))
    for c in (about_saved, about_temp):
        await store.create(c)
    await store.create(Chat("t", "", "", ""))
    return "t" in store, "s1" in store, "s2" in store


def test_side_chats_dont_expire_on_their_own() -> None:
    import asyncio

    assert asyncio.run(_expiry()) == (False, True, False)
