"""Forking a chat: a new one with the same history up to a reply."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_chat_files import IMAGE, app, names, upload
from test_chats import LLM, NO_TOOLS, llm, send  # noqa: F401
from test_reliability import answer, send_in_background, until, waiting
from test_tools import call_chunks
from yudus_chat import workspace
from yudus_chat.chat_store import Message, default_permissions, fork_title, new_id, now

SAME = ("role", "content", "reasoning", "tool_calls", "model_id", "created_at")


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with app(tmp_path / "data") as c:
        yield c


@pytest.fixture
def chat(client: TestClient, llm) -> str:  # noqa: F811
    ep = client.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    body = {
        "endpoint_id": ep["id"],
        "model_id": "m",
        "tools": dict.fromkeys(NO_TOOLS, False),
        "title": "Plans",
        "system_prompt": "Be brief",
    }
    return client.post("/api/chats", json=body).json()["id"]


def fork(c: TestClient, chat_id: str, message_id: str, status: int = 201) -> dict:
    r = c.post(f"/api/chats/{chat_id}/fork", json={"message_id": message_id})
    assert r.status_code == status, r.text
    return r.json()


def get(c: TestClient, chat_id: str) -> dict:
    return c.get(f"/api/chats/{chat_id}").json()


def test_history_up_to_the_reply(client: TestClient, chat: str, llm) -> None:  # noqa: F811
    for word in ("one", "two", "three"):
        llm.say(f"re {word}")
        send(client, chat, word)
    second = get(client, chat)["messages"][3]
    llm.say("another version")
    client.post(f"/api/chats/{chat}/regenerate", json={"message_id": second["id"]})
    client.patch(f"/api/chats/{chat}", json={"allow_tools": ["run_python"], "pinned": True})
    before = get(client, chat)

    made = fork(client, chat, second["id"])
    new = get(client, made["id"])
    assert [m["content"] for m in new["messages"]] == ["one", "re one", "two", "re two"]
    for old, copy in zip(before["messages"], new["messages"], strict=False):
        assert {k: old[k] for k in SAME} == {k: copy[k] for k in SAME}
        assert old["id"] != copy["id"]
    ids = [m["id"] for m in new["messages"]]
    assert [m["parent_id"] for m in new["messages"]] == [None, *ids[:-1]]
    assert new["active_leaf_id"] == ids[-1]
    assert (new["title"], new["system_prompt"], new["model_id"]) == (
        "Plans (fork)",
        "Be brief",
        "m",
    )
    assert new["allow_tools"] == default_permissions() and not new["pinned"]
    assert {k: v for k, v in get(client, chat).items() if k != "as_of"} == {
        k: v for k, v in before.items() if k != "as_of"
    }

    # The model gets the same conversation, and the two go on apart.
    send(client, made["id"], "four")
    sent = [m["content"] for m in llm.requests[-1]["messages"] if m["role"] != "system"]
    assert sent == ["one", "re one", "two", "re two", "four"]
    assert len(get(client, chat)["messages"]) == len(before["messages"])
    # Found by its text, and still there without the first chat.
    client.delete(f"/api/chats/{chat}")
    assert [c["id"] for c in client.get("/api/chats?q=one").json()] == [made["id"]]


def test_files_come_along(client: TestClient, chat: str, tmp_path: Path) -> None:
    store = client.app.state.chats.saved
    folder = store.files.folder(chat)
    upload(client, chat, "a.csv", b"other")
    second = upload(client, chat, "a.csv", b"mine")  # stored as a (2).csv
    send(client, chat, "look", attachments=[second])
    reply = Message(
        id=new_id(),
        chat_id=chat,
        parent_id=get(client, chat)["active_leaf_id"],
        role="assistant",
        content="",
        created_at=now(),
        tool_calls=[{"content": "", "calls": [{"id": "c", "name": "x", "meta": {}}]}],
        stats={"status": "done"},
    )
    (folder / "tool-images").mkdir()
    image = "ab" * 16 + ".png"
    (folder / "tool-images" / image).write_bytes(b"png")
    (folder / "tool-images" / ("cd" * 16 + ".png")).write_bytes(b"unused")
    reply.tool_calls[0]["calls"][0]["meta"]["images"] = [
        {"name": IMAGE["name"], "mime_type": "image/png", "file": image}
    ]
    client.portal.call(store.add_message, reply)
    (folder / "workspace" / "sub").mkdir(parents=True, exist_ok=True)
    (folder / "workspace" / "sub" / "out.txt").write_text("v1")
    (folder / "checkpoints").mkdir(exist_ok=True)
    user = get(client, chat)["messages"][0]["id"]
    context = {"work_dir": "w", "text": "t", "notices": {user: {"text": "n"}, "gone": {}}}
    (folder / "folder-context.json").write_text(json.dumps(context))

    new = get(client, fork(client, chat, reply.id)["id"])
    copy = store.files.folder(new["id"])
    assert names(copy) == [
        "folder-context.json",
        f"tool-images/{image}",
        "uploads/a (2).csv",
        "workspace/sub/out.txt",
    ]
    [part] = [p for p in new["messages"][0]["content"] if p["type"] == "attachment"]
    assert part["id"] != second
    assert client.get(f"/api/chats/{new['id']}/attachments/{part['id']}").content == b"mine"
    assert client.get(f"/api/chats/{new['id']}/tool-images/{image}").content == b"png"
    kept = json.loads((copy / "folder-context.json").read_text())
    assert kept["notices"] == {new["messages"][0]["id"]: {"text": "n"}}
    assert new["messages"][-1]["stats"]["forked"] is True

    (copy / "workspace" / "sub" / "out.txt").write_text("v2")
    assert (folder / "workspace" / "sub" / "out.txt").read_text() == "v1"


def test_what_cant_be_forked(
    client: TestClient,
    chat: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send(client, chat, "hi")
    user, reply = (m["id"] for m in get(client, chat)["messages"])
    fork(client, chat, "nope", 404)
    fork(client, chat, user, 422)
    temp = client.post("/api/chats", json={"temporary": True}).json()["id"]
    fork(client, temp, reply, 422)
    with monkeypatch.context() as m:
        m.setattr(workspace, "busy", lambda _: True)
        fork(client, chat, reply, 409)

    # Files that can't be copied: no half of a chat is left.
    files = client.app.state.chats.files
    files.workspace(chat)

    def fail(*_: object, **__: object) -> None:
        raise OSError("disk full")

    before = set(files.root.iterdir())
    with monkeypatch.context() as m:
        m.setattr("yudus_chat.chat_files.shutil.copytree", fail)
        fork(client, chat, reply, 507)
    assert [c["id"] for c in client.get("/api/chats").json()] == [chat]
    assert set(files.root.iterdir()) == before


def test_a_reply_that_broke_off(client: TestClient, chat: str) -> None:
    send(client, chat, "hi")
    store = client.app.state.chats.saved
    [_, reply] = client.portal.call(store.messages, chat)
    reply.stats = {"status": "streaming"}
    calls = [
        {"id": "c1", "name": "write_file", "status": "running", "changes": True},
        {"id": "c2", "name": "write_file", "status": "queued"},
    ]
    reply.tool_calls = [{"content": "", "calls": calls}]
    client.portal.call(store.save_message, reply)
    new = fork(client, chat, reply.id)["id"]
    [_, copy] = client.portal.call(store.messages, new)
    assert copy.stats["status"] == "error"
    assert [c["status"] for c in copy.tool_calls[0]["calls"]] == ["unknown", "cancelled"]


def write(c: TestClient, llm, chat_id: str, text: str) -> dict:  # noqa: F811
    """Have the model write a.txt. Returns its call."""
    c.patch(f"/api/chats/{chat_id}", json={"allow_tools": ["write_file"]})
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": text})))
    llm.say("Done.")
    send(c, chat_id, f"write {text}")
    return get(c, chat_id)["messages"][-1]["tool_calls"][0]["calls"][0]


def test_a_file_changed_after_the_reply_is_read_first(
    client: TestClient,
    chat: str,
    llm,  # noqa: F811
) -> None:
    write(client, llm, chat, "v1")
    first = get(client, chat)["active_leaf_id"]
    write(client, llm, chat, "v2")
    last = get(client, chat)["active_leaf_id"]

    new = fork(client, chat, first)["id"]
    call = write(client, llm, new, "v3")
    assert not call["ok"] and "has changed since you last read" in call["result"]
    assert (client.app.state.chats.files.workspace(new) / "a.txt").read_text() == "v2"
    # Where the model knows the file as it is, it can go on.
    assert write(client, llm, fork(client, chat, last)["id"], "v3")["ok"]


def test_in_a_picked_folder(client: TestClient, chat: str, llm, tmp_path: Path) -> None:  # noqa: F811
    work = tmp_path / "work"
    work.mkdir()
    client.patch(f"/api/chats/{chat}", json={"work_dir": str(work)})
    send(client, chat, "hi")
    prompt = llm.requests[-1]["messages"][0]["content"]
    (work / "later.txt").write_text("x")

    # A later reply may be saving its request just then.
    files = client.app.state.chats.files
    being_written = files.folder(chat) / ".last-prompt.json.0123abcd.tmp"
    being_written.write_text("{")
    new = fork(client, chat, get(client, chat)["active_leaf_id"])["id"]
    being_written.unlink()  # still where it was
    kept = ["folder-context.json"]
    # Neither gets a workspace it has no use for.
    for i, there in ((chat, [*kept, "last-prompt.json"]), (new, kept)):
        assert names(files.folder(i)) == there
        assert not (files.folder(i) / "workspace").exists()
    send(client, new, "go on")
    assert llm.requests[-1]["messages"][0]["content"] == prompt
    assert get(client, new)["work_dir"] == get(client, chat)["work_dir"]


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows'")
def test_what_is_behind_a_junction_is_not_copied(
    client: TestClient, chat: str, tmp_path: Path
) -> None:
    import _winapi

    send(client, chat, "hi")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_text("x")
    files = client.app.state.chats.files
    work = files.workspace(chat)
    (work / "a.txt").write_text("a")
    _winapi.CreateJunction(str(outside), str(work / "link"))
    new = fork(client, chat, get(client, chat)["active_leaf_id"])["id"]
    assert names(files.folder(new)) == ["workspace/a.txt"]


def test_while_a_reply_is_written(client: TestClient, chat: str, llm) -> None:  # noqa: F811
    send(client, chat, "hi")
    first = get(client, chat)["active_leaf_id"]
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "x"})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat, "write")
    until(lambda: waiting(client, chat))
    running = get(client, chat)["generating_id"]
    fork(client, chat, running, 409)
    assert len(get(client, fork(client, chat, first)["id"])["messages"]) == 2
    answer(client, chat, "c1")
    t.join(10)
    copy = get(client, fork(client, chat, running)["id"])["messages"]
    assert [m["content"] for m in copy][-1] == "Done."


def test_a_reply_about_to_run(client: TestClient, chat: str) -> None:
    """In the database already, but not running yet."""
    send(client, chat, "hi")
    store, gens = client.app.state.chats.saved, client.app.state.generations
    [_, first] = client.portal.call(store.messages, chat)
    reply = Message(
        id=new_id(),
        chat_id=chat,
        parent_id=first.id,
        role="assistant",
        content="",
        created_at=now(),
        stats={"status": "streaming"},
    )
    client.portal.call(store.add_message, reply)
    with gens_claim(client, gens, chat, "sent as this"):
        fork(client, chat, reply.id, 409)
        fork(client, chat, first.id)


class gens_claim:
    """The chat claimed, as the app's own thread does it."""

    def __init__(self, c: TestClient, gens: Any, *args: str) -> None:
        self.c, self.claim = c, gens.claim(*args)

    def __enter__(self) -> None:
        async def enter() -> None:
            self.claim.__enter__()

        self.c.portal.call(enter)

    def __exit__(self, *_: object) -> None:
        async def leave() -> None:
            self.claim.__exit__(None, None, None)

        self.c.portal.call(leave)


