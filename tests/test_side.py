"""Side chats: a question about a passage, next to the chat it is from."""

import base64
import io
import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import respx
from fastapi.testclient import TestClient
from openpyxl import Workbook

from test_chats import (  # noqa: F401
    COMPLETIONS,
    LLM,
    FakeLLM,
    client,
    delta,
    ep,
    llm,
    new_chat,
    parse_sse,
    text_of,
)
from yudus_chat.chat_store import Chat, MemoryChats, Message, SideOf
from yudus_chat.main import create_app
from yudus_chat.side import join_history
from yudus_chat.tools import run_python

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


def test_without_a_passage_it_goes_on_from_the_reply() -> None:
    before = [msg("user", "Hi"), msg("assistant", "Hello")]
    out = join_history(before, "", [msg("user", "Why?")], "Limits.\n\n")
    assert [m.role for m in out] == ["user", "assistant", "user"]
    assert "side chat" in out[2].text() and "<passage>" not in out[2].text()
    assert "Limits." in out[2].text() and out[2].text().endswith("Why?")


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
    assert new_chat(side=passage, allow_tools=[])["allow_tools"] == []  # as set in the popup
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


def test_side_chat_from_a_reply(
    client: TestClient, llm: FakeLLM, new_chat: Callable[..., dict]
) -> None:
    main = new_chat()
    url = f"/api/chats/{main['id']}"
    llm.say("From China.")
    client.post(f"{url}/messages", json={"content": "Tea?"})
    asked, reply = client.get(url).json()["messages"]
    llm.say("Ethiopia.")
    client.post(f"{url}/messages", json={"content": "And coffee?"})
    main_sent = llm.requests[-1]["messages"]
    about = {"chat_id": main["id"], "message_id": reply["id"]}

    for side in (about, {**about, "quote": " \n "}):
        made = new_chat(side=side)
        llm.say("Yunnan.")
        client.post(f"/api/chats/{made['id']}/messages", json={"content": "Which part?"})
        sent = llm.requests[-1]["messages"]
        assert sent[:-1] == main_sent[:-1]  # begins as the main chat's: the server has read it
        assert sent[-1]["content"].startswith("This is a side chat")
        assert sent[-1]["content"].endswith("Which part?")
        assert "<passage>" not in str(sent)

    # Only from a reply; a passage can be of any message.
    side = {**about, "message_id": asked["id"]}
    assert client.post("/api/chats", json={"side": side}).status_code == 422
    assert client.post("/api/chats", json={"side": {**side, "quote": "Tea"}}).status_code == 201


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


def upload(client: TestClient, chat_id: str, name: str, content: str | bytes) -> str:
    raw = content.encode() if isinstance(content, str) else content
    data = base64.b64encode(raw).decode()
    r = client.post(f"/api/chats/{chat_id}/attachments", json={"name": name, "data": data})
    return r.json()["id"]


