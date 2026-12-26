"""Races, stops and failures (docs/LOG.md, Reliability): a stale preview never allows a
different change, and a reply that is stopped has nothing left running."""

import asyncio
import base64
import contextlib
import json
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from test_chats import COMPLETIONS, LLM, FakeLLM, delta, parse_sse, send, sql, sse_body
from test_more_tools import answer, asked, send_in_background
from test_tools import call_chunks
from yudus_chat import atomic, compact, workspace
from yudus_chat import checkpoints as cp
from yudus_chat import generation as gm
from yudus_chat.agent_loop import NEVER_RAN_RESULT, UNCERTAIN_RESULT
from yudus_chat.chat_store import Message, SqliteChats, now
from yudus_chat.context_fit import ContextFit
from yudus_chat.endpoint_store import Endpoint
from yudus_chat.generation import ChatBusyError, Generation, Generations
from yudus_chat.lifecycle import Phase, Run
from yudus_chat.llm.client import UpstreamError, stream_chat
from yudus_chat.main import create_app
from yudus_chat.routes import chats as chat_routes
from yudus_chat.settle import Halt, settled
from yudus_chat.tools import files as ft
from yudus_chat.tools.registry import Tool, ToolContext, ToolResult

NO_ARGS = {"type": "object", "properties": {"x": {"type": "string"}}}


@pytest.fixture
def llm() -> Iterator[FakeLLM]:
    fake = FakeLLM()
    with respx.mock:
        respx.post(COMPLETIONS).mock(side_effect=fake)
        respx.route(host="llm.test").respond(404)
        yield fake


@pytest.fixture
def app(tmp_path: Path) -> Iterator[TestClient]:
    data = tmp_path / "data"
    data.mkdir()
    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        yield c


@pytest.fixture
def work(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    (root / "a.txt").write_text("a1\nsecond\n")
    return root


@pytest.fixture
def cid(app: TestClient, work: Path) -> str:
    ep = app.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    body = {"endpoint_id": ep["id"], "model_id": "m", "work_dir": str(work)}
    return app.post("/api/chats", json=body).json()["id"]


def add_tool(app: TestClient, name: str, run: Any, **kw: Any) -> None:
    app.app.state.tools.add(Tool(name, name, "Does things", NO_ARGS, run, **kw))  # type: ignore[attr-defined]


def until(check: Any, seconds: float = 5) -> Any:
    deadline = time.monotonic() + seconds
    while not (got := check()):
        assert time.monotonic() < deadline, "it never came to that"
        time.sleep(0.02)
    return got


def waiting(app: TestClient, cid: str) -> list[str]:
    gen = app.app.state.generations.get(cid)  # type: ignore[attr-defined]
    return gen.approvals.pending() if gen else []


def calls_of(app: TestClient, cid: str) -> dict[str, dict]:
    last = app.get(f"/api/chats/{cid}").json()["messages"][-1]
    return {c["id"]: c for r in last["tool_calls"] or [] for c in r["calls"]}


def tool_texts(request: dict) -> list[str]:
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


def previews(events: list[tuple[str, dict]]) -> list[dict]:
    return [d["meta"] for e, d in events if e == "tool_status" and d["status"] == "needs_approval"]


# --- one reply per chat ----------------------------------------------------------------


def test_of_two_sends_at_once_one_is_refused(app: TestClient, llm: FakeLLM, cid: str) -> None:
    gate = threading.Barrier(4)

    def post(n: int) -> int:
        gate.wait()
        return app.post(f"/api/chats/{cid}/messages", json={"content": f"q{n}"}).status_code

    async def slow(args: dict, ctx: ToolContext) -> ToolResult:
        await asyncio.sleep(0.5)
        return ToolResult("ok")

    add_tool(app, "slow", slow)
    llm.reply(*call_chunks(("c1", "slow", {})))
    with ThreadPoolExecutor(4) as pool:
        codes = sorted(pool.map(post, range(4)))
    assert codes == [200, 409, 409, 409]
    # The refused ones left nothing behind.
    assert len(app.get(f"/api/chats/{cid}").json()["messages"]) == 2


def test_of_two_regenerates_at_once_one_is_refused(app: TestClient, llm: FakeLLM, cid: str) -> None:
    send(app, cid, "hi")
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]

    async def slow(args: dict, ctx: ToolContext) -> ToolResult:
        await asyncio.sleep(0.5)
        return ToolResult("ok")

    add_tool(app, "slow", slow)
    llm.reply(*call_chunks(("c1", "slow", {})))
    gate = threading.Barrier(2)

    def post(_: int) -> int:
        gate.wait()
        body = {"message_id": reply}
        return app.post(f"/api/chats/{cid}/regenerate", json=body).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(post, range(2))) == [200, 409]


async def test_a_claimed_chat_starts_nothing() -> None:
    gens = Generations()
    with gens.claim("c"):
        with pytest.raises(ChatBusyError), gens.claim("c"):
            pass
        with gens.claim("other"):
            pass
    with gens.claim("c"):
        pass  # free again


