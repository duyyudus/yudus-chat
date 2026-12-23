"""The preview pane's files (routes/preview.py) and how the guard lets them through."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yudus_chat.main import create_app
from yudus_chat.routes import preview
from yudus_chat.routes.preview import list_files, newest

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
TOKEN = "t0ken-for-the-tests-1234"


@pytest.fixture
def site(tmp_path: Path) -> Path:
    root = tmp_path / "site"
    (root / "css").mkdir(parents=True)
    (root / "index.html").write_bytes(b"<link rel=stylesheet href=css/style.css><h1>Hi</h1>")
    (root / "css" / "style.css").write_bytes(b"h1 { color: red }")
    (root / "app.js").write_bytes(b"console.log(1)")
    (root / "notes.md").write_bytes(b"# Notes\n")
    (root / "logo.png").write_bytes(PNG)
    (root / "data.bin").write_bytes(b"\0\1\2\3")
    (root / "docs").mkdir()
    (tmp_path / "secret.txt").write_bytes(b"outside")
    return root


def _client(token: str | None = None, base: str = "http://testserver") -> TestClient:
    return TestClient(create_app(static_dir=None, token=token), base_url=base)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with _client() as c:
        yield c


def _chat(client: TestClient, folder: Path | None, **headers: str) -> str:
    ep = client.post(
        "/api/endpoints", json={"name": "L", "base_url": "http://127.0.0.1:9/v1"}, headers=headers
    ).json()
    chat = client.post(
        "/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}, headers=headers
    ).json()
    if folder is not None:
        client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(folder)}, headers=headers)
    return chat["id"]


def _info(client: TestClient, chat_id: str, path: str, **headers: str):
    return client.get(f"/api/chats/{chat_id}/preview", params={"path": path}, headers=headers)


def test_what_each_file_is(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    kinds = {
        p: _info(client, cid, p).json()["kind"]
        for p in ["index.html", "notes.md", "logo.png", "app.js", "css/style.css", "data.bin"]
    }
    assert kinds == {
        "index.html": "html",
        "notes.md": "markdown",
        "logo.png": "image",
        "app.js": "text",
        "css/style.css": "text",
        "data.bin": "other",
    }
    info = _info(client, cid, "css/style.css").json()
    assert info["path"] == "css/style.css" and info["size"] == 17
    assert info["url"].startswith(f"/preview/{cid}/") and info["url"].endswith("/css/style.css")
    # A folder means its index.html; an absolute path inside the folder works too.
    assert _info(client, cid, ".").json()["path"] == "index.html"
    assert _info(client, cid, str(site / "notes.md")).json()["path"] == "notes.md"


def test_only_files_in_the_folder(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    for path in ["../secret.txt", str(site.parent / "secret.txt"), "missing.html", "docs"]:
        assert _info(client, cid, path).status_code == 404, path
    assert "outside the chat's folder" in _info(client, cid, "../secret.txt").json()["detail"]
    assert _info(client, _chat(client, None), "index.html").status_code == 404
    assert _info(client, "nope", "index.html").status_code == 404


def test_files_are_served_sandboxed(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    url = _info(client, cid, "index.html").json()["url"]
    res = client.get(url)
    assert res.status_code == 200 and res.content.startswith(b"<link")
    h = res.headers
    assert h["content-type"].startswith("text/html")
    assert h["content-security-policy"] == "sandbox allow-scripts allow-forms allow-modals"
    assert h["x-content-type-options"] == "nosniff"
    assert h["access-control-allow-origin"] == "*"
    assert h["referrer-policy"] == "no-referrer"
    # Relative links resolve beside the page, with the right types.
    base = url.rsplit("/", 1)[0]
    css = client.get(f"{base}/css/style.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert client.get(f"{base}/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get(f"{base}/logo.png").headers["content-type"] == "image/png"
    # Not with another key, nor out of the folder.
    wrong = url.replace(url.split("/")[3], "0" * 32)
    assert client.get(wrong).status_code == 404
    assert client.get(f"{base}/..%2Fsecret.txt").status_code == 404
    assert client.get(f"{base}/%2E%2E/secret.txt").status_code == 404
    # The key is for one chat.
    other = _chat(client, site)
    assert client.get(url.replace(cid, other)).status_code == 404


def test_pages_can_fetch_their_files_but_not_the_api(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    url = _info(client, cid, "index.html").json()["url"]
    # A sandboxed page's own requests carry Origin: null.
    assert client.get(url, headers={"Origin": "null"}).status_code == 200
    assert client.get("/api/chats", headers={"Origin": "null"}).status_code == 403
    assert _info(client, cid, "index.html", Origin="null").status_code == 403
    # Another site still can't.
    assert client.get(url, headers={"Origin": "https://evil.example"}).status_code == 403


def test_with_a_token_the_key_is_enough(site: Path) -> None:
    lan = "http://192.168.1.20:8765"
    with _client(TOKEN, base=lan) as c:
        auth = {"Authorization": f"Bearer {TOKEN}"}
        cid = _chat(c, site, **auth)
        url = _info(c, cid, "index.html", **auth).json()["url"]
        assert _info(c, cid, "index.html").status_code == 401
        # No cookie: a sandboxed frame doesn't send one.
        assert c.get(url).status_code == 200
        assert c.get(url.replace(url.split("/")[3], "0" * 32)).status_code == 404


def test_a_page_changes_when_its_files_do(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    before = _info(client, cid, "index.html").json()["mtime"]
    css = site / "css" / "style.css"
    later = before + 5_000_000_000
    os.utime(css, ns=(later, later))
    assert _info(client, cid, "index.html").json()["mtime"] == later
    # Other files only for themselves.
    assert _info(client, cid, "notes.md").json()["mtime"] < later


def test_newest_stops_early(tmp_path: Path) -> None:
    for i in range(5):
        f = tmp_path / f"{i}.txt"
        f.write_bytes(b"x")
        os.utime(f, ns=(i * 10**9, i * 10**9))
    assert newest(tmp_path) == 4 * 10**9
    assert newest(tmp_path / "missing") == 0


def test_the_folders_files_for_the_picker(client: TestClient, site: Path) -> None:
    (site / ".gitignore").write_bytes(b"*.bin\n")
    (site / "node_modules" / "x").mkdir(parents=True)
    (site / "node_modules" / "x" / "index.js").write_bytes(b"")
    cid = _chat(client, site)
    res = client.get(f"/api/chats/{cid}/files").json()
    assert res == {
        "files": [
            ".gitignore",
            "app.js",
            "css/style.css",
            "index.html",
            "logo.png",
            "notes.md",
        ],
        "truncated": False,
    }
    assert client.get(f"/api/chats/{_chat(client, None)}/files").status_code == 404
    assert client.get("/api/chats/nope/files").status_code == 404


def test_the_picker_list_stops(site: Path) -> None:
    res = list_files(str(site), None, 3)
    assert res == {"files": ["app.js", "css/style.css", "data.bin"], "truncated": True}


def test_the_size_check_comes_before_the_pages_scripts() -> None:
    check = f"<script>{preview.SIZED}</script>".encode()
    for start, rest in (
        (b"<!DOCTYPE html>\n<html lang='en'>\n<head>", b"<meta charset=utf-8><script>1</script>"),
        (b"<!doctype html>", b"<header>x</header>"),
        (b"\xef\xbb\xbf", b"<p>x"),
    ):
        assert preview._with_scripts(start + rest).startswith(start + check + rest)
