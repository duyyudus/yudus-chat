from collections.abc import Iterator

import pytest

from yudus_chat import guard


@pytest.fixture(autouse=True)
def _allow_testclient_host(request: pytest.FixtureRequest) -> Iterator[None]:
    """TestClient sends `Host: testserver`; let it through everywhere but the guard's own tests."""
    if request.module.__name__.endswith("test_guard"):
        yield
        return
    guard.LOOPBACK_HOSTS.add("testserver")
    try:
        yield
    finally:
        guard.LOOPBACK_HOSTS.discard("testserver")


@pytest.fixture(autouse=True)
def _browser_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replies are given the browser tools whether or not this computer has a browser."""
    monkeypatch.setattr("yudus_chat.routes.chats.find_browser", lambda: "browser")
