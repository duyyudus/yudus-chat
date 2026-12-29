"""Chat folders: attachments, tools' images and run_python's files."""

import base64
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from test_tools import FakeLLM, llm, make_pdf  # noqa: F401 (fixture)
from yudus_chat import chat_files, db, generation, main
from yudus_chat.chat_files import ChatFiles, safe_name, store_images, write_upload
from yudus_chat.chat_store import Attachment
from yudus_chat.generation import tool_guidance, user_content
from yudus_chat.tools import calculate
from yudus_chat.tools import files as ft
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


def workbook(*rows: list) -> bytes:
    book = openpyxl.Workbook()
    for r in rows:
        book.active.append(r)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def test_documents_are_kept_with_their_text(client: TestClient, tmp_path: Path) -> None:
    chat = client.post("/api/chats", json={}).json()["id"]
    raw = workbook(["Item", "Cost"], ["Tea", 3])
    ids = [upload(client, chat, "sales.xlsx", raw) for _ in range(2)]
    folder = tmp_path / "data" / "chats" / chat / "uploads"
    both = ["sales (2).xlsx", "sales.xlsx", "sales.xlsx (2).txt", "sales.xlsx.txt"]
    assert names(folder) == sorted(both)
    assert (folder / "sales (2).xlsx").read_bytes() == raw
    url = f"/api/chats/{chat}/attachments"
    assert "Tea" in client.get(f"{url}/{ids[0]}").text  # opened in the browser: its text

    # A scan has no text, so it is given back itself.
    scan = make_pdf("")
    r = client.get(f"{url}/{upload(client, chat, 'scan.pdf', scan)}")
    assert r.content == scan and r.headers["content-disposition"].startswith("attachment")
    # Named like a document, but plain text; and a broken one.
    assert client.get(f"{url}/{upload(client, chat, 'notes.pdf', b'just text')}").text
    data = base64.b64encode(b"PK broken").decode()
    assert client.post(url, json={"name": "b.xlsx", "data": data}).status_code == 422

    # Export and import keep the documents.
    backup = client.get("/api/export").json()
    with app(tmp_path / "other") as other:
        other.post("/api/import", json=backup).raise_for_status()
    new = tmp_path / "other" / "chats" / chat / "uploads"
    assert (new / "sales (2).xlsx").read_bytes() == raw
    assert (new / "scan.pdf").read_bytes() == scan


def test_the_model_is_told_where_attached_files_are(tmp_path: Path) -> None:
    book = Attachment("1", "c", "a.xlsx", "text/plain", 9, b"| 1 |", "", document=b"PK")
    book.stored = "a (2).xlsx"
    content = [book.meta()]
    assert user_content(content, {"1": book}) == '<file name="a.xlsx">\n| 1 |\n</file>'
    told = user_content(content, {"1": book}, where=generation.FilesAt("uploads"))
    assert told.startswith('<file name="a.xlsx" path="uploads/a (2).xlsx">')
    big = Attachment("2", "c", "b.csv", "text/plain", 9, "é".encode() * 300_000, "", stored="b.csv")
    cut = user_content([big.meta()], {"2": big}, where=generation.FilesAt("uploads"))
    assert cut.count("é") == 200_000 and "Open it at its path" in cut
    books = generation.FilesAt("uploads", only_workbooks=True)  # without run_python
    assert "path=" in user_content(content, {"1": book}, where=books)
    assert "path" not in user_content([big.meta()], {"2": big}, where=books)
    scan = Attachment("3", "c", "s.pdf", "text/plain", 9, b"", "", document=make_pdf(*[""] * 10))
    scan.pages = generation._scan_pages(scan)
    assert len(scan.pages) == generation.SCAN_PAGES
    parts = user_content([scan.meta()], {"3": scan}, vision=True)
    assert "probably a scan" in parts[0]["text"]
    assert [p["type"] for p in parts[1:]] == ["image_url"] * 8
    assert "follow" in user_content([scan.meta()], {"3": scan}, vision=True)[0]["text"]

    # Those of temporary chats get names for run_python.
    generation.name_files(two := [replace(book, name="A.xlsx"), book, big])
    assert [a.stored for a in two] == ["A.xlsx", "a (2).xlsx", "b.csv"]


