"""One pass through the real app: built frontend, backend, fake model server, real browser.

    uv run --group e2e pytest -m e2e

Build the frontend first. Uses the installed Edge; set E2E_BROWSER=chrome for Chrome.
"""

import json
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from yudus_chat import desktop, main
from yudus_chat.tools import web_search as ws

pytestmark = pytest.mark.e2e


class FakeModel(BaseHTTPRequestHandler):
    """Searches the web for a question, then answers from the result. Asked to be "slow", it
    reads the prompt for a while first, as llama.cpp reports it."""

    models = tuple({"id": i, "owned_by": "llamacpp"} for i in ("fake-model", "other-model"))

    def _send(self, kind: str, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            self._send("application/json", json.dumps({"data": self.models}).encode())
        else:
            self._send("application/json", b"{}", 404)

    def do_POST(self) -> None:
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if not req.get("stream"):
            answer = {"choices": [{"message": {"content": "Tea origins"}}]}
            self._send("application/json", json.dumps(answer).encode())
            return
        if "slow" in str(req["messages"][-1]["content"]):
            self._slow()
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

    def _slow(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for i in range(1, 11):
            progress = {"total": 1000, "cache": 0, "processed": i * 100, "time_ms": i}
            self._chunk({"choices": [], "prompt_progress": progress})
            time.sleep(0.6)
        self._chunk({"choices": [{"delta": {"content": "Slow **done**."}}]})
        self.wfile.write(b"data: [DONE]\n\n")

    def _chunk(self, chunk: dict[str, Any]) -> None:
        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.flush()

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


@contextmanager
def open_app(base_url: str, init_script: str = "") -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.environ.get("E2E_BROWSER", "msedge"))
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        if init_script:
            page.add_init_script(init_script)
        page.goto(base_url)
        yield page
        assert errors == []
        browser.close()


def test_ask_search_answer_and_reload(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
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


# Stands in for the system: which notifications were shown, and whether the window is in front.
DESKTOP = """
window.shown = []; window.copied = []; window.inFront = true;
window.Notification = class {
  static permission = "granted";
  static requestPermission = async () => "granted";
  constructor(title, opts) { window.shown.push([title, opts.body]); }
};
document.hasFocus = () => window.inFront;
navigator.clipboard.writeText = async (t) => { window.copied.push(t); };
"""


def test_conveniences(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url, DESKTOP) as page:
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name="Settings").click()
        page.get_by_role("button", name="Appearance & data").click()
        page.get_by_role("switch", name="Notify when a reply is ready").click()
        nav.get_by_role("button", name="Settings").click()

        # How much of the prompt was read; a notification, since the window isn't in front.
        box = page.get_by_role("textbox", name="Message")
        box.fill("slow question")
        page.evaluate("window.inFront = false")
        box.press("Enter")
        expect(page.get_by_text("Reading the prompt · ")).to_be_visible(timeout=8000)
        reply = page.get_by_role("article")
        expect(reply).to_contain_text("Slow done.", timeout=15000)
        page.wait_for_function("window.shown.length > 0")
        assert page.evaluate("window.shown[0][0]") == "Reply ready"
        assert page.title().startswith("● Reply ready")
        page.evaluate("window.inFront = true; window.dispatchEvent(new Event('focus'))")
        assert page.title() == "Yudus Chat"

        reply.get_by_role("button", name="Copy reply as plain text").click()
        reply.get_by_role("button", name="Copy reply", exact=True).click()
        assert page.evaluate("window.copied") == ["Slow done.", "Slow **done**."]

        # Another model for this reply only. Leaving meanwhile: a dot once it's ready.
        reply.get_by_role("button", name="Regenerate with another model").click()
        page.get_by_role("option", name="other-model").click()
        expect(reply).to_have_attribute("aria-busy", "true")
        nav.get_by_role("button", name="New chat").click()
        expect(nav.get_by_role("img", name="Writing a reply")).to_be_visible()
        expect(nav.get_by_role("img", name="New reply")).to_be_visible(timeout=15000)
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        expect(nav.get_by_role("img", name="New reply")).to_have_count(0)
        expect(reply).to_contain_text("other-model")
        expect(reply).to_contain_text("2 / 2")
        expect(page.locator("header")).to_contain_text("fake-model")

        # Ctrl+Up edits the last message, but only from an empty message box.
        box.fill("draft")
        box.press("Control+ArrowUp")
        editor = page.get_by_role("textbox", name="Edit message")
        expect(editor).to_have_count(0)
        box.fill("")
        box.press("Control+ArrowUp")
        expect(editor).to_have_value("slow question")
        editor.press("Escape")
        expect(box).to_be_focused()

        page.get_by_role("button", name="Chat options").click()
        page.get_by_role("menuitem", name="Pin").click()
        expect(nav.get_by_role("heading", name="Pinned")).to_be_visible()
        if path := os.environ.get("E2E_SCREENSHOT"):
            reply.get_by_role("button", name="Regenerate with another model").click()
            page.screenshot(path=path)