@respx.mock
@pytest.mark.parametrize("kind", ["own folder", "picked folder", "temporary"])
def test_the_request_begins_as_the_main_chats(tmp_path: Path, kind: str) -> None:
    """So that a server reuses what it has read of the main chat, all of it."""
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "data").mkdir()
    (project / "AGENTS.md").write_text("Use tabs.")
    (project / "notes.txt").write_text("secret tea")
    fake = FakeLLM()
    respx.post(COMPLETIONS).mock(side_effect=fake)
    respx.route(host="llm.test").respond(404)
    with TestClient(create_app(static_dir=None, data_dir=tmp_path / "data")) as c:
        on = {"run_python": True, "run_command": True}
        c.put("/api/settings", json={"auto_title": False, "tools_enabled": on})
        endpoint = c.post("/api/endpoints", json={"name": "L", "base_url": LLM}).json()["id"]

        def make(**kw: object) -> str:
            r = c.post("/api/chats", json={"endpoint_id": endpoint, "model_id": "m", **kw})
            assert r.status_code == 201, r.text
            return r.json()["id"]

        def send(chat_id: str, text: str, *files: str) -> list[tuple[str, dict]]:
            body = {"content": text, "attachments": list(files)}
            r = c.post(f"/api/chats/{chat_id}/messages", json=body)
            assert r.status_code == 200, r.text
            return parse_sse(r.text)

        extra = {"picked folder": {"work_dir": str(project)}, "temporary": {"temporary": True}}
        main = make(**extra.get(kind, {}))
        send(main, "One", upload(c, main, "a.csv", "x,1"))
        (project / "AGENTS.md").write_text("Use spaces.")
        send(main, "Two")
        before = fake.requests[-1]

        def kept() -> dict[Path, bytes]:
            files = ("folder-context.json", "last-prompt.json")
            return {p: p.read_bytes() for name in files for p in tmp_path.rglob(name)}

        saved = kept()
        assert any(p.name == "last-prompt.json" for p in saved) == (kind != "temporary")

        leaf = c.get(f"/api/chats/{main}").json()["active_leaf_id"]
        side = make(side={"chat_id": main, "message_id": leaf, "quote": "ok"})
        call = {"name": "write_file", "arguments": json.dumps({"path": "b.txt", "content": "x"})}
        read = {"name": "read_file", "arguments": json.dumps({"path": "notes.txt"})}
        browse = {"name": "browser_open", "arguments": json.dumps({"url": "https://a.example"})}
        fns = [browse] if kind == "temporary" else [browse, call, read]
        calls = [
            {"index": i, "id": f"c{i}", "type": "function", "function": f}
            for i, f in enumerate(fns)
        ]
        fake.reply(delta(tool_calls=calls))
        events = send(side, "Why?", upload(c, side, "a.csv", "y,2"))
        first = fake.requests[-2]

        # All but the messages is the same, and those begin the same.
        n = len(before["messages"])
        assert first["messages"][:n] == before["messages"]
        assert {**first, "messages": 0} == {**before, "messages": 0}
        said = first["messages"][-1]["content"]
        assert "In a side chat some tools are limited." in said and said.endswith("Why?")
        if kind == "picked folder":
            assert "Use spaces." in str(before["messages"])
        # Its own file goes by a name that isn't the main chat's.
        assert '<file name="a.csv" path="uploads/a (2).csv">' in said

        results = {d["call_id"]: d for e, d in events if e == "tool_result"}
        assert results["c0"]["summary"] == "Not in a side chat"
        if kind != "temporary":
            assert results["c1"]["summary"] == "Not in a side chat"
            assert results["c2"]["ok"] is (kind == "picked folder")
        assert not list(tmp_path.rglob("b.txt"))
        assert not [e for e, d in events if d.get("status") == "needs_approval"]

        # The next question goes on from there, and so does the main chat.
        send(side, "And?")
        assert fake.requests[-1]["messages"][: n + 1] == first["messages"][: n + 1]
        assert kept() == saved
        send(main, "Three")
        assert fake.requests[-1]["messages"][:n] == before["messages"]
        contexts = {p: b for p, b in saved.items() if p.name == "folder-context.json"}
        assert contexts.items() <= kept().items()


def book(value: int) -> bytes:
    w = Workbook()
    w.active["A1"] = value
    w.save(out := io.BytesIO())
    return out.getvalue()


class InFolder:
    """A chat that works in a project folder, and side chats about it."""

    def __init__(self, c: TestClient, fake: FakeLLM, project: Path) -> None:
        self.c, self.fake, self.project = c, fake, project
        ep = c.post("/api/endpoints", json={"name": "L", "base_url": LLM}).json()["id"]
        self.model = {"endpoint_id": ep, "model_id": "m"}
        on = {"run_python": True, "run_command": True}
        self.set(auto_title=False, tools_enabled=on, tool_approval={"run_python": "auto"})
        self.main = self.make(work_dir=str(project))

    def set(self, **settings: object) -> None:
        assert self.c.put("/api/settings", json=settings).status_code == 200

    def make(self, **kw: object) -> str:
        r = self.c.post("/api/chats", json={**self.model, **kw})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def aside(self, message_id: str | None = None, **kw: object) -> str:
        at = message_id or self.c.get(f"/api/chats/{self.main}").json()["active_leaf_id"]
        return self.make(side={"chat_id": self.main, "message_id": at, "quote": "ok"}, **kw)

    def send(self, chat_id: str, text: str, *files: str) -> dict:
        """The request it made (the first one, if tools were called)."""
        n = len(self.fake.requests)
        body = {"content": text, "attachments": list(files)}
        r = self.c.post(f"/api/chats/{chat_id}/messages", json=body)
        assert r.status_code == 200, r.text
        self.events = parse_sse(r.text)
        return self.fake.requests[n]

    def call(self, chat_id: str, *calls: tuple[str, dict]) -> list[dict]:
        """The results of tool calls the model makes there."""
        fns = [{"name": name, "arguments": json.dumps(args)} for name, args in calls]
        self.fake.reply(
            delta(
                tool_calls=[
                    {"index": i, "id": f"c{i}", "type": "function", "function": f}
                    for i, f in enumerate(fns)
                ]
            )
        )
        self.send(chat_id, "Go")
        assert not [e for e, d in self.events if d.get("status") == "needs_approval"]
        found = {d["call_id"]: d for e, d in self.events if e == "tool_result"}
        said = {
            m["tool_call_id"]: m["content"]
            for m in self.fake.requests[-1]["messages"]
            if m["role"] == "tool"
        }
        return [{**found[f"c{i}"], "said": said[f"c{i}"]} for i in range(len(fns))]