async def test_attached_files_are_read_in_place_not_changed(tmp_path: Path) -> None:
    data, work = tmp_path / "data", tmp_path / "work"
    uploads = data / "chats" / "c" / "uploads"
    uploads.mkdir(parents=True)
    work.mkdir()
    (uploads / "a.xlsx").write_bytes(raw := workbook(["Tea", 3]))
    ctx = ToolContext(http=None, settings={}, data_dir=data, folder=uploads.parent, work_dir=work)  # type: ignore[arg-type]
    at = (uploads / "a.xlsx").as_posix()
    r = await ft.read_file({"path": at}, ctx)
    assert "Tea" in r.text and r.meta["path"].endswith("uploads/a.xlsx")
    r = await calculate.calculate({"path": at, "formulas": ["=B1*2"]}, ctx)
    assert "6" in r.text
    with pytest.raises(ft.FileToolError, match="with copy_file"):
        await ft.write_file({"path": at, "content": "x"}, ctx)
    # Nothing else in the data folder can be read.
    for other in (data / "chats" / "c", data / "x.sqlite3", uploads / ".." / "p.txt"):
        with pytest.raises(ft.FileToolError):
            await ft.read_file({"path": str(other)}, ctx)
    assert (uploads / "a.xlsx").read_bytes() == raw

    # A copy can be changed; nothing is replaced.
    r = await ft.copy_file({"source": at, "path": "new/"}, ctx)
    assert (work / "new" / "a.xlsx").read_bytes() == raw
    assert r.meta == {"path": "new/a.xlsx", "source": "a.xlsx (attached)"}
    with pytest.raises(ft.FileToolError, match="there already"):
        await ft.copy_file({"source": "new/a.xlsx", "path": "new/a.xlsx"}, ctx)
    for source, path in ((at, "../out.xlsx"), (str(data / "x.sqlite3"), "x"), ("new", "y")):
        with pytest.raises(ft.FileToolError):
            await ft.copy_file({"source": source, "path": path}, ctx)
    (work / ".env").write_text("A=1")
    assert ft.COPY_FILE.always_ask is not None
    assert ft.COPY_FILE.always_ask({"source": ".env", "path": "b.txt"}, ctx)
    assert not ft.COPY_FILE.always_ask({"source": at, "path": "b.xlsx"}, ctx)


async def test_attached_files_beside_the_chats_own_folder(tmp_path: Path) -> None:
    files = ChatFiles(tmp_path)
    work = files.workspace("a" * 32)
    write_upload(files.uploads("a" * 32), "a.xlsx", "", raw := workbook(["Tea", 3]))
    ctx = ToolContext(
        http=None,  # type: ignore[arg-type]
        settings={},
        data_dir=tmp_path,
        folder=work.parent,
        work_dir=work,
        own_folder=True,
    )
    at = "../uploads/a.xlsx"
    r = await ft.read_file({"path": at}, ctx)
    assert "Tea" in r.text and r.meta["path"] == at
    r = await calculate.calculate({"path": at, "formulas": ["=B1*2"]}, ctx)
    assert "6" in r.text
    await ft.copy_file({"source": at, "path": "b.xlsx"}, ctx)
    assert (work / "b.xlsx").read_bytes() == raw
    r = await run(f"open({at!r}, 'rb').read(2)", ctx)
    assert "PK" in r.text
    # Older chats have full paths in their messages: they still work, and aren't repeated.
    r = await ft.read_file({"path": str(work.parent / "uploads" / "a.xlsx")}, ctx)
    assert r.meta["path"] == at
    with pytest.raises(ft.FileToolError) as e:
        await ft.read_file({"path": "../../x.txt"}, ctx)
    assert tmp_path.name not in str(e.value)


