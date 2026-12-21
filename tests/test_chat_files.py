"""Chat folders: attachments, tools' images and run_python's files."""

import base64
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yudus_chat import chat_files, db, main
from yudus_chat.chat_files import ChatFiles, safe_name, store_images, write_upload
from yudus_chat.tools import run_python as rp
from yudus_chat.tools.registry import CallRunner, ToolContext, ToolResult

PNG = b"\x89PNG data"
IMAGE = {"name": "a.png", "mime_type": "image/png", "data": base64.b64encode(PNG).decode()}
ROUNDS = [
    {"content": "", "calls": [{"id": "c", "name": "run_python", "meta": {"images": [IMAGE]}}]}
]


def app(folder: Path) -> TestClient:
    folder.mkdir(exist_ok=True)
    return TestClient(
        main.create_app(static_dir=None, data_dir=folder), base_url="http://localhost"
    )


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with app(tmp_path / "data") as c:
        yield c


def upload(c: TestClient, chat_id: str, name: str, data: bytes = b"a,b") -> str:
    r = c.post(
        f"/api/chats/{chat_id}/attachments",
        json={"name": name, "data": base64.b64encode(data).decode()},
    )
    r.raise_for_status()
    return r.json()["id"]


def names(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def add_message(folder: Path, chat_id: str, rounds: list) -> None:
    with closing(sqlite3.connect(folder / db.DB_FILENAME)) as c, c:
        c.execute(
            "INSERT INTO messages (id, chat_id, role, content_json, tool_calls_json, created_at)"
            " VALUES ('m', ?, 'assistant', '\"\"', ?, '')",
            (chat_id, json.dumps(rounds)),
        )


def images_of(c: TestClient, chat_id: str) -> list[dict]:
    message = c.get(f"/api/chats/{chat_id}").json()["messages"][0]
    return message["tool_calls"][0]["calls"][0]["meta"]["images"]


def test_safe_names(tmp_path: Path) -> None:
    assert safe_name("../../a:b?.csv") == ".._.._a_b_.csv"
    assert safe_name("con.txt") == "_con.txt" and safe_name(" .. ") == "file"
    assert len(safe_name("x" * 250 + ".csv")) == 100
    assert safe_name("paper.PDF", "text/plain") == "paper.PDF.txt"
    used = [write_upload(tmp_path, "a.csv", "", b"") for _ in range(3)]
    assert used == ["a.csv", "a (2).csv", "a (3).csv"]
    assert ChatFiles(tmp_path).folder("../../etc").parent == tmp_path / "chats"


def test_attachments_are_files_and_go_with_the_chat(client: TestClient, tmp_path: Path) -> None:
    chats = [client.post("/api/chats", json={}).json()["id"] for _ in range(3)]
    root = tmp_path / "data" / "chats"
    ids = [upload(client, i, "data.csv", i.encode()) for i in chats]
    for chat, file in zip(chats, ids, strict=True):
        assert (root / chat / "uploads" / "data.csv").read_bytes() == chat.encode()
        assert client.get(f"/api/chats/{chat}/attachments/{file}").content == chat.encode()
    client.delete(f"/api/chats/{chats[0]}")
    assert {p.name for p in root.iterdir()} == set(chats[1:])
    (root / chats[1] / "uploads" / "data.csv").unlink()
    assert client.get(f"/api/chats/{chats[1]}/attachments/{ids[1]}").status_code == 404
    client.request("DELETE", "/api/chats", json={"confirm": "delete all"}).raise_for_status()
    assert list(root.iterdir()) == []


def test_temporary_chats_have_a_folder_once_kept(client: TestClient, tmp_path: Path) -> None:
    chat = client.post("/api/chats", json={"temporary": True}).json()["id"]
    upload(client, chat, "data.csv")
    root = tmp_path / "data" / "chats"
    assert not root.exists()
    client.post(f"/api/chats/{chat}/keep").raise_for_status()
    assert names(root) == [f"{chat}/uploads/data.csv"]


def test_a_folder_in_use_is_deleted_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = ChatFiles(tmp_path)
    write_upload(files.uploads("a" * 32), "x.txt", "", b"")
    write_upload(files.uploads("b" * 32), "x.txt", "", b"")
    with monkeypatch.context() as m:
        m.setattr(chat_files.shutil, "rmtree", lambda *a, **k: None)
        m.setattr(chat_files.time, "sleep", lambda s: None)
        files.delete(["a" * 32])
    files.finish_deletes()
    assert [p.name for p in files.root.iterdir()] == ["b" * 32]


def test_files_in_an_older_database_move_to_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    with monkeypatch.context() as m:
        # As the version before attachments' paths left it: everything in the database.
        paths = next(
            i for i, sql in enumerate(db.MIGRATIONS) if "attachments ADD COLUMN path" in sql
        )
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:paths])
        m.setattr(main, "ChatFiles", lambda d: None)
        with app(data):
            pass
    chat = "c" * 32
    with closing(sqlite3.connect(data / db.DB_FILENAME)) as c, c:
        c.execute(
            "INSERT INTO chats (id, created_at, updated_at) VALUES (?, ?, ?)",
            (chat, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
        for i in ("f1", "f2"):
            c.execute(
                "INSERT INTO attachments VALUES (?, ?, 'n.csv', 'text/plain', 3, ?, '')",
                (i, chat, i.encode()),
            )
    add_message(data, chat, ROUNDS)

    for _ in range(2):  # the second start finds nothing to do
        with app(data) as c:
            (image,) = images_of(c, chat)
            assert set(image) == {"name", "mime_type", "file"}
            assert names(data / "chats" / chat) == sorted(
                ["uploads/n.csv", "uploads/n (2).csv", f"tool-images/{image['file']}"]
            )
            got = [c.get(f"/api/chats/{chat}/attachments/{i}").content for i in ("f1", "f2")]
            assert got == [b"f1", b"f2"]
            r = c.get(f"/api/chats/{chat}/tool-images/{image['file']}")
            assert (r.content, r.headers["content-type"]) == (PNG, "image/png")
            assert "sandbox" in r.headers["content-security-policy"]
    with closing(sqlite3.connect(data / db.DB_FILENAME)) as c:
        assert c.execute("SELECT SUM(length(data)) FROM attachments").fetchone() == (0,)
    assert len(list((data / "backups").glob("upgrade-*"))) == 1  # with the files still in it


def test_export_has_the_images_and_import_stores_them(client: TestClient, tmp_path: Path) -> None:
    chat = client.post("/api/chats", json={}).json()["id"]
    upload(client, chat, "data.csv")
    rounds = chat_files.map_images(
        ROUNDS, lambda i: store_images(tmp_path / "data" / "chats" / chat, i)
    )
    # A file name from outside must not lead out of the folder.
    rounds[0]["calls"].append(
        {"id": "d", "name": "x", "meta": {"images": [{"file": "../../../secret.png"}]}}
    )
    add_message(tmp_path / "data", chat, rounds)
    backup = client.get("/api/export").json()
    calls = backup["chats"][0]["messages"][0]["tool_calls"][0]["calls"]
    assert calls[0]["meta"]["images"] == [IMAGE] and calls[1]["meta"]["images"] == []

    backup["chats"][0]["id"] = "../evil"
    with app(tmp_path / "other") as other:
        report = other.post("/api/import", json=backup).json()
        assert report["chats"] == 1 and not report["errors"]
        (folder,) = (tmp_path / "other" / "chats").iterdir()
        assert len(names(folder)) == 2 and "uploads/data.csv" in names(folder)
        # One that fails leaves no files, and doesn't touch the other chat's.
        backup["chats"][0]["id"] = "again"
        assert other.post("/api/import", json=backup).json()["errors"]
        assert list((tmp_path / "other" / "chats").iterdir()) == [folder]
    url = f"/api/chats/{chat}/tool-images"
    for bad in ("..%2F..%2Fyudus-chat.sqlite3", "x.png", "a" * 32 + ".exe", "a" * 32 + ".png"):
        assert client.get(f"{url}/{bad}").status_code == 404


async def run(code: str, ctx: ToolContext) -> ToolResult:
    outcome = await CallRunner([rp.TOOL], ctx).run("c", "run_python", {"code": code})
    assert outcome.result.ok, outcome.result.text
    return outcome.result


async def test_python_works_in_the_chat_folder(tmp_path: Path) -> None:
    folder = tmp_path / "chat"
    write_upload(folder / "uploads", "in.csv", "", b"1,2")
    write_upload(folder / "uploads", "photo.png", "", PNG)
    ctx = ToolContext(http=None, settings={}, folder=folder)  # type: ignore[arg-type]
    r = await run("s = open('uploads/in.csv').read()\nopen('a.png', 'w').write(s)\ns", ctx)
    assert r.meta["result"] == "'1,2'"
    (image,) = r.meta["images"]
    assert image["name"] == "a.png" and "data" not in image
    # The next run has the files, and shows only what it wrote itself.
    r = await run("open('b.png', 'w').write(open('a.png').read() + '!')", ctx)
    assert [i["name"] for i in r.meta["images"]] == ["b.png"]
    r = await run("open('a.png', 'w').write('changed')", ctx)
    assert [i["name"] for i in r.meta["images"]] == ["a.png"]
    # What the first card shows doesn't change with it, and nothing else is left behind.
    assert (folder / "tool-images" / image["file"]).read_bytes() == b"1,2"
    here = [n for n in names(folder) if not n.startswith("tool-images/")]
    assert here == ["a.png", "b.png", "uploads/in.csv", "uploads/photo.png"]


async def test_python_in_a_temporary_chat_has_its_files(tmp_path: Path) -> None:
    ctx = ToolContext(http=None, settings={}, uploads=[("in.csv", "text/plain", b"1,2")])  # type: ignore[arg-type]
    r = await run("import os\nopen('a.png', 'w').write('x')\nos.listdir('uploads')", ctx)
    assert r.meta["result"] == "['in.csv']"
    assert r.meta["images"][0]["data"] == "eA=="
    assert (await run("import os\nos.path.exists('a.png')", ctx)).meta["result"] == "False"
