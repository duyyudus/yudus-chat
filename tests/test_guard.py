"""The access guard: Host / Origin checks against other websites, and the LAN token."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yudus_chat import desktop, main
from yudus_chat.main import create_app

LOCAL = "http://127.0.0.1:8765"
TOKEN = "t0ken-for-the-tests-1234"


@pytest.fixture
def spa(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html><title>spa</title>")
    return tmp_path


def client(static: Path | None = None, token: str | None = None, base: str = LOCAL) -> TestClient:
    return TestClient(create_app(static_dir=static, token=token), base_url=base)


@pytest.mark.parametrize("base", [LOCAL, "http://localhost:8765", "http://[::1]:8765"])
def test_loopback_names_pass(base: str) -> None:
    assert client(base=base).get("/api/health").status_code == 200


def test_rebinding_host_is_refused(spa: Path) -> None:
    # A page whose name was rebound to 127.0.0.1: same origin to the browser, wrong Host to us.
    c = client(spa, base="http://evil.example:8765")
    res = c.post("/api/settings", json={}, headers={"Origin": "http://evil.example:8765"})
    assert res.status_code == 421
    assert res.json()["detail"].startswith("This address isn't allowed")
    page = c.get("/")
    assert page.status_code == 421 and "text/html" in page.headers["content-type"]
    # A LAN address is refused too until a token is set.
    assert client(base="http://192.168.1.20:8765").get("/api/health").status_code == 421


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "file://", "http://10.0.0.5"])
def test_cross_site_origin_is_refused(origin: str) -> None:
    res = client().post("/api/mcp-servers", json={}, headers={"Origin": origin})
    assert res.status_code == 403
    assert res.json() == {"detail": "Requests from other sites aren't allowed."}


def test_another_sites_pictures_and_links_get_nothing_from_the_api(spa: Path) -> None:
    # Without an Origin: <img>, <script>, a link. Pages of the preview send the same.
    c = client(spa)
    assert c.get("/api/health", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    for site in ("same-origin", "none"):
        assert c.get("/api/health", headers={"Sec-Fetch-Site": site}).status_code == 200
    # A link elsewhere may still open the app.
    assert c.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


@pytest.mark.parametrize("origin", [LOCAL, "http://localhost:5173"])  # same origin; Vite dev proxy
def test_local_origins_pass(origin: str) -> None:
    assert client().get("/api/health", headers={"Origin": origin}).status_code == 200


def test_token_signs_in_with_a_cookie(spa: Path) -> None:
    c = client(spa, TOKEN, base="http://192.168.1.20:8765")
    assert c.get("/api/health").status_code == 401
    assert c.get("/").status_code == 401
    assert c.get("/?token=wrong", follow_redirects=False).status_code == 401

    res = c.get("/chat/abc?token=" + TOKEN + "&x=1", follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == "/chat/abc?x=1"
    set_cookie = res.headers["set-cookie"]
    assert "HttpOnly" in set_cookie and "SameSite=Strict" in set_cookie
    # The client keeps the cookie from here on.
    assert c.get("/api/health").status_code == 200
    assert c.get("/chat/abc").text.startswith("<!doctype html>")


def test_token_as_bearer_header() -> None:
    c = client(token=TOKEN, base="http://myhost.lan:8765")
    assert c.get("/api/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert c.get("/api/health", headers={"Authorization": "Bearer nope"}).status_code == 401
    # The token doesn't excuse a request from another site.
    res = c.get(
        "/api/health",
        headers={"Authorization": f"Bearer {TOKEN}", "Origin": "https://evil.example"},
    )
    assert res.status_code == 403


def test_token_needed_on_loopback_too() -> None:
    assert client(token=TOKEN).get("/api/health").status_code == 401


def test_cli_requires_a_token_beyond_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(main.TOKEN_ENV, raising=False)
    served: list[dict] = []
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **k: served.append(k))
    args = ["--data-dir", str(tmp_path)]

    with pytest.raises(SystemExit):
        main.cli(["--host", "0.0.0.0", *args])
    assert "set an access token" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main.cli(["--host", "0.0.0.0", "--token", "short", *args])

    main.cli(["--host", "0.0.0.0", "--token", "new", *args])
    out = capsys.readouterr().out
    assert "http://127.0.0.1:8765/?token=" in out
    assert len(out.split("?token=")[1].split()[0]) >= 16

    monkeypatch.setenv(main.TOKEN_ENV, TOKEN)
    main.cli(["--host", "0.0.0.0", *args])
    assert f"/?token={TOKEN}" in capsys.readouterr().out

    monkeypatch.delenv(main.TOKEN_ENV)
    main.cli(args)  # loopback needs none
    assert "token" not in capsys.readouterr().out
    assert [k["host"] for k in served] == ["0.0.0.0", "0.0.0.0", "127.0.0.1"]


def test_desktop_passes_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    server, thread, base = desktop.start_server(
        create_app(static_dir=None, token=TOKEN), "127.0.0.1", 0
    )
    try:
        assert not desktop._is_yudus(base)
        assert desktop._is_yudus(base, TOKEN)
        assert desktop.DesktopApi(base, TOKEN)._headers == {"Authorization": f"Bearer {TOKEN}"}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