@pytest.fixture
def there(tmp_path: Path) -> Iterator[InFolder]:
    project = tmp_path / "project"
    (project / "uploads").mkdir(parents=True)
    (tmp_path / "data").mkdir()
    fake = FakeLLM()
    with respx.mock:
        respx.post(COMPLETIONS).mock(side_effect=fake)
        respx.route(host="llm.test").respond(404)
        with TestClient(create_app(static_dir=None, data_dir=tmp_path / "data")) as c:
            yield InFolder(c, fake, project)


def test_settings_are_the_main_chats_unless_given(there: InFolder) -> None:
    own = {
        "system_prompt": "Be kind.",
        "params": {"think": "off", "temperature": 0.3},
        "tools": {"web_search": False},
        "skills": {"pdf": False},
    }
    there.c.patch(f"/api/chats/{there.main}", json=own)
    before = there.send(there.main, "One")
    first = there.send(there.aside(), "Why?")
    n = len(before["messages"])
    assert first["messages"][:n] == before["messages"]
    assert {**first, "messages": 0} == {**before, "messages": 0}
    # Given as the default: not the main chat's.
    default = there.aside(system_prompt=None, tools=None)
    made = there.c.get(f"/api/chats/{default}").json()
    assert (made["system_prompt"], made["tools"]) == (None, None)
    assert made["params"] == own["params"] and made["skills"] == own["skills"]


def test_commands_in_a_side_chat(there: InFolder) -> None:
    subprocess.run(["git", "init", "-q", str(there.project)], check=True)
    (there.project / "new.txt").write_text("x")
    there.send(there.main, "One")
    side = there.aside()
    status, other, empty = there.call(
        side,
        ("run_command", {"command": "git status --short"}),
        ("run_command", {"command": "echo hi > made.txt"}),
        ("run_command", {"command": " "}),
    )
    assert status["ok"] and "new.txt" in status["said"]
    assert (other["ok"], other["summary"]) == (False, "Not allowed")
    assert (empty["ok"], empty["summary"]) == (False, "No command")
    there.set(run_command={"git_unasked": False})
    (status,) = there.call(side, ("run_command", {"command": "git status --short"}))
    assert (status["ok"], status["summary"]) == (False, "Not in a side chat")
    assert not (there.project / "made.txt").exists()


def test_python_in_a_side_chat(there: InFolder, monkeypatch: pytest.MonkeyPatch) -> None:
    async def env(data_dir: object) -> Path:
        return Path(sys.executable)

    monkeypatch.setattr(run_python, "ensure_env", env)
    (there.project / "uploads" / "b.csv").write_text("project")
    there.send(there.main, "One", upload(there.c, there.main, "a.csv", "main"))
    side = there.aside()
    asked = there.send(
        side, "These", *(upload(there.c, side, n, "side") for n in ("a.csv", "b.csv"))
    )
    # Named unlike the main chat's file, and unlike the one of the folder.
    said = asked["messages"][-1]["content"]
    assert 'path="uploads/a (2).csv"' in said and 'path="uploads/b (2).csv"' in said
    code = (
        "import os, pathlib\n"
        "pathlib.Path('made.txt').write_text('x')\n"
        "for n in sorted(os.listdir('uploads')): print(n, open('uploads/' + n).read())"
    )
    (ran,) = there.call(side, ("run_python", {"code": code}))
    assert ran["ok"], ran
    assert "a (2).csv side" in ran["said"] and "a.csv main" in ran["said"]
    assert "b (2).csv side" in ran["said"] and "project" not in ran["said"]
    assert [p.name for p in there.project.iterdir()] == ["uploads"]


