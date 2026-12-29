"""Work in folder: a chat's folder on the computer (work_dir.py), and run_python working there."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_more_tools import answer, send_in_background
from test_tools import call_chunks, chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat.generation import tool_guidance
from yudus_chat.main import create_app
from yudus_chat.tools import run_python as rp
from yudus_chat.tools.registry import ToolContext
from yudus_chat.work_dir import FolderError, check_folder


def test_check_folder(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (tmp_path / "notes.txt").write_text("x")
    assert check_folder(f'  "{site}"  ') == str(site.resolve())
    assert check_folder(str(site / ".." / "site")) == str(site.resolve())
    for bad, why in (
        ("", "Give a folder"),
        ("site", "full path"),
        (str(tmp_path / "nope"), "There's no folder"),
        (str(tmp_path / "notes.txt"), "is a file"),
    ):
        with pytest.raises(FolderError, match=why):
            check_folder(bad)
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    for inside in (data, data / "chats"):
        with pytest.raises(FolderError, match="data folder"):
            check_folder(str(inside), data)
    assert check_folder(str(site), data) == str(site.resolve())


def test_folder_on_create_and_patch(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    folder = str(tmp_path.resolve())
    made = client.post("/api/chats", json={"work_dir": str(tmp_path / ".")}).json()
    assert made["work_dir"] == folder
    assert client.get(f"/api/chats/{made['id']}").json()["work_dir"] == folder

    r = client.post("/api/chats", json={"temporary": True, "work_dir": folder})
    assert r.status_code == 422 and "temporary" in r.json()["detail"]
    temp = client.post("/api/chats", json={"temporary": True}).json()
    r = client.patch(f"/api/chats/{temp['id']}", json={"work_dir": folder})
    assert r.status_code == 422

    r = client.patch(f"/api/chats/{made['id']}", json={"work_dir": "relative/path"})
    assert r.status_code == 422 and "full path" in r.json()["detail"]
    assert client.get(f"/api/chats/{made['id']}").json()["work_dir"] == folder
    # Other changes leave it alone; null or "" clears it.
    assert client.patch(f"/api/chats/{made['id']}", json={"pinned": True}).json()["work_dir"]
    for clear in (None, ""):
        client.patch(f"/api/chats/{made['id']}", json={"work_dir": folder})
        r = client.patch(f"/api/chats/{made['id']}", json={"work_dir": clear})
        assert r.json()["work_dir"] is None

    assert client.post("/api/folders/check", json={"path": folder}).json() == {"path": folder}
    r = client.post("/api/folders/check", json={"path": str(tmp_path / "nope")})
    assert r.status_code == 422 and "no folder" in r.json()["detail"]


def test_export_keeps_the_folder_and_import_drops_it(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    made = client.post("/api/chats", json={"work_dir": str(tmp_path)}).json()
    exported = client.get("/api/export").json()
    (c,) = [c for c in exported["chats"] if c["id"] == made["id"]]
    assert c["work_dir"] == str(tmp_path.resolve())
    client.delete(f"/api/chats/{made['id']}")
    # A backup can come from anywhere: it doesn't get to point a chat at a folder.
    assert client.post("/api/import", json=exported).status_code == 200
    assert client.get(f"/api/chats/{made['id']}").json()["work_dir"] is None


def test_guidance_says_where_files_are(tmp_path: Path) -> None:
    tools = [rp.TOOL]
    plain = tool_guidance(tools, keeps_files=True)
    assert "uploads/ of the working directory" in plain and "stay for later runs" in plain
    uploads = tmp_path / "chat" / "uploads"
    text = tool_guidance(tools, keeps_files=True, work_dir=tmp_path, uploads=uploads)
    assert "working in a folder" in text
    assert f"attached to the chat are in the folder {uploads.as_posix()}" in text
    # Without attachments there's no full path at all, which would have the user's name in it.
    none = tool_guidance(tools, work_dir=tmp_path, uploads=uploads, has_uploads=False)
    assert "working in a folder" in none and tmp_path.name not in none
    assert "uploads/ of the working directory" not in text
    # Without run_python the model can't reach the folder, so it isn't told about it.
    assert "working in a folder" not in tool_guidance([], work_dir=tmp_path)


async def test_python_works_in_the_folder(tmp_path: Path) -> None:
    work, own = tmp_path / "project", tmp_path / "chat"
    work.mkdir()
    (work / "data.csv").write_text("1,2,3")
    ctx = ToolContext(
        http=None,  # type: ignore[arg-type]
        settings={},
        folder=own,
        work_dir=work,
        uploads=[("ignored.txt", "text/plain", b"x")],
    )
    code = (
        "import os, pathlib\n"
        "pathlib.Path('out.txt').write_text(open('data.csv').read())\n"
        "print(os.getcwd())"
    )
    r = await rp.run({"code": code}, ctx)
    assert r.ok, r.text
    assert os.path.normcase(r.meta["stdout"]) == os.path.normcase(str(work))
    assert (work / "out.txt").read_text() == "1,2,3"
    # Nothing goes into the chat's own folder, and the folder gets no uploads/ of its own.
    assert not own.exists() and not (work / "uploads").exists()


async def test_python_imports_the_folder_modules(tmp_path: Path) -> None:
    (tmp_path / "inventory.py").write_text("def stock():\n    return 3\n")
    ctx = ToolContext(http=None, settings={}, work_dir=tmp_path)  # type: ignore[arg-type]
    r = await rp.run({"code": "from inventory import stock\nstock()"}, ctx)
    assert r.ok and r.meta["result"] == "3", r.text


async def test_python_says_when_the_folder_is_gone(tmp_path: Path) -> None:
    ctx = ToolContext(http=None, settings={}, work_dir=tmp_path / "gone")  # type: ignore[arg-type]
    r = await rp.run({"code": "1"}, ctx)
    assert not r.ok and "isn't there anymore" in r.text


def test_image_scan_skips_packages_and_stops_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "logo.png").write_bytes(b"png")
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "photo.png").write_bytes(b"png")
    (tmp_path / "chart.png").write_bytes(b"png")
    # In a folder the user picked, uploads/ is just another folder.
    assert {p.name for p in rp.image_files(tmp_path, chat_folder=False)} == {
        "chart.png",
        "photo.png",
    }
    assert {p.name for p in rp.image_files(tmp_path)} == {"chart.png"}
    monkeypatch.setattr(rp, "MAX_SCANNED_FILES", 0)
    assert rp.image_files(tmp_path) == {}


def test_run_python_in_the_folder_through_a_reply(
    client: TestClient,  # noqa: F811
    llm,  # noqa: F811
    chat: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    client.put("/api/settings", json={"tools_enabled": {"run_python": True}})
    llm.reply(*call_chunks(("c1", "run_python", {"code": "open('hi.txt', 'w').write('hi')"})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "write hi.txt")
    answer(client, chat["id"], "c1")
    t.join(10)
    assert (tmp_path / "hi.txt").read_text() == "hi"
    system = llm.requests[0]["messages"][0]["content"]
    assert "working in a folder" in system
    assert tmp_path.name not in json.dumps(llm.requests)


def test_the_folder_prompt_fits_the_tools(tmp_path: Path) -> None:
    from yudus_chat.tools import files as ft

    both = tool_guidance([rp.TOOL, *ft.TOOLS], work_dir=tmp_path, uploads=tmp_path / "UPLOADS")
    headings = [line for line in both.splitlines() if line.startswith("# ")]
    assert headings == [
        "# Working in a folder",
        "# Doing the task",
        "# Using the file tools",
        "# Writing code",
        "# Checking your work",
        "# Being accurate",
        "# Writing to the user",
    ]
    assert "Don't use run_python to read, search or change files" in both
    assert f"attached to the chat are in the folder {(tmp_path / 'UPLOADS').as_posix()}" in both

    files_only = tool_guidance(ft.TOOLS, work_dir=tmp_path)
    assert "# Checking your work" not in files_only and "run_python" not in files_only

    python_only = tool_guidance([rp.TOOL], work_dir=tmp_path)
    assert "# Using the file tools" not in python_only and "# Checking your work" in python_only

    # A chat without a folder keeps the one short paragraph.
    assert "\n" not in tool_guidance([rp.TOOL, *ft.TOOLS])


def test_open_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "data").mkdir()
    with TestClient(create_app(static_dir=None, data_dir=tmp_path / "data")) as c:
        _open_folder(c, tmp_path, monkeypatch)


def _open_folder(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    shown: list[Path] = []
    monkeypatch.setattr("yudus_chat.routes.chats.show_folder", shown.append)
    site = tmp_path / "site"
    site.mkdir()
    picked = client.post("/api/chats", json={"work_dir": str(site)}).json()["id"]
    own = client.post("/api/chats", json={}).json()["id"]
    temp = client.post("/api/chats", json={"temporary": True}).json()["id"]

    # From another computer the window would open where nobody sees it.
    assert client.post(f"/api/chats/{own}/open-folder").status_code == 403
    monkeypatch.setattr("yudus_chat.routes.chats._same_computer", lambda _: True)

    assert client.post(f"/api/chats/{picked}/open-folder").status_code == 204
    assert client.post(f"/api/chats/{own}/open-folder").status_code == 204
    assert shown[0] == site.resolve()
    assert shown[1].name == "workspace" and shown[1].is_dir()  # made if it wasn't there

    assert client.post(f"/api/chats/{temp}/open-folder").status_code == 422
    assert client.post("/api/chats/nope/open-folder").status_code == 404
    site.rmdir()
    r = client.post(f"/api/chats/{picked}/open-folder")
    assert r.status_code == 404 and "no folder" in r.json()["detail"]
    assert len(shown) == 2

    def fail(_: Path) -> None:
        raise OSError("no file manager")

    monkeypatch.setattr("yudus_chat.routes.chats.show_folder", fail)
    r = client.post(f"/api/chats/{own}/open-folder")
    assert r.status_code == 500 and "no file manager" in r.json()["detail"]
