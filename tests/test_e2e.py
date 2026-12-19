"""One pass through the real app: built frontend, backend, fake model server, real browser.

    uv run --group e2e pytest -m e2e

Build the frontend first. Uses the installed Edge; set E2E_BROWSER=chrome for Chrome.
"""

import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from yudus_chat import desktop, main
from yudus_chat.tools import web_search as ws

pytestmark = pytest.mark.e2e


class FakeModel(BaseHTTPRequestHandler):
    """Searches the web for the first question, then answers from the result."""

    def _send(self, kind: str, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            self._send("application/json", b'{"data": [{"id": "fake-model"}]}')
        else:
            self._send("application/json", b"{}", 404)

    def do_POST(self) -> None:
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if not req.get("stream"):
            answer = {"choices": [{"message": {"content": "Tea origins"}}]}
            self._send("application/json", json.dumps(answer).encode())
            return
        delta: dict[str, Any]
        if req["messages"][-1]["role"] == "tool":
            delta, reason = {"content": "Tea comes from **China** [1]."}, "stop"
        else:
            fn = {"name": "web_search", "arguments": '{"query": "origin of tea"}'}
            delta = {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": fn}]}
            reason = "tool_calls"
        chunks = [{"delta": delta}, {"delta": {}, "finish_reason": reason}]
        body = "".join(f"data: {json.dumps({'choices': [c]})}\n\n" for c in chunks)
        self._send("text/event-stream", (body + "data: [DONE]\n\n").encode())

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def base_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    if not (main.STATIC_DIR / "index.html").is_file():
        pytest.skip("build the frontend first: npm run build in frontend/")

    async def search(query: str, settings: dict) -> list[dict]:
        return [{"title": "Tea history", "url": "https://tea.example/origin", "snippet": "China"}]

    monkeypatch.setattr(ws, "search", search)
    model = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    backend = desktop.open_backend(
        lambda: main.create_app(data_dir=tmp_path), "127.0.0.1", 0, tmp_path
    )
    try:
        httpx.post(
            f"{backend.base_url}/api/endpoints",
            json={"name": "Fake", "base_url": f"http://127.0.0.1:{model.server_port}"},
        ).raise_for_status()
        yield backend.base_url
    finally:
        backend.stop()
        model.shutdown()
        model.server_close()


def test_ask_search_answer_and_reload(base_url: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.environ.get("E2E_BROWSER", "msedge"))
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base_url)
        expect(page.get_by_text("1 model detected")).to_be_visible()
        if page.get_by_role("button", name="Choose a model").count():
            page.get_by_role("button", name="Choose a model").click()
            page.get_by_role("option", name="fake-model").click()

        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        reply = page.get_by_role("article")
        expect(reply).to_contain_text("Tea comes from China")
        expect(reply).to_contain_text("origin of tea")  # the search card
        expect(reply.locator('a[href="https://tea.example/origin"]').first).to_be_attached()
        expect(page.get_by_role("navigation")).to_contain_text("Tea origins")  # the title

        page.reload()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        assert errors == []
        browser.close()