def test_a_failed_start_leaves_the_chat_free(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yudus_chat.routes import chats as routes

    with monkeypatch.context() as m:

        async def broken(*a: object, **k: object) -> None:
            raise RuntimeError("no settings")

        m.setattr(routes.settings_store, "for_reply", broken)
        with pytest.raises(RuntimeError):
            app.post(f"/api/chats/{cid}/messages", json={"content": "x"})
    # No reply that never comes, and the chat takes the next message.
    assert all(m["role"] == "user" for m in app.get(f"/api/chats/{cid}").json()["messages"])
    assert send(app, cid, "again")[-1][0] in ("done", "title")


# --- a preview stands for one change ---------------------------------------------------


def test_a_file_changed_while_asking_is_asked_about_again(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "model\n"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "write")
    until(lambda: waiting(app, cid))
    (work / "a.txt").write_text("the user's own work\n")
    answer(app, cid, "c1")
    # Not done: it asks again, with the new diff.
    until(lambda: waiting(app, cid))
    assert (work / "a.txt").read_text() == "the user's own work\n"
    answer(app, cid, "c1", approve=False)
    t.join(10)
    assert (work / "a.txt").read_text() == "the user's own work\n"
    first, second = previews(box["events"])
    assert "-a1" in first["diff"] and not first.get("asked_again")
    assert "-the user's own work" in second["diff"] and second["asked_again"]


def test_an_answer_holds_only_for_the_question_it_was_given_to(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "model\n"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "write")
    until(lambda: waiting(app, cid))
    old = {**asked(app, cid, "c1"), "approve": True, "always": True}
    (work / "a.txt").write_text("the user's own work\n")
    answer(app, cid, "c1")
    until(lambda: waiting(app, cid))
    # A second click, or another window, that still shows the first diff.
    url = f"/api/chats/{cid}/tool-approval"
    assert app.post(url, json=old).status_code == 409
    del old["approval_id"]
    assert app.post(url, json=old).status_code == 422
    assert waiting(app, cid) == ["c1"]
    assert (work / "a.txt").read_text() == "the user's own work\n"
    assert app.get(f"/api/chats/{cid}").json()["allow_tools"] == []
    answer(app, cid, "c1", approve=False)
    t.join(10)
    ids = [d["approval_id"] for e, d in box["events"] if d.get("status") == "needs_approval"]
    assert len(set(ids)) == 2


def test_a_file_made_while_asking_is_not_overwritten(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    llm.reply(*call_chunks(("c1", "write_file", {"path": "new.txt", "content": "model\n"})))
    llm.say("Done.")
    t, _ = send_in_background(app, cid, "write")
    until(lambda: waiting(app, cid))
    (work / "new.txt").write_text("the user's\n")
    answer(app, cid, "c1")
    until(lambda: waiting(app, cid))
    assert (work / "new.txt").read_text() == "the user's\n"
    answer(app, cid, "c1")  # having seen that, the user agrees
    t.join(10)
    assert (work / "new.txt").read_text() == "model\n"


INI = "[demo]\nenabled=false\n[production]\nenabled=true\n"


@pytest.mark.parametrize(
    ("now", "after"),
    [
        # The text to change moved to the other section; its section got another name; something
        # was added far from it.
        (
            "[demo]\nenabled=true\n[production]\nenabled=false\n",
            "[demo]\nenabled=true\n[production]\nenabled=true\n",
        ),
        (
            "[production]\nenabled=false\n[demo]\nenabled=true\n",
            "[production]\nenabled=true\n[demo]\nenabled=true\n",
        ),
        (INI + "x=1\n", "[demo]\nenabled=true\n[production]\nenabled=true\nx=1\n"),
    ],
)
def test_an_edit_is_asked_about_again_when_the_file_changed(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, now: str, after: str
) -> None:
    (work / "a.ini").write_text(INI)
    edit = {"path": "a.ini", "old_text": "enabled=false", "new_text": "enabled=true"}
    llm.reply(*call_chunks(("c1", "edit_file", edit)))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "edit")
    until(lambda: waiting(app, cid))
    (work / "a.ini").write_text(now)
    answer(app, cid, "c1")
    until(lambda: waiting(app, cid))
    assert (work / "a.ini").read_text() == now
    answer(app, cid, "c1")
    t.join(10)
    assert (work / "a.ini").read_text() == after
    first, second = previews(box["events"])
    assert second["asked_again"] and (first["line"], second["line"]) in {(2, 4), (2, 2)}


def test_edits_of_one_file_at_once_are_each_asked_about_once(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    (work / "a.ini").write_text(INI)

    def edit(old: str, new: str) -> dict:
        return {"path": "a.ini", "old_text": old, "new_text": new}

    llm.reply(
        *call_chunks(
            ("c1", "edit_file", edit("[demo]", "# longer\n[demo]")),
            ("c2", "edit_file", edit("[production]", "[live]")),
            ("c3", "edit_file", edit("enabled=false", "enabled=maybe")),
        )
    )
    llm.say("Done.")
    t, box = send_in_background(app, cid, "edit")
    until(lambda: len(waiting(app, cid)) == 3)
    for call in ("c2", "c1", "c3"):
        answer(app, cid, call)
    t.join(10)
    assert len(previews(box["events"])) == 3
    want = "# longer\n[demo]\nenabled=maybe\n[live]\nenabled=true\n"
    assert (work / "a.ini").read_text() == want


@pytest.mark.parametrize("there", [False, True])
def test_a_copy_for_undo_that_failed_is_made_anew(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    there: bool,
) -> None:
    file = work / "b.txt"
    if there:
        file.write_text("first\n")
    real, tried = cp._write_json, []

    def once(path: Path, data: dict) -> None:
        tried.append(1)
        if len(tried) == 1:
            raise OSError(5, "I/O error")
        real(path, data)

    monkeypatch.setattr(cp, "_write_json", once)
    write = {"path": "b.txt", "content": "model\n"}
    llm.reply(*call_chunks(("c1", "write_file", write)))
    llm.reply(*call_chunks(("c2", "write_file", write)))
    llm.say("Done.")
    t, _ = send_in_background(app, cid, "write")
    answer(app, cid, "c1")
    until(lambda: waiting(app, cid) == ["c2"])
    file.write_bytes(b"the user's\r\nown \xff")
    answer(app, cid, "c2")  # with the old text shown: asks again
    until(lambda: waiting(app, cid) == ["c2"])
    answer(app, cid, "c2")
    t.join(10)
    assert file.read_text() == "model\n"
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    folder = app.app.state.chats.files.folder(cid) / "checkpoints" / reply  # type: ignore[attr-defined]
    assert len(list(folder.iterdir())) == 2  # the manifest and one copy
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    plan = app.get(url).json()
    assert plan["files"][0]["action"] == "restore"
    assert app.post(url, json={"token": plan["token"]}).status_code == 200
    assert file.read_bytes() == b"the user's\r\nown \xff"


def test_undo_says_that_it_loses_what_the_user_wrote_in_between(
    tmp_path: Path,
) -> None:
    file = tmp_path / "work" / "a.txt"
    file.parent.mkdir()
    file.write_text("0")
    keep = cp.Checkpoint(tmp_path / "chat", "r", file.parent)
    for n, by_user in enumerate([False, False, True]):
        if by_user:
            file.write_text("the user's")
        keep.before(file)
        file.write_text(f"model {n}")
        keep.after(file)
        plan = cp.plan_undo(tmp_path / "chat", "r")
        assert plan and plan.files[0].changed_since is by_user


@pytest.mark.parametrize("there", [False, True])
@pytest.mark.parametrize("by_user", ["agent\nand my own work", None])
def test_undo_says_what_the_user_changed_between_replies(
    tmp_path: Path, there: bool, by_user: str | None
) -> None:
    work, chat = tmp_path / "work", tmp_path / "chat"
    work.mkdir()
    file = work / "a.txt"
    if there:
        file.write_text("first")

    def reply(n: int, path: Path, text: str) -> None:
        keep = cp.Checkpoint(chat, f"r{n}", work)
        keep._load()["started"] = n
        keep.before(path)
        path.write_text(text)
        keep.after(path)

    reply(1, file, "agent")
    reply(2, work / "other.txt", "x")  # has nothing to do with it
    reply(3, file, "agent 2")
    plan = cp.plan_undo(chat, "r1")
    assert plan and plan.replies == ["r1", "r3"] and not plan.files[0].changed_since
    if by_user is None:
        file.unlink()
    else:
        file.write_text(by_user)
    reply(4, file, "agent 3")
    plan = cp.plan_undo(chat, "r1")
    assert plan and plan.files[0].changed_since
    later = cp.plan_undo(chat, "r4")
    assert later and not later.files[0].changed_since


def undoable(app: TestClient, llm: FakeLLM, cid: str, *paths: str) -> tuple[str, list[Path]]:
    """The undo address of a reply that wrote "model" to files, and the copies it kept."""
    llm.reply(
        *call_chunks(
            *((f"c{n}", "write_file", {"path": p, "content": "model"}) for n, p in enumerate(paths))
        )
    )
    llm.say("Done.")
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    t, _ = send_in_background(app, cid, "write")
    for n, p in enumerate(paths):
        if ft.is_private(Path(p)):  # always asks
            answer(app, cid, f"c{n}")
    t.join(10)
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    folder = app.app.state.chats.files.folder(cid) / "checkpoints" / reply  # type: ignore[attr-defined]
    entries = cp.read_manifest(folder)["files"].values()
    copies = {e["rel"]: folder / e["copy"] for e in entries if e["existed"]}
    return f"/api/chats/{cid}/messages/{reply}/undo", [copies[p] for p in paths if p in copies]


@pytest.mark.parametrize("how", ["empty", "gone", "while undoing"])
def test_a_damaged_copy_is_never_put_back(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    for name in ("1.txt", "2.txt"):
        (work / name).write_text(name)
    url, copies = undoable(app, llm, cid, "1.txt", "2.txt")
    token = app.get(url).json()["token"]
    good = copies[1].read_bytes()
    if how == "gone":
        copies[1].unlink()
    elif how == "empty":
        copies[1].write_bytes(b"")
    else:  # after all copies were checked
        real = cp.undo_file

        def undo_file(f: cp.FileUndo) -> None:
            if f.rel == "2.txt":
                copies[1].write_bytes(b"")
            real(f)

        monkeypatch.setattr(cp, "undo_file", undo_file)
    res = app.post(url, json={"token": token})
    assert res.status_code == 500 and "2.txt: the copy kept of it is damaged" in res.text
    assert (work / "2.txt").read_text() == "model"
    assert (work / "1.txt").read_text() == "model"  # all or nothing
    # The copies are still there: with a good one, it works.
    monkeypatch.undo()
    copies[1].write_bytes(good)
    assert app.post(url, json={"token": app.get(url).json()["token"]}).status_code == 200
    assert [(work / n).read_text() for n in ("1.txt", "2.txt")] == ["1.txt", "2.txt"]


@pytest.mark.parametrize("ext", ["", ".txt"])  # one has the first file undone first, one last
def test_undo_never_deletes_the_copy_it_keeps(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, ext: str
) -> None:
    names = [f"notes{ext}", f"notes (before undo){ext}"]
    url, _ = undoable(app, llm, cid, *names)
    for name in names:  # the same in both
        (work / name).write_text("mine")
    before = {p.name for p in work.iterdir()}
    res = app.post(url, json={"token": app.get(url).json()["token"], "keep": True})
    assert res.status_code == 200
    made = {p.name for p in work.iterdir()} - before
    assert made == {f"notes (before undo 2){ext}", f"notes (before undo) (before undo){ext}"}
    assert all((work / n).read_text() == "mine" for n in made)
    assert not any((work / n).exists() for n in names)


@pytest.mark.parametrize("taken_back", [True, False])
def test_an_undo_that_fails_half_way_is_taken_back(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    taken_back: bool,
) -> None:
    (work / "3.txt").write_text("three")
    url, _ = undoable(app, llm, cid, "sub/1.txt", "2.txt", "3.txt", "4.txt")
    (work / "3.txt").write_text("model and mine")
    before = {p: p.read_bytes() for p in work.rglob("*") if p.is_file()}
    real, real_back = cp.undo_file, cp._take_back

    def undo_file(f: cp.FileUndo) -> None:
        if f.rel == "4.txt":  # saved just now, after everything was checked
            assert not (work / "2.txt").exists() and (work / "3.txt").read_text() == "three"
            f.path.write_text("later")
            with (work / "3 (before undo).txt").open("a") as copy:
                copy.write(" edited")
        real(f)

    def take_back(f: cp.FileUndo, copy: Path | None, found: str | None) -> None:
        if f.rel == "2.txt" and not taken_back:
            raise PermissionError(13, "in use")
        real_back(f, copy, found)

    monkeypatch.setattr(cp, "undo_file", undo_file)
    monkeypatch.setattr(cp, "_take_back", take_back)
    body = {"token": app.get(url).json()["token"], "keep": True}
    res = app.post(url, json=body)
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]
    before[work / "4.txt"] = b"later"
    kept = work / "3 (before undo).txt"  # stays: it may be in use by now
    assert kept.read_text() == "model and mine edited"
    assert "Copies were kept: 3 (before undo).txt." in res.text
    kept.unlink()
    if taken_back:
        assert res.status_code == 409 and "No file was changed" in res.text
        assert {p: p.read_bytes() for p in work.rglob("*") if p.is_file()} == before
        assert "undone_part" not in reply["stats"]
    else:
        assert res.status_code == 500 and "Only these were undone: 2.txt." in res.text
        del before[work / "2.txt"]
        assert {p: p.read_bytes() for p in work.rglob("*") if p.is_file()} == before
        assert reply["stats"]["undone_part"]["files"] == ["2.txt"]
        llm.say("Hm.")
        send(app, cid, "and now?")
        assert "Back as they were before it: 2.txt." in json.dumps(llm.requests[-1]["messages"])
    # Again, with nothing in the way.
    monkeypatch.undo()
    res = app.post(url, json={"token": app.get(url).json()["token"]})
    assert res.status_code == 200
    assert {p.name for p in work.iterdir()} == {"a.txt", "3.txt"}
    assert (work / "3.txt").read_text() == "three"


def test_what_others_change_during_a_failed_undo_is_not_called_undone(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _ = undoable(app, llm, cid, "1.txt", "2.txt", "3.txt")
    real = cp.undo_file

    def undo_file(f: cp.FileUndo) -> None:
        if f.rel == "3.txt":
            (work / "1.txt").write_text("fresh")
            raise PermissionError(13, "in use")
        real(f)

    monkeypatch.setattr(cp, "undo_file", undo_file)
    res = app.post(url, json={"token": app.get(url).json()["token"]})
    assert res.status_code == 500 and "Only these were undone" not in res.text
    assert "Changed by something else meanwhile, and left like that: 1.txt." in res.text
    assert "No file was changed" not in res.text
    assert [(work / f"{n}.txt").read_text() for n in (1, 2, 3)] == ["fresh", "model", "model"]
    llm.say("Hm.")
    send(app, cid, "and now?")
    sent = json.dumps(llm.requests[-1]["messages"])
    assert "Changed by something else, so read them: 1.txt." in sent
    assert "Back as they were" not in sent
    from yudus_chat.chat_store import Message

    m = Message("m", "c", None, "assistant", "", "2026-12-24")
    m.stats = {"undone_part": {"at": "2026-12-25", "files": [], "others": ["1.txt"]}}
    said = compact._undone_since([m], m)
    assert "1.txt" in said and "back as they were" not in said


def rewrites(app: TestClient, llm: FakeLLM, cid: str, *calls: dict) -> str:
    """One reply that writes files; returns its id."""
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    # A file someone else changed has to be read first.
    llm.reply(
        *call_chunks(*((f"r{n}", "read_file", {"path": c["path"]}) for n, c in enumerate(calls)))
    )
    llm.reply(*call_chunks(*((f"c{n}", "write_file", c) for n, c in enumerate(calls))))
    llm.say("Done.")
    send(app, cid, "write")
    return str(app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"])


@pytest.mark.parametrize("last", ["model", "first"])  # "first": the file is as it was again
def test_every_version_of_someone_else_can_be_kept(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, last: str
) -> None:
    file = work / "n.txt"
    file.write_text("first")
    replies = [rewrites(app, llm, cid, {"path": "n.txt", "content": "model"})]
    for mine in ("my notes", "more notes", "my notes"):
        file.write_text(mine)
        replies.append(rewrites(app, llm, cid, {"path": "n.txt", "content": last}))
    url = f"/api/chats/{cid}/messages/{replies[0]}/undo"
    plan = app.get(url).json()
    [f] = plan["files"]
    assert f["changed_since"] and f["action"] == ("restore" if last == "model" else "unchanged")
    assert f["keeps"] == (3 if last == "model" else 2)
    # One of them is damaged: nothing is done.
    folder = app.app.state.chats.files.folder(cid) / "checkpoints" / replies[2]  # type: ignore[attr-defined]
    [entry] = cp.read_manifest(folder)["files"].values()
    good = (folder / entry["copy"]).read_bytes()
    (folder / entry["copy"]).write_bytes(b"")
    res = app.post(url, json={"token": plan["token"], "keep": True})
    assert res.status_code == 500 and "without keeping copies" in res.text
    assert file.read_text() == last and len(list(work.iterdir())) == 2
    (folder / entry["copy"]).write_bytes(good)
    assert app.post(url, json={"token": plan["token"], "keep": True}).status_code == 200
    assert file.read_text() == "first"
    kept = {p.read_text() for p in work.glob("n (before undo*")}
    assert kept == {"my notes", "more notes"} | ({"model"} if last == "model" else set())


def test_a_version_of_someone_else_within_a_reply_is_kept_too(tmp_path: Path) -> None:
    work, chat = tmp_path / "work", tmp_path / "chat"
    work.mkdir()
    file = work / "a.txt"
    keep = cp.Checkpoint(chat, "r", work)
    for text, mine in (("model", "mine"), ("model", "mine 2"), ("model", "")):
        keep.before(file)
        file.write_text(text)
        keep.after(file)
        if mine:
            file.write_text(mine)
    plan = cp.plan_undo(chat, "r")
    assert plan and cp.undo_all(plan, keep=True).failed == []
    assert not file.exists()
    assert sorted(p.read_text() for p in work.iterdir()) == ["mine", "mine 2", "model"]


@pytest.mark.parametrize("how", ["cut", "locked", "odd"])
def test_undo_needs_to_know_what_later_replies_did(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    ids = [
        rewrites(app, llm, cid, {"path": "a.txt", "content": "A"}),
        rewrites(
            app, llm, cid, {"path": "a.txt", "content": "B"}, {"path": "b.txt", "content": "B"}
        ),
        rewrites(app, llm, cid, {"path": "c.txt", "content": "C"}),
    ]
    urls = [f"/api/chats/{cid}/messages/{i}/undo" for i in ids]
    token = app.get(urls[0]).json()["token"]
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    manifest = folder / ids[1] / "manifest.json"
    good, real = manifest.read_text(), Path.read_text
    if how == "locked":

        def read_text(self: Path, *a: Any, **kw: Any) -> str:
            if self == manifest:
                raise PermissionError(13, "in use")
            return real(self, *a, **kw)

        monkeypatch.setattr(Path, "read_text", read_text)
    else:
        manifest.write_text(good[: len(good) // 2] if how == "cut" else "[]")
    for res in (
        app.get(urls[0]),
        app.get(urls[1]),
        app.post(urls[0], json={"token": token}),
    ):
        assert res.status_code == 409 and "Nothing was changed" in res.text
    assert (work / "a.txt").read_text() == "B" and (work / "b.txt").exists()
    # A later reply has nothing to do with it.
    assert app.post(urls[2], json={"token": app.get(urls[2]).json()["token"]}).status_code == 200
    monkeypatch.undo()
    manifest.write_text(good)
    (folder / "left-over").mkdir()  # a reply that ended before its first change
    assert app.post(urls[0], json={"token": token}).status_code == 200
    assert not (work / "b.txt").exists()


def test_a_save_right_after_a_copy_is_not_taken_for_it(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["copy_file"]})
    llm.reply(*call_chunks(("c1", "copy_file", {"source": "a.txt", "path": "b.txt"})))
    llm.say("Done.")
    real = atomic.write

    def write(path: Path, *a: Any, **k: Any) -> str:
        written = real(path, *a, **k)
        if path.name == "b.txt":
            path.write_text("mine")
        return written

    with monkeypatch.context() as m:
        m.setattr(atomic, "write", write)
        send(app, cid, "copy")
    assert calls_of(app, cid)["c1"]["status"] == "done", calls_of(app, cid)
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    plan = app.get(url).json()
    assert plan["files"][0]["changed_since"] and plan["files"][0]["keeps"] == 1
    assert app.post(url, json={"token": plan["token"], "keep": True}).status_code == 200
    assert not (work / "b.txt").exists()
    assert (work / "b (before undo).txt").read_text() == "mine"


class Broken:
    """The disk fails while files are written over: the first `writes` put two bytes in the file
    and fail, and none can be put back. Copies next to the file still work."""

    def __init__(self, m: pytest.MonkeyPatch, fails: Callable[[Path], bool]) -> None:
        def over(f: Any, chunks: Any) -> None:
            f.seek(0)
            if not any(fails(p) for p in self.paths):
                return real(f, chunks)
            f.write(b"".join(chunks)[:2].upper())
            raise OSError(5, "device error")

        def open_alone(path: Path) -> Any:
            self.paths = [path]
            return real_open(path)

        self.paths: list[Path] = []
        real, real_open = atomic._fill, atomic._open_alone
        m.setattr(atomic, "TRIES", 0)
        m.setattr(atomic, "PAUSE", 0)
        m.setattr(atomic, "_fill", over)
        m.setattr(atomic, "_open_alone", open_alone)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows writes over files")
def test_a_half_written_file_can_be_undone(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = work / "a.txt"
    old = b"a1\r\nsecond\r\n"
    file.write_bytes(old)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "model"})))
    llm.say("Oh.")
    with monkeypatch.context() as m:
        Broken(m, lambda p: True)
        send(app, cid, "write")
    assert file.read_bytes() == b"MO" + old[2:]
    assert calls_of(app, cid)["c1"]["status"] == "unknown"
    assert "with Undo on this reply" in json.dumps(llm.requests[-1]["messages"])
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    plan = app.get(url).json()
    assert plan["files"][0]["action"] == "restore" and not plan["files"][0]["changed_since"]
    assert app.post(url, json={"token": plan["token"]}).status_code == 200
    assert file.read_bytes() == old


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows writes over files")
def test_a_half_written_file_without_undo_leaves_its_old_content(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = ft.Folder(work.resolve(), None)
    (work / "a.txt").write_text("precious")
    Broken(monkeypatch, lambda p: True)
    with pytest.raises(ft.HalfWrittenError, match=r"a \(recovered\).txt"):
        ft.write(folder, work.resolve() / "a.txt", "model")
    assert (work / "a (recovered).txt").read_text() == "precious"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows writes over files")
def test_a_write_that_fails_once_is_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.txt"
    file.write_text("old and longer")
    monkeypatch.setattr(atomic, "TRIES", 1)
    monkeypatch.setattr(atomic, "PAUSE", 0)

    def busy(*a: object) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(atomic, "_swap", busy)
    real, tries = atomic._fill, []

    def fill(f: Any, chunks: Any) -> None:
        tries.append(f)
        if len(tries) == 1:
            f.write(b"NE")
            raise OSError(5, "device error")
        real(f, chunks)

    monkeypatch.setattr(atomic, "_fill", fill)
    with pytest.raises(OSError) as err:
        atomic.write(file, b"new")
    assert not isinstance(err.value, atomic.PartialWriteError)
    assert file.read_text() == "old and longer"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows writes over files")
@pytest.mark.parametrize("again", [False, True])  # whether it can be put back after all
def test_an_undo_that_damages_a_file_says_so_and_keeps_its_content(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    again: bool,
) -> None:
    (work / "1.txt").write_text("first")
    (work / "2.txt").write_text("second")
    url, _ = undoable(app, llm, cid, "1.txt", "2.txt")
    tries = []

    def fails(path: Path) -> bool:
        if path.name != "2.txt":
            return False
        tries.append(path)
        return not (again and len(tries) > 1)

    with monkeypatch.context() as m:
        Broken(m, fails)
        real = atomic._put_back
        # The first time it can't be put back in either case.
        m.setattr(atomic, "_put_back", lambda f, old: bool(tries[1:]) and real(f, old))
        res = app.post(url, json={"token": app.get(url).json()["token"]})
    assert res.status_code == 500
    assert (work / "1.txt").read_text() == "model"
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    aside = list(folder.glob("now-*/*"))
    if again:
        assert "No file was changed" in res.text and not aside
        assert (work / "2.txt").read_text() == "model"
        return
    assert "No file was changed" not in res.text
    assert "Damaged, as writing them failed half way: 2.txt." in res.text
    assert [p.read_text() for p in aside] == ["model"] and aside[0].name in res.text
    llm.say("Hm.")
    send(app, cid, "and now?")
    sent = json.dumps(llm.requests[-1]["messages"])
    assert "Perhaps only half written, so not to be relied on: 2.txt." in sent
    assert app.post(url, json={"token": app.get(url).json()["token"]}).status_code == 200
    assert [(work / f"{n}.txt").read_text() for n in (1, 2)] == ["first", "second"]
    assert aside[0].exists()


def saved_after_damage(m: pytest.MonkeyPatch, text: str | None) -> None:
    """Someone saves `text` over a file as soon as a failed write lets go of it. None: nobody does,
    but what the write left can't be read."""
    real = atomic._over

    def over(tmp: Path, path: Path, check: Any) -> None:
        try:
            real(tmp, path, check)
        except atomic.PartialWriteError as exc:
            if text is None:
                exc.found = atomic.UNKNOWN
            else:
                path.write_text(text)
            raise

    m.setattr(atomic, "_over", over)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows writes over files")
@pytest.mark.parametrize("text", ["fresh", None])
def test_a_save_after_a_failed_write_is_kept(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str | None,
) -> None:
    file = work / "a.txt"
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "model"})))
    llm.say("Oh.")
    with monkeypatch.context() as m:
        Broken(m, lambda p: True)
        saved_after_damage(m, text)
        send(app, cid, "write")
    now = file.read_text()
    assert now == "fresh" or text is None
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    plan = app.get(url).json()
    assert plan["files"][0]["changed_since"] and plan["files"][0]["keeps"] == 1
    assert app.post(url, json={"token": plan["token"], "keep": True}).status_code == 200
    assert file.read_text() == "a1\nsecond\n"
    assert (work / "a (before undo).txt").read_text() == now


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows writes over files")
@pytest.mark.parametrize("text", ["fresh", None])
def test_a_save_after_a_failed_undo_is_left_alone(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str | None,
) -> None:
    file = work / "a.txt"
    url, _ = undoable(app, llm, cid, "a.txt")
    with monkeypatch.context() as m:
        tries: list[int] = []
        Broken(m, lambda p: not tries)
        saved_after_damage(m, text)
        real = cp._take_back

        def take_back(*a: Any) -> None:  # by then the disk works again
            tries.append(1)
            real(*a)

        m.setattr(cp, "_take_back", take_back)
        res = app.post(url, json={"token": app.get(url).json()["token"]})
    assert res.status_code == 500 and "No file was changed" not in res.text
    assert file.read_text() == (text or "A1del")
    how = "Changed by something else meanwhile" if text else "Not known how they are now"
    assert how in res.text and "What was in them before is in" in res.text
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    assert [p.read_text() for p in folder.glob("now-*/*")] == ["model"]


@pytest.mark.parametrize("then", ["open", "undo", "send", "regenerate"])
def test_an_undo_the_chat_has_no_note_of_is_finished_first(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    then: str,
) -> None:
    first = rewrites(app, llm, cid, {"path": "a.txt", "content": "A"})
    later = rewrites(
        app, llm, cid, {"path": "a.txt", "content": "B"}, {"path": "b.txt", "content": "B"}
    )
    url = f"/api/chats/{cid}/messages/{{}}/undo"
    seen = app.get(url.format(later)).json()["token"]
    token = app.get(url.format(first)).json()["token"]
    real, saves = SqliteChats._save_stats, []

    async def save(self: Any, messages: Any) -> None:
        await real(self, messages)
        saves.append(messages)
        raise sqlite3.OperationalError("disk I/O error")

    async def stats() -> list[Any]:
        rows = await app.app.state.db.execute_fetchall(  # type: ignore[attr-defined]
            "SELECT stats_json FROM messages WHERE id IN (?, ?)", (first, later)
        )
        return [json.loads(r[0]) for r in rows]

    with monkeypatch.context() as m:
        m.setattr(SqliteChats, "_save_stats", save)
        res = app.post(url.format(first), json={"token": token})
        assert res.status_code == 500 and "The files are back as they were" in res.text
    # Both or none.
    assert not any("undone" in s for s in app.portal.call(stats))  # type: ignore[union-attr]
    assert (work / "a.txt").read_text() == "a1\nsecond\n"
    (work / "b.txt").write_text("new")  # whatever is done with the files since

    if then == "undo":  # of the other one, which would bring back what the first wrote
        res = app.post(url.format(later), json={"token": seen, "keep": True})
        assert res.status_code == 404
    elif then == "open":
        app.get(f"/api/chats/{cid}")
    else:
        llm.say("Hm.")
        if then == "send":
            send(app, cid, "and now?")
        else:
            body = {"message_id": later}
            assert app.post(f"/api/chats/{cid}/regenerate", json=body).status_code == 200
        sent = json.dumps(llm.requests[-1]["messages"])
        assert "they are back as they were before it" in sent
    assert all("undone" in s for s in app.portal.call(stats))  # type: ignore[union-attr]
    assert (work / "a.txt").read_text() == "a1\nsecond\n"
    assert (work / "b.txt").read_text() == "new"
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    assert not list(folder.iterdir())


@pytest.mark.parametrize("done", [0, 1, 2])
def test_an_undo_the_app_ended_in_is_noted_later(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    done: int,
) -> None:
    class Ended(BaseException):
        pass

    url, _ = undoable(app, llm, cid, "1.txt", "2.txt")
    folder = app.app.state.chats.files.folder(cid)  # type: ignore[attr-defined]
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    plan = cp.plan_undo(folder, reply)
    assert plan
    real, n = cp.undo_file, []

    def undo_file(f: cp.FileUndo) -> None:
        if len(n) == done:
            raise Ended
        n.append(f)
        real(f)
        if done == 2 == len(n):
            raise Ended

    with monkeypatch.context() as m:
        m.setattr(cp, "undo_file", undo_file)
        with pytest.raises(Ended):
            cp.undo(plan, False, "2026-12-23")
    stats = app.get(f"/api/chats/{cid}").json()["messages"][-1]["stats"]
    assert not (folder / "checkpoints" / cp.JOURNAL).exists()
    if done == 2:
        assert stats["undone"]["files"] == ["1.txt", "2.txt"]
        return
    assert "undone" not in stats
    assert stats.get("undone_part", {}).get("files", []) == ["1.txt"][:done]
    assert app.post(url, json={"token": app.get(url).json()["token"]}).status_code == 200
    assert not list(work.glob("?.txt")) or [p.name for p in work.glob("?.txt")] == ["a.txt"]