def test_not_while_files_are_undone(
    client: TestClient,
    chat: str,
    llm,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write(client, llm, chat, "v1")
    reply = get(client, chat)["active_leaf_id"]
    gens = client.app.state.generations
    url = f"/api/chats/{chat}/messages/{reply}/undo"
    with gens_claim(client, gens, chat):  # as undo has it
        fork(client, chat, reply, 409)

    # Nor the other way round.
    files = client.app.state.chats.files
    token, said = client.get(url).json()["token"], []
    real = files.fork

    def during(*args: Any) -> None:
        said.append(client.post(url, json={"token": token}).status_code)
        real(*args)

    with monkeypatch.context() as m:
        m.setattr(files, "fork", during)
        fork(client, chat, reply)
    assert said == [409]
    assert client.post(url, json={"token": token}).status_code == 200
    # An undo that is noted goes along.
    [copy] = [
        m for m in get(client, fork(client, chat, reply)["id"])["messages"] if m["tool_calls"]
    ]
    assert "undone" in copy["stats"]


def test_not_before_an_undo_is_noted(
    client: TestClient,
    chat: str,
    llm,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yudus_chat.routes import chats as routes

    write(client, llm, chat, "v1")
    reply = get(client, chat)["active_leaf_id"]
    url = f"/api/chats/{chat}/messages/{reply}/undo"
    token = client.get(url).json()["token"]

    async def fail(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(routes, "_note_undo", fail)
        assert client.post(url, json={"token": token}).status_code == 500
        fork(client, chat, reply, 500)
    new = fork(client, chat, reply)["id"]  # now it can be noted first
    assert "undone" in get(client, new)["messages"][-1]["stats"]


def test_deleted_meanwhile(client: TestClient, chat: str, monkeypatch: pytest.MonkeyPatch) -> None:
    file = upload(client, chat, "a.csv")
    send(client, chat, "look", attachments=[file])
    reply = get(client, chat)["active_leaf_id"]
    files, real = client.app.state.chats.files, client.app.state.chats.files.fork

    def during(*args: Any) -> None:
        real(*args)
        assert client.delete(f"/api/chats/{chat}").status_code == 204

    monkeypatch.setattr(files, "fork", during)
    fork(client, chat, reply, 404)
    assert client.get("/api/chats").json() == []
    assert list(files.root.iterdir()) == []


def test_titles() -> None:
    assert fork_title("", set()) == ""
    assert fork_title("A", {"A"}) == "A (fork)"
    assert fork_title("A (fork)", {"A", "A (fork)"}) == "A (fork 2)"
    assert len(fork_title("x" * 200, set())) <= 200


def test_bookmarks(client: TestClient, chat: str, llm) -> None:  # noqa: F811
    for word in ("one", "two"):
        llm.say(f"re {word}")
        send(client, chat, word)
    before = get(client, chat)
    asked, reply, other, last = before["messages"]

    def mark(message: dict, on: bool, where: str = chat) -> int:
        url = f"/api/chats/{where}/messages/{message['id']}/bookmark"
        return client.post(url, json={"on": on}).status_code

    def marked(where: str) -> list[str]:
        found = get(client, where)["messages"]
        return [m["content"] for m in found if (m["stats"] or {}).get("bookmarked")]

    assert mark(asked, True) == mark(other, True) == 204
    assert marked(chat) == ["one", "two"]
    assert get(client, chat)["updated_at"] == before["updated_at"]
    # A fork has them too, as its own.
    made = fork(client, chat, last["id"])["id"]
    assert mark(other, False) == 204
    assert (marked(chat), marked(made)) == (["one"], ["one", "two"])
    # Only the user's messages, and only the chat's own.
    assert mark(reply, True) == mark(asked, True, made) == 404


def test_bookmark_in_a_temporary_chat_is_kept_with_it(
    client: TestClient,
    chat: str,
    llm,  # noqa: F811
) -> None:
    made = {k: get(client, chat)[k] for k in ("endpoint_id", "model_id", "tools")}
    temp = client.post("/api/chats", json={**made, "temporary": True}).json()["id"]
    llm.say("re one")
    send(client, temp, "one")
    asked = get(client, temp)["messages"][0]
    url = f"/api/chats/{temp}/messages/{asked['id']}/bookmark"
    assert client.post(url, json={"on": True}).status_code == 204
    assert client.post(f"/api/chats/{temp}/keep", json={}).is_success
    assert get(client, temp)["messages"][0]["stats"]["bookmarked"]