def test_no_full_path_is_sent(
    client: TestClient,
    llm: FakeLLM,  # noqa: F811
    tmp_path: Path,
) -> None:
    ep = client.post("/api/endpoints", json={"base_url": "http://llm.test/v1"}).json()
    picked = tmp_path / "picked"
    picked.mkdir()

    def sent(body: dict, *names: str) -> str:
        made = {"endpoint_id": ep["id"], "model_id": "m", **body}
        chat = client.post("/api/chats", json=made).json()["id"]
        ids = [upload(client, chat, n) for n in names]
        llm.say("Hi.")
        r = client.post(f"/api/chats/{chat}/messages", json={"content": "Hi", "attachments": ids})
        assert r.status_code == 200
        return json.dumps(next(q for q in reversed(llm.requests) if q.get("tools")))

    own = sent({}, "a.csv")
    assert tmp_path.name not in own and "../uploads/a.csv" in own
    assert tmp_path.name not in sent({"work_dir": str(picked)})
    # Attached files are far from a picked folder: that takes the full path.
    assert f"{tmp_path.name}/data/chats/" in sent({"work_dir": str(picked)}, "a.csv")


async def test_formulas_on_an_attached_workbook_without_a_folder(tmp_path: Path) -> None:
    raw = workbook(["Tea", 3], ["Milk", 4])
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "a.xlsx").write_bytes(raw)
    for kw in ({"folder": tmp_path}, {"uploads": [("a.xlsx", "", raw)]}):
        ctx = ToolContext(http=None, settings={}, **kw)  # type: ignore[arg-type]
        r = await calculate.calculate({"path": "uploads/a.xlsx", "formulas": ["=SUM(B:B)"]}, ctx)
        assert "7" in r.text
        for other in ("uploads/b.xlsx", "../x.xlsx", "uploads/../../x.xlsx"):
            with pytest.raises(ft.FileToolError, match=r"uploads/a\.xlsx"):
                await calculate.calculate({"path": other, "formulas": ["=B1"]}, ctx)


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


async def test_files_python_makes_can_be_downloaded(client: TestClient, tmp_path: Path) -> None:
    chat = client.post("/api/chats", json={}).json()["id"]
    upload(client, chat, "in.csv")
    folder = tmp_path / "data" / "chats" / chat
    ctx = ToolContext(http=None, settings={}, folder=folder)  # type: ignore[arg-type]
    code = "import os\nos.mkdir('out')\nopen('out/a..b é.csv', 'w').write('1')\nopen('c.png', 'w')"
    r = await run(code + ".write('x')", ctx)
    assert r.meta["files"] == [{"path": "out/a..b é.csv", "bytes": 1}]
    assert "download these files" in r.text and "out/a..b é.csv" in r.text
    url = f"/api/chats/{chat}/made-files"
    got = client.get(url, params={"path": "out/a..b é.csv"})
    assert got.content == b"1" and got.headers["content-disposition"].startswith("attachment")
    # Only what the run changed; reading makes nothing.
    r = await run("open('out/a..b é.csv').read()", ctx)
    assert "files" not in r.meta
    r = await run("[open(f'{i}.txt', 'w').write('x') for i in range(25)]", ctx)
    assert len(r.meta["files"]) == rp.MAX_FILES and "5 more" in r.text

    # Not what the app keeps there, and nothing outside.
    (folder / "folder-context.json").write_text("{}")
    being_written = ".last-prompt.json.0123abcd.tmp"
    for name in ("last-prompt.json", being_written):
        (folder / name).write_text("{}")
    outside = ["uploads/in.csv", "folder-context.json", "../../yudus-chat.sqlite3", "out", "no.csv"]
    outside += ["last-prompt.json", being_written]
    for path in [*outside, "", str(tmp_path), "out/../uploads/in.csv"]:
        assert client.get(url, params={"path": path}).status_code == 404, path

    # A folder of the user's has its files in reach already.
    ctx.work_dir = tmp_path
    assert "files" not in (await run("open('w.txt', 'w').write('x')", ctx)).meta


