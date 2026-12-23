"""Undo per reply (checkpoints.py): copies before changes, and undoing back to a reply."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_more_tools import answer, send_in_background
from test_tools import LLM, call_chunks, llm  # noqa: F401 (fixtures)
from yudus_chat import checkpoints as cp
from yudus_chat import main
from yudus_chat.tools import files as ft


@pytest.fixture
def work(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    (root / "a.txt").write_text("a1\n")
    (root / "b.txt").write_text("b1\n")
    return root


def change(chat: Path, reply: str, root: Path, rel: str, text: str) -> None:
    """Write a file as a reply's write_file would."""
    folder = ft.Folder(root.resolve(), None)
    ft.write(folder, root.resolve() / rel, text, cp.Checkpoint(chat, reply, root.resolve()))


def test_a_reply_is_undone(tmp_path: Path, work: Path) -> None:
    chat = tmp_path / "chat"
    change(chat, "r1", work, "a.txt", "a2\n")
    change(chat, "r1", work, "a.txt", "a3\n")  # the copy is from before the first change
    change(chat, "r1", work, "new/deep/c.txt", "c\n")
    plan = cp.plan_undo(chat, "r1")
    assert plan is not None and plan.replies == ["r1"]
    assert [f.to_json() for f in plan.files] == [
        {"path": "a.txt", "action": "restore", "changed_since": False, "keeps": 0},
        {"path": "new/deep/c.txt", "action": "delete", "changed_since": False, "keeps": 0},
    ]
    for f in plan.files:
        cp.undo_file(f)
    cp.forget(chat, {"outcome": cp.DONE, "replies": plan.own})
    assert (work / "a.txt").read_text() == "a1\n"
    assert not (work / "new").exists()  # folders made for the new file go too
    assert cp.plan_undo(chat, "r1") is None


def test_undo_goes_back_to_here(tmp_path: Path, work: Path) -> None:
    chat = tmp_path / "chat"
    change(chat, "r1", work, "a.txt", "a2\n")
    change(chat, "r2", work, "b.txt", "b2\n")  # nothing in common with r1
    change(chat, "r3", work, "a.txt", "a3\n")
    change(chat, "r3", work, "c.txt", "c\n")
    change(chat, "r4", work, "c.txt", "c2\n")  # shares a file with r3 only
    plan = cp.plan_undo(chat, "r1")
    assert plan is not None and plan.replies == ["r1", "r3", "r4"]
    for f in plan.files:
        cp.undo_file(f)
    cp.forget(chat, {"outcome": cp.DONE, "replies": plan.own})
    assert (work / "a.txt").read_text() == "a1\n"
    assert not (work / "c.txt").exists()
    assert (work / "b.txt").read_text() == "b2\n"  # r2 stays, and can still be undone
    assert cp.plan_undo(chat, "r2").replies == ["r2"]  # type: ignore[union-attr]
    # Undoing the latest reply alone is clean.
    change(chat, "r5", work, "b.txt", "b3\n")
    assert cp.plan_undo(chat, "r5").replies == ["r5"]  # type: ignore[union-attr]


def test_changes_from_outside_are_flagged(tmp_path: Path, work: Path) -> None:
    chat = tmp_path / "chat"
    change(chat, "r1", work, "a.txt", "a2\n")
    change(chat, "r1", work, "b.txt", "b2\n")
    (work / "a.txt").write_text("edited by hand\n")
    (work / "b.txt").write_text("b1\n")  # back as it was already
    plan = cp.plan_undo(chat, "r1")
    assert plan is not None
    assert [f.to_json() for f in plan.files] == [
        {"path": "a.txt", "action": "restore", "changed_since": True, "keeps": 1},
        {"path": "b.txt", "action": "unchanged", "changed_since": True, "keeps": 0},
    ]


def test_a_change_that_fails_keeps_nothing_wrong(tmp_path: Path, work: Path) -> None:
    chat = tmp_path / "chat"
    folder = ft.Folder(work.resolve(), None)
    keep = cp.Checkpoint(chat, "r1", work.resolve())
    with pytest.raises(ft.FileToolError):
        ft.edit(folder, work.resolve() / "a.txt", "nope", "x", False, keep)
    assert cp.plan_undo(chat, "r1") is None  # nothing was changed, so nothing was kept


def test_too_big_to_keep(tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cp, "MAX_COPY", 2)
    with pytest.raises(cp.CheckpointError, match="too big"):
        change(tmp_path / "chat", "r1", work, "a.txt", "x\n")
    assert (work / "a.txt").read_text() == "a1\n"


# --- through the app -------------------------------------------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Iterator[TestClient]:
    data = tmp_path / "data"
    data.mkdir()
    with TestClient(main.create_app(static_dir=None, data_dir=data)) as c:
        yield c


def test_undo_through_the_app(app: TestClient, llm, work: Path) -> None:  # noqa: F811
    ep = app.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    chat = app.post(
        "/api/chats", json={"endpoint_id": ep["id"], "model_id": "m", "work_dir": str(work)}
    ).json()
    cid = chat["id"]

    edit = {"path": "a.txt", "old_text": "a1", "new_text": "a2"}
    llm.reply(*call_chunks(("c1", "edit_file", edit)))
    llm.say("Done.")
    t, box = send_in_background(app, cid, "change a")
    answer(app, cid, "c1")
    t.join(10)
    assert (work / "a.txt").read_text() == "a2\n"
    [start] = [d for e, d in box["events"] if e == "message_start"]
    reply = start["message_id"]

    plan = app.get(f"/api/chats/{cid}/messages/{reply}/undo").json()
    assert [r["prompt"] for r in plan["replies"]] == ["change a"]
    assert plan["files"] == [
        {"path": "a.txt", "action": "restore", "changed_since": False, "keeps": 0}
    ]

    url = f"/api/chats/{cid}/messages/{reply}/undo"
    assert app.post(url, json={"token": "other"}).status_code == 409
    r = app.post(url, json={"token": plan["token"]})
    assert r.status_code == 200, r.text
    assert r.json()["undone"] == [reply]
    assert (work / "a.txt").read_text() == "a1\n"
    assert app.get(url).status_code == 404  # undone already

    messages = app.get(f"/api/chats/{cid}").json()["messages"]
    [undone] = [m for m in messages if m["id"] == reply]
    assert undone["stats"]["undone"]["files"] == ["a.txt"]

    # The model is told, so it doesn't go on as if the change were there.
    llm.say("Ok.")
    send_in_background(app, cid, "and now?")[0].join(10)
    sent = [m.get("content") or "" for m in llm.requests[-1]["messages"]]
    assert any("undid this reply's changes to files (a.txt)" in c for c in sent)


def test_nothing_to_undo(app: TestClient, llm, work: Path) -> None:  # noqa: F811
    ep = app.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    chat = app.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}).json()
    llm.say("Hi.")
    t, box = send_in_background(app, chat["id"], "hello")
    t.join(10)
    [start] = [d for e, d in box["events"] if e == "message_start"]
    r = app.get(f"/api/chats/{chat['id']}/messages/{start['message_id']}/undo")
    assert r.status_code == 404 and "nothing to undo" in r.json()["detail"]