def test_files_in_a_side_chat(there: InFolder) -> None:
    (there.project / "uploads" / "budget.xlsx").write_bytes(book(1))
    main_file = upload(there.c, there.main, "budget.xlsx", book(2))
    there.send(there.main, "One", main_file, upload(there.c, there.main, "n.txt", "main notes"))
    side = there.aside()
    long = "start\n" + "x" * 100 + "\n" + "y\n" * 120_000 + "the end"
    files = [upload(there.c, side, "budget.xlsx", book(3)), upload(there.c, side, "big.txt", long)]
    said = there.send(side, "These", *files)["messages"][-1]["content"]
    assert 'path="uploads/budget (2).xlsx"' in said
    assert 'path="uploads/big.txt"' in said and "Open it at its path for the rest" in said
    # The path the main chat's prompt gives for its own.
    stored = next(there.project.parent.glob("data/chats/*/uploads/budget.xlsx")).as_posix()

    def value(path: str) -> tuple[str, dict]:
        return "calculate", {"path": path, "formulas": ["=A1*10"]}

    project, own, mains, missing, text, end, read, notes = there.call(
        side,
        value("uploads/budget.xlsx"),
        value("uploads/budget (2).xlsx"),
        value(stored),
        value("uploads/none.xlsx"),
        value("uploads/big.txt"),
        ("read_file", {"path": "uploads/big.txt", "offset": 120_003}),
        ("read_file", {"path": "./uploads/budget (2).xlsx"}),
        ("read_file", {"path": "uploads/n.txt"}),
    )
    assert [r["summary"] for r in (project, own, mains)] == ["10", "30", "20"]
    assert not missing["ok"]
    assert not text["ok"] and "must be an Excel file" in text["said"]
    assert end["ok"] and "the end" in end["said"] and end["meta"]["path"] == "uploads/big.txt"
    assert read["ok"] and "3" in read["said"]
    assert notes["ok"] and "main notes" in notes["said"]  # there for run_python too


def test_about_a_users_message_with_a_notice(there: InFolder) -> None:
    (there.project / "AGENTS.md").write_text("Use tabs.")
    there.send(there.main, "One")
    (there.project / "AGENTS.md").write_text("Use spaces.")
    before = there.send(there.main, "Two")
    asked = next(
        m
        for m in there.c.get(f"/api/chats/{there.main}").json()["messages"]
        if m["content"] == "Two"
    )
    first = there.send(there.aside(asked["id"]), "Why?")
    assert "Use spaces." in before["messages"][-1]["content"]
    assert len(first["messages"]) == len(before["messages"])
    assert first["messages"][:-1] == before["messages"][:-1]
    said = first["messages"][-1]["content"]
    assert said.startswith("Two") and "Why?" in said and "Use spaces." in said


def test_picks_a_skill_of_the_main_chats_folder(there: InFolder) -> None:
    folder = there.project / ".agents" / "skills" / "brew"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: brew\ndescription: Making tea\n---\nWarm the pot first."
    )
    there.send(there.main, "One")
    assert "Warm the pot" in str(there.send(there.aside(), "/brew now")["messages"][-1])


def test_same_named_files_on_branches(there: InFolder) -> None:
    """Each was the only one of its name in its own branch, then both are in one."""
    main = there.main = there.make(temporary=True)
    a, b = (upload(there.c, main, "a.csv", t) for t in ("one", "two"))
    there.send(main, "One", a)
    n = len(there.fake.requests)
    body = {"content": "Other", "attachments": [b], "parent_id": None}
    assert there.c.post(f"/api/chats/{main}/messages", json=body).status_code == 200
    assert 'path="uploads/a.csv"' in there.fake.requests[n]["messages"][-1]["content"]
    before = there.send(main, "Both", a)
    first = there.send(there.aside(), "Why?")
    k = len(before["messages"])
    assert 'path="uploads/a (2).csv"' in str(before["messages"])
    assert first["messages"][:k] == before["messages"]


def test_the_tools_a_side_chat_has(client: TestClient) -> None:
    tools = {t["name"]: t["in_side"] for t in client.get("/api/tools").json()}
    assert tools["read_file"] and tools["calculate"] and tools["run_python"]
    assert not (tools["write_file"] or tools["run_command"] or tools["browser_open"])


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