@pytest.mark.parametrize("how", ["entry", "older"])
def test_undo_notices_a_record_that_lacks_a_file(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    kept: list[dict[str, Any]] = []
    real = cp.Checkpoint._commit

    def commit(self: Any, data: dict[str, Any]) -> None:
        real(self, data)
        kept.append(json.loads(json.dumps(data)))

    first = rewrites(app, llm, cid, {"path": "a.txt", "content": "A"})
    with monkeypatch.context() as m:
        m.setattr(cp.Checkpoint, "_commit", commit)
        later = rewrites(
            app, llm, cid, {"path": "a.txt", "content": "B"}, {"path": "b.txt", "content": "B"}
        )
    url = f"/api/chats/{cid}/messages/{first}/undo"
    token = app.get(url).json()["token"]
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    manifest = folder / later / "manifest.json"
    good = cp.read_manifest(folder / later)
    if how == "older":
        bad = kept[0]
        assert len(bad["files"]) == 1
    else:
        bad = {**good, "files": {k: e for k, e in good["files"].items() if e["rel"] != "b.txt"}}
    manifest.write_text(json.dumps(bad))
    for res in (app.get(url), app.post(url, json={"token": token})):
        assert res.status_code == 409 and "Nothing was changed" in res.text
    assert (work / "a.txt").read_text() == "B" and (work / "b.txt").exists()
    manifest.write_text(json.dumps(good))
    # A mark from before it had hashes only says that there must be a record.
    (folder / f"{later}.kept").write_text("")
    assert app.post(url, json={"token": token}).status_code == 200
    assert not (work / "b.txt").exists()


@pytest.mark.parametrize("step", [1, 2, 3])
def test_a_record_holds_whenever_writing_it_breaks_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int
) -> None:
    work, chat = tmp_path / "work", tmp_path / "chat"
    work.mkdir()
    keep = cp.Checkpoint(chat, "r", work)
    for name in ("a.txt", "b.txt"):
        with monkeypatch.context() as m:
            real, n = cp._write_json, []

            def write(path: Path, data: Any, real: Any = real, n: Any = n) -> None:
                n.append(1)
                if len(n) == step:
                    raise PermissionError(13, "in use")
                real(path, data)

            m.setattr(cp, "_write_json", write)
            with contextlib.suppress(PermissionError):
                keep.before(work / name)
        cp.plan_undo(chat, "r")  # it can be read
        keep.before(work / name)
        (work / name).write_text(name)
        keep.after(work / name)
    plan = cp.plan_undo(chat, "r")
    assert plan and [f.rel for f in plan.files] == ["a.txt", "b.txt"]
    keep.drop(work / "b.txt")
    plan = cp.plan_undo(chat, "r")
    assert plan and [f.rel for f in plan.files] == ["a.txt"]


@pytest.mark.parametrize("how", ["started", "after", "gone", "folder gone"])
def test_undo_needs_whole_records(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, how: str
) -> None:
    first = rewrites(app, llm, cid, {"path": "a.txt", "content": "A"})
    later = rewrites(
        app, llm, cid, {"path": "a.txt", "content": "B"}, {"path": "b.txt", "content": "B"}
    )
    url = f"/api/chats/{cid}/messages/{first}/undo"
    token = app.get(url).json()["token"]
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    manifest = folder / later / "manifest.json"
    good = manifest.read_text()
    if how == "folder gone":
        moved = (folder / later).rename(work.parent / "moved")
    elif how == "gone":
        manifest.unlink()
    else:
        data = json.loads(good)
        for d in [data] if how == "started" else data["files"].values():
            del d[how]
        manifest.write_text(json.dumps(data))
    for res in (app.get(url), app.post(url, json={"token": token})):
        assert res.status_code == 409 and "Nothing was changed" in res.text
    assert (work / "a.txt").read_text() == "B" and (work / "b.txt").exists()
    if how == "folder gone":
        moved.rename(folder / later)
    manifest.write_text(good)
    # An undone reply's record is gone for good, which is no reason to refuse.
    after = f"/api/chats/{cid}/messages/{later}/undo"
    assert app.post(after, json={"token": app.get(after).json()["token"]}).status_code == 200
    assert not list(folder.glob(f"{later}*"))
    assert app.post(url, json={"token": app.get(url).json()["token"]}).status_code == 200
    assert (work / "a.txt").read_text() == "a1\nsecond\n"


def test_a_second_failed_undo_adds_to_the_first(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _ = undoable(app, llm, cid, "1.txt", "2.txt", "3.txt")
    real = cp.undo_file

    def attempt(fails: str) -> Any:
        def undo_file(f: cp.FileUndo) -> None:
            if f.rel == fails:
                raise PermissionError(13, "in use")
            real(f)

        def take_back(*a: object) -> None:
            raise PermissionError(13, "in use")

        with monkeypatch.context() as m:
            m.setattr(cp, "undo_file", undo_file)
            m.setattr(cp, "_take_back", take_back)
            return app.post(url, json={"token": app.get(url).json()["token"]})

    def part() -> Any:
        return app.get(f"/api/chats/{cid}").json()["messages"][-1]["stats"].get("undone_part")

    assert "Only these were undone: 1.txt." in attempt("2.txt").text
    assert part()["files"] == ["1.txt"]
    assert "Only these were undone: 1.txt, 2.txt." in attempt("3.txt").text
    assert part()["files"] == ["1.txt", "2.txt"] and part()["others"] == []
    # What someone makes of a file in between counts too, also if this time nothing is undone.
    (work / "1.txt").write_text("mine")
    assert "No file was changed" in attempt("1.txt").text
    assert part()["files"] == ["2.txt"] and part()["others"] == ["1.txt"]
    (work / "1.txt").unlink()
    attempt("3.txt")
    llm.say("Hm.")
    send(app, cid, "and now?")
    sent = json.dumps(llm.requests[-1]["messages"])
    assert "Back as they were before it: 1.txt, 2.txt." in sent


def test_a_failed_undo_is_noted_with_every_reply_it_took_in(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = rewrites(app, llm, cid, {"path": "a.txt", "content": "A"})
    later = rewrites(
        app, llm, cid, {"path": "a.txt", "content": "B"}, {"path": "b.txt", "content": "B"}
    )
    url = f"/api/chats/{cid}/messages/{first}/undo"
    real = cp.undo_file

    def undo_file(f: cp.FileUndo) -> None:
        if f.rel == "b.txt":
            raise PermissionError(13, "in use")
        real(f)

    def take_back(*a: object) -> None:
        raise PermissionError(13, "in use")

    def parts() -> dict[str, Any]:
        messages = app.get(f"/api/chats/{cid}").json()["messages"]
        return {m["id"]: (m["stats"] or {}).get("undone_part") for m in messages}

    with monkeypatch.context() as m:
        m.setattr(cp, "undo_file", undo_file)
        m.setattr(cp, "_take_back", take_back)
        app.post(url, json={"token": app.get(url).json()["token"]})
    assert (work / "a.txt").read_text() == "a1\nsecond\n"
    assert parts()[first]["files"] == parts()[later]["files"] == ["a.txt"]
    # Undoing only the later one brings the first one's version back, so its note goes.
    after = f"/api/chats/{cid}/messages/{later}/undo"
    assert app.post(after, json={"token": app.get(after).json()["token"]}).status_code == 200
    assert (work / "a.txt").read_text() == "A" and parts()[first] is None


def test_attaching_only_to_the_reply_that_was_meant(
    app: TestClient, llm: FakeLLM, cid: str
) -> None:
    risky_tool(app, cid, says_so)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": []})
    assert app.get(f"/api/chats/{cid}").json()["generating_id"] is None
    llm.reply(*call_chunks(("c1", "risky", {"x": "1"})))
    llm.say("Done.")
    t, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    running = app.get(f"/api/chats/{cid}").json()["generating_id"]
    assert running == app.app.state.generations.get(cid).message_id  # type: ignore[attr-defined]
    url = f"/api/chats/{cid}/stream"
    assert app.get(url, params={"message_id": "another"}).status_code == 204
    answer(app, cid, "c1")
    t.join(5)
    assert app.get(url, params={"message_id": running}).status_code == 204


@pytest.mark.parametrize("temporary", [False, True])
def test_a_branch_chosen_before_a_newer_message_comes_too_late(
    app: TestClient, llm: FakeLLM, cid: str, temporary: bool
) -> None:
    of = app.get(f"/api/chats/{cid}").json()
    new = {"temporary": temporary, "endpoint_id": of["endpoint_id"], "model_id": of["model_id"]}
    chat = app.post("/api/chats", json=new).json()["id"]
    for text in ("one", "two"):
        llm.say("Yes.")
        send(app, chat, text)
    url = f"/api/chats/{chat}"
    ids = [m["id"] for m in app.get(url).json()["messages"]]
    late = {"active_leaf_id": ids[1], "newest_id": ids[1]}
    assert app.patch(url, json=late).json()["active_leaf_id"] == ids[3]
    known = {"active_leaf_id": ids[1], "newest_id": ids[3], "title": "T"}
    got = app.patch(url, json=known).json()
    assert (got["active_leaf_id"], got["title"]) == (ids[1], "T")


def test_a_late_stop_spares_the_next_reply(app: TestClient, llm: FakeLLM, cid: str) -> None:
    risky_tool(app, cid, says_so)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": []})
    llm.say("First.")
    send(app, cid, "one")
    first = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    llm.reply(*call_chunks(("c1", "risky", {"x": "1"})))
    t, _ = send_in_background(app, cid, "two")
    until(lambda: waiting(app, cid))
    second = app.app.state.generations.get(cid).message_id  # type: ignore[attr-defined]
    url = f"/api/chats/{cid}/stop"
    none = {"stopped": False, "stopping": False}
    assert app.post(url, json={"message_id": first}).json() == none
    assert waiting(app, cid) == ["c1"]
    assert app.post(url, json={"message_id": second}).json()["stopped"]
    t.join(5)
    assert app.post(url, json={"message_id": second}).json() == none


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
@pytest.mark.parametrize("odd", ["\\\\?\\{}", "{}~RF12ab.TMP"])
def test_a_file_is_found_while_another_call_replaces_it(
    work: Path, monkeypatch: pytest.MonkeyPatch, odd: str
) -> None:
    folder = ft.Folder.at(work, None)
    real, asked = atomic.os.path.realpath, []

    def realpath(path: Any, **kw: Any) -> str:
        asked.append(path)
        got = real(path, **kw)
        return odd.format(got) if len(asked) < 3 else got

    monkeypatch.setattr(atomic.os.path, "realpath", realpath)
    assert folder.resolve("a.txt") == folder.root / "a.txt"
    assert len(asked) == 3


def test_undo_can_keep_what_someone_else_wrote(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    (work / "same.txt").write_text("as before")
    (work / "new (before undo).txt").write_text("another file")
    url, _ = undoable(app, llm, cid, "new.txt", "same.txt", ".env")
    for name in ("new.txt", ".env"):
        with (work / name).open("a") as f:
            f.write(" and mine")
    token = app.get(url).json()["token"]
    before = {p.name for p in work.iterdir()}
    assert app.post(url, json={"token": token, "keep": True}).status_code == 200
    assert {p.name for p in work.iterdir()} - before == {
        "new (before undo 2).txt",
        ".env (before undo)",
    }
    assert (work / "new (before undo 2).txt").read_text() == "model and mine"
    assert (work / "same.txt").read_text() == "as before"
    assert not (work / "new.txt").exists() and not (work / ".env").exists()
    assert ft.is_private(Path(".env (before undo)"))


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_copy_is_of_what_was_approved(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    source = work / "a.txt"
    size = len(source.read_bytes())
    llm.reply(*call_chunks(("c1", "copy_file", {"source": "a.txt", "path": "b.txt"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "copy")
    until(lambda: waiting(app, cid))
    new = b"x" * size
    with monkeypatch.context() as m:
        if when == "before":  # after it was looked at, while the copy for undo is made
            real = cp.Checkpoint.before

            def before(self: Any, path: Path) -> bool:
                m.undo()
                source.write_bytes(new)
                return real(self, path)

            m.setattr(cp.Checkpoint, "before", before)
        else:
            real_beside = atomic._beside

            def beside(path: Path) -> Path:
                m.undo()
                source.write_bytes(new)
                return real_beside(path)

            m.setattr(atomic, "_beside", beside)
        answer(app, cid, "c1")
        until(lambda: waiting(app, cid))
    assert not (work / "b.txt").exists()
    assert previews(box.get("events", [])) == []  # the reply isn't over: it asks again
    answer(app, cid, "c1")
    t.join(10)
    assert (work / "b.txt").read_bytes() == new
    assert previews(box["events"])[1]["asked_again"]
    assert sorted(p.name for p in work.iterdir()) == ["a.txt", "b.txt"]


def test_an_approved_place_moves_only_with_the_replys_own_edits(tmp_path: Path) -> None:
    from yudus_chat.tools.files import Edited, Planned, _still

    def plan(before: str, *spots: tuple[int, int, str]) -> Planned:
        lines = ["-x", "+y"]
        return Planned(tmp_path / "a", b"", "", {}, before, list(spots), lines)

    path = plan("").approves().path
    shown = plan("v1", (10, 11, "y")).approves()
    grew = Edited(path, "v1", "v2", [(0, 2, "12345")])
    assert _still(shown, plan("v1", (10, 11, "y")), [])
    assert _still(shown, plan("v2", (13, 14, "y")), [grew])
    assert not _still(shown, plan("v2", (30, 31, "y")), [grew])  # another place
    assert not _still(shown, plan("v3", (13, 14, "y")), [grew])  # changed by someone else since
    assert not _still(shown, plan("v2", (10, 11, "y")), [])
    over = Edited(path, "v1", "v2", [(9, 12, "abc")])
    assert not _still(shown, plan("v2", (10, 11, "y")), [over])


@pytest.mark.parametrize("fails", [1, 100])
def test_a_change_that_can_not_be_recorded_is_made_once(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    fails: int,
) -> None:
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["edit_file"]})
    real, tried = cp._write_json, []

    def broken(path: Path, data: dict) -> None:
        files = data.get("files", {})
        if any(f["after"] != f["before"] for f in files.values()):  # it was changed
            tried.append(1)
            if len(tried) <= fails:
                raise PermissionError(13, "in use")
        real(path, data)

    edit = {"path": "a.txt", "old_text": "second", "new_text": "second plus"}
    llm.reply(*call_chunks(("c1", "edit_file", edit)))
    llm.say("Done.")
    with monkeypatch.context() as m:
        m.setattr(cp, "_write_json", broken)
        send(app, cid, "edit")
    assert calls_of(app, cid)["c1"]["status"] == "done"
    assert (work / "a.txt").read_text() == "a1\nsecond plus\n"
    # It can still be undone; if it couldn't be recorded, the user is told to look.
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    plan = app.get(url).json()
    assert plan["files"][0]["changed_since"] is (fails > 1)
    assert app.post(url, json={"token": plan["token"]}).status_code == 200
    assert (work / "a.txt").read_text() == "a1\nsecond\n"


def test_undo_of_a_file_that_changed_since_the_question(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "a2\n"})))
    llm.say("Done.")
    t, _ = send_in_background(app, cid, "write")
    answer(app, cid, "c1")
    t.join(10)
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    shown = app.get(url).json()
    (work / "a.txt").write_text("the user's own work\n")
    assert app.post(url, json={"token": shown["token"]}).status_code == 409
    assert (work / "a.txt").read_text() == "the user's own work\n"
    again = app.get(url).json()
    assert again["files"][0]["changed_since"] and again["token"] != shown["token"]
    assert app.post(url, json={"token": again["token"]}).status_code == 200
    assert (work / "a.txt").read_text() == "a1\nsecond\n"


# --- files are replaced in one step ----------------------------------------------------


def test_a_write_that_fails_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "a.txt"
    f.write_text("old")

    def full(fd: int) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(atomic.os, "fsync", full)
        with pytest.raises(OSError, match="No space"):
            atomic.write(f, b"new")
    assert f.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]  # and no temporary file
    atomic.write(f, b"new")
    assert f.read_text() == "new"
    with pytest.raises(FileExistsError):
        atomic.write(f, b"other", new=True)
    assert f.read_text() == "new"


class Busy:
    """A file that can't be replaced at first, and that the user saves meanwhile."""

    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch, fails: int) -> None:
        self.path, self.fails, self.tries, self.real = path, fails, 0, atomic._swap
        monkeypatch.setattr(atomic, "_swap", self.swap)
        monkeypatch.setattr(atomic, "PAUSE", 0.01)

    def swap(self, tmp: Path, path: Path) -> None:
        if path != self.path:
            return self.real(tmp, path)
        self.tries += 1
        if self.tries == self.fails:
            path.write_text("saved by the user\n")
        if self.tries <= self.fails:
            raise PermissionError(13, "in use")
        return self.real(tmp, path)


# The replacement works on the next try, or never does.
@pytest.mark.skipif(sys.platform != "win32", reason="only Windows tries again")
@pytest.mark.parametrize("fails", [1, atomic.TRIES])
def test_a_save_between_tries_is_kept(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    fails: int,
) -> None:
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "model\n"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "write")
    until(lambda: waiting(app, cid))
    with monkeypatch.context() as m:
        Busy(work / "a.txt", m, fails)
        answer(app, cid, "c1")
        until(lambda: waiting(app, cid))  # asks again
        assert (work / "a.txt").read_text() == "saved by the user\n"
    answer(app, cid, "c1")
    t.join(10)
    assert (work / "a.txt").read_text() == "model\n"
    assert "-saved by the user" in previews(box["events"])[1]["diff"]

    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    url = f"/api/chats/{cid}/messages/{reply}/undo"
    with monkeypatch.context() as m:
        Busy(work / "a.txt", m, fails)
        r = app.post(url, json={"token": app.get(url).json()["token"]})
    assert r.status_code == 409, r.text
    assert (work / "a.txt").read_text() == "saved by the user\n"


@pytest.mark.skipif(sys.platform != "win32", reason="files are only locked on Windows")
def test_a_file_another_program_has_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(atomic, "PAUSE", 0.01)
    path = tmp_path / "a.txt"
    path.write_text("old and longer")
    with path.open("r+b"), pytest.raises(PermissionError, match="another program"):
        atomic.write(path, b"new")  # it may be about to save
    assert path.read_text() == "old and longer"
    with path.open("rb"):
        atomic.write(path, b"new")
    assert path.read_text() == "new"
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]


def test_a_failed_write_can_not_be_undone_later(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep = cp.Checkpoint(tmp_path / "chat", "r1", work.resolve())
    folder = ft.Folder(work.resolve(), None)

    def full(*a: object, **k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(atomic, "write", full)
    with pytest.raises((OSError, ft.FileToolError)):
        ft.write(folder, work.resolve() / "a.txt", "x", keep)
    # Else undo would put this old copy over whatever the user does with the file.
    assert cp.plan_undo(tmp_path / "chat", "r1") is None


# --- stop ------------------------------------------------------------------------------


def test_stop_waits_for_a_write_under_way(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, go_on = threading.Event(), threading.Event()
    real = atomic.write

    def slow(*a: Any, **k: Any) -> None:
        if a[0].name == "a.txt":
            entered.set()
            assert go_on.wait(20)
        real(*a, **k)

    monkeypatch.setattr(atomic, "write", slow)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "a2\n"})))
    t, box = send_in_background(app, cid, "write")
    assert entered.wait(5)
    gens = app.app.state.generations  # type: ignore[attr-defined]
    # It says that it isn't over, and the chat stays taken.
    assert app.portal.call(gens.stop, cid, 0.2) is False  # type: ignore[union-attr]
    assert gens.get(cid).run.phase is Phase.STOPPING
    assert app.post(f"/api/chats/{cid}/messages", json={"content": "x"}).status_code == 409
    go_on.set()
    t.join(10)
    names = [e for e, _ in box["events"]]
    assert "stopping" in names and names[-1] == "done"
    # The write completed, so it is on record as done, and can be undone.
    assert (work / "a.txt").read_text() == "a2\n"
    assert calls_of(app, cid)["c1"]["status"] == "done"
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert reply["stats"]["status"] == "stopped"
    assert app.get(f"/api/chats/{cid}/messages/{reply['id']}/undo").json()["files"]


