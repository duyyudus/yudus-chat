from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yudus_chat import __version__, build_info
from yudus_chat.main import create_app


@pytest.fixture
def spa_dir(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "assets" / "app.js").write_text("console.log('hi')")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    return tmp_path


def test_health() -> None:
    client = TestClient(create_app(static_dir=None))
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__, "build": build_info.build()}


def test_api_only_without_build(tmp_path: Path) -> None:
    client = TestClient(create_app(static_dir=tmp_path))
    assert client.get("/").status_code == 404


def test_serves_spa(spa_dir: Path) -> None:
    client = TestClient(create_app(static_dir=spa_dir))
    assert "root" in client.get("/").text
    assert client.get("/assets/app.js").text == "console.log('hi')"
    assert client.get("/favicon.svg").text == "<svg/>"


def test_client_routes_fall_back_to_index(spa_dir: Path) -> None:
    client = TestClient(create_app(static_dir=spa_dir))
    r = client.get("/chat/abc123")
    assert r.status_code == 200
    assert "root" in r.text


def test_unknown_api_path_is_404_not_index(spa_dir: Path) -> None:
    client = TestClient(create_app(static_dir=spa_dir))
    r = client.get("/api/nope")
    assert r.status_code == 404
    assert r.json() == {"detail": "Not found"}


def test_no_path_traversal(spa_dir: Path) -> None:
    (spa_dir.parent / "secret.txt").write_text("secret")
    client = TestClient(create_app(static_dir=spa_dir))
    r = client.get("/..%2Fsecret.txt")
    assert "secret" not in r.text