async def test_python_in_a_temporary_chat_has_its_files(tmp_path: Path) -> None:
    ctx = ToolContext(http=None, settings={}, uploads=[("in.csv", "text/plain", b"1,2")])  # type: ignore[arg-type]
    r = await run("import os\nopen('a.png', 'w').write('x')\nos.listdir('uploads')", ctx)
    assert r.meta["result"] == "['in.csv']"
    assert r.meta["images"][0]["data"] == "eA=="
    r = await run("open('t.csv', 'w').write('x')", ctx)
    assert "files" not in r.meta and "they are gone now" in r.text
    assert (await run("import os\nos.path.exists('a.png')", ctx)).meta["result"] == "False"


def test_every_saved_chat_has_a_workspace(client: TestClient, tmp_path: Path) -> None:
    chat = client.post("/api/chats", json={}).json()["id"]
    upload(client, chat, "in.csv")
    folder = tmp_path / "data" / "chats" / chat
    # From before chats had one: what Python made was beside the app's own files.
    (folder / "old.csv").write_text("1")
    assert client.get(f"/api/chats/{chat}/files").json()["files"] == ["old.csv"]
    assert (folder / "workspace" / "old.csv").is_file() and not (folder / "old.csv").exists()
    assert (folder / "uploads" / "in.csv").is_file()
    (folder / "workspace" / "map.html").write_text("<p>Map")
    info = client.get(f"/api/chats/{chat}/preview", params={"path": "map.html"}).json()
    assert info["kind"] == "html" and "<p>Map" in client.get(info["url"]).text
    made = f"/api/chats/{chat}/made-files"
    assert client.get(made, params={"path": "old.csv"}).content == b"1"
    # The rest of the app's data stays out of reach.
    for path in ("../uploads/in.csv", "../../../yudus-chat.sqlite3"):
        assert client.get(f"/api/chats/{chat}/preview", params={"path": path}).status_code == 404

    temp = client.post("/api/chats", json={"temporary": True}).json()["id"]
    assert client.get(f"/api/chats/{temp}/files").status_code == 404
    client.request("DELETE", f"/api/chats/{chat}")
    assert not folder.exists()


async def test_tools_work_in_the_workspace(tmp_path: Path) -> None:
    files = ChatFiles(tmp_path)
    work, chat = files.workspace("a" * 32), files.folder("a" * 32)
    ctx = ToolContext(
        http=None,  # type: ignore[arg-type]
        settings={},
        data_dir=tmp_path,
        folder=chat,
        work_dir=work,
        own_folder=True,
    )
    runner = CallRunner(ft.TOOLS, ctx)
    out = await runner.run("1", "write_file", {"path": "a.html", "content": "x"})
    assert out.result.ok and (work / "a.html").read_text() == "x"
    out = await runner.run("2", "read_file", {"path": str(tmp_path / "yudus-chat.sqlite3")})
    assert not out.result.ok
    # Another chat's workspace is off limits, also from a folder around the app's data.
    other = files.workspace("b" * 32) / "secret.txt"
    other.write_text("s")
    for work_dir in (work, tmp_path.parent):
        ctx.work_dir = work_dir
        assert not (await runner.run("3", "read_file", {"path": str(other)})).result.ok


def test_the_workspace_prompt_leaves_answers_alone(tmp_path: Path) -> None:
    tools = [rp.TOOL, *ft.TOOLS]
    own = tool_guidance(tools, True, tmp_path, tmp_path / "up", own_folder=True)
    assert "a folder of its own" in own and "# Using the file tools" in own
    assert tmp_path.name not in own and "in the folder ../uploads." in own
    for heading in ("# Writing code", "# Doing the task", "# Writing to the user"):
        assert heading not in own and heading in tool_guidance(tools, True, tmp_path)