def test_stop_while_a_call_waits_for_the_user(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    llm.reply(*call_chunks(("c1", "write_file", {"path": "a.txt", "content": "a2\n"})))
    t, _ = send_in_background(app, cid, "write")
    until(lambda: waiting(app, cid))
    r = app.post(f"/api/chats/{cid}/stop").json()
    assert r == {"stopped": True, "stopping": False}
    t.join(5)
    assert calls_of(app, cid)["c1"]["status"] == "cancelled"
    assert (work / "a.txt").read_text() == "a1\nsecond\n"
    llm.say("ok")
    send(app, cid, "go on")
    assert tool_texts(llm.requests[-1]) == [NEVER_RAN_RESULT]


def test_stop_while_preparing(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, go_on = threading.Event(), threading.Event()
    real = gm.prepare

    def slow(*a: Any, **k: Any) -> Any:
        entered.set()
        go_on.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(gm, "prepare", slow)
    t, box = send_in_background(app, cid, "hi")
    assert entered.wait(5)
    # Deleting the chat has to wait for the thread, or it would make the chat's folder again.
    with ThreadPoolExecutor(1) as pool:
        deleted = pool.submit(app.delete, f"/api/chats/{cid}")
        time.sleep(0.3)
        assert not deleted.done()
        go_on.set()
        assert deleted.result(10).status_code in (200, 204)
    t.join(5)
    assert box["events"][-1][1]["finish_reason"] == "cancelled"
    assert llm.requests == []
    folder = app.app.state.chats.files.folder(cid)  # type: ignore[attr-defined]
    time.sleep(0.2)
    assert not folder.exists()


def test_stop_before_the_reply_began(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Generations.start
    stops: list[Any] = []

    def start(self: Generations, gen: Generation, run: Any) -> Generation:
        real(self, gen, run)
        # Runs up to its first wait right now, before the reply's own task has had a turn.
        loop = asyncio.get_running_loop()
        stops.append(asyncio.Task(self.stop(gen.chat_id), loop=loop, eager_start=True))
        assert not gen.begun and gen.run.stopping
        return gen

    with monkeypatch.context() as m:
        m.setattr(Generations, "start", start)
        events = send(app, cid, "hi")
    assert events[-1][1]["finish_reason"] == "cancelled"
    until(stops[0].done)
    assert stops[0].result() is True
    assert app.app.state.generations.get(cid) is None  # type: ignore[attr-defined]
    last = app.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert last["role"] == "assistant" and last["stats"]["finish_reason"] == "cancelled"
    assert llm.requests == []
    llm.say("Hello.")
    assert ("content_delta", {"text": "Hello."}) in send(app, cid, "again")


def test_stop_during_the_final_save(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    real = SqliteChats.save_message

    async def slow(self: SqliteChats, m: Any) -> None:
        entered.set()
        await asyncio.sleep(0.4)
        await real(self, m)

    monkeypatch.setattr(SqliteChats, "save_message", slow)
    llm.say("the whole answer")
    t, _ = send_in_background(app, cid, "hi")
    assert entered.wait(5)
    assert app.post(f"/api/chats/{cid}/stop").json()["stopped"]
    t.join(5)
    # It was written in full, so it is not a stopped reply.
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert (reply["content"], reply["stats"]["status"]) == ("the whole answer", "done")


async def test_a_thread_is_never_left_behind() -> None:
    ended = threading.Event()

    def work(halt: Halt) -> str:
        time.sleep(0.2)
        ended.set()
        return "did it"

    task = asyncio.create_task(settled(work))
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()  # a second Stop changes nothing
    assert await task == "did it" and ended.is_set()

    def early(halt: Halt) -> str:
        while True:
            halt.check()
            time.sleep(0.01)

    task = asyncio.create_task(settled(early))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- what is on record -----------------------------------------------------------------


def test_a_finished_change_is_saved_while_another_call_waits(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    async def ask_me(args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult("ok")

    add_tool(app, "risky", ask_me, needs_approval=True)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    write = {"path": "n.txt", "content": "x\n"}
    llm.reply(*call_chunks(("c1", "write_file", write), ("c2", "risky", {})))
    t, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid) and (work / "n.txt").exists())

    def saved() -> list[str]:
        [[raw]] = sql(app, "SELECT tool_calls_json FROM messages WHERE role = 'assistant'")
        return [c["status"] for r in json.loads(raw or "[]") for c in r["calls"]]

    # In the database itself, which is all that is left if the app is killed now.
    until(lambda: saved()[:1] == ["done"])
    app.post(f"/api/chats/{cid}/stop")
    t.join(5)
    assert saved() == ["done", "cancelled"]


def crash(app: TestClient, cid: str, calls: list[dict]) -> None:
    """Leave the last reply as it is when the app is killed in the middle of `calls`."""
    rounds = json.dumps([{"content": "", "reasoning": None, "think_ms": None, "calls": calls}])

    async def run() -> None:
        db = app.app.state.db  # type: ignore[attr-defined]
        await db.execute(
            "UPDATE messages SET tool_calls_json = ?, stats_json = ? WHERE id = "
            "(SELECT active_leaf_id FROM chats WHERE id = ?)",
            (rounds, json.dumps({"status": "streaming"}), cid),
        )
        await db.commit()

    app.portal.call(run)  # type: ignore[union-attr]


def test_a_call_cut_off_by_a_crash_is_uncertain_and_asks_again(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    ran = []

    async def risky(args: dict, ctx: ToolContext) -> ToolResult:
        ran.append(args)
        return ToolResult("ok")

    add_tool(app, "risky", risky, needs_approval=True, changes=True)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["risky"]})
    send(app, cid, "hi")
    base = {"name": "risky", "changes": True}
    crash(
        app,
        cid,
        [
            {
                "id": "a",
                "arguments": {"x": "1"},
                "status": "done",
                "ok": True,
                "result": "R",
                **base,
            },
            {"id": "b", "arguments": {"x": "2"}, "status": "running", **base},
            {"id": "c", "arguments": {"x": "3"}, "status": "queued", **base},
        ],
    )
    assert [c["status"] for c in calls_of(app, cid).values()] == ["done", "unknown", "cancelled"]
    # The model makes the same call again: the chat allows the tool, yet this one asks.
    llm.reply(*call_chunks(("n1", "risky", {"x": "2"}), ("n2", "risky", {"x": "9"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "go on")
    until(lambda: waiting(app, cid) == ["n1"])
    answer(app, cid, "n1")
    t.join(5)
    assert tool_texts(llm.requests[1]) == ["R", UNCERTAIN_RESULT, NEVER_RAN_RESULT]
    [asked] = previews(box["events"])
    assert asked["uncertain"] and asked["always_asks"]
    assert sorted(a["x"] for a in ran) == ["2", "9"]


def risky_tool(app: TestClient, cid: str, fail: Any, **kw: Any) -> list[str]:
    """A tool the chat runs without asking; `fail` runs after its work is done."""
    ran: list[str] = []

    async def risky(args: dict, ctx: ToolContext) -> ToolResult:
        ran.append(args["x"])
        if len(ran) == 1:
            return await fail()
        return ToolResult("ok")

    add_tool(app, "risky", risky, needs_approval=True, changes=True, cache=False, **kw)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["risky"]})
    return ran


async def hangs() -> ToolResult:
    await asyncio.sleep(30)
    raise AssertionError


async def breaks() -> ToolResult:
    raise ConnectionError("The connection was lost")


async def says_so() -> ToolResult:
    return ToolResult("Error: lost", ok=False, uncertain=True)


@pytest.mark.parametrize("fail", [hangs, breaks, says_so])
def test_a_change_that_failed_half_way_is_not_made_again_unasked(
    app: TestClient, llm: FakeLLM, cid: str, fail: Any
) -> None:
    ran = risky_tool(app, cid, fail, timeout=0.2)
    llm.reply(*call_chunks(("c1", "risky", {"x": "1"})))
    llm.reply(*call_chunks(("c2", "risky", {"x": "1"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid) == ["c2"])
    assert ran == ["1"]
    assert calls_of(app, cid)["c1"]["status"] == "unknown"
    assert "Check what is there now" in tool_texts(llm.requests[1])[0]
    answer(app, cid, "c2")
    t.join(5)
    assert ran == ["1", "1"]
    assert previews(box["events"])[0]["uncertain"]
    # The user agreed and it worked: nothing is uncertain any more.
    llm.reply(*call_chunks(("c3", "risky", {"x": "1"})))
    llm.say("Done.")
    send(app, cid, "once more")
    assert ran == ["1", "1", "1"]


@pytest.mark.parametrize("checked", [False, True])
def test_the_user_can_say_that_uncertain_steps_are_settled(
    app: TestClient, llm: FakeLLM, cid: str, checked: bool
) -> None:
    async def act(args: dict, ctx: ToolContext) -> ToolResult:
        if args["x"] == "add":
            meta = {"unsure": ["Click Add", "http://a", ""]}
            return ToolResult("Error: lost", ok=False, uncertain=True, meta=meta)
        return ToolResult("ok", meta={"deeds": [["Click Show", "http://a", ""]]})

    add_tool(app, "browser_act", act, needs_approval=True, changes=True, cache=False)
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["browser_act"]})
    llm.reply(*call_chunks(("c1", "browser_act", {"x": "add"})))
    llm.say("Done.")
    send(app, cid, "go")
    asks = []
    for n in ("c2", "c3"):  # each in a reply of its own, which knows the first from the chat
        llm.reply(*call_chunks((n, "browser_act", {"x": "show"})))
        llm.say("Done.")
        t, box = send_in_background(app, cid, "go on")
        if n == "c2" or not checked:
            until(lambda n=n: waiting(app, cid) == [n])
            body = {**asked(app, cid, n), "approve": True, "settled": checked}
            assert app.post(f"/api/chats/{cid}/tool-approval", json=body).status_code == 200
        t.join(5)
        asks.append([p["unsettled"] for p in previews(box["events"])])
    assert asks == [[["Click Add"]], [] if checked else [["Click Add"]]]


@pytest.mark.parametrize("slots", [1, 4])
def test_identical_changes_wait_for_each_other(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch, slots: int
) -> None:
    from yudus_chat.tools import registry

    monkeypatch.setattr(registry, "AT_ONCE", slots)

    async def slowly() -> ToolResult:
        await asyncio.sleep(0.3)  # the second would be done long before
        raise ConnectionError("The connection was lost")

    ran = risky_tool(app, cid, slowly)
    llm.reply(*call_chunks(("c1", "risky", {"x": "1"}), ("c2", "risky", {"x": "1"})))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid) == ["c2"])
    assert ran == ["1"]
    answer(app, cid, "c2", approve=False)
    t.join(5)
    assert [c["status"] for c in calls_of(app, cid).values()] == ["unknown", "skipped"]
    # Still not known in the next reply. Once it is allowed and works, it is settled.
    for n, asks in (("c3", True), ("c4", False)):
        llm.reply(*call_chunks((n, "risky", {"x": "1"})))
        llm.say("Done.")
        t, box = send_in_background(app, cid, "go on")
        if asks:
            answer(app, cid, n)
        t.join(5)
        assert len(previews(box["events"])) == asks
    assert ran == ["1", "1", "1"]


def test_only_a_confirmed_call_settles_an_unknown_one() -> None:
    from yudus_chat.chat_store import Message

    def reply(*calls: dict) -> Message:
        base = {"name": "risky", "arguments": {"x": "1"}, "changes": True}
        rounds = [{"calls": [{**base, **c} for c in calls]}]
        return Message("m", "c", None, "assistant", "", "2026-12-23", tool_calls=rounds)

    unknown, done = {"id": "a", "status": "unknown"}, {"id": "b", "status": "done", "ok": True}
    # They ran at the same time, as an earlier version let them: which of them did what?
    assert [c["id"] for c in gm.uncertain_calls([reply(unknown, done)])] == ["a"]
    assert gm.uncertain_calls([reply(unknown, {**done, "confirmed": True})]) == []


async def test_changes_and_what_mcp_servers_say_are_never_reused() -> None:
    from types import SimpleNamespace

    from yudus_chat.mcp_store import McpServer
    from yudus_chat.tools.mcp_tools import Conn, McpManager
    from yudus_chat.tools.registry import CallRunner, Registry

    count = 0

    class Client:
        async def call_tool(self, name: str, args: dict, **_: Any) -> Any:
            nonlocal count
            count += name == "add"
            text = SimpleNamespace(type="text", text=str(count))
            return SimpleNamespace(content=[text], is_error=False, structured_content=None)

    server = McpServer("s", "counter", "http", "", tool_policy={"get": "auto", "add": "auto"})
    conn = Conn(server, "connected", client=Client(), tools=[{"name": "get"}, {"name": "add"}])
    registry = Registry()
    McpManager(registry)._register(conn)
    get, add = (t.name for t in registry._tools.values())
    async with httpx.AsyncClient() as http:
        runner = CallRunner(list(registry._tools.values()), ToolContext(http=http, settings={}))
        said = [(await runner.run(str(n), t, {})).result.text for n, t in enumerate([get, add] * 2)]
    assert said == ["0", "1", "1", "2"]


async def test_failures_that_changed_nothing_are_plain_errors() -> None:
    from yudus_chat.browser.session import BrowserError
    from yudus_chat.tools.registry import CallRunner

    async def refuses(args: dict, ctx: ToolContext) -> ToolResult:
        raise BrowserError("No page is open.")

    async def lost(args: dict, ctx: ToolContext) -> ToolResult:
        raise ConnectionError("lost")

    async with httpx.AsyncClient() as http:
        for run, changes, want in (
            (refuses, True, "error"),
            (lost, False, "error"),
            (lost, True, "unknown"),
        ):
            tool = Tool("t", "t", "t", NO_ARGS, run, changes=changes)
            out = await CallRunner([tool], ToolContext(http=http, settings={})).run("c", "t", {})
            assert out.status == want


def test_what_a_failed_mcp_call_may_have_done() -> None:
    from mcp.shared.exceptions import MCPError

    from yudus_chat.tools.mcp_tools import _maybe_done

    assert _maybe_done(httpx.ReadError("gone"))
    assert _maybe_done(MCPError(code=-32001, message="timed out"))
    assert _maybe_done(MCPError(code=-32000, message="Connection closed"))
    assert not _maybe_done(MCPError(code=-32602, message="Invalid params"))
    assert not _maybe_done(MCPError(code=-32601, message="No such tool"))


@pytest.mark.parametrize("how", ["continue", "regenerate", "edit"])
def test_an_unknown_call_asks_on_every_branch(
    app: TestClient, llm: FakeLLM, cid: str, how: str
) -> None:
    ran = risky_tool(app, cid, breaks)
    llm.reply(*call_chunks(("c1", "risky", {"x": "1"})))
    llm.say("It broke.")
    send(app, cid, "go")
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    llm.reply(*call_chunks(("c2", "risky", {"x": "1"})))
    llm.say("Done.")
    path, body = {
        "continue": ("messages", {"content": "go on"}),
        "regenerate": ("regenerate", {"message_id": reply}),
        "edit": ("messages", {"content": "go!", "parent_id": None}),
    }[how]
    t = threading.Thread(target=lambda: app.post(f"/api/chats/{cid}/{path}", json=body))
    t.start()
    until(lambda: waiting(app, cid) == ["c2"])
    assert ran == ["1"]
    answer(app, cid, "c2")
    t.join(5)
    assert ran == ["1", "1"]


def test_a_reply_can_not_make_more_calls_than_its_limit(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yudus_chat import agent_loop

    monkeypatch.setattr(agent_loop, "MAX_CALLS", 3)
    ran = []

    async def count(args: dict, ctx: ToolContext) -> ToolResult:
        ran.append(args["x"])
        return ToolResult("ok")

    add_tool(app, "count", count, cache=False)
    llm.reply(*call_chunks(("a", "count", {"x": "1"}), ("b", "count", {"x": "2"})))
    llm.reply(*call_chunks(("c", "count", {"x": "3"}), ("d", "count", {"x": "4"})))
    llm.say("Done.")
    send(app, cid, "count")
    assert sorted(ran) == ["1", "2", "3"]
    assert "limit of 3 tool calls" in calls_of(app, cid)["d"]["result"]
    assert "tried 3 tool calls, which is the limit" in str(llm.requests[2]["messages"][-1])


def test_the_limit_counts_every_call_that_was_let_through(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yudus_chat import agent_loop

    monkeypatch.setattr(agent_loop, "MAX_CALLS", 4)

    async def fine(args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult("ok")

    add_tool(app, "look", fine)
    add_tool(app, "risky", fine, needs_approval=True, changes=True)
    llm.reply(*call_chunks(("run", "look", {}), ("skipped", "risky", {"x": "1"})))
    llm.reply(*call_chunks(("invalid", "nothing", {}), ("cached", "look", {})))
    llm.say("Done.")
    t, _ = send_in_background(app, cid, "go")
    answer(app, cid, "skipped", approve=False)
    t.join(5)
    said = str(llm.requests[2]["messages"][-1])
    assert "tried 4 tool calls, which is the limit" in said


def test_a_reply_that_can_not_be_saved_says_so(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as m:

        async def full(self: SqliteChats, msg: Any) -> None:
            raise OSError(28, "No space left on device")

        m.setattr(SqliteChats, "save_message", full)
        events = send(app, cid, "hi")
    assert events[-1][0] == "error" and "couldn't be saved" in events[-1][1]["message"]
    # The chat isn't stuck.
    assert ("content_delta", {"text": "ok"}) in send(app, cid, "again")


def test_the_log_of_a_reply(app: TestClient, llm: FakeLLM, cid: str, work: Path) -> None:
    llm.reply(*call_chunks(("c1", "read_file", {"path": "a.txt"})))
    llm.say("The secret answer")
    send(app, cid, "a secret question")
    reply = app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"]
    log = app.get(f"/api/chats/{cid}/messages/{reply}/run").json()
    phases = [e["phase"] for e in log["events"] if e["event"] == "phase"]
    assert phases == ["generating", "executing", "generating", "finalizing", "completed"]
    [tool] = [e for e in log["events"] if e["event"] == "tool"]
    assert (tool["tool"], tool["status"]) == ("read_file", "done")
    assert "secret" not in json.dumps(log)
    assert app.delete(f"/api/chats/{cid}").status_code == 204
    assert sql(app, "SELECT count(*) FROM run_events") == [(0,)]


def test_a_reply_moves_only_where_it_can() -> None:
    run = Run()
    run.move(Phase.GENERATING)
    run.move(Phase.COMPLETED)  # not saved yet
    assert run.phase is Phase.GENERATING
    run.move(Phase.STOPPING)
    run.move(Phase.EXECUTING)  # a late tool doesn't bring it back
    assert run.phase is Phase.STOPPING and not run.ended
    run.move(Phase.STOPPED)
    assert run.ended


# --- broken streams and calls ----------------------------------------------------------


async def streamed(body: bytes) -> tuple[list[tuple[str, dict]], str]:
    from yudus_chat.endpoint_store import Endpoint

    ep = Endpoint("e", "L", LLM, None, True, "openai", 0, "")
    events: list[tuple[str, dict]] = []
    with respx.mock:
        respx.post(COMPLETIONS).respond(headers={"content-type": "text/event-stream"}, content=body)
        async with httpx.AsyncClient() as http:
            try:
                async for e in stream_chat(http, ep, {"model": "m", "messages": []}):
                    events.append(e)
            except UpstreamError as exc:
                return events, str(exc)
    return events, ""


CALL = {
    "index": 0,
    "id": "c1",
    "type": "function",
    "function": {"name": "write_file", "arguments": '{"path": "a.txt", "content": "half'},
}


async def test_a_stream_that_breaks_off_runs_no_calls() -> None:
    cut = sse_body(delta(content="Hello"), delta(tool_calls=[CALL])).replace(b"data: [DONE]", b"")
    events, error = await streamed(cut)
    assert ("content_delta", {"text": "Hello"}) in events
    assert error and "tool_calls" not in [e for e, _ in events]


async def test_a_damaged_chunk_runs_no_calls() -> None:
    body = sse_body(delta(tool_calls=[CALL]), delta(content="x"))
    events, error = await streamed(body.replace(b'"content": "x"', b'"content": "x'))
    assert error and "tool_calls" not in [e for e, _ in events]


async def test_a_finish_reason_ends_a_stream_too() -> None:
    end = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    body = sse_body(delta(content="Hi"), end).replace(b"data: [DONE]\n\n", b"")
    events, error = await streamed(body)
    assert not error and events[-1][0] == "done"


def test_a_call_cut_off_by_the_token_limit_is_not_run(
    app: TestClient, llm: FakeLLM, cid: str, work: Path
) -> None:
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    llm.reply(
        delta(tool_calls=[CALL]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
    )
    llm.say("Sorry.")
    send(app, cid, "write")
    assert (work / "a.txt").read_text() == "a1\nsecond\n"
    assert "token limit" in tool_texts(llm.requests[1])[0]


def test_ids_used_twice_and_missing(app: TestClient, llm: FakeLLM, cid: str) -> None:
    async def echo(args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(f"got {args.get('x')}")

    add_tool(app, "echo", echo)

    def call(i: int, call_id: str | None, x: str) -> dict:
        fn = {"name": "echo", "arguments": json.dumps({"x": x})}
        return {
            "index": i,
            "type": "function",
            "function": fn,
            **({"id": call_id} if call_id else {}),
        }

    llm.reply(delta(tool_calls=[call(0, "same", "1"), call(1, "same", "2"), call(2, None, "3")]))
    llm.reply(delta(tool_calls=[call(0, "same", "4")]))  # used in the round before
    llm.say("Done.")
    events = send(app, cid, "go")
    results = [d for e, d in events if e == "tool_result"]
    assert len({d["call_id"] for d in results}) == 4
    for request, want in ((llm.requests[1], ["1", "2", "3"]), (llm.requests[2], list("1234"))):
        assert tool_texts(request) == [f"got {x}" for x in want]
        first = next(m for m in request["messages"] if m.get("tool_calls"))
        ids = [c["id"] for c in first["tool_calls"]]
        assert len(set(ids)) == 3
        assert [m["tool_call_id"] for m in request["messages"] if m["role"] == "tool"][:3] == ids


def test_hundreds_of_calls_at_once(app: TestClient, llm: FakeLLM, cid: str) -> None:
    now = most = runs = 0

    async def busy(args: dict, ctx: ToolContext) -> ToolResult:
        nonlocal now, most, runs
        now, runs = now + 1, runs + 1
        most = max(most, now)
        await asyncio.sleep(0.005)
        now -= 1
        return ToolResult("ok")

    add_tool(app, "busy", busy)
    llm.reply(*call_chunks(*((f"c{i}", "busy", {"x": str(i)}) for i in range(300))))
    llm.say("Done.")
    send(app, cid, "go")
    assert runs == 50 and 1 < most <= 8
    texts = tool_texts(llm.requests[1])
    assert len(texts) == 300 and "too many calls" in texts[-1]


def test_the_same_failure_over_and_over_ends(app: TestClient, llm: FakeLLM, cid: str) -> None:
    async def broken(args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult("Error: no such thing", ok=False)

    add_tool(app, "broken", broken)
    app.patch("/api/settings", json={"max_folder_rounds": 40})
    for i in range(12):
        llm.reply(*call_chunks((f"c{i}", "broken", {"x": "1"})))
    send(app, cid, "go")
    assert len(llm.requests) < 9  # not all twelve
    assert "failed 3 times in the same way" in str(llm.requests[-1]["messages"])
    assert llm.requests[-1]["tool_choice"] == "none"


# --- titles, followers -----------------------------------------------------------------


def test_a_follow_up_while_the_title_is_written(app: TestClient, llm: FakeLLM, cid: str) -> None:
    hang, asked = threading.Event(), threading.Event()
    title = llm.title

    async def answer_slowly(request: httpx.Request) -> httpx.Response:
        if not json.loads(request.content).get("stream") and not hang.is_set():
            asked.set()
            await asyncio.to_thread(hang.wait, 5)
        return llm(request)

    respx.post(COMPLETIONS).mock(side_effect=answer_slowly)
    t, _ = send_in_background(app, cid, "first")
    assert asked.wait(5)
    # The reply is over although its title isn't there: the next one starts at once.
    box: dict = {}
    t2 = threading.Thread(target=lambda: box.update(events=send(app, cid, "second")))
    t2.start()
    until(lambda: len(llm.requests) == 2)
    hang.set()
    t.join(5)
    t2.join(5)
    assert box["events"][-1][0] == "title"
    assert app.get(f"/api/chats/{cid}").json()["title"] == title


async def test_a_slow_follower_gets_the_whole_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gm, "RECENT_EVENTS", 10)
    gen = Generation("c", "m")
    await gen.emit("message_start", {"message_id": "m"})
    follower = gen.subscribe()
    assert "message_start" in await anext(follower)
    for i in range(5000):
        await gen.emit("content_delta", {"text": f"{i} "})
        await gen.emit("prompt_progress", {"processed": i, "total": 5000})
    await gen.close()
    events = parse_sse("".join([e async for e in follower]))
    assert events[0][0] == "message_start"  # it starts over, in a few events
    text = "".join(d["text"] for e, d in events if e == "content_delta")
    assert text == "".join(f"{i} " for i in range(5000))
    assert len(gen._recent) == 10
    late = parse_sse("".join([e async for e in gen.subscribe()]))
    assert "".join(d["text"] for e, d in late if e == "content_delta") == text


# --- folders shared by chats -----------------------------------------------------------


async def test_a_command_has_its_folder_to_itself(tmp_path: Path) -> None:
    (tmp_path / "in" / "deep").mkdir(parents=True)
    log: list[str] = []

    async def hold(name: str, root: Path, alone: bool, gate: asyncio.Event) -> None:
        async with workspace.claim(root, alone=alone):
            log.append(name)
            await gate.wait()

    a, b = asyncio.Event(), asyncio.Event()
    tasks = [
        asyncio.create_task(hold("command", tmp_path / "in", True, a)),
        asyncio.create_task(hold("write, deeper", tmp_path / "in" / "deep", False, b)),
        asyncio.create_task(hold("write, above", tmp_path, False, b)),
    ]
    await asyncio.sleep(0.01)
    assert log == ["command"]
    assert workspace.busy(tmp_path) and not workspace.busy(tmp_path.parent / "elsewhere")
    a.set()
    await asyncio.sleep(0.01)
    assert log[1:] == ["write, deeper", "write, above"]  # these share it
    waiter = asyncio.create_task(hold("next command", tmp_path, True, b))
    await asyncio.sleep(0.01)
    waiter.cancel()  # stopped while waiting: it isn't in the way of others
    await asyncio.gather(waiter, return_exceptions=True)
    assert len(log) == 3 and not workspace.busy(tmp_path)
    b.set()
    await asyncio.gather(*tasks)


# --- summing up a conversation that is too long ----------------------------------------


@pytest.fixture
def full(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Say when the context is full, whatever its size."""
    state = {"full": False}

    def is_full(self: ContextFit, messages: list, extra: int = 0) -> bool:
        now, state["full"] = state["full"], False
        return now

    monkeypatch.setattr(ContextFit, "is_full", is_full)
    return state


def test_a_summary_takes_the_place_of_older_messages(
    app: TestClient, llm: FakeLLM, cid: str, full: dict[str, bool]
) -> None:
    llm.say("Green tea, called heliotrope. " + "It is fine. " * 500)
    send(app, cid, "Which tea?")
    llm.say("Water at 80 degrees, two minutes.")
    send(app, cid, "How?")
    llm.title = "The user picked green tea."  # the answer to any request that isn't streamed
    llm.title_requests.clear()
    full["full"] = True
    llm.say("Brewed.")
    events = send(app, cid, "Brew it")
    assert [e for e, _ in events if e.startswith("compact")] == ["compacting", "compacted"]
    asked = str(llm.title_requests[0]["messages"])
    assert "heliotrope" in asked and "Brew it" not in asked  # that one stays as it is
    sent = str(llm.requests[-1]["messages"])
    assert "picked green tea" in sent and "Brew it" in sent and "heliotrope" not in sent
    assert "Water at 80 degrees, two minutes." in sent  # the last reply, word for word

    # The next reply goes on from the summary; the chat still has every message.
    llm.say("Enjoy.")
    send(app, cid, "Thanks")
    sent = str(llm.requests[-1]["messages"])
    assert "picked green tea" in sent and "Brewed." in sent and "heliotrope" not in sent
    messages = app.get(f"/api/chats/{cid}").json()["messages"]
    assert "heliotrope" in messages[1]["content"]
    made = messages[5]["stats"]["compaction"]
    assert "green tea" in made["summary"] and 0 < made["after"] < made["before"]
    [(_, told)] = [e for e in events if e[0] == "compacted"]
    assert told == {k: made[k] for k in ("summary", "before", "after")}

    # A branch from before it has nothing to do with it.
    llm.say("Black tea.")
    send(app, cid, "And black tea?", parent_id=messages[1]["id"])
    sent = str(llm.requests[-1]["messages"])
    assert "heliotrope" in sent and "picked green tea" not in sent


def test_undo_of_what_a_summary_covers(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, full: dict[str, bool]
) -> None:
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["write_file"]})
    ids = []
    for name in ("first.txt", "second.txt"):
        llm.reply(*call_chunks((name, "write_file", {"path": name, "content": "x\n"})))
        llm.say("Made it.")
        send(app, cid, f"make {name} " + "please " * 1_000)
        ids.append(app.get(f"/api/chats/{cid}").json()["messages"][-1]["id"])
    llm.title = "first.txt and second.txt were made."
    full["full"] = True
    llm.say("Fine.")
    send(app, cid, "Go on")
    assert "the user undid" not in str(llm.requests[-1]["messages"])

    def undo(reply: str) -> None:
        url = f"/api/chats/{cid}/messages/{reply}/undo"
        r = app.post(url, json={"token": app.get(url).json()["token"]})
        assert r.status_code == 200, r.text

    for reply, gone in ((ids[1], ["second.txt"]), (ids[0], ["first.txt", "second.txt"])):
        undo(reply)
        llm.say("Fine.")
        send(app, cid, "What is there?")
        sent = str(llm.requests[-1]["messages"])
        assert "were made" in sent  # the notes are still used
        assert f"the user undid the changes to files described there ({', '.join(gone)})" in sent
        assert not (work / gone[0]).exists()


def test_a_summary_that_fails_changes_nothing(
    app: TestClient, llm: FakeLLM, cid: str, full: dict[str, bool]
) -> None:
    send(app, cid, "Remember heliotrope.")
    llm.title = ""
    full["full"] = True
    llm.say("Fine.")
    events = send(app, cid, "Go on")
    assert ("compacted", {"summary": None}) in events and events[-1][0] == "done"
    assert "heliotrope" in str(llm.requests[-1]["messages"])


def test_a_long_conversation_is_summed_up_in_parts() -> None:
    long = " ".join(f"w{i}" for i in range(20_000))
    said = [{"role": "user", "content": f"{n} {long} end{n}"} for n in range(3)]
    pieces = compact.parts(said, 60_000)
    assert 5 < len(pieces) <= compact.MAX_PARTS and all(len(p) <= 60_000 for p in pieces)
    # Nothing is left out.
    assert " ".join(" ".join(pieces).split()) == " ".join(
        " ".join(f"User: {m['content']}" for m in said).split()
    )
    # Nor of one very long message, if there is room for it.
    one = [{"role": "user", "content": f"{long} heliotrope {long}"}]
    assert "heliotrope" in "".join(compact.parts(one, 60_000))
    assert len(one[0]["content"]) > 200_000
    # Far too long: the middle of long messages goes, but every message is there.
    pieces = compact.parts(said, 5_000)
    assert len(pieces) <= compact.MAX_PARTS
    assert all(f"end{n}" in "".join(pieces) for n in range(3))


async def test_parts_are_smaller_where_a_token_has_fewer_characters(llm: FakeLLM) -> None:
    endpoint = Endpoint("e", "e", LLM, None, True, "auto", 0, now())
    said = [{"role": "user", "content": "word " * 6_000}]

    async def sizes(chars_per_token: float) -> list[int]:
        llm.title_requests.clear()
        async with httpx.AsyncClient() as http:
            assert await compact.write(
                http,
                endpoint,
                "m",
                said,
                "",
                context_len=8_000,
                seconds=5,
                chars_per_token=chars_per_token,
            )
        return [len(r["messages"][1]["content"]) for r in llm.title_requests]

    usual, dense = await sizes(4.0), await sizes(1.5)
    assert len(dense) > len(usual) and max(dense) < max(usual)


def test_a_summary_that_makes_it_longer_is_not_used(
    app: TestClient, llm: FakeLLM, cid: str, full: dict[str, bool]
) -> None:
    llm.say("Heliotrope.")
    send(app, cid, "Which word?")
    llm.title = "Notes longer than what they are on. " * 50
    full["full"] = True
    events = send(app, cid, "Go on")
    assert ("compacted", {"summary": None}) in events and events[-1][0] == "done"
    sent = str(llm.requests[-1]["messages"])
    assert "Which word?" in sent and "Notes longer" not in sent
    last = app.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert "compaction" not in last["stats"]


def test_no_summary_when_the_new_message_is_what_fills_the_context(
    app: TestClient, llm: FakeLLM, cid: str, full: dict[str, bool]
) -> None:
    ep = app.get("/api/endpoints").json()[0]["id"]
    app.put(f"/api/models/{ep}/m", json={"context_len": 8_000})
    send(app, cid, "Hello")
    llm.title_requests.clear()
    full["full"] = True
    events = send(app, cid, "x " * 12_000)
    assert not [e for e, _ in events if e.startswith("compact")]
    assert not [r for r in llm.title_requests if "handover notes" in str(r)]


def test_the_last_reply_is_the_one_the_model_sees() -> None:
    def msg(role: str, content: str, status: str = "done", **kw: Any) -> Message:
        stats = {"status": status, **kw.pop("stats", {})}
        return Message("x", "c", None, role, content, created_at="", stats=stats, **kw)

    def last(*more: Message) -> str:
        history = [msg("user", "a"), msg("assistant", "First."), msg("user", "b"), *more]
        return compact._last_reply(history, 1_000)

    calls = [{"calls": [{"name": "t"}]}]
    assert last(msg("assistant", "Second.")).endswith("word for word\n\nSecond.")
    # A failed reply isn't sent to the model, unless its tools did something.
    assert last(msg("assistant", "Sec", "error")).endswith("First.")
    assert last(msg("assistant", "", "stopped")).endswith("First.")
    assert "cut short)\n\nSec" in last(msg("assistant", "Sec", "error", tool_calls=calls))
    # Stopped among its calls: the one before is not the last.
    assert last(msg("assistant", "", "stopped", tool_calls=calls)) == ""
    undone = msg("assistant", "Made it.", stats={"undone": {"files": ["a"]}})
    assert "undone changes to files" in last(undone)


def test_each_part_gets_the_notes_so_far(
    app: TestClient, llm: FakeLLM, cid: str, full: dict[str, bool]
) -> None:
    ep = app.get("/api/endpoints").json()[0]["id"]
    app.put(f"/api/models/{ep}/m", json={"context_len": 8_000})
    send(app, cid, "x " * 9_000 + "The word is heliotrope. " + "y " * 9_000)
    llm.title_requests.clear()
    llm.titles = ["first notes", "second notes", "third notes", "fourth notes", "fifth notes"]
    full["full"] = True
    events = send(app, cid, "Go on")
    [made] = [d["summary"] for e, d in events if e == "compacted"]
    asked = [str(r["messages"]) for r in llm.title_requests if "handover notes" in str(r)]
    assert len(asked) > 1 and sum("heliotrope" in a for a in asked) == 1
    assert "first notes" not in asked[0] and "first notes" in asked[1]
    last = ["first", "second", "third", "fourth", "fifth"][len(asked) - 1]
    assert made.startswith(f"{last} notes")


class Ended(BaseException):
    """The app ended here."""


@pytest.mark.parametrize("at", ["journal", "first copy", "all copies"])
@pytest.mark.parametrize("same", [False, True])
def test_an_undo_that_ended_early_keeps_what_the_user_wrote(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    at: str,
    same: bool,
) -> None:
    (work / "b.txt").write_text("b1")
    first = rewrites(
        app, llm, cid, {"path": "a.txt", "content": "A"}, {"path": "b.txt", "content": "B"}
    )
    mine = ["mine a", "mine b"]
    (work / "a.txt").write_text(mine[0])
    (work / "b.txt").write_text(mine[1])
    rewrites(app, llm, cid, {"path": "a.txt", "content": "A2"}, {"path": "b.txt", "content": "B2"})
    if same:  # nothing would have to be changed: that doesn't make it done
        (work / "a.txt").write_bytes(b"a1\nsecond\n")
        (work / "b.txt").write_bytes(b"b1")
    url = f"/api/chats/{cid}/messages/{first}/undo"
    folder = app.app.state.chats.files.folder(cid)  # type: ignore[attr-defined]
    plan = cp.plan_undo(folder, first)
    assert plan
    aside, write, copies = cp.keep_aside, cp._write_json, []

    def keep_aside(*a: Any) -> Any:
        if at == "journal":
            raise Ended
        out = aside(*a)
        copies.append(out)
        if at == "first copy":
            raise Ended
        return out

    def write_json(path: Path, data: dict[str, Any]) -> None:
        if data.get("begun"):
            raise Ended
        write(path, data)

    with monkeypatch.context() as m:
        m.setattr(cp, "keep_aside", keep_aside)
        m.setattr(cp, "_write_json", write_json)
        with pytest.raises(Ended):
            cp.undo(plan, True, "2026-12-23")
    assert (work / "a.txt").read_text() == ("a1\nsecond\n" if same else "A2")

    stats = app.get(f"/api/chats/{cid}").json()["messages"]
    assert not any("undone" in (m["stats"] or {}) for m in stats)
    assert not (folder / "checkpoints" / cp.JOURNAL).exists()
    res = app.post(url, json={"token": app.get(url).json()["token"], "keep": True})
    assert res.status_code == 200, res.text
    assert (work / "a.txt").read_text() == "a1\nsecond\n"
    assert (work / "b.txt").read_text() == "b1"
    kept = [p.read_text() for p in work.glob("*before undo*")]
    assert all(kept.count(text) == 1 for text in mine), kept


def test_an_undo_that_cannot_note_its_start_changes_nothing(
    app: TestClient, llm: FakeLLM, cid: str, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _ = undoable(app, llm, cid, "1.txt")
    write = cp._write_json

    def write_json(path: Path, data: dict[str, Any]) -> None:
        if data.get("begun") and data.get("outcome") is None:
            raise OSError(28, "No space left on device")
        write(path, data)

    with monkeypatch.context() as m:
        m.setattr(cp, "_write_json", write_json)
        res = app.post(url, json={"token": app.get(url).json()["token"]})
        assert res.status_code == 500 and "No file was changed" in res.text, res.text
    assert (work / "1.txt").exists()
    assert app.post(url, json={"token": app.get(url).json()["token"]}).status_code == 200
    assert not (work / "1.txt").exists()


@pytest.mark.parametrize("locked", [cp.MANIFEST, cp.KEPT])
def test_an_undone_reply_stays_undone_if_its_record_cannot_be_deleted(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    locked: str,
) -> None:
    x = rewrites(app, llm, cid, {"path": "x.txt", "content": "X"})
    a = rewrites(app, llm, cid, {"path": "a.txt", "content": "A"})
    b = rewrites(
        app, llm, cid, {"path": "a.txt", "content": "B"}, {"path": "b.txt", "content": "B"}
    )
    url = f"/api/chats/{cid}/messages/{{}}/undo"
    folder = app.app.state.chats.files.folder(cid) / "checkpoints"  # type: ignore[attr-defined]
    unlink, rmtree = Path.unlink, cp.shutil.rmtree

    def held(path: Path) -> bool:
        return b in str(path) and path.name.endswith(locked)

    def fake_unlink(self: Path, *args: Any, **kw: Any) -> None:
        if held(self):
            raise PermissionError(13, "in use")
        unlink(self, *args, **kw)

    def fake_rmtree(d: Any, *args: Any, **kw: Any) -> None:
        if locked == cp.MANIFEST and b in str(d):
            return  # what a file in it that is open does to it, with ignore_errors
        rmtree(d, *args, **kw)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", fake_unlink)
        m.setattr(cp.shutil, "rmtree", fake_rmtree)
        res = app.post(url.format(a), json={"token": app.get(url.format(a)).json()["token"]})
        assert res.status_code == 200, res.text
        assert not (work / "b.txt").exists()
        assert any(held(p) for p in folder.rglob("*"))
        (work / "b.txt").write_text("new")  # the user's own
        assert app.get(url.format(b)).status_code == 404
        plan = app.get(url.format(x)).json()
        assert "b.txt" not in json.dumps(plan)
    assert app.post(url.format(x), json={"token": plan["token"]}).status_code == 200
    assert (work / "b.txt").read_text() == "new" and not (work / "x.txt").exists()
    assert not list(folder.iterdir())  # deleted once that works


@pytest.mark.parametrize("fails", [False, True])
def test_a_reader_sees_an_undo_whole_or_not_at_all(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    a = rewrites(app, llm, cid, {"path": "a.txt", "content": "A"})
    b = rewrites(app, llm, cid, {"path": "b.txt", "content": "B"})
    store = app.app.state.chats.saved  # type: ignore[attr-defined]
    real = SqliteChats._save_stats

    async def check() -> None:
        saved, go = asyncio.Event(), asyncio.Event()

        async def save(self: Any, messages: Any) -> None:
            await real(self, messages)
            saved.set()
            await go.wait()  # written, but not committed
            if fails:
                raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(SqliteChats, "_save_stats", save)
        changed = [m for m in await store.messages(cid) if m.id in (a, b)]
        for m in changed:
            m.stats["undone"] = {"files": []}
        writer = asyncio.create_task(store.save_messages(changed))
        await saved.wait()
        all_of_them = asyncio.create_task(store.messages(cid))
        one = asyncio.create_task(store.message(cid, b))
        await asyncio.sleep(0.05)
        assert not all_of_them.done() and not one.done()
        go.set()
        with contextlib.suppress(sqlite3.OperationalError):
            await writer
        seen = {m.id: "undone" in (m.stats or {}) for m in await all_of_them}
        assert (seen[a], seen[b]) == (not fails, not fails)
        assert ("undone" in (await one).stats) is not fails

    app.portal.call(check)  # type: ignore[union-attr]


def test_what_was_sent_already_is_not_sent_again(app: TestClient, llm: FakeLLM, cid: str) -> None:
    llm.say("One.")
    ids = [f"{n:032x}" for n in (1, 2)]
    body = {"content": "hi", "new_id": ids[0]}
    url = f"/api/chats/{cid}/messages"
    assert app.post(url, json=body).status_code == 200
    assert app.post(url, json=body).status_code == 409
    llm.say("Two.")
    again = {"message_id": ids[0], "new_id": ids[1]}
    assert app.post(f"/api/chats/{cid}/regenerate", json=again).status_code == 200
    assert app.post(f"/api/chats/{cid}/regenerate", json=again).status_code == 409
    messages = app.get(f"/api/chats/{cid}").json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "assistant"]
    assert (messages[0]["id"], messages[2]["id"]) == (ids[0], ids[1])
    assert app.post(url, json={**body, "new_id": "tmp-1"}).status_code == 422


# --- half a message, and what became of one ---------------------------------------------

IDS = [f"{n:032x}" for n in range(1, 6)]


@pytest.mark.parametrize("what", ["messages", "regenerate"])
@pytest.mark.parametrize("step", ["index", "leaf"])
def test_a_message_that_failed_half_way_leaves_nothing(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    step: str,
) -> None:
    send(app, cid, "first", new_id=IDS[0])
    before = app.get(f"/api/chats/{cid}").json()
    db = app.app.state.db  # type: ignore[attr-defined]
    real = type(db).execute
    failed = []

    def execute(self: Any, query: str, *args: Any) -> Any:
        found = "messages_fts" in query if step == "index" else "SET active_leaf_id" in query
        if found:
            failed.append(query)
            raise sqlite3.OperationalError("disk I/O error")
        return real(self, query, *args)

    body = {"new_id": IDS[1], "content": "second"}
    if what == "regenerate":
        body = {"new_id": IDS[1], "message_id": IDS[0]}
    url = f"/api/chats/{cid}/{what}"
    with monkeypatch.context() as m:
        m.setattr(type(db), "execute", execute)
        with pytest.raises(sqlite3.OperationalError):
            app.post(url, json=body)
    assert failed and not db.in_transaction
    assert app.patch(f"/api/chats/{cid}", json={"title": "New"}).status_code == 200
    after = app.get(f"/api/chats/{cid}").json()
    assert after["messages"] == before["messages"]
    assert after["active_leaf_id"] == before["active_leaf_id"]
    assert app.post(url, json=body).status_code == 200
    assert app.post(url, json=body).status_code == 409
    ids = [m["id"] for m in app.get(f"/api/chats/{cid}").json()["messages"]]
    assert ids.count(IDS[1]) == 1


@pytest.mark.parametrize("how", ["fails", "is cancelled"])
def test_others_do_not_commit_half_a_message(
    app: TestClient, cid: str, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    from yudus_chat import settings_store

    db, store = app.app.state.db, app.app.state.chats.saved  # type: ignore[attr-defined]

    async def check() -> None:
        inserted, go = asyncio.Event(), asyncio.Event()

        async def index(self: Any, msg: Any) -> None:
            inserted.set()
            await go.wait()
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(SqliteChats, "_index", index)
        msg = Message(IDS[0], cid, None, "user", "x", created_at=now())
        adding = asyncio.create_task(store.add_message(msg))
        await inserted.wait()
        saving = asyncio.create_task(settings_store.put(db, {"system_prompt": "mine"}))
        await asyncio.sleep(0.05)
        assert not saving.done()
        if how == "fails":
            go.set()
        else:
            adding.cancel()
        with pytest.raises((sqlite3.OperationalError, asyncio.CancelledError)):
            await adding
        await saving
        assert await store.messages(cid) == []
        assert (await settings_store.get_all(db))["system_prompt"] == "mine"
        assert not db.in_transaction

    app.portal.call(check)  # type: ignore[union-attr]


@pytest.mark.parametrize("what", ["messages", "regenerate"])
@pytest.mark.parametrize("at_once", [False, True])
def test_an_id_of_another_chat_is_refused(
    app: TestClient, llm: FakeLLM, what: str, at_once: bool
) -> None:
    ep = app.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    chat_body = {"endpoint_id": ep["id"], "model_id": "m"}
    chats = [app.post("/api/chats", json=chat_body).json()["id"] for _ in range(2)]
    bodies = []
    for n, chat in enumerate(chats):
        body = {"new_id": IDS[4], "content": "x"}
        if what == "regenerate":
            send(app, chat, "hi", new_id=IDS[n])
            body = {"new_id": IDS[4], "message_id": IDS[n]}
        bodies.append((f"/api/chats/{chat}/{what}", body))
    before = [len(app.get(f"/api/chats/{c}").json()["messages"]) for c in chats]
    with ThreadPoolExecutor(2 if at_once else 1) as pool:
        answers = list(pool.map(lambda b: app.post(b[0], json=b[1]), bodies))
    codes = [r.status_code for r in answers]
    assert sorted(codes) == [200, 409]
    refused = codes.index(409)
    assert chats[1 - refused] not in answers[refused].text
    assert not app.app.state.db.in_transaction  # type: ignore[attr-defined]
    messages = app.get(f"/api/chats/{chats[refused]}").json()["messages"]
    assert len(messages) == before[refused]
    send(app, chats[refused], "goes on")


def test_another_broken_rule_is_not_taken_for_a_known_id(app: TestClient) -> None:
    store = app.app.state.chats.saved  # type: ignore[attr-defined]
    msg = Message(IDS[0], "no such chat", None, "user", "x", created_at=now())
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        app.portal.call(store.add_message, msg)  # type: ignore[union-attr]


@pytest.fixture
def held(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], Any]]:
    """Holds a reply's preparation at a step until what it returns is set."""
    from yudus_chat.routes import chats as routes

    gates: list[threading.Event] = []

    def hold(step: str) -> tuple[threading.Event, threading.Event]:
        there, go = threading.Event(), threading.Event()
        gates.append(go)
        real = getattr(routes, step)

        async def wait(*a: Any, **k: Any) -> Any:
            there.set()
            await asyncio.to_thread(go.wait, 20)
            return await real(*a, **k)

        monkeypatch.setattr(routes, step, wait)
        return there, go

    yield hold
    for g in gates:
        g.set()


# Before the message is saved, and after.
STEPS = ["_endpoint_and_model", "history_for"]


@pytest.mark.parametrize("step", STEPS)
def test_what_is_being_prepared_is_not_called_missing(
    app: TestClient, llm: FakeLLM, cid: str, held: Any, step: str
) -> None:
    there, go = held(step)
    url = f"/api/chats/{cid}/withdraw"
    body = {"message_id": IDS[0]}
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(
            app.post, f"/api/chats/{cid}/messages", json={"content": "x", "new_id": IDS[0]}
        )
        assert there.wait(5)
        for _ in range(3):
            assert app.post(url, json=body).json() == {"state": "preparing"}
        # Whoever opens the chat now is told that there is more to come.
        full = app.get(f"/api/chats/{cid}").json()
        assert (full["preparing"], full["generating"]) == (True, False)
        assert len(full["messages"]) == STEPS.index(step)
        # The same one again isn't called another reply, which would mean that it was refused.
        texts = []
        for new_id in IDS[:2]:
            again = {"content": "x", "new_id": new_id}
            answer = app.post(f"/api/chats/{cid}/messages", json=again)
            assert answer.status_code == 409
            texts.append(answer.json()["detail"])
        assert texts == ["This was sent already", "A reply is already being written in this chat"]
        go.set()
        assert sent.result(10).status_code == 200
    assert app.post(url, json=body).json() == {"state": "here"}
    full = app.get(f"/api/chats/{cid}").json()
    assert len(full["messages"]) == 2 and not full["preparing"]


@pytest.mark.parametrize("how", ["messages", "regenerate"])
def test_a_reply_is_seen_being_prepared_without_an_id(
    app: TestClient, llm: FakeLLM, cid: str, held: Any, how: str
) -> None:
    send(app, cid, "first")
    url = f"/api/chats/{cid}"
    [user, _] = app.get(url).json()["messages"]
    body = {"content": "x"} if how == "messages" else {"message_id": user["id"]}
    there, go = held("history_for")
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(app.post, f"{url}/{how}", json=body)
        assert there.wait(5)
        full = app.get(url).json()
        assert (full["preparing"], full["generating"]) == (True, False)
        go.set()
        assert sent.result(10).status_code == 200
    assert not app.get(url).json()["preparing"]


def test_a_repeated_request_is_known_while_another_is_prepared(
    app: TestClient, llm: FakeLLM, cid: str, held: Any
) -> None:
    send(app, cid, "first", new_id=IDS[0])
    there, go = held("history_for")
    url = f"/api/chats/{cid}/messages"
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(app.post, url, json={"content": "second", "new_id": IDS[1]})
        assert there.wait(5)
        again = app.post(url, json={"content": "first", "new_id": IDS[0]})
        assert (again.status_code, again.json()["detail"]) == (409, "This was sent already")
        other = app.post(url, json={"content": "third", "new_id": IDS[2]})
        assert "already being written" in other.json()["detail"]
        go.set()
        assert sent.result(10).status_code == 200
    assert len(app.get(f"/api/chats/{cid}").json()["messages"]) == 4


@pytest.mark.parametrize("works", [True, False])
def test_a_permission_being_saved_is_waited_for(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    marks: list[int],
    monkeypatch: pytest.MonkeyPatch,
    works: bool,
) -> None:
    llm.reply(*call_chunks(("c1", "mark", {})))
    thread, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    url = f"/api/chats/{cid}"
    there, go = threading.Event(), threading.Event()
    real = SqliteChats.update

    async def slow(self: Any, *a: Any, **k: Any) -> Any:
        if "allow_tools" in k:
            there.set()
            await asyncio.to_thread(go.wait, 20)
            if not works:
                raise sqlite3.OperationalError("disk I/O error")
        return await real(self, *a, **k)

    monkeypatch.setattr(SqliteChats, "update", slow)
    with ThreadPoolExecutor(2) as pool:
        allowed = pool.submit(answer, app, cid, "c1", True, always=True)
        assert there.wait(5)
        read = pool.submit(app.get, url)
        time.sleep(0.3)
        assert not read.done()
        go.set()
        assert read.result(10).json()["allow_tools"] == (["mark"] if works else [])
        assert (allowed.exception(10) is None) is works
    app.post(f"{url}/stop")
    thread.join(10)


@pytest.mark.parametrize("works", [True, False])
def test_a_chat_on_its_way_to_being_saved_is_waited_for(
    tmp_path: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    there, go = threading.Event(), threading.Event()
    real, tries = SqliteChats.import_chat, []

    async def slow(self: Any, *a: Any) -> None:
        tries.append(1)
        there.set()
        await asyncio.to_thread(go.wait, 20)
        if not works and len(tries) == 1:
            raise HTTPException(500, "No room on the disk")
        await real(self, *a)

    monkeypatch.setattr(SqliteChats, "import_chat", slow)
    with TestClient(create_app(static_dir=None, data_dir=tmp_path)) as c:
        ep = c.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
        body = {"endpoint_id": ep["id"], "model_id": "m", "temporary": True}
        url = f"/api/chats/{c.post('/api/chats', json=body).json()['id']}"
        with ThreadPoolExecutor(3) as pool:
            first = pool.submit(c.post, f"{url}/keep")
            assert there.wait(5)
            # The answer to the first is lost: the client asks again, and looks.
            again, look = pool.submit(c.post, f"{url}/keep"), pool.submit(c.get, url)
            time.sleep(0.3)
            assert not again.done() and not look.done()
            go.set()
            assert first.result(10).status_code == (200 if works else 507)
            assert again.result(10).json()["temporary"] is False
            assert look.result(10).status_code == 200
        assert c.get(url).json()["temporary"] is False
        assert len(tries) == (1 if works else 2)


@pytest.fixture
def temp(tmp_path: Path, llm: FakeLLM) -> Iterator[tuple[TestClient, str]]:
    """A temporary chat with one reply, and its URL."""
    with TestClient(create_app(static_dir=None, data_dir=tmp_path)) as c:
        ep = c.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
        body = {"endpoint_id": ep["id"], "model_id": "m", "temporary": True}
        chat = c.post("/api/chats", json=body).json()["id"]
        llm.say("hello")
        send(c, chat, "hi")
        yield c, f"/api/chats/{chat}"


def test_keeping_a_chat_does_not_depend_on_reading_it_again(
    temp: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, url = temp
    before = c.get(url).json()
    real, saved = SqliteChats.import_chat, []

    async def note(self: Any, *a: Any) -> None:
        await real(self, *a)
        saved.append(1)

    async def fail(self: Any, chat_id: str) -> Any:
        assert saved, "read too early"
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(SqliteChats, "import_chat", note)
        m.setattr(SqliteChats, "get", fail)
        kept = c.post(f"{url}/keep")
    assert kept.status_code == 200
    after = c.get(url).json()
    told = kept.json()
    assert after["as_of"]["n"] > told.pop("as_of")["n"]
    assert told == {k: v for k, v in after.items() if k in told}
    assert after["temporary"] is False and after["messages"] == before["messages"]


def test_an_old_try_to_keep_a_chat_that_comes_late_is_left_out(
    temp: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, url = temp

    async def fail(self: Any, *a: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(SqliteChats, "import_chat", fail)
        assert c.post(f"{url}/keep", json={"attempt": 2}).status_code == 507
    # The client gave up on this one and was told since that the chat isn't saved.
    assert c.post(f"{url}/keep", json={"attempt": 1}).status_code == 409
    assert c.get(url).json()["temporary"] is True
    assert c.post(f"{url}/keep", json={"attempt": 3}).status_code == 200
    # Once it is saved, any of them says so.
    assert c.post(f"{url}/keep", json={"attempt": 1}).json()["temporary"] is False


def test_an_old_change_of_the_settings_that_comes_late_is_left_out(
    temp: tuple[TestClient, str],
) -> None:
    c, url = temp

    def change(n: int, by: str = "one", **what: Any) -> int:
        return c.patch(url, json={**what, "edit": {"by": by, "n": n}}).status_code

    assert change(2, system_prompt="new") == 200
    assert change(1, system_prompt="old", tools={"web_search": False}) == 409
    chat = c.get(url).json()
    assert chat["system_prompt"] == "new" and chat["tools"] is None
    # An empty one only tells what there is, but nothing older can come after it. Another client
    # has its own numbers, and saving the chat doesn't start them again.
    assert change(4) == 200
    assert change(1, by="two", system_prompt="other") == 200
    assert c.post(f"{url}/keep", json={"attempt": 1}).status_code == 200
    assert change(3, system_prompt="old") == 409
    assert c.get(url).json()["system_prompt"] == "other"
    assert change(5, system_prompt="newest") == 200


def test_a_chat_gets_the_id_it_was_asked_for_with(app: TestClient, cid: str) -> None:
    ep = app.get(f"/api/chats/{cid}").json()["endpoint_id"]
    for temporary, new_id in ((False, IDS[0]), (True, IDS[1])):
        body = {"new_id": new_id, "endpoint_id": ep, "model_id": "m", "temporary": temporary}
        assert app.post("/api/chats", json=body).json()["id"] == new_id
        assert app.get(f"/api/chats/{new_id}").json()["temporary"] is temporary
        assert app.post("/api/chats", json=body).status_code == 409
    assert app.post("/api/chats", json={"new_id": "../x"}).status_code == 422


def test_settings_that_cannot_be_read_again_are_not_saved(
    app: TestClient, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(self: Any, chat_id: str) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    async def change() -> None:
        with monkeypatch.context() as m:
            m.setattr(SqliteChats, "_get", fail)
            with pytest.raises(sqlite3.OperationalError):
                await store.update(cid, title="new", allow_tools=["mark"])

    store = app.app.state.chats.saved  # type: ignore[attr-defined]
    app.portal.call(change)  # type: ignore[union-attr]
    chat = app.get(f"/api/chats/{cid}").json()
    assert (chat["title"], chat["allow_tools"]) == ("", [])


@pytest.mark.parametrize("then", ["kept", "deleted"])
def test_a_chat_that_goes_while_it_is_read(
    temp: tuple[TestClient, str], held: Any, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    c, url = temp
    there, go = held("_try_finish_undo")
    with ThreadPoolExecutor(1) as pool:
        read = pool.submit(c.get, url)
        assert there.wait(5)
        gone = c.post(f"{url}/keep") if then == "kept" else c.delete(f"{url}/temporary")
        assert gone.status_code in (200, 204)
        go.set()
        res = read.result(10)
    if then == "deleted":
        assert res.status_code == 404
        return
    chat = res.json()
    assert chat["temporary"] is False
    assert chat["active_leaf_id"] in [m["id"] for m in chat["messages"]]


def test_a_chat_deleted_between_its_settings_and_its_messages(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    send(app, cid, "hi")
    real = SqliteChats.messages

    async def late(self: SqliteChats, chat_id: str) -> Any:
        await self.delete([chat_id])
        return await real(self, chat_id)

    monkeypatch.setattr(SqliteChats, "messages", late)
    assert app.get(f"/api/chats/{cid}").status_code == 404


@pytest.mark.parametrize("what", ["settings", "file"])
def test_what_is_saved_while_a_chat_is_kept_goes_along(
    temp: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    c, url = temp
    there, go = threading.Event(), threading.Event()
    if what == "file":

        async def slow(name: str, data: bytes) -> str:
            there.set()
            await asyncio.to_thread(go.wait, 20)
            return "text"

        monkeypatch.setattr(chat_routes, "_document_text", slow)
    else:
        real = Generations.permissions

        class Slow:
            def __init__(self, lock: asyncio.Lock) -> None:
                self.lock = lock

            async def __aenter__(self) -> None:
                there.set()
                await asyncio.to_thread(go.wait, 20)
                await self.lock.acquire()

            async def __aexit__(self, *a: Any) -> None:
                self.lock.release()

        # Only the change of settings waits: keeping the chat takes the same lock.
        def permissions(*a: Any) -> Any:
            return real(*a) if there.is_set() else Slow(real(*a))

        monkeypatch.setattr(Generations, "permissions", permissions)
    with ThreadPoolExecutor(1) as pool:
        if what == "file":
            pdf = base64.b64encode(b"%PDF-1.4").decode()
            body = {"name": "a.pdf", "mime": "application/pdf", "data": pdf}
            sent = pool.submit(c.post, f"{url}/attachments", json=body)
        else:
            sent = pool.submit(c.patch, url, json={"allow_tools": ["mark"]})
        assert there.wait(5)
        assert c.post(f"{url}/keep").status_code == 200
        go.set()
        res = sent.result(10)
    monkeypatch.undo()
    assert res.status_code in (200, 201), res.text
    if what == "file":
        assert c.get(f"{url}/attachments/{res.json()['id']}").status_code == 200
    else:
        assert c.get(url).json()["allow_tools"] == ["mark"]


def test_what_a_chat_is_said_to_be_can_be_put_in_order(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int]
) -> None:
    llm.reply(*call_chunks(("c1", "mark", {})))
    thread, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    url = f"/api/chats/{cid}"
    names = asked(app, cid, "c1")
    question = {"id": names["approval_id"], "always_id": names["approval_id"]}
    told = [app.get(url).json(), app.patch(url, json={"title": "Tea"}).json()]
    assert [t["asking"] for t in told] == [[question], [question]]
    told.append(app.patch(url, json={"ask_tools": ["mark"]}).json())
    [again] = told[-1]["asking"]
    assert again["id"] == question["id"] and again["always_id"] != question["always_id"]
    body = {**names, "always_id": again["always_id"], "approve": True, "always": True}
    told.append(app.post(f"{url}/tool-approval", json=body).json()["chat"])
    # The question is closed, and in the same moment the permission is there.
    assert told[-1]["asking"] == [] and told[-1]["allow_tools"] == ["mark"]
    thread.join(10)
    told.append(app.get(url).json())
    assert len({t["as_of"]["run"] for t in told}) == 1
    moments = [t["as_of"]["n"] for t in told]
    assert moments == sorted(set(moments))


@pytest.mark.parametrize("patch", [{"ask_tools": ["mark"]}, {"allow_tools": None}])
def test_a_late_always_does_not_undo_asking_again(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int], patch: dict[str, Any]
) -> None:
    llm.reply(*call_chunks(("c1", "mark", {})))
    llm.reply(*call_chunks(("c2", "mark", {"n": 2})))
    thread, box = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    url = f"/api/chats/{cid}"
    late = {**asked(app, cid, "c1"), "approve": True, "always": True}
    assert app.patch(url, json={"ask_tools": ["other"]}).status_code == 200  # not about it
    gen = app.app.state.generations.get(cid)  # type: ignore[attr-defined]
    assert gen.approvals.always_id_of("c1") == late["approval_id"]
    assert app.patch(url, json=patch).json()["allow_tools"] == []
    res = app.post(f"{url}/tool-approval", json=late)
    assert res.status_code == 409 and "ask again" in res.json()["detail"]
    time.sleep(0.2)
    assert not marks and waiting(app, cid) == ["c1"]
    # Running it once is still up to the user, and so is allowing it from now on.
    assert app.post(f"{url}/tool-approval", json={**late, "always": False}).status_code == 200
    until(lambda: waiting(app, cid) == ["c2"])
    assert app.get(url).json()["allow_tools"] == []
    app.patch(url, json=patch)
    body = {**asked(app, cid, "c2"), "approve": True, "always": True}
    new = gen.approvals.always_id_of("c2")
    res = app.post(f"{url}/tool-approval", json={**body, "always_id": new})
    assert res.status_code == 200
    thread.join(10)
    assert app.get(url).json()["allow_tools"] == ["mark"] and len(marks) == 2
    said = [d for e, d in box["events"] if e == "tool_status" and "always_id" in d]
    assert [(d["call_id"], d["status"]) for d in said] == [
        ("c1", "needs_approval"),
        ("c2", "needs_approval"),
    ]


def test_a_reply_that_cannot_be_prepared_is_not_awaited(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*args: Any) -> Any:
        raise HTTPException(500, "No")

    with monkeypatch.context() as m:
        m.setattr(chat_routes, "history_for", fail)
        r = app.post(f"/api/chats/{cid}/messages", json={"content": "x", "new_id": IDS[0]})
        assert r.status_code == 500
    full = app.get(f"/api/chats/{cid}").json()
    assert len(full["messages"]) == 1 and not full["preparing"]
    withdrawn = app.post(f"/api/chats/{cid}/withdraw", json={"message_id": IDS[0]})
    assert withdrawn.json() == {"state": "here"}


def test_what_was_withdrawn_does_not_begin_later(app: TestClient, llm: FakeLLM, cid: str) -> None:
    body = {"message_id": IDS[0]}
    assert app.post(f"/api/chats/{cid}/withdraw", json=body).json() == {"state": "withdrawn"}
    late = app.post(f"/api/chats/{cid}/messages", json={"content": "x", "new_id": IDS[0]})
    assert late.status_code == 409
    assert app.get(f"/api/chats/{cid}").json()["messages"] == [] and not llm.requests
    send(app, cid, "x", new_id=IDS[1])
    assert app.post("/api/chats/nope/withdraw", json=body).status_code == 404


@pytest.mark.parametrize("step", STEPS)
def test_a_reply_can_be_stopped_while_it_is_prepared(
    app: TestClient, llm: FakeLLM, cid: str, held: Any, step: str
) -> None:
    there, go = held(step)
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(
            app.post, f"/api/chats/{cid}/messages", json={"content": "x", "new_id": IDS[0]}
        )
        assert there.wait(5)
        res = app.post(f"/api/chats/{cid}/stop", json={"message_id": IDS[0]})
        assert res.json() == {"stopped": False, "stopping": True}
        go.set()
        code = sent.result(10).status_code
    messages = app.get(f"/api/chats/{cid}").json()["messages"]
    if step == STEPS[0]:
        assert code == 409 and messages == []
    else:
        assert code == 200 and messages[1]["stats"]["status"] == "stopped"
    assert not llm.requests
    send(app, cid, "goes on", new_id=IDS[1])


def test_a_reply_is_stopped_by_what_was_sent_for_it(
    app: TestClient, llm: FakeLLM, cid: str
) -> None:
    async def slow(args: dict, ctx: ToolContext) -> ToolResult:
        await asyncio.sleep(30)
        return ToolResult("ok")

    add_tool(app, "slow", slow)
    send(app, cid, "before", new_id=IDS[0])
    llm.reply(*call_chunks(("c1", "slow", {})))
    gens = app.app.state.generations  # type: ignore[attr-defined]
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(send, app, cid, "x", new_id=IDS[1])
        until(lambda: gens.get(cid) is not None)
        url = f"/api/chats/{cid}/stop"
        # A late one, for the message before, spares it.
        nothing = {"stopped": False, "stopping": False}
        assert app.post(url, json={"message_id": IDS[0]}).json() == nothing
        assert gens.get(cid) is not None and not gens.get(cid).run.stopping
        assert app.post(url, json={"message_id": IDS[1]}).json()["stopped"] is True
        sent.result(10)
    assert app.get(f"/api/chats/{cid}").json()["messages"][-1]["stats"]["status"] == "stopped"


@pytest.mark.parametrize("other", [False, True])
def test_a_stop_finds_a_reply_that_begins_meanwhile(
    app: TestClient, llm: FakeLLM, cid: str, held: Any, other: bool
) -> None:
    async def slow(args: dict, ctx: ToolContext) -> ToolResult:
        await asyncio.sleep(30)
        return ToolResult("ok")

    add_tool(app, "slow", slow)
    llm.reply(*call_chunks(("c1", "slow", {})))
    gens = app.app.state.generations  # type: ignore[attr-defined]
    there, go = held("_never_begin")  # after it found nothing to stop
    url = f"/api/chats/{cid}/stop"
    with ThreadPoolExecutor(2) as pool:
        stop = pool.submit(app.post, url, json={"message_id": IDS[0]})
        assert there.wait(5)
        sent = pool.submit(send, app, cid, "x", new_id=IDS[1] if other else IDS[0])
        until(lambda: gens.get(cid) is not None and gens.get(cid).begun)
        go.set()
        assert stop.result(10).json() == {"stopped": not other, "stopping": False}
        if other:
            assert not gens.get(cid).run.stopping
            assert app.post(url, json={"message_id": IDS[1]}).json()["stopped"] is True
        sent.result(10)


@pytest.mark.parametrize("fails", [False, True])
def test_a_reply_goes_by_settings_that_were_saved(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    held: Any,
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
) -> None:
    ran = []

    async def mark(args: dict, ctx: ToolContext) -> ToolResult:
        ran.append(1)
        return ToolResult("ok")

    add_tool(app, "mark", mark, needs_approval=True)
    llm.reply(*call_chunks(("c1", "mark", {})))
    db = app.app.state.db  # type: ignore[attr-defined]
    real, written, save = type(db).commit, threading.Event(), threading.Event()

    async def commit(self: Any) -> None:
        if not written.is_set():
            written.set()
            await asyncio.to_thread(save.wait, 20)
            if fails:
                raise sqlite3.OperationalError("disk I/O error")
        await real(self)

    there, go = held("history_for")
    changes = {
        "system_prompt": "Be brief.",
        "tool_approval": {"mark": "auto"},
    }
    with ThreadPoolExecutor(2) as pool:
        sent = pool.submit(send, app, cid, "x")
        assert there.wait(5)
        monkeypatch.setattr(type(db), "commit", commit)
        saving = pool.submit(app.put, "/api/settings", json=changes)
        assert written.wait(5)
        go.set()
        time.sleep(0.3)
        assert not llm.requests  # it waits to know
        save.set()
        if fails:
            with pytest.raises(sqlite3.OperationalError):
                saving.result(10)
            assert until(lambda: waiting(app, cid)) == ["c1"]
            assert not ran
            app.post(f"/api/chats/{cid}/stop")
        else:
            assert saving.result(10).status_code == 200
        sent.result(10)
    assert bool(ran) is not fails
    assert ("Be brief." in json.dumps(llm.requests[0]["messages"])) is not fails
    assert bool(app.get("/api/settings").json()["tool_approval"]) is not fails


def test_nobody_reads_what_is_not_saved_yet(app: TestClient, cid: str) -> None:
    from yudus_chat import endpoint_store, mcp_store, model_store, settings_store
    from yudus_chat.db import writing

    db = app.app.state.db  # type: ignore[attr-defined]

    async def check() -> None:
        reads = [
            lambda: settings_store.get_all(db),
            lambda: settings_store.search_keys(db),
            lambda: settings_store.for_reply(db),
            lambda: endpoint_store.list_all(db),
            lambda: endpoint_store.get(db, "x"),
            lambda: mcp_store.list_all(db),
            lambda: mcp_store.get(db, "x"),
            lambda: mcp_store.name_taken(db, "x"),
            lambda: model_store.list_all(db),
            lambda: model_store.get(db, "x", "m"),
        ]
        async with writing(db):
            for read in reads:
                await read()  # the writer itself may
            tasks = [asyncio.create_task(read()) for read in reads]
            await asyncio.sleep(0.1)
            assert not any(t.done() for t in tasks)
        await asyncio.wait_for(asyncio.gather(*tasks), 5)

    app.portal.call(check)  # type: ignore[union-attr]


def test_what_was_withdrawn_stays_so(tmp_path: Path, llm: FakeLLM) -> None:
    data = tmp_path / "data"
    data.mkdir()

    def late(c: TestClient, chat: str) -> None:
        body = {"content": "x", "new_id": IDS[0]}
        assert c.post(f"/api/chats/{chat}/messages", json=body).status_code == 409
        regenerate = {"message_id": IDS[2], "new_id": IDS[0]}
        assert c.post(f"/api/chats/{chat}/regenerate", json=regenerate).status_code == 409
        assert not llm.requests

    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        ep = c.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
        body = {"endpoint_id": ep["id"], "model_id": "m"}
        chat, busy = (c.post("/api/chats", json=body).json()["id"] for _ in range(2))
        temp = c.post("/api/chats", json={**body, "temporary": True}).json()["id"]
        for of in (chat, temp):
            res = c.post(f"/api/chats/{of}/withdraw", json={"message_id": IDS[0]})
            assert res.json() == {"state": "withdrawn"}

        async def many() -> None:
            for n in range(1100):
                await c.app.state.chats.saved.withdraw(busy, f"{n:032x}")  # type: ignore[attr-defined]

        c.portal.call(many)  # type: ignore[union-attr]
        late(c, chat)
        late(c, temp)
        assert c.post(f"/api/chats/{temp}/keep").status_code == 200
        late(c, temp)
    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        late(c, chat)
        late(c, temp)
        assert c.delete(f"/api/chats/{chat}").status_code in (200, 204)
        assert not sql(c, "SELECT 1 FROM withdrawn WHERE chat_id = ?", chat)


def test_a_temporary_chat_survives_a_failure_to_keep_it(
    app: TestClient, llm: FakeLLM, cid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = app.get(f"/api/chats/{cid}").json()["endpoint_id"]
    body = {"endpoint_id": ep, "model_id": "m", "temporary": True}
    chat = app.post("/api/chats", json=body).json()["id"]
    send(app, chat, "hi")

    async def broken(*a: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(SqliteChats, "_index", broken)
        assert app.post(f"/api/chats/{chat}/keep").status_code == 507
    assert len(app.get(f"/api/chats/{chat}").json()["messages"]) == 2
    assert app.post(f"/api/chats/{chat}/keep").status_code == 200
    assert app.get(f"/api/chats/{chat}").json()["temporary"] is False


# --- what runs without asking ------------------------------------------------------------


@pytest.fixture
def marks(app: TestClient) -> list[int]:
    """Calls of `mark`, a tool that asks."""
    ran: list[int] = []

    async def mark(args: dict, ctx: ToolContext) -> ToolResult:
        ran.append(1)
        return ToolResult("ok")

    args = {"type": "object", "properties": {"n": {"type": "integer"}}}
    tool = Tool("mark", "mark", "Does things", args, mark, needs_approval=True)
    app.app.state.tools.add(tool)  # type: ignore[attr-defined]
    return ran


def permissions_fail(m: pytest.MonkeyPatch) -> None:
    real = SqliteChats.update

    async def update(self: Any, chat_id: str, **fields: Any) -> Any:
        if "allow_tools" in fields:
            raise sqlite3.OperationalError("disk I/O error")
        return await real(self, chat_id, **fields)

    m.setattr(SqliteChats, "update", update)


@pytest.mark.parametrize("what", ["messages", "regenerate"])
@pytest.mark.parametrize("change", ["taken back", "given"])
def test_a_reply_has_the_permissions_of_when_it_begins(
    app: TestClient, llm: FakeLLM, cid: str, held: Any, marks: list[int], what: str, change: str
) -> None:
    send(app, cid, "first", new_id=IDS[0])
    given = change == "given"
    app.patch(f"/api/chats/{cid}", json={"allow_tools": [] if given else ["mark"]})
    llm.reply(*call_chunks(("c1", "mark", {})))
    there, go = held("history_for")
    body = {"content": "x"} if what == "messages" else {"message_id": IDS[0]}
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(app.post, f"/api/chats/{cid}/{what}", json=body)
        assert there.wait(5)
        allow = ["mark"] if given else None
        assert app.patch(f"/api/chats/{cid}", json={"allow_tools": allow}).status_code == 200
        go.set()
        if not given:
            assert until(lambda: waiting(app, cid)) == ["c1"]
            assert not marks
            app.post(f"/api/chats/{cid}/stop")
        assert sent.result(10).status_code == 200
    assert bool(marks) is given


@pytest.mark.parametrize("change", ["taken back", "given"])
def test_a_permission_that_was_not_saved_does_not_count(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    marks: list[int],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    running, go = threading.Event(), threading.Event()

    async def wait(args: dict, ctx: ToolContext) -> ToolResult:
        running.set()
        await asyncio.to_thread(go.wait, 20)
        return ToolResult("ok")

    add_tool(app, "wait", wait)
    if change == "taken back":
        app.patch(f"/api/chats/{cid}", json={"allow_tools": ["mark"]})
    llm.reply(*call_chunks(("c0", "wait", {})))
    llm.reply(*call_chunks(("c1", "mark", {})))
    thread, _ = send_in_background(app, cid, "go")
    assert running.wait(5)
    with monkeypatch.context() as m:
        permissions_fail(m)
        with pytest.raises(sqlite3.OperationalError):
            allow = ["mark"] if change == "given" else []
            app.patch(f"/api/chats/{cid}", json={"allow_tools": allow})
    go.set()
    # It asks either way: what the user wanted to take back isn't used on an error.
    assert until(lambda: waiting(app, cid)) == ["c1"]
    assert not marks
    app.post(f"/api/chats/{cid}/stop")
    thread.join(10)


def test_always_that_was_not_saved_leaves_the_calls_waiting(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    marks: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm.reply(*call_chunks(("c1", "mark", {}), ("c2", "mark", {"n": 2})))
    llm.reply(*call_chunks(("c3", "mark", {"n": 3})))
    thread, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    first = waiting(app, cid)[0]
    url = f"/api/chats/{cid}/tool-approval"
    body = {**asked(app, cid, first), "approve": True}
    with monkeypatch.context() as m:
        permissions_fail(m)
        res = app.post(url, json={**body, "always": True})
        assert res.status_code == 507 and "still waits" in res.json()["detail"]
    time.sleep(0.2)
    assert not marks and first in waiting(app, cid)
    assert app.get(f"/api/chats/{cid}").json()["allow_tools"] == []
    # The same question can be answered again: once, then for all.
    assert app.post(url, json=body).status_code == 200
    second = until(lambda: [c for c in waiting(app, cid) if c != first])[0]
    until(lambda: len(marks) == 1)
    assert answer(app, cid, second, always=True)["tool"] == "mark"
    thread.join(10)
    assert len(marks) == 3 and app.get(f"/api/chats/{cid}").json()["allow_tools"] == ["mark"]


async def test_a_permission_whose_saving_is_cancelled_is_not_given() -> None:
    gens = Generations()
    gen = Generation("c", "r", ["old"])
    done = asyncio.Event()

    async def run(g: Generation) -> None:
        await done.wait()

    gens.start(gen, run)

    async def forever() -> None:
        await asyncio.sleep(60)

    task = asyncio.create_task(gens.permit("c", ["old"], ["new"], forever))
    await asyncio.sleep(0.01)
    assert not gen.approvals.is_allowed("new") and not gen.approvals.is_allowed("old")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gen.approvals.allowed == set()

    async def saved() -> str:
        return "saved"

    assert await gens.permit("c", ["old"], ["new"], saved) == "saved"
    assert gen.approvals.allowed == {"new"}
    done.set()
    await gen.task  # type: ignore[misc]


@pytest.mark.parametrize("fails_at", [1, 3])
def test_keeping_a_chat_keeps_what_was_withdrawn(
    tmp_path: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch, fails_at: int
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    real, n = SqliteChats._withdraw, []

    async def withdraw(self: Any, *a: Any) -> None:
        n.append(1)
        if len(n) == fails_at:
            raise sqlite3.OperationalError("disk I/O error")
        await real(self, *a)

    def late(c: TestClient, chat: str) -> None:
        for i in IDS[:3]:
            body = {"content": "x", "new_id": i}
            assert c.post(f"/api/chats/{chat}/messages", json=body).status_code == 409
        assert not llm.requests

    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        ep = c.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
        body = {"endpoint_id": ep["id"], "model_id": "m", "temporary": True}
        chat = c.post("/api/chats", json=body).json()["id"]
        for i in IDS[:3]:
            c.post(f"/api/chats/{chat}/withdraw", json={"message_id": i})
        with monkeypatch.context() as m:
            m.setattr(SqliteChats, "_withdraw", withdraw)
            # Which says for certain that it isn't saved.
            assert c.post(f"/api/chats/{chat}/keep").status_code == 507
        assert c.get(f"/api/chats/{chat}").json()["temporary"] is True
        assert not sql(c, "SELECT 1 FROM chats")
        late(c, chat)
        assert c.post(f"/api/chats/{chat}/keep").json()["temporary"] is False
        late(c, chat)
    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        late(c, chat)


@pytest.mark.parametrize("what", ["messages", "regenerate"])
def test_what_was_stopped_while_prepared_does_not_begin_when_sent_again(
    app: TestClient, llm: FakeLLM, cid: str, held: Any, what: str
) -> None:
    send(app, cid, "first", new_id=IDS[1])
    llm.requests.clear()
    body = {"content": "x", "new_id": IDS[0]}
    if what == "regenerate":
        body = {"message_id": IDS[1], "new_id": IDS[0]}
    url = f"/api/chats/{cid}/{what}"
    there, go = held("_endpoint_and_model")
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(app.post, url, json=body)
        assert there.wait(5)
        assert app.post(f"/api/chats/{cid}/stop", json={"message_id": IDS[0]}).status_code == 200
        go.set()
        assert sent.result(10).status_code == 409
    assert app.post(url, json=body).status_code == 409
    assert sql(app, "SELECT id FROM withdrawn") == [(IDS[0],)]  # so also after a restart
    assert len(app.get(f"/api/chats/{cid}").json()["messages"]) == 2 and not llm.requests


@pytest.fixture
def slow_save(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[threading.Event, threading.Event]]:
    """Holds the next saving of a chat's permissions."""
    there, go = threading.Event(), threading.Event()
    real = SqliteChats.update

    async def update(self: Any, chat_id: str, **fields: Any) -> Any:
        if "allow_tools" in fields and not there.is_set():
            there.set()
            await asyncio.to_thread(go.wait, 20)
        return await real(self, chat_id, **fields)

    monkeypatch.setattr(SqliteChats, "update", update)
    yield there, go
    go.set()


@pytest.mark.parametrize("other", ["skip", "stop"])
def test_nothing_else_answers_while_always_is_saved(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int], slow_save: Any, other: str
) -> None:
    there, go = slow_save
    llm.reply(*call_chunks(("c1", "mark", {})))
    thread, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    url = f"/api/chats/{cid}/tool-approval"
    body = asked(app, cid, "c1")
    with ThreadPoolExecutor(1) as pool:
        always = pool.submit(app.post, url, json={**body, "approve": True, "always": True})
        assert there.wait(5)
        if other == "skip":
            assert app.post(url, json={**body, "approve": False}).status_code == 409
        else:
            assert app.post(f"/api/chats/{cid}/stop").json()["stopped"] is True
        go.set()
        # The permission is saved, so that is what the answer says.
        assert always.result(10).status_code == 200
    thread.join(10)
    assert app.get(f"/api/chats/{cid}").json()["allow_tools"] == ["mark"]
    assert len(marks) == (1 if other == "skip" else 0)


@pytest.mark.parametrize("other", ["skip", "stop"])
def test_always_that_comes_too_late_allows_nothing(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int], slow_save: Any, other: str
) -> None:
    there, go = slow_save
    llm.reply(*call_chunks(("c1", "mark", {})))
    thread, _ = send_in_background(app, cid, "go")
    until(lambda: waiting(app, cid))
    url = f"/api/chats/{cid}/tool-approval"
    body = asked(app, cid, "c1")
    with ThreadPoolExecutor(2) as pool:
        # Another change of the permissions is under way, so it has to wait.
        change = pool.submit(app.patch, f"/api/chats/{cid}", json={"allow_tools": ["else"]})
        assert there.wait(5)
        always = pool.submit(app.post, url, json={**body, "approve": True, "always": True})
        time.sleep(0.2)
        if other == "skip":
            assert app.post(url, json={**body, "approve": False}).status_code == 200
        else:
            app.post(f"/api/chats/{cid}/stop")
        go.set()
        assert change.result(10).status_code == 200
        assert always.result(10).status_code == 409
    thread.join(10)
    assert app.get(f"/api/chats/{cid}").json()["allow_tools"] == ["else"]
    llm.reply(*call_chunks(("c2", "mark", {"n": 2})))
    thread, _ = send_in_background(app, cid, "again")
    assert until(lambda: waiting(app, cid)) == ["c2"]
    assert not marks
    app.post(f"/api/chats/{cid}/stop")
    thread.join(10)


@pytest.mark.parametrize("by", ["always", "settings"])
def test_allowing_one_tool_does_not_bring_back_another(
    app: TestClient,
    llm: FakeLLM,
    cid: str,
    marks: list[int],
    monkeypatch: pytest.MonkeyPatch,
    by: str,
) -> None:
    async def fine(args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult("ok")

    schema = {"type": "object", "properties": {}}
    app.app.state.tools.add(  # type: ignore[attr-defined]
        Tool("other", "other", "Does things", schema, fine, needs_approval=True)
    )
    app.patch(f"/api/chats/{cid}", json={"allow_tools": ["mark"]})
    llm.reply(*call_chunks(("c1", "other", {})))
    llm.reply(*call_chunks(("c2", "mark", {})))
    thread, _ = send_in_background(app, cid, "go")
    assert until(lambda: waiting(app, cid)) == ["c1"]
    with monkeypatch.context() as m:
        permissions_fail(m)
        with pytest.raises(sqlite3.OperationalError):
            app.patch(f"/api/chats/{cid}", json={"allow_tools": []})
    if by == "settings":  # which still show both
        app.patch(f"/api/chats/{cid}", json={"allow_tools": ["mark", "other"]})
    answer(app, cid, "c1", always=by == "always")
    assert until(lambda: [c for c in waiting(app, cid) if c != "c1"]) == ["c2"]
    assert not marks
    gen = app.app.state.generations.get(cid)  # type: ignore[attr-defined]
    assert gen.approvals.allowed == {"other"}
    # Allowed anew, it runs.
    answer(app, cid, "c2", always=True)
    thread.join(10)
    assert marks and gen.approvals.allowed == {"mark", "other"}


@pytest.mark.parametrize("when", ["before", "meanwhile", "after"])
def test_leaving_a_chat_does_not_delete_it_once_kept(
    tmp_path: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    there, go = threading.Event(), threading.Event()
    real = SqliteChats.import_chat

    async def slow(self: Any, *a: Any) -> None:
        there.set()
        await asyncio.to_thread(go.wait, 20)
        await real(self, *a)

    monkeypatch.setattr(SqliteChats, "import_chat", slow)
    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        ep = c.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
        body = {"endpoint_id": ep["id"], "model_id": "m", "temporary": True}
        chat = c.post("/api/chats", json=body).json()["id"]
        llm.say("hello")
        send(c, chat, "hi")
        url = f"/api/chats/{chat}"
        if when == "before":
            assert c.delete(f"{url}/temporary").status_code == 204
            assert c.get(url).status_code == 404
            return
        with ThreadPoolExecutor(2) as pool:
            keep = pool.submit(c.post, f"{url}/keep")
            assert there.wait(5)
            if when == "after":
                go.set()
                keep.result(10)
            left = pool.submit(c.delete, f"{url}/temporary")
            time.sleep(0.2)
            go.set()
            assert keep.result(10).json()["temporary"] is False
            assert left.result(10).status_code == 204
    with TestClient(create_app(static_dir=None, data_dir=data)) as c:
        assert len(c.get(url).json()["messages"]) == 2


@pytest.mark.parametrize("order", [["mark", "wait"], ["wait", "mark"]])
def test_taking_back_one_permission_leaves_the_others_taken_back(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int], order: list[str]
) -> None:
    running, go = threading.Event(), threading.Event()

    async def wait(args: dict, ctx: ToolContext) -> ToolResult:
        running.set()
        await asyncio.to_thread(go.wait, 20)
        return ToolResult("ok")

    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    app.app.state.tools.add(  # type: ignore[attr-defined]
        Tool("wait", "wait", "Waits", schema, wait, needs_approval=True)
    )
    url = f"/api/chats/{cid}"
    app.patch(url, json={"allow_tools": ["mark", "wait", "else"]})
    llm.reply(*call_chunks(("c0", "wait", {})))
    llm.reply(*call_chunks(("c1", "mark", {}), ("c2", "wait", {"n": 2})))
    thread, _ = send_in_background(app, cid, "go")
    assert running.wait(5)
    # Two windows that both show all three: each only says what it takes back.
    for tool in order:
        assert app.patch(url, json={"ask_tools": [tool]}).status_code == 200
    assert app.get(url).json()["allow_tools"] == ["else"]
    go.set()
    assert sorted(until(lambda: len(w := waiting(app, cid)) == 2 and w)) == ["c1", "c2"]
    app.post(f"{url}/stop")
    thread.join(10)
    llm.reply(*call_chunks(("c3", "mark", {}), ("c4", "wait", {"n": 3})))
    thread, _ = send_in_background(app, cid, "again")
    assert sorted(until(lambda: len(w := waiting(app, cid)) == 2 and w)) == ["c3", "c4"]
    assert not marks
    app.post(f"{url}/stop")
    thread.join(10)


def test_a_chat_says_what_its_reply_was_sent_for(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int]
) -> None:
    """By which a client knows its own reply from a newer one to the same message."""
    llm.reply(*call_chunks(("c1", "mark", {})))
    url = f"/api/chats/{cid}"
    body = {"content": "x", "new_id": IDS[0]}
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(app.post, f"{url}/messages", json=body)
        until(lambda: waiting(app, cid))
        assert app.get(url).json()["generating_for"] == IDS[0]
        app.post(f"{url}/stop", json={"message_id": IDS[0]})
        first.result(10)
        assert app.get(url).json()["generating_for"] is None
        llm.reply(*call_chunks(("c2", "mark", {})))
        again = {"message_id": IDS[0], "new_id": IDS[1]}
        second = pool.submit(app.post, f"{url}/regenerate", json=again)
        until(lambda: waiting(app, cid))
        full = app.get(url).json()
        assert full["generating_for"] == full["generating_id"] == IDS[1]
        # A late Stop of the first leaves it alone.
        app.post(f"{url}/stop", json={"message_id": IDS[0]})
        assert waiting(app, cid) == ["c2"]
        app.post(f"{url}/stop", json={"message_id": IDS[1]})
        second.result(10)


def test_a_reply_says_which_folder_it_worked_in(
    app: TestClient, llm: FakeLLM, cid: str, marks: list[int], tmp_path: Path
) -> None:
    """Also after the chat got another one, while it was written and once it is done."""
    url = f"/api/chats/{cid}"
    work = tmp_path / "another"
    work.mkdir()
    app.patch(url, json={"work_dir": None}).raise_for_status()
    for where, then in (("", str(work)), (str(work), "")):
        llm.reply(*call_chunks(("c1", "mark", {})))
        with ThreadPoolExecutor(1) as pool:
            sent = pool.submit(app.post, f"{url}/messages", json={"content": "x"})
            until(lambda: waiting(app, cid))
            app.patch(url, json={"work_dir": then or None})
            during = app.get(url).json()
            app.post(f"{url}/stop")
            events = parse_sse(sent.result(10).text)
        assert (during["work_dir"] or "") == then
        assert during["messages"][-1]["stats"]["folder"] == where
        [start] = [d for e, d in events if e == "message_start"]
        assert start["folder"] == where
        assert app.get(url).json()["messages"][-1]["stats"]["folder"] == where
