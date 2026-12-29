"""The preview pane's files (routes/preview.py) and how the guard lets them through."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from yudus_chat.atomic import _beside
from yudus_chat.main import create_app
from yudus_chat.routes import preview
from yudus_chat.routes.preview import list_files, near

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


def test_what_isnt_a_file(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    for path in ["missing.html", "docs", str(site.parent), str(site.parent / "missing.txt")]:
        assert _info(client, cid, path).status_code == 404, path
    assert _info(client, _chat(client, None), "index.html").status_code == 404
    assert _info(client, "nope", "index.html").status_code == 404


def test_files_outside_the_folder(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    away = site.parent / "my files"
    away.mkdir()
    (away / "page.html").write_bytes(b"<script>1</script>")
    (away / "notes.md").write_bytes(b"# Notes")
    (away / "README").write_bytes(b"no extension")
    (away / "export.reg").write_bytes("Windows".encode("utf-16"))
    (away / "data.bin").write_bytes(b"\0\1\2")
    (away / "big.html").write_bytes(b"x" * (preview.MAX_TEXT + 1))
    kinds = {p.name: _info(client, cid, f'"{p}"').json()["kind"] for p in away.iterdir()}
    assert kinds == {
        "page.html": "text",
        "notes.md": "markdown",
        "README": "text",
        "export.reg": "text",
        "data.bin": "other",
        "big.html": "other",
    }
    info = _info(client, cid, "../my files/README").json()
    assert info["path"] == Path(os.path.realpath(away / "README")).as_posix()
    assert client.get(info["url"]).content == b"no extension"
    # HTML from elsewhere never runs, also not in a tab of its own.
    (away / "pic.svg").write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    for name in ("page.html", "big.html", "pic.svg"):
        url = _info(client, cid, str(away / name)).json()["url"]
        res = client.get(url, headers={"Accept": "text/html"})
        assert res.headers["content-type"].startswith("text/plain") or name == "pic.svg"
        assert res.headers["content-security-policy"] == "sandbox"  # no scripts
        assert res.content == (away / name).read_bytes()


def test_a_key_opens_nothing_else_outside(client: TestClient, site: Path) -> None:
    cid, other = _chat(client, site), _chat(client, site)
    secret = site.parent / "secret.txt"
    (site.parent / "more.txt").write_bytes(b"more")
    one = _info(client, cid, str(secret)).json()["url"]
    assert client.get(one).content == b"outside"
    inside = _info(client, cid, "index.html").json()["url"]
    own, folders = one.split("/")[3], inside.split("/")[3]
    assert own != folders
    # The folder's key, which its pages know, opens no file outside; a file's opens only that one.
    assert client.get(one.replace(own, folders)).status_code == 404
    assert client.get(one.replace("secret.txt", "more.txt")).status_code == 404
    assert client.get(inside.replace(folders, own)).status_code == 404
    assert client.get(one.replace(cid, other)).status_code == 404


def test_the_apps_own_data_stays_closed(site: Path) -> None:
    data = site.parent / "data"
    data.mkdir()
    app = create_app(static_dir=None, data_dir=data)
    with TestClient(app, base_url="http://localhost") as c:
        (data / "private.txt").write_bytes(b"x")
        res = _info(c, _chat(c, site), str(data / "private.txt"))
        assert res.status_code == 404 and "off limits" in res.json()["detail"]


def test_a_file_that_cant_be_read(
    client: TestClient, site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ["locked", "a.txt", "a.pdf", "a.png", "a.html"]
    cid = _chat(client, site)
    urls = {}
    for name in names:
        (site.parent / name).write_bytes(b"x")
        urls[name] = _info(client, cid, str(site.parent / name)).json()["url"]
    urls["index.html"] = _info(client, cid, "index.html").json()["url"]

    fails: list[type[OSError]] = [PermissionError]
    really = Path.open

    def denied(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name in urls:
            raise fails[0](13, "no", str(path))
        return really(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    monkeypatch.setattr(preview.time, "sleep", lambda _: None)
    for error, status in ((PermissionError, 403), (FileNotFoundError, 404)):
        fails[0] = error
        for name, url in urls.items():
            path = name if name == "index.html" else str(site.parent / name)
            res = _info(client, cid, path)
            assert res.status_code == status and "can't be read" in res.json()["detail"], name
            assert client.get(url).status_code == status, name
            assert client.get(url, params={"view": 1}).status_code == status, name


def test_a_file_locked_for_a_moment(site: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    really, left = Path.open, [2]

    def busy(path: Path, *args: Any, **kwargs: Any) -> Any:
        if left[0]:
            left[0] -= 1
            raise PermissionError(13, "busy", str(path))
        return really(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", busy)
    assert preview._head(site / "notes.md") == b"# Notes\n"


def test_quotes_in_a_name(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    for folder in (site, site.parent):
        (folder / "bob").write_bytes(b"without")
        (folder / "bob'").write_bytes(b"with")
        for given in (str(folder / "bob'"), f'"{folder / "bob'"}"'):
            info = _info(client, cid, given).json()
            assert client.get(info["url"]).content == b"with"


def test_a_files_key_stays_for_one_file(client: TestClient, site: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "page.html").write_bytes(b"<script>1</script>")
    cid = _chat(client, site)
    url = _info(client, cid, str(other / "page.html")).json()["url"]
    client.patch(f"/api/chats/{cid}", json={"work_dir": str(other)})
    res = client.get(url, headers={"Accept": "text/html"})
    assert res.headers["content-type"].startswith("text/plain")
    assert res.content == b"<script>1</script>"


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

    def version(name: str) -> str:
        said = _info(client, cid, name).json()["version"]
        assert isinstance(said, str)
        return said

    before, notes = version("index.html"), version("notes.md")
    assert version("index.html") == before
    css = site / "css" / "style.css"
    later = time.time_ns() + 5_000_000_000
    os.utime(css, ns=(later, later))
    assert version("index.html") != before
    # Other files only for themselves.
    assert version("notes.md") == notes
    # Another file in its place, as programs save: also with the same size and time.
    at = (site / "notes.md").stat()
    other = site / "other"
    other.write_bytes(b"z" * at.st_size)
    os.utime(other, ns=(at.st_atime_ns, at.st_mtime_ns))
    other.replace(site / "notes.md")
    assert (site / "notes.md").stat().st_mtime_ns == at.st_mtime_ns
    assert version("notes.md") != notes


def test_a_page_changes_when_a_file_near_it_goes_or_comes(client: TestClient, site: Path) -> None:
    cid = _chat(client, site)
    css = site / "css" / "style.css"
    os.utime(css, ns=(10**18, 10**18))  # older than the page

    def version() -> str:
        return _info(client, cid, "index.html").json()["version"]

    seen = [version()]
    assert version() == seen[0]

    def another() -> None:
        now = version()
        assert now not in seen and version() == now
        seen.append(now)

    kept = site.parent / "kept.css"
    css.replace(kept)
    another()
    kept.replace(css)
    assert version() == seen[0]  # just as it was
    css.rename(css.with_name("other.css"))
    another()
    # Another file in its place, with the same size and time.
    css.with_name("other.css").rename(css)
    kept.write_bytes(b"z" * css.stat().st_size)
    os.utime(kept, ns=(10**18, 10**18))
    kept.replace(css)
    another()
    # What the app has beside a file for a moment while it writes.
    tmp = _beside(css)
    tmp.write_bytes(b"x")
    assert version() == seen[-1]


def test_what_is_near_a_page_stops_early(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    for name in ("a/1.txt", "a/2.txt", "b.css", "c.js"):
        (tmp_path / name).write_bytes(b"x")
    few, all_ = near(tmp_path, 3), near(tmp_path)
    (tmp_path / "a" / "2.txt").write_bytes(b"xy")
    assert near(tmp_path, 3) == few and near(tmp_path) != all_
    (tmp_path / "c.js").write_bytes(b"xy")  # beside the page: counts before what is below
    assert near(tmp_path, 3) != few
    assert near(tmp_path / "missing") == near(tmp_path / "missing")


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


def test_a_file_of_the_folder_before_is_never_another_one(
    client: TestClient, site: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "index.html").write_text("another")
    cid = _chat(client, site)
    url = f"/api/chats/{cid}/preview"
    in_site = {"path": "index.html", "folder": client.get(f"/api/chats/{cid}").json()["work_dir"]}
    info = client.get(url, params=in_site).json()
    assert client.get(info["url"]).status_code == 200
    client.patch(f"/api/chats/{cid}", json={"work_dir": str(other)})
    refused = client.get(url, params=in_site)
    assert refused.status_code == 409 and str(site) in refused.json()["detail"]
    files = f"/api/chats/{cid}/files"
    assert client.get(files, params={"folder": in_site["folder"]}).status_code == 409
    assert client.get(info["url"]).status_code == 404  # a page that is still open
    own = client.get(url, params={"path": "index.html", "folder": ""})
    assert own.status_code == 409 and "the chat's own folder" in own.json()["detail"]
    assert client.get(url, params={"path": "index.html"}).json()["path"] == "index.html"
