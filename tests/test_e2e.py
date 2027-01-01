"""One pass through the real app: built frontend, backend, fake model server, real browser.

    uv run --group e2e pytest -m e2e

Build the frontend first. Uses the installed Edge; set E2E_BROWSER=chrome for Chrome.
"""

import asyncio
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import Workbook
from PIL import Image

from test_tools import make_pdf, unasked
from yudus_chat import __version__, desktop, main, workspace
from yudus_chat.browser.session import ChatBrowser, Download
from yudus_chat.chat_files import ChatFiles
from yudus_chat.chat_store import Chats, default_permissions
from yudus_chat.routes import chats as chat_routes
from yudus_chat.tools import browser as browser_tools
from yudus_chat.tools import files as files_tool
from yudus_chat.tools import web_search as ws
from yudus_chat.tools.registry import Preview, ToolResult

pytestmark = pytest.mark.e2e


# Stands in for a plot, so the test needs no matplotlib.
CHART = """s = '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"><circle/></svg>'
open("chart.svg", "w").write(s)"""


WIDGET = """<label>Years <input type="range" id="years" min="1" max="30" value="10"></label>
<p id="sum"></p><div id="bars"></div>
<script>
  const years = document.getElementById("years");
  let themes = 0;
  function show() {
    document.getElementById("sum").textContent = `After ${years.value} years: ${years.value * 5}`;
    document.getElementById("bars").style.height = years.value * 10 + "px";
  }
  years.oninput = show;
  addEventListener("themechange", () => (document.body.dataset.themes = ++themes));
  show();
</script>"""


WIDE_TABLE = """| Topic | First | Second | Third | Fourth |
|---|---|---|---|---|
| Organisers | {0} | {0} | {0} | {1} |
| **{1}** | {0} | {0} | {0} | short |
""".format(
    "Internationalisation of telecommunications", "backend/yudus_chat/tools/web_search_engines.py"
)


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
        asked = str(req["messages"][-1]["content"])
        if "<passage>" in asked or "This is a side chat" in asked:
            asked = asked.rsplit("\n\n", 1)[-1]  # what the user typed, after the app's words
        if "slow" in asked:
            self._slow()
            return
        delta: dict[str, Any]
        said = str(req["messages"])
        side = "<passage>" in said or "This is a side chat" in said
        if req["messages"][-1]["role"] == "tool":
            text = "It means **Yunnan** [2]." if side else "Tea comes from **China** [1]."
            if "wide table" in said:
                text = WIDE_TABLE
            if "shows the widget" in req["messages"][-1]["content"]:
                text = "Drag the slider."
            if "chart.svg" in req["messages"][-1]["content"]:
                text = "Here it is:\n\n![My chart](chart.svg)\n\nIt went up."
            delta, reason = {"content": text}, "stop"
        elif "[From the app: your report" in asked:
            delta, reason = {"content": "# Teas\n\nThere are six."}, "stop"
        elif "briefing" in asked:
            job = {"description": "Write it", "prompt": "Teas?", "save_to": "notes/teas.md"}
            calls = [("list_files", {}), ("task", job)]
            delta = {
                "tool_calls": [
                    {
                        "index": i,
                        "id": f"b{i}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for i, (name, args) in enumerate(calls)
                ]
            }
            reason = "tool_calls"
        elif "widget" in asked:
            page = WIDGET
            if "tall" in asked:
                page = (
                    f'<div style="min-height: 100vh">{WIDGET}<form><input id="name"></form></div>'
                )
            # By other names, as loose models do: the reply must show it all the same.
            args = json.dumps({"name": "Savings", "code": page})
            fn = {"name": "widget", "arguments": args}
            delta = {"tool_calls": [{"index": 0, "id": "w1", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "chart" in asked:
            fn = {"name": "run_python", "arguments": json.dumps({"code": CHART})}
            delta = {"tool_calls": [{"index": 0, "id": "c3", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "note" in asked:
            text = f"note {len(req['messages'])}\n"
            args = json.dumps({"path": "notes.txt", "content": text})
            fn = {"name": "write_file", "arguments": args}
            delta = {"tool_calls": [{"index": 0, "id": "c5", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "press" in asked:
            args = '{"steps": [{"action": "press", "text": "Enter"}]}'
            fn = {"name": "browser_act", "arguments": args}
            delta = {"tool_calls": [{"index": 0, "id": "c6", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "timer" in asked:
            code = "import time; time.sleep(8)"
            fn = {"name": "run_python", "arguments": json.dumps({"code": code})}
            delta = {"tool_calls": [{"index": 0, "id": "c4", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "python" in asked:
            fn = {"name": "run_python", "arguments": '{"code": "print(1)"}'}
            delta = {"tool_calls": [{"index": 0, "id": "c2", "type": "function", "function": fn}]}
            reason = "tool_calls"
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

    async def search(query: str, settings: dict, http: httpx.AsyncClient) -> ws.Found:
        return ws.Found(
            [{"title": "Tea history", "url": "https://tea.example/origin", "snippet": "China"}]
        )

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
    from playwright.sync_api import expect, sync_playwright

    expect.set_options(timeout=15_000)  # 5 seconds is too short with several tests at a time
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
        took = reply.get_by_text(re.compile(r"^\d+\.\ds$")).last  # after the search's own
        expect(took).to_be_visible()
        shown = took.inner_text()

        page.reload()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(took).to_have_text(shown)


def test_a_helpers_report_is_saved(base_url: str, tmp_path: Path) -> None:
    """It asks first, then shows the file: that one only, though a listing ran beside it."""
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        if page.get_by_role("button", name="Choose a model").count():
            page.get_by_role("button", name="Choose a model").click()
            page.get_by_role("option", name="fake-model").click()
        page.get_by_role("textbox", name="Message").fill("a briefing")
        page.keyboard.press("Enter")
        expect(page.get_by_text("save its report as notes/teas.md?")).to_be_visible()
        if to := os.environ.get("E2E_SHOTS"):
            page.screenshot(path=f"{to}/asks.png")
        page.get_by_role("button", name="Run", exact=True).click()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        files = page.get_by_role("list", name="Files made").get_by_role("listitem")
        expect(files).to_have_count(1)
        expect(files).to_contain_text("notes/teas.md")
        if to:
            page.screenshot(path=f"{to}/saved.png")
        files.get_by_role("button", name="Open notes/teas.md").click()
        expect(page.get_by_text("There are six.").first).to_be_visible()


def test_wide_table(base_url: str) -> None:
    """A table that doesn't fit keeps its first column in view and fades where it goes on."""
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        if page.get_by_role("button", name="Choose a model").count():
            page.get_by_role("button", name="Choose a model").click()
            page.get_by_role("option", name="fake-model").click()
        page.get_by_role("textbox", name="Message").fill("a wide table")
        page.keyboard.press("Enter")
        table = page.locator(".reply table")
        expect(table).to_be_visible()

        page.set_viewport_size({"width": 1280, "height": 720})
        expect(table).not_to_have_attribute("data-more", "")
        page.set_viewport_size({"width": 700, "height": 720})
        expect(table).to_have_attribute("data-more", "")
        expect(table).to_have_attribute("data-pinned", "")

        cell = table.get_by_role("cell", name="Organisers")
        before = cell.bounding_box()
        table.evaluate("t => t.parentElement.scrollLeft = 1e6")
        expect(table).not_to_have_attribute("data-more", "")
        expect(table).to_have_attribute("data-scrolled", "")
        after = cell.bounding_box()
        assert before and after and abs(before["x"] - after["x"]) < 2

        # Long names wrap, bold ones too, and are still copied as they were.
        name = "backend/yudus_chat/tools/web_search_engines.py"
        for r, c in ((1, 4), (2, 0)):
            assert table.evaluate(f"t => t.rows[{r}].cells[{c}].innerText") == name
            assert table.evaluate(f"t => t.rows[{r}].cells[{c}].offsetWidth") < 250

        # Full screen: the pinned column is flush with the box, so nothing shows left of it.
        page.get_by_role("button", name="View fullscreen").click()
        full = page.locator("[data-streamdown=table-fullscreen] table")
        expect(full).to_have_attribute("data-pinned", "")
        expect(full).to_have_attribute("data-more", "")
        full.evaluate("t => t.parentElement.scrollLeft = 60")
        expect(full).to_have_attribute("data-scrolled", "")
        gap = """t => t.rows[1].cells[0].getBoundingClientRect().left
            - t.parentElement.getBoundingClientRect().left"""
        assert abs(full.evaluate(gap)) < 2
        head = full.evaluate("t => getComputedStyle(t.tHead).backgroundColor")
        assert "/" not in head and "rgba" not in head  # rows pass under it
        assert full.evaluate("t => getComputedStyle(t.rows[1].cells[1]).verticalAlign") == "top"
        full.evaluate("t => t.parentElement.scrollLeft = 1e6")
        expect(full).not_to_have_attribute("data-more", "")
        page.keyboard.press("Escape")

        # Too narrow for a pinned column.
        page.set_viewport_size({"width": 480, "height": 720})
        expect(table).not_to_have_attribute("data-pinned", "")


def test_fork_from_a_reply(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        if page.get_by_role("button", name="Choose a model").count():
            page.get_by_role("button", name="Choose a model").click()
            page.get_by_role("option", name="fake-model").click()
        box = page.get_by_role("textbox", name="Message")
        nav = page.get_by_role("navigation")
        replies = page.get_by_role("article")
        for n, text in enumerate(("Where is tea from?", "And who drank it?"), 1):
            box.fill(text)
            box.press("Enter")
            expect(replies).to_have_count(n)
            expect(replies.last).to_contain_text("Tea comes from China")
        expect(nav).to_contain_text("Tea origins")
        first = page.url

        replies.first.get_by_role("button", name="Fork into a new chat").click()
        expect(nav).to_contain_text("Tea origins (fork)")
        expect(replies).to_have_count(1)
        expect(page.get_by_text("Where is tea from?")).to_be_visible()
        assert page.url != first
        if shot := os.environ.get("E2E_SHOT"):
            page.screenshot(path=shot)
        box.fill("What about coffee?")
        box.press("Enter")
        expect(replies).to_have_count(2)

        page.goto(first)
        expect(replies).to_have_count(2)
        expect(page.get_by_text("And who drank it?")).to_be_visible()
        expect(page.get_by_text("What about coffee?")).to_have_count(0)

        # A temporary chat isn't saved, so it has no forks.
        nav.get_by_role("button", name="New chat").first.click()
        page.get_by_role("button", name="Temporary chat").click()
        box.fill("Tea?")
        box.press("Enter")
        expect(replies.last).to_contain_text("Tea comes from China")
        expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Fork into a new chat")).to_have_count(0)


def test_navigation_rail(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        if page.get_by_role("button", name="Choose a model").count():
            page.get_by_role("button", name="Choose a model").click()
            page.get_by_role("option", name="fake-model").click()
        box = page.get_by_role("textbox", name="Message")
        replies = page.get_by_role("article")
        rail = page.get_by_role("toolbar", name="Your messages in this chat")
        ticks = rail.get_by_role("button")
        card = page.locator("[data-rail-card]")
        asked = [f"Question {n} about tea?" for n in range(1, 6)]
        for n, text in enumerate(asked, 1):
            box.fill(text)
            box.press("Enter")
            expect(replies).to_have_count(n)
            expect(replies.last).to_contain_text("Tea comes from China")
            expect(rail).to_have_count(int(n > 1))  # nothing to navigate with one
        expect(page.get_by_role("button", name="Regenerate", exact=True).last).to_be_visible()
        expect(ticks).to_have_count(5)
        expect(ticks.last).to_have_attribute("aria-current", "true")

        ticks.first.hover()
        expect(card).to_contain_text(asked[0])
        expect(card).to_contain_text("Tea comes from China [1].")
        if shot := os.environ.get("E2E_SHOT"):
            page.wait_for_timeout(300)
            page.screenshot(path=shot)
        first = page.locator("[data-message-id]").first
        expect(first).not_to_be_in_viewport()
        ticks.first.click()
        expect(first).to_be_in_viewport()
        expect(ticks.first).to_have_attribute("aria-current", "true")

        # The pointer can go over to the card. The bookmark is saved with the chat.
        card.get_by_role("button", name="Bookmark this message").click()
        expect(card.get_by_role("button", name="Remove bookmark")).to_be_visible()
        expect(ticks.first).to_have_accessible_name(f"Go to: {asked[0]} (bookmarked)")
        box.hover()
        expect(card).to_have_count(0)
        page.reload()
        expect(ticks.first).to_have_accessible_name(f"Go to: {asked[0]} (bookmarked)")

        # By keyboard: one stop for Tab, the arrows from there.
        ticks.last.focus()
        page.keyboard.press("ArrowUp")
        expect(card).to_contain_text(asked[3])
        page.keyboard.press("Home")
        expect(card).to_contain_text(asked[0])
        page.keyboard.press("Enter")
        expect(page.locator("[data-message-id]").first).to_be_in_viewport()
        page.keyboard.press("Escape")
        expect(card).to_have_count(0)
        # The focus stays where it was, and shows, though another message is read.
        page.keyboard.press("End")
        page.keyboard.press("ArrowUp")
        page.keyboard.press("Escape")
        expect(ticks.first).to_have_attribute("aria-current", "true")
        expect(ticks.nth(3)).to_be_focused()
        expect(ticks.nth(3).locator("span")).to_have_css("outline-style", "solid")
        page.keyboard.press("ArrowUp")
        expect(ticks.nth(2)).to_be_focused()
        expect(card).to_contain_text(asked[2])
        # Esc on the card's button, which goes with it: back to the tick.
        page.keyboard.press("Tab")
        expect(card.get_by_role("button", name="Bookmark this message")).to_be_focused()
        page.keyboard.press("Escape")
        expect(card).to_have_count(0)
        expect(ticks.nth(2)).to_be_focused()
        box.focus()
        expect(card).to_have_count(0)

        # A bookmark that isn't saved goes back, and the card says so.
        page.route("**/bookmark", lambda route: route.fulfill(status=500, body="{}"))
        ticks.nth(1).hover()
        card.get_by_role("button", name="Bookmark this message").click()
        expect(card.get_by_role("alert")).to_have_text("The bookmark couldn't be saved")
        expect(ticks.nth(1)).to_have_accessible_name(f"Go to: {asked[1]}")
        box.hover()
        expect(card).to_have_count(0)

        # Too many for the window: the rail scrolls, and keeps to the one that is read.
        page.set_viewport_size({"width": 1000, "height": 330})
        page.get_by_role("button", name="Jump to latest").click()
        expect(ticks.last).to_have_attribute("aria-current", "true")
        expect(ticks.last).to_be_in_viewport()
        # Scrolled under the pointer: the card is of the tick that is there now.
        ticks.last.hover()
        expect(card).to_contain_text(asked[4])
        page.mouse.wheel(0, -200)
        expect(card).not_to_contain_text(asked[4])
        # Or none, if only the space at the end of the rail is there; and it stays scrolled.
        page.mouse.wheel(0, 200)
        expect(card).to_contain_text(asked[4])
        at = rail.bounding_box()
        page.mouse.move(at["x"] + 12, at["y"] + 8)
        expect(card).not_to_contain_text(asked[4])
        page.mouse.wheel(0, -200)
        expect(card).to_have_count(0)
        page.wait_for_timeout(300)
        assert rail.evaluate("e => e.scrollTop") == 0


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


def test_color_themes(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url, DESKTOP) as page:
        body = page.locator("body")
        # Chosen before there were themes: the mode stays, in the default colors.
        page.evaluate(
            "localStorage.setItem('yudus.appearance',"
            " JSON.stringify({state: {theme: 'light'}, version: 0}))"
        )
        page.reload()
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name="Settings").click()
        page.get_by_role("button", name="Appearance & data").click()
        themes = page.get_by_role("radiogroup", name="Theme")
        modes = page.get_by_role("radiogroup", name="Mode")
        expect(themes.get_by_role("radio", name="Ayu")).to_be_checked()
        expect(modes.get_by_role("radio", name="Light")).to_be_checked()
        expect(body).to_have_css("background-color", "rgb(252, 252, 252)")

        themes.get_by_role("radio", name="Claude").click()
        expect(body).to_have_css("background-color", "rgb(244, 244, 241)")
        themes.get_by_role("radio", name="Ayu").click()
        modes.get_by_role("radio", name="Dark").click()
        expect(body).to_have_css("background-color", "rgb(16, 20, 28)")
        modes.get_by_role("radio", name="System").click()
        page.emulate_media(color_scheme="light")
        expect(body).to_have_css("background-color", "rgb(252, 252, 252)")
        page.emulate_media(color_scheme="dark")
        expect(body).to_have_css("background-color", "rgb(16, 20, 28)")

        # Set by index.html already, before the app's own script runs.
        page.route("**/assets/*.js", lambda route: route.abort())
        page.reload()
        expect(body).to_have_css("background-color", "rgb(16, 20, 28)")


def test_conveniences(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url, DESKTOP) as page:
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name="Settings").click()
        expect(page.get_by_text(f"v{__version__}")).to_be_visible()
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
        page.get_by_role("menuitem", name="Inspect prompt").click()
        dialog = page.get_by_role("dialog", name="Prompt")
        expect(dialog).to_contain_text("as sent to other-model")
        expect(dialog.locator("pre").last).to_have_text("slow question")
        # Open, the list of tools still shows what each one in it is.
        dialog.locator("summary", has_text="Tools (").click()
        first = dialog.locator("details details").first
        expect(first.locator("summary > span").nth(1)).to_be_visible()
        first.locator("summary").click()
        expect(first.locator("summary > span").nth(1)).to_be_hidden()
        # Leaving the chat closes it for good.
        page.go_back()
        expect(dialog).to_have_count(0)
        page.go_forward()
        expect(page.get_by_role("button", name="Chat options")).to_be_visible()
        expect(reply).to_be_visible()
        expect(dialog).to_have_count(0)

        page.get_by_role("button", name="Chat options").click()
        page.get_by_role("menuitem", name="Pin").click()
        expect(nav.get_by_role("heading", name="Pinned")).to_be_visible()
        if path := os.environ.get("E2E_SCREENSHOT"):
            reply.get_by_role("button", name="Regenerate with another model").click()
            page.screenshot(path=path)


def test_a_reply_that_was_seen_to_end_is_not_new(base_url: str) -> None:
    """The chat list may still say that it is being written when the user leaves the chat."""
    from playwright.sync_api import expect

    late = True

    def chats(route: Any) -> None:
        if route.request.method != "GET":
            route.continue_()
            return
        rows = httpx.get(f"{base_url}/api/chats").json()
        for row in rows if late else []:
            [*_, reply] = httpx.get(f"{base_url}/api/chats/{row['id']}").json()["messages"]
            row |= {"generating": True, "generating_id": reply["id"]}
        route.fulfill(json=rows)

    with open_app(base_url) as page:
        page.route(re.compile(r"/api/chats(\?.*)?$"), chats)
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        nav = page.get_by_role("navigation")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(nav).to_contain_text("Tea origins")
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        nav.get_by_role("button", name="New chat").first.click()
        writing = nav.get_by_role("img", name="Writing a reply")
        expect(writing).to_be_visible()
        late = False
        expect(writing).to_have_count(0)
        page.wait_for_timeout(500)
        expect(nav.get_by_role("img", name="New reply")).to_have_count(0)


def test_attach_documents(base_url: str) -> None:
    from playwright.sync_api import expect

    def pick(name: str, data: bytes) -> None:
        file = {"name": name, "mimeType": "application/pdf", "buffer": data}
        page.locator("input[type=file]").set_input_files(file)

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        pick("scan.pdf", make_pdf(""))
        # The model gets pictures of a scan's pages.
        expect(page.get_by_text("scan.pdf: no text, probably a scan")).to_be_visible()
        page.get_by_role("button", name="Remove scan.pdf").click()

        pick("tea.pdf", make_pdf("Tea comes from Yunnan"))
        files = page.get_by_role("list", name="Attached files")
        expect(files).to_contain_text("tea.pdf")
        expect(files).to_contain_text("tokens")
        expect(page.get_by_role("alert")).to_have_count(0)
        if path := os.environ.get("E2E_PDF_SCREENSHOT"):
            page.screenshot(path=path)
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where is it from?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        chip = page.get_by_role("link", name=re.compile("tea.pdf"))
        stored = httpx.get(base_url + chip.get_attribute("href"))
        assert stored.text == "[PDF page 1 of 1]\nTea comes from Yunnan"

        book = Workbook()
        book.active["B2"] = "Oolong"
        out = io.BytesIO()
        book.save(out)
        pick("teas.xlsx", out.getvalue())
        expect(files).to_contain_text("teas.xlsx")
        pick("teas.xls", b"\xd0\xcf\x11\xe0")
        expect(page.get_by_role("alert")).to_contain_text("Save it as .xlsx")


def test_documents_in_the_preview_pane(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    folder = tmp_path_factory.mktemp("work")  # not in the app's data folder
    (folder / "two.pdf").write_bytes(make_pdf("Tea", "Coffee"))
    book = Workbook()
    book.active.append(["Tea", 3])
    book.create_sheet("Stock").append(["Oolong", "<script>alert(1)</script>"])
    book.save(folder / "teas.xlsx")
    (folder / "site.html").write_text("<p>Hello</p>")
    api = f"{base_url}/api"
    endpoint = httpx.get(f"{api}/endpoints").json()[0]["id"]
    chat = httpx.post(
        f"{api}/chats", json={"endpoint_id": endpoint, "model_id": "fake-model"}
    ).json()["id"]
    httpx.patch(f"{api}/chats/{chat}", json={"work_dir": str(folder)}).raise_for_status()

    with open_app(f"{base_url}/chat/{chat}") as page:
        expect(page.get_by_role("button", name=ADD)).to_be_visible()

        def show(name: str, button: str | None) -> Any:
            if button:
                page.get_by_role("button", name=button).click()
            page.get_by_label("File name").fill(name)
            page.get_by_role("option", name=name).click()
            return page.frame_locator(f'iframe[title="{name}"]')

        frame = show("teas.xlsx", "Open a file in the preview")
        expect(frame.get_by_role("cell", name="Tea")).to_be_visible()
        frame.get_by_text("Stock").click()  # sheets switch without a script
        expect(frame.get_by_role("cell", name="Oolong")).to_be_visible()
        expect(frame.get_by_role("cell", name="Tea")).to_be_hidden()

        page.keyboard.press("Control+p")  # the keys go to the document, which was clicked last
        frame = show("two.pdf", None)
        expect(frame.get_by_role("img")).to_have_count(2)
        # The page's picture got through its own policy.
        expect(frame.get_by_role("img", name="Page 1")).to_have_js_property("complete", True)
        assert frame.get_by_role("img", name="Page 1").evaluate("i => i.naturalWidth") > 100
        frame.get_by_role("img", name="Page 1").click()
        page.keyboard.press("Control+p")
        frame = show("site.html", None)
        frame.get_by_text("Hello").click()
        page.keyboard.press("Control+p")
        expect(page.get_by_label("File name")).to_be_focused()

        # Any file on the computer, by its full path as Explorer copies it.
        away = tmp_path_factory.mktemp("away") / "old notes.txt"
        away.write_bytes("Café au lait".encode("cp1252"))
        page.get_by_label("File name").fill(f'"{away}"')
        page.keyboard.press("Enter")
        expect(page.get_by_text("Café au lait")).to_be_visible()

        # A page in the folder can't have the app look up files. (A picture's address is refused
        # the same way, but the browser doesn't say with what status.)
        (folder / "asks.html").write_text(
            f"<iframe src='/api/chats/{chat}/preview?path=site.html'></iframe>"
        )
        page.keyboard.press("Control+p")
        with page.expect_response(lambda r: "/preview?path=site.html" in r.url) as asked:
            show("asks.html", None)
        assert asked.value.status == 403


def test_a_widget_in_the_reply(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Show me a widget")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Drag the slider.")
        widget = page.locator("section[aria-label=Savings]")
        outer = widget.locator("iframe")
        inside = outer.content_frame.locator("iframe").content_frame
        expect(inside.get_by_text("After 10 years: 50")).to_be_visible()

        # As tall as what is in it, also when that changes.
        def height() -> float:
            return outer.bounding_box()["height"]

        until(page, lambda: 150 < height() < 230)
        slider = inside.get_by_role("slider")
        slider.fill("20")
        until(page, lambda: 250 < height() < 330)

        # What the user set stays: with the card open, in the large view, in other colors.
        page.get_by_role("button", name="Made a widget").click()
        expect(page.locator("pre", has_text="themechange")).to_be_visible()
        widget.get_by_role("button", name="Enlarge the widget").click()
        large = page.get_by_role("dialog", name="Savings")
        assert large.bounding_box() == {"x": 0, "y": 0, **page.viewport_size}
        slider.fill("28")  # it grows while it is large, and the room in the chat stays
        assert 290 < widget.locator("..").bounding_box()["height"] < 380
        reached = set()
        for _ in range(8):  # Tab never leaves it, and gets to every button
            page.keyboard.press("Tab")
            assert widget.evaluate("w => w.contains(document.activeElement)")
            reached.add(page.evaluate("document.activeElement.ariaLabel"))
        assert {"Start the widget over", "Save the widget as a file"} <= reached
        slider.focus()
        page.keyboard.press("Escape")  # the key goes to the widget
        expect(large).to_have_count(0)
        until(page, lambda: 330 < height() < 410)
        slider.fill("20")
        until(page, lambda: 250 < height() < 330)
        color = "getComputedStyle(document.documentElement).backgroundColor"
        before = inside.locator("body").evaluate(color)
        page.evaluate("document.documentElement.dataset.theme = 'light'")
        expect(inside.locator("body")).to_have_attribute("data-themes", "1")
        assert inside.locator("body").evaluate(color) != before
        expect(inside.get_by_text("After 20 years: 100")).to_be_visible()

        with page.expect_download() as saved:
            widget.get_by_role("button", name="Save the widget as a file").click()
        assert saved.value.suggested_filename == "savings.html"
        assert WIDGET in Path(saved.value.path()).read_text(encoding="utf-8")

        # As a script's error arrives; a real one would count as the app's here.
        failed = "dispatchEvent(new ErrorEvent('error', {message: 'years is not defined'}))"
        inside.locator("body").evaluate(failed)
        expect(widget.get_by_role("alert")).to_contain_text("years is not defined")
        if path := os.environ.get("E2E_WIDGET_SCREENSHOT"):
            page.screenshot(path=path)
        widget.get_by_role("button", name="Start the widget over").click()
        expect(inside.get_by_text("After 10 years: 50")).to_be_visible()
        expect(widget.get_by_role("alert")).to_have_count(0)

        page.reload()
        expect(inside.get_by_text("After 10 years: 50")).to_be_visible()


def test_a_widget_as_tall_as_its_frame_does_not_grow_for_ever(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Show me a tall widget")
        box.press("Enter")
        widget = page.locator("section[aria-label=Savings]")
        outer = widget.locator("iframe")
        inside = outer.content_frame.locator("iframe").content_frame
        expect(inside.get_by_role("slider")).to_be_visible()
        page.wait_for_timeout(1500)
        assert outer.bounding_box()["height"] < 500
        # Enter in a form sends nothing, and isn't an error.
        inside.locator("#name").press("Enter")
        page.wait_for_timeout(300)
        expect(widget.get_by_role("alert")).to_have_count(0)
        expect(inside.get_by_role("slider")).to_be_visible()
        # Nor by being large for a while.
        for _ in range(2):
            before = outer.bounding_box()["height"]
            widget.get_by_role("button", name="Enlarge the widget").click()
            until(page, lambda: outer.bounding_box()["height"] > 600)
            page.wait_for_timeout(300)
            widget.get_by_role("button", name="Close the large view").click()
            page.wait_for_timeout(1000)
            assert outer.bounding_box()["height"] == before
        # What really is in it still counts.
        inside.locator("#bars").evaluate("b => (b.style.height = '700px')")
        until(page, lambda: 750 < outer.bounding_box()["height"] < 1000)

        # One without it that grows and shrinks smoothly is never cut off.
        box.fill("Show me a widget")
        box.press("Enter")
        outer = widget.nth(1).locator("iframe")
        smooth = outer.content_frame.locator("iframe").content_frame
        expect(smooth.get_by_role("slider")).to_be_visible()
        bars = smooth.locator("#bars")
        fits = "() => document.documentElement.scrollHeight <= innerHeight"
        for to in (600, 100, 437):
            bars.evaluate(
                "(b, to) => { b.style.transition = 'height .4s linear'; "
                "b.style.height = to + 'px' }",
                to,
            )
            page.wait_for_timeout(1300)
            assert smooth.locator("body").evaluate(fits), to
            assert to < outer.bounding_box()["height"] < to + 130


def test_a_widget_reaches_nothing(base_url: str) -> None:
    """Neither the app nor another server, whatever its scripts try."""
    from playwright.sync_api import expect

    asked: list[str] = []

    class Outside(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(200)
            self.send_header("access-control-allow-origin", "*")
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Outside)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{server.server_port}"
    add = "(tag, more) => document.body.append(Object.assign(document.createElement(tag), more))"
    ways = {
        "fetch": f"fetch('{at}/fetch').catch(() => 0)",
        "app": f"fetch('{base_url}/api/chats').catch(() => 0)",
        "beacon": f"navigator.sendBeacon('{at}/beacon')",
        "image": f"new Image().src = '{at}/image'",
        "script": f"({add})('script', {{src: '{at}/script'}})",
        "style": f"({add})('link', {{rel: 'stylesheet', href: '{at}/style'}})",
        "frame": f"({add})('iframe', {{src: '{at}/frame'}})",
        "form": f"({add})('form', {{action: '{at}/form', id: 'f'}}); f.submit()",
        "popup": f"open('{at}/popup')",
        "itself": f"location.href = '{at}/itself'",
        "refresh": f"document.head.innerHTML += '<meta http-equiv=refresh content=\"0;{at}/r\">'",
        "link": f"({add})('a', {{href: '{at}/link', id: 'l'}}); l.click()",
        "around": f"parent.location.href = '{at}/around'",
        "top": f"top.location.href = '{at}/top'",
        "in a frame": f"({add})('iframe', {{srcdoc: '<script>location = \"{at}/in\"</script>'}})",
    }
    try:
        with open_app(base_url) as page:
            expect(page.get_by_text("2 models detected")).to_be_visible()
            box = page.get_by_role("textbox", name="Message")
            box.fill("Show me a widget")
            box.press("Enter")
            widget = page.locator("section[aria-label=Savings]")
            inside = widget.locator("iframe").content_frame.locator("iframe").content_frame
            expect(inside.get_by_role("slider")).to_be_visible()
            # The probe works: from the app itself the server is reached.
            page.evaluate(f"fetch('{at}/probe')")
            until(page, lambda: asked == ["/probe"])
            sent: list[str] = []
            page.on("response", lambda r: sent.append(r.url))
            for name, way in ways.items():
                expect(inside.get_by_role("slider")).to_be_visible()
                inside.locator("body").evaluate(
                    f"() => setTimeout(() => {{ try {{ {way} }} catch {{}} }})"
                )
                page.wait_for_timeout(300)
                assert asked == ["/probe"], name
                widget.get_by_role("button", name="Start the widget over").click()
            assert not [u for u in sent if "/api/chats" in u and "/messages" not in u]
            hidden = "() => { try { return !parent.parent.document } catch { return true } }"
            assert inside.locator("body").evaluate(hidden)
            assert page.url.startswith(base_url)
    finally:
        server.shutdown()
        server.server_close()


def test_quote(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        reply = page.get_by_role("article")
        expect(reply).to_contain_text("Tea comes from China")

        # It goes after what is typed, and the caret after it.
        box.fill("Hm.")
        button = page.get_by_role("button", name="Quote", exact=True)
        reply.get_by_text("China", exact=True).dblclick()
        button.click()
        expect(button).to_have_count(0)
        expect(box).to_be_focused()
        expect(box).to_have_value("Hm.\n\n> China\n\n")
        page.keyboard.type("Which part?")
        if path := os.environ.get("E2E_QUOTE_SCREENSHOT"):
            reply.get_by_text("China", exact=True).dblclick()
            expect(button).to_be_visible()
            page.screenshot(path=path)
        box.press("Enter")

        # Sent in the same chat, with the quote set apart.
        expect(reply).to_have_count(2)
        expect(page.locator(".user-bubble").last.locator("blockquote")).to_have_text("China")
        expect(page.locator(".user-bubble").last).to_contain_text("Which part?")
        expect(box).to_have_value("")
        expect(page.get_by_role("dialog")).to_have_count(0)
        if path := os.environ.get("E2E_QUOTE_SCREENSHOT"):
            page.screenshot(path=path.replace(".png", "-sent.png"))


def test_side_question(base_url: str) -> None:
    from playwright.sync_api import expect

    body = {"tools_enabled": {"run_python": True}}
    httpx.put(f"{base_url}/api/settings", json=body).raise_for_status()
    with open_app(base_url) as page:
        side_chats_top_right(page)
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        reply = page.get_by_role("article")
        expect(reply).to_contain_text("Tea comes from China")

        button = page.get_by_role("button", name="Ask side question")
        expect(button).to_have_count(0)
        reply.get_by_text("China", exact=True).dblclick()
        button.click()
        popup = page.get_by_role("dialog", name="Side question")
        expect(popup.get_by_label("Selected text")).to_have_text("China")
        expect(button).to_have_count(0)

        # A chat of its own, tools included.
        ask = popup.get_by_role("textbox", name="Message")
        expect(ask).to_be_focused()
        ask.fill("Which part?")
        ask.press("Enter")
        answer = popup.get_by_role("article")
        expect(answer).to_contain_text("It means Yunnan")
        expect(answer).to_contain_text("origin of tea")  # the search card
        expect(answer.locator("a.citation")).to_have_text("2")  # numbered on from the chat's

        # Tools that ask first do so in the popup. The menus fit in it, and Esc closes just them.
        menu = open_tools(popup)
        inside(popup, menu)
        python = menu.get_by_role("menuitemcheckbox", name=re.compile("run_python"))
        expect(python).to_be_checked()
        # It reads the chat's files; what it is refused isn't offered.
        names = menu.get_by_role("menuitemcheckbox")
        expect(names.filter(has_text="read_file")).to_have_count(1)
        expect(names.filter(has_text=re.compile("write_file|browser_open"))).to_have_count(0)
        page.keyboard.press("Escape")
        expect(popup.get_by_role("button", name=ADD)).to_be_focused()
        expect(menu).to_have_count(0)
        ask.fill("Check it with python")
        ask.press("Enter")
        popup.get_by_role("button", name="Skip").click()
        expect(answer).to_have_count(2)
        expect(answer.last).to_contain_text("Skipped")
        expect(answer.last).to_contain_text("It means Yunnan")
        expect(page.locator("main").get_by_role("article")).to_have_count(1)
        if path := os.environ.get("E2E_SIDE_SCREENSHOT"):
            page.screenshot(path=path)

        # Regenerate with another model; edit the question: Esc leaves the popup open.
        answer.last.get_by_role("button", name="Regenerate with another model").click()
        inside(popup, popup.get_by_role("listbox"))
        popup.get_by_role("option", name="other-model").click()
        popup.get_by_role("button", name="Skip").click()
        expect(answer.last).to_contain_text("2 / 2")
        ask.press("Control+ArrowUp")
        editor = popup.get_by_role("textbox", name="Edit message")
        expect(editor).to_have_value("Check it with python")
        editor.press("Escape")
        expect(ask).to_be_focused()
        popup.get_by_role("button", name="Side question settings").click()
        inside(popup, popup.get_by_role("complementary", name="Chat settings"))
        popup.get_by_role("button", name="Close chat settings").click()

        # Moved by its title bar.
        before = popup.bounding_box()
        page.mouse.move(before["x"] + 60, before["y"] + 20)
        page.mouse.down()
        page.mouse.move(before["x"] - 20, before["y"] + 70)
        page.mouse.up()
        after = popup.bounding_box()
        assert (round(before["x"] - after["x"]), round(after["y"] - before["y"])) == (80, 50)

        # Resized by its bottom left corner: the one opposite stays, and it stops at the edges.
        def drag_corner(dx: float, dy: float) -> dict[str, float]:
            b = popup.bounding_box()
            x, y = b["x"] + 6, b["y"] + b["height"] - 6
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + dx, y + dy, steps=4)
            page.mouse.up()
            now = popup.bounding_box()
            assert round(now["x"] + now["width"]) == round(b["x"] + b["width"])
            assert round(now["y"]) == round(b["y"])
            return now

        small = drag_corner(100, -60)
        assert (round(small["width"]), round(small["height"])) == (420, 500)
        assert round(drag_corner(400, 0)["width"]) == 320
        pane = page.locator("[data-chat-pane]").bounding_box()
        big = drag_corner(-1000, 400)
        assert round(big["x"] - pane["x"]) == 8
        assert round(big["y"] + big["height"]) == round(pane["y"] + pane["height"]) - 8
        after = drag_corner(300, -50)
        if path := os.environ.get("E2E_RESIZE_SCREENSHOT"):
            page.screenshot(path=path)

        # Another chat doesn't show it; back in this one it's as it was left.
        nav = page.get_by_role("navigation")
        ask.fill("And then")
        nav.get_by_role("button", name="New chat").click()
        expect(popup).to_have_count(0)
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        expect(answer).to_have_count(2)
        expect(ask).to_have_value("And then")
        assert popup.bounding_box() == after

        reply = page.locator("main").get_by_role("article")
        ask.press("Escape")
        expect(popup).to_have_count(0)
        expect(box).to_be_focused()
        page.reload()
        expect(reply).to_contain_text("Tea comes from China")
        expect(page.get_by_text("Yunnan")).to_have_count(0)


def test_side_chat_from_a_reply(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        side_chats_top_right(page)
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        reply = page.locator("main").get_by_role("article")
        expect(reply).to_contain_text("Tea comes from China")
        button = reply.get_by_role("button", name="Side chat")
        button.click()
        popup = page.get_by_role("dialog", name="Side chat")
        expect(popup.get_by_text("Goes on from: Tea comes from China")).to_be_visible()
        expect(popup.get_by_label("Selected text")).to_have_count(0)
        ask = popup.get_by_role("textbox", name="Message")
        expect(ask).to_be_focused()
        ask.fill("Which part?")
        ask.press("Enter")
        answer = popup.get_by_role("article")
        expect(answer).to_contain_text("It means Yunnan")
        # No side chat of a side chat.
        expect(answer.get_by_role("button", name="Copy reply", exact=True)).to_be_visible()
        expect(answer.get_by_role("button", name="Side chat")).to_have_count(0)
        if path := os.environ.get("E2E_SIDE_SCREENSHOT"):
            page.screenshot(path=path)

        # Another one opens beside it, in front, with a discussion of its own.
        button.click()
        expect(popup).to_have_count(2)
        first, second = popup.nth(0), popup.nth(1)
        expect(second.get_by_role("textbox", name="Message")).to_be_focused()
        assert in_front(first, second) == 1
        second.get_by_role("textbox", name="Message").fill("And where else?")
        page.keyboard.press("Enter")
        expect(second.get_by_role("article")).to_contain_text("It means Yunnan")
        expect(first.get_by_role("article")).to_have_count(1)
        expect(first.get_by_text("Which part?")).to_have_count(2)  # also in the title bar
        if path := os.environ.get("E2E_SIDES_SCREENSHOT"):
            page.screenshot(path=path)

        # A click on what shows of the other brings it to the front. Esc closes only that one.
        a, b = first.bounding_box(), second.bounding_box()
        page.mouse.click(a["x"] + a["width"] - 150, (a["y"] + b["y"]) / 2)
        assert in_front(first, second) == 0
        first.get_by_role("textbox", name="Message").press("Escape")
        expect(popup).to_have_count(1)
        expect(popup.get_by_text("And where else?")).to_be_visible()
        expect(reply).to_have_count(1)


def test_side_chat_position(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        reply = page.locator("main").get_by_role("article")
        expect(reply).to_contain_text("Tea comes from China")
        reply.get_by_role("button", name="Side chat").click()
        popup = page.get_by_role("dialog", name="Side chat")
        expect(popup).to_be_visible()

        def gaps() -> tuple[int, int]:
            """To the left and right edges of the chat."""
            a, b = page.locator("[data-chat-pane]").bounding_box(), popup.bounding_box()
            left = b["x"] - a["x"]
            return round(left), round(a["width"] - left - b["width"])

        assert gaps()[0] == 24
        if path := os.environ.get("E2E_SIDE_LEFT_SCREENSHOT"):
            page.screenshot(path=path)

        # One that is open already goes to the other corner too.
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name="Settings").click()
        page.get_by_role("button", name="Appearance & data").click()
        corners = page.get_by_role("radiogroup", name="Side chat position")
        expect(corners.get_by_role("radio", name="Top left")).to_be_checked()
        corners.get_by_role("radio", name="Top right").click()
        if path := os.environ.get("E2E_SIDE_SETTING_SCREENSHOT"):
            page.screenshot(path=path)
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        expect(popup).to_be_visible()
        page.wait_for_timeout(300)
        assert gaps()[1] == 24

        # Kept after a reload.
        page.reload()
        reply.get_by_role("button", name="Side chat").click()
        expect(popup).to_be_visible()
        assert gaps()[1] == 24


def test_several_side_chats(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        side_chats_top_right(page)
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        reply = page.locator("main").get_by_role("article")
        expect(reply).to_contain_text("Tea comes from China")
        button = reply.get_by_role("button", name="Side chat")
        popup = page.get_by_role("dialog", name="Side chat")
        for n in range(4):
            button.click()
            popup.nth(n).get_by_role("textbox", name="Message").fill(f"Question {n}")
            page.keyboard.press("Enter")
            expect(popup.nth(n).get_by_role("article")).to_contain_text("It means Yunnan")

        # A strip of every title bar can be clicked, in a small window too.
        def reachable(n: int) -> bool:
            b = popup.nth(n).bounding_box()
            at = [b["x"] + 150, b["y"] + 12]
            return popup.nth(n).evaluate(
                "(e, [x, y]) => e.contains(document.elementFromPoint(x, y))", at
            )

        assert all(reachable(n) for n in range(4))
        page.set_viewport_size({"width": 800, "height": 720})
        page.wait_for_timeout(300)
        assert all(reachable(n) for n in range(4))
        if path := os.environ.get("E2E_FOUR_SCREENSHOT"):
            page.screenshot(path=path)
        page.set_viewport_size({"width": 1280, "height": 720})
        page.wait_for_timeout(300)

        # A fifth replaces the oldest, after asking.
        button.click()
        expect(page.get_by_text("Replace the oldest side chat?")).to_be_visible()
        page.get_by_role("button", name="Cancel").click()
        expect(popup.get_by_text("Question 0")).not_to_have_count(0)
        button.click()
        page.get_by_role("button", name="Replace", exact=True).click()
        expect(popup).to_have_count(4)
        expect(popup.get_by_text("Question 0")).to_have_count(0)

        # Esc goes on to the next one, and from the last to the chat.
        for left in (3, 2, 1):
            page.keyboard.press("Escape")
            expect(popup).to_have_count(left)
            expect(popup.nth(left - 1).get_by_role("textbox", name="Message")).to_be_focused()

        # In the smallest popup the menus fit too.
        b = popup.bounding_box()
        page.mouse.move(b["x"] + 6, b["y"] + b["height"] - 6)
        page.mouse.down()
        page.mouse.move(b["x"] + 600, b["y"], steps=4)
        page.mouse.up()
        assert round(popup.bounding_box()["height"]) == 320
        inside(popup, open_tools(popup))
        if path := os.environ.get("E2E_SMALL_SCREENSHOT"):
            page.screenshot(path=path)
        page.keyboard.press("Escape")
        expect(popup.get_by_role("button", name=ADD)).to_be_focused()
        popup.get_by_role("textbox", name="Message").press("Escape")
        expect(popup).to_have_count(0)
        expect(box).to_be_focused()


def test_chart_from_python(base_url: str) -> None:
    from playwright.sync_api import expect

    httpx.put(
        f"{base_url}/api/settings",
        json={"tools_enabled": {"run_python": True}, "tool_approval": {"run_python": "auto"}},
    ).raise_for_status()
    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Draw a chart")
        box.press("Enter")
        chart = page.get_by_role("article").get_by_role("img", name="chart.svg")
        expect(chart).to_be_visible(timeout=60000)  # makes the venv first
        page.reload()
        expect(chart).to_be_visible()
        assert chart.evaluate("e => e.naturalWidth") == 300
        assert "/tool-images/" in chart.get_attribute("src")
        # The model's own link to the file can't work: just its caption.
        expect(page.get_by_role("article").locator("em")).to_have_text("My chart")
        expect(page.get_by_role("article").locator("img")).to_have_count(1)

        chart.click()
        viewer = page.get_by_role("dialog", name="chart.svg")
        with page.expect_download() as download:
            viewer.get_by_role("link", name="Save image").click()
        assert download.value.suggested_filename == "chart.svg"

        # The wheel zooms at the pointer, a drag moves the image, and a click fits it again.
        img = viewer.get_by_role("img")
        fits = img.bounding_box()
        assert fits["width"] == 300
        at = (fits["x"] + 0.75 * fits["width"], fits["y"] + 0.5 * fits["height"])
        page.mouse.move(*at)
        for _ in range(30):
            page.mouse.wheel(0, -100)
        expect(img).to_have_css("width", "2400px")  # as far as it goes
        big = img.bounding_box()
        assert abs(big["x"] + 0.75 * big["width"] - at[0]) < 3
        page.mouse.down()
        page.mouse.move(at[0] + 80, at[1], steps=4)
        page.mouse.up()
        assert abs(img.bounding_box()["x"] - big["x"] - 80) < 2
        expect(img).to_have_css("width", "2400px")  # the drag's end is no click
        for _ in range(30):
            page.mouse.wheel(0, 100)
        expect(img).to_have_css("width", "300px")
        assert img.bounding_box() == fits
        page.mouse.wheel(0, -100)
        expect(img).not_to_have_css("width", "300px")
        img.click()
        expect(img).to_have_css("width", "300px")
        page.keyboard.press("Escape")
        expect(viewer).to_have_count(0)
        if path := os.environ.get("E2E_CHART_SCREENSHOT"):
            page.screenshot(path=path)


def test_the_add_menu_has_files_tools_and_thinking(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, chat = ask_about_tea(page, base_url)
        add = page.get_by_role("button", name=ADD)
        menu = page.get_by_role("menu")

        add.click()
        with page.expect_file_chooser() as chooser:
            menu.get_by_role("menuitem", name="Attach files").click()
        expect(menu).to_have_count(0)
        chooser.value.set_files({"name": "tea.txt", "mimeType": "text/plain", "buffer": b"Oolong"})
        expect(page.get_by_role("list", name="Attached files")).to_contain_text("tea.txt")
        expect(box).to_be_focused()

        add.click()
        for mode in ("On", "Off", "Auto"):
            with page.expect_response(lambda r: r.request.method == "PATCH"):
                menu.get_by_role("menuitemradio", name=mode, exact=True).click()
            expect(menu.get_by_role("menuitemradio", checked=True)).to_have_text(mode)
            think = httpx.get(chat).json()["params"].get("think")
            assert think == (None if mode == "Auto" else mode.lower())

        # The tools have a page of their own, and the keyboard's focus goes along.
        row = menu.get_by_role("menuitem", name="Tools")
        before = int(re.search(r"\d+", row.inner_text())[0])
        row.press("Enter")
        back = menu.get_by_role("menuitem", name="Back")
        expect(back).to_be_focused()
        menu.get_by_role("menuitemcheckbox", name="web_search").click()
        back.press("Enter")
        expect(row).to_be_focused()
        expect(row).to_contain_text(f"{before - 1} on")
        page.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        expect(add).to_be_focused()


def test_escape_closes_just_the_add_menu(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        add = page.get_by_role("button", name=ADD)
        menu = page.get_by_role("menu")

        add.click()
        label = menu.get_by_role("group", name="Thinking")
        label.click(position={"x": 50, "y": 18})  # takes the focus off the button
        expect(add).not_to_be_focused()
        page.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        expect(add).to_be_focused()

        add.click()
        page.keyboard.press("Shift+Escape")
        expect(menu).to_have_count(0)
        expect(box).to_be_focused()

        # The back row stays in view however far the tools are scrolled.
        tools = open_tools(page)
        tools.get_by_role("menuitemcheckbox").last.scroll_into_view_if_needed()
        expect(tools.get_by_role("menuitem", name="Back")).to_be_in_viewport(ratio=1)
        page.keyboard.press("Escape")

        # In a side chat its popup stays open, also with the focus outside the menu.
        page.get_by_role("article").get_by_text("China", exact=True).dblclick()
        page.get_by_role("button", name="Ask side question").click()
        popup = page.get_by_role("dialog", name="Side question")
        ask = popup.get_by_role("textbox", name="Message")
        popup.get_by_role("button", name=ADD).click()
        expect(menu).to_have_count(1)
        ask.focus()
        page.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        expect(ask).to_be_focused()
        page.keyboard.press("Escape")
        expect(popup).to_have_count(0)


def test_the_add_menu_of_a_model_without_tools_or_thinking(base_url: str) -> None:
    from playwright.sync_api import expect

    endpoint = httpx.get(f"{base_url}/api/endpoints").json()[0]["id"]
    for model in ("fake-model", "other-model"):
        httpx.put(
            f"{base_url}/api/models/{endpoint}/{model}",
            json={"caps": {"tools": False, "reasoning": False}},
        ).raise_for_status()
    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        add = page.get_by_role("button", name=ADD)
        expect(add).to_have_attribute("data-tip", "Files and tools")
        add.click()
        menu = page.get_by_role("menu")
        expect(menu.get_by_role("group", name="Thinking")).to_have_count(0)
        row = menu.get_by_role("menuitem", name="Tools")
        expect(row).to_be_disabled()
        expect(row).not_to_have_css("cursor", "pointer")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        expect(row).to_be_focused()
        expect(page.get_by_role("tooltip")).to_contain_text("not handling tools")
        page.keyboard.press("Enter")
        expect(menu.get_by_role("menuitemcheckbox")).to_have_count(0)


def test_mcp_tools_are_listed_once_connected_and_renamed(base_url: str) -> None:
    from playwright.sync_api import expect

    # Takes a while to start, so the page asks for the tools before it is connected.
    echo = str(Path(__file__).with_name("mcp_echo_server.py"))
    code = f"import runpy, time; time.sleep(5); runpy.run_path({echo!r}, run_name='__main__')"
    server = {"name": "echo", "transport": "stdio", "command": sys.executable}
    httpx.put(f"{base_url}/api/settings", json={"mcp_enabled": True}).raise_for_status()
    httpx.post(
        f"{base_url}/api/mcp-servers", json={**server, "args": ["-c", code]}
    ).raise_for_status()
    with open_app(base_url) as page:
        open_tools(page)
        expect(page.get_by_role("group", name="Built-in tools")).to_be_visible()
        assert page.get_by_role("group", name="echo").count() == 0  # still starting
        expect(page.get_by_role("group", name="echo")).to_contain_text("shout")
        page.keyboard.press("Escape")

        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("button", name="Tools", exact=True).click()
        page.get_by_role("button", name="Edit", exact=True).click()
        page.get_by_label("Name (prefixes its tools").fill("renamed")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_label("Policy for all renamed tools")).to_be_visible()
        page.get_by_role("button", name="Back to chat").click()
        open_tools(page)
        expect(page.get_by_role("group", name="renamed")).to_contain_text("shout")
        expect(page.get_by_role("group", name="echo")).to_have_count(0)


def test_running_tool_shows_its_time(base_url: str) -> None:
    from playwright.sync_api import expect

    httpx.put(
        f"{base_url}/api/settings", json={"tools_enabled": {"run_python": True}}
    ).raise_for_status()
    httpx.post(
        f"{base_url}/api/tools/run_python/env", json={"packages": ""}, timeout=60
    ).raise_for_status()
    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Start the timer")
        box.press("Enter")
        run = page.get_by_role("button", name="Run", exact=True)
        expect(run).to_be_visible()
        page.wait_for_timeout(2500)  # not counted
        run.click()
        expect(page.get_by_text(re.compile(r"Running… 1s"))).to_be_visible()
        expect(page.get_by_text(re.compile(r"Running… 3s"))).to_be_visible()
        if path := os.environ.get("E2E_TIMER_SCREENSHOT"):
            page.screenshot(path=path)
        page.reload()  # goes on counting, not from 0
        expect(page.get_by_text(re.compile(r"Running… [4-7]s"))).to_be_visible(timeout=3000)
        expect(page.get_by_text(re.compile(r"^Done · [89]\.\ds$"))).to_be_visible(timeout=15000)


def test_files_changed_while_asking(base_url: str, tmp_path: Path) -> None:
    from playwright.sync_api import expect

    httpx.put(
        f"{base_url}/api/settings", json={"tools_enabled": {"run_python": True}}
    ).raise_for_status()
    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        run = page.get_by_role("button", name="Run", exact=True)
        undo = page.get_by_role("button", name="Undo file changes")
        box.fill("Write a note")
        box.press("Enter")
        expect(run).to_be_visible()

        # A file of that name appears before Run is pressed: it asks again, and overwrites nothing.
        [chat] = httpx.get(f"{base_url}/api/chats").json()
        note = ChatFiles(tmp_path).workspace(chat["id"]) / "notes.txt"
        note.write_text("my own words\n")
        run.click()
        expect(page.get_by_text("This changed after you were asked")).to_be_visible()
        assert note.read_text() == "my own words\n"
        shots = os.environ.get("E2E_RELIABILITY_SCREENSHOTS")
        if shots:
            page.screenshot(path=f"{shots}/asked-again.png")
        run.click()
        expect(undo).to_have_count(1)
        assert note.read_text().startswith("note ")

        # Changed while the undo question is open: nothing is undone until it is asked again.
        undo.click()
        dialog = page.get_by_role("dialog")
        confirm = dialog.get_by_role("button", name="Undo")
        expect(confirm).to_be_enabled()
        note.write_text("later words\n")
        confirm.click()
        expect(dialog.get_by_text("A file changed while this was open")).to_be_visible()
        assert note.read_text() == "later words\n"
        expect(dialog.get_by_text("Also changed outside this chat")).to_be_visible()
        expect(dialog.get_by_role("checkbox", name="Keep a copy")).to_be_checked()
        if shots:
            page.screenshot(path=f"{shots}/undo-changed.png")
        confirm.click()
        expect(dialog).to_have_count(0)
        assert note.with_name("notes (before undo).txt").read_text() == "later words\n"
        assert note.read_text() == "my own words\n"

        # Stop while it waits for an answer.
        box.fill("Start the timer")
        box.press("Enter")
        expect(run).to_be_visible()
        stop = page.get_by_role("button", name="Stop generating")
        page.route("**/stop", lambda route: route.abort())
        stop.click()
        expect(page.get_by_text("Couldn't confirm the stop")).to_be_visible()
        expect(run).to_be_visible()  # the reply goes on, and is still shown
        if shots:
            page.screenshot(path=f"{shots}/stop-failed.png")
        page.unroute("**/stop")
        stop.click()
        expect(page.get_by_role("button", name="Send")).to_be_visible()
        expect(run).to_have_count(0)
        if shots:
            page.screenshot(path=f"{shots}/stopped.png")
        assert note.read_text() == "my own words\n"


@pytest.fixture
def lost_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """browser_act without a browser. Nobody knows whether its first call worked."""
    ran = []

    async def act(args: dict, ctx: Any) -> ToolResult:
        ran.append(1)
        deed = [f"Press key {len(ran)}", "http://shop.test/", ""]
        meta = {"url": deed[1], "steps": [deed[0]], "deeds": [deed]}
        if len(ran) > 1:
            return ToolResult("Done", meta=meta)
        return ToolResult("Lost", meta={**meta, "unsure": deed}, ok=False, uncertain=True)

    async def preview(args: dict, ctx: Any) -> Preview:
        return Preview({"url": "http://shop.test/", "steps": ["Press Enter"]})

    [tool] = [t for t in browser_tools.TOOLS if t.name == "browser_act"]
    for name, value in (("run", act), ("preview", preview), ("unasked", None)):
        monkeypatch.setattr(tool, name, value)


def test_steps_with_an_unknown_outcome(lost_steps: None, base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        run = page.get_by_role("button", name="Run", exact=True)
        warning = page.get_by_text("known whether this was done before")
        checked = page.get_by_role("checkbox", name="I've checked")
        for warns, ticks in ((False, False), (True, False), (True, True), (False, False)):
            box.fill("press it")
            box.press("Enter")
            expect(run).to_be_visible()
            expect(warning).to_have_count(int(warns))
            if warns:
                expect(warning.get_by_text("Press key 1")).to_be_visible()
                expect(checked).not_to_be_checked()
            if ticks:
                checked.check()
                if shots := os.environ.get("E2E_RELIABILITY_SCREENSHOTS"):
                    page.screenshot(path=f"{shots}/unsettled.png")
            run.click()
            expect(run).to_have_count(0)
            expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)


def test_a_message_whose_answer_was_lost(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        posts: list[Any] = []

        def lose(route: Any) -> None:
            if route.request.method == "POST":
                posts.append(route.request.post_data_json)
                route.fetch()  # it gets there, but the answer doesn't come back
            route.abort()

        page.route("**/api/chats/*/messages", lose)
        page.route(re.compile(r"/api/chats/[0-9a-f]+$"), lose)
        box.fill("Where does tea come from?")
        box.press("Enter")
        again = page.get_by_role("button", name="Check again")
        expect(again).to_be_visible(timeout=20_000)
        page.unroute("**/api/chats/*/messages")
        page.unroute(re.compile(r"/api/chats/[0-9a-f]+$"))
        again.click()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(again).to_have_count(0)
        expect(page.get_by_role("article")).to_have_count(1)
        assert len(posts) == 1


def test_a_follow_up_waits_for_the_message_before_it(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        [chat] = httpx.get(f"{base_url}/api/chats").json()
        url = f"{base_url}/api/chats/{chat['id']}"

        posts: list[Any] = []
        checks: list[Any] = []
        down = True

        def post(route: Any) -> None:
            posts.append(route.request.post_data_json)
            route.abort()

        page.route("**/api/chats/*/messages", post)
        page.route("**/api/chats/*/withdraw", lambda r: r.abort() if down else checks.append(r))
        box.fill("And coffee?")
        box.press("Enter")
        expect(page.get_by_role("button", name="Check again")).to_be_visible(timeout=20_000)
        down = False
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name="New chat").click()
        expect(page.get_by_role("article")).to_have_count(0)
        page.go_back()
        expect(page.get_by_role("article")).to_have_count(1)

        # The request gets there after all, while the page is still asking about it.
        assert httpx.post(f"{url}/messages", json=posts[0], timeout=30).status_code == 200
        box.fill("And milk?")
        box.press("Enter")
        expect(page.get_by_text("Not sent yet")).to_be_visible()
        expect(box).to_have_value("And milk?")
        assert len(posts) == 1 and checks
        for r in checks:
            r.continue_()
        expect(page.get_by_role("article")).to_have_count(2)
        expect(page.get_by_text("Not sent yet")).to_have_count(0)
        page.unroute("**/api/chats/*/messages")
        page.unroute("**/api/chats/*/withdraw")
        box.press("Enter")
        expect(page.get_by_role("article")).to_have_count(3)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        messages = httpx.get(url).json()["messages"]
        assert [m["parent_id"] for m in messages] == [None, *(m["id"] for m in messages[:-1])]


def test_a_permission_that_could_not_be_taken_back_is_shown(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        [chat] = httpx.get(f"{base_url}/api/chats").json()
        url = f"{base_url}/api/chats/{chat['id']}"
        httpx.patch(url, json={"allow_tools": ["run_command", "write_file"]})
        page.reload()
        page.get_by_role("button", name="Chat settings").click()
        command = page.get_by_role("button", name="Ask before running run_command")
        file = page.get_by_role("button", name="Ask before running write_file")
        held: list[Any] = []

        def patch(route: Any) -> None:
            if route.request.method != "PATCH" or held:
                route.continue_()
            else:
                held.append(route)

        page.route(re.compile(r"/api/chats/[0-9a-f]+$"), patch)
        command.click()
        file.click()
        expect(file).to_have_count(0)
        held[0].fulfill(status=500, json={"detail": "No room on the disk"})
        panel = page.get_by_role("complementary", name="Chat settings")
        expect(panel.get_by_text("No room on the disk")).to_be_visible()
        expect(command).to_be_visible()
        command.click()
        expect(command).to_have_count(0)
        assert unasked(httpx.get(url).json()) == []


def test_permission_of_a_tool_that_asks_first(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        menu = open_tools(page)
        row = menu.get_by_role("menuitemcheckbox", name="write_file")
        choice = menu.get_by_label("Permission for write_file")
        expect(choice).to_have_value("auto")  # as all that change the chat's files
        expect(menu.get_by_label("Permission for browser_act")).to_have_value("auto")
        expect(menu.get_by_label("Permission for read_file")).to_have_count(0)

        menu.get_by_label("Permission for edit_file").select_option("Manual")
        menu.get_by_label("Permission for copy_file").select_option("Allowed")
        row.click()
        expect(choice).to_have_count(0)  # nothing to choose for a tool that is off
        row.click()
        expect(choice).to_have_value("auto")
        page.keyboard.press("Escape")

        # Chosen before the chat was made.
        _, url = ask_about_tea(page, base_url)

        others = {t for t in default_permissions() if t != "auto:write_file"}
        assert "auto:edit_file" not in httpx.get(url).json()["allow_tools"]

        def allowed() -> set[str]:
            return set(httpx.get(url).json()["allow_tools"]) - others

        assert allowed() == {"auto:write_file", "copy_file"}
        open_tools(page)
        for label, entry in (
            ("Allowed", {"write_file"}),
            ("Manual", set()),
            ("Auto", {"auto:write_file"}),
        ):
            choice.select_option(label)
            until(page, lambda entry=entry: allowed() == {"copy_file", *entry})
        page.reload()
        open_tools(page)
        expect(choice).to_have_value("auto")
        choice.select_option("Allowed")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Chat settings").click()
        page.get_by_role("button", name="Ask before running write_file").click()
        until(page, lambda: allowed() == {"copy_file"})
        page.get_by_role("button", name="Close chat settings").click()

        # All at once, then one of them otherwise.
        open_tools(page)
        every = menu.get_by_label("Permission for all tools")
        expect(every).to_have_value("mixed")
        names = {t.removeprefix("auto:") for t in default_permissions()}

        def stored() -> set[str]:
            return set(httpx.get(url).json()["allow_tools"])

        for label, entries in (("Manual", set()), ("Auto", {f"auto:{n}" for n in names})):
            every.select_option(label)
            until(page, lambda entries=entries: stored() & {*names, *entries} == entries)
            expect(every).to_have_value(label.lower())
            expect(choice).to_have_value(label.lower())
        every.select_option("Allowed")
        until(page, lambda: names <= stored())
        choice.select_option("Manual")
        expect(every).to_have_value("mixed")
        page.keyboard.press("Escape")

        # Another chat begins anew.
        new_chat(page)
        open_tools(page)
        expect(choice).to_have_value("auto")


def test_permissions_follow_the_main_chat_and_settings(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        _, url = ask_about_tea(page, base_url)
        httpx.patch(url, json={"permit_tools": ["write_file"]}).raise_for_status()
        page.reload()
        # A side chat has them before its first message, and can take them back for itself.
        page.get_by_role("article").first.hover()
        page.get_by_role("button", name="Side chat", exact=True).click()
        popup = page.get_by_role("dialog", name="Side chat")
        popup.get_by_role("button", name="Side chat settings").click()
        file = popup.get_by_role("button", name="Ask before running write_file")
        file.click()
        expect(file).to_have_count(0)
        assert "write_file" in httpx.get(url).json()["allow_tools"]
        popup.get_by_role("button", name="Close side chat", exact=True).click()

        # The Tools menu follows Settings without a reload.
        menu = open_tools(page)
        choice = menu.get_by_label("Permission for browser_act")
        expect(choice).to_have_value("auto")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("button", name="Tools", exact=True).click()
        page.get_by_role("switch", name="Ask before clicking and typing").click()
        page.go_back()
        open_tools(page)
        expect(menu.get_by_label("Permission for browser_save")).to_have_value("auto")
        expect(choice).to_have_count(0)
        httpx.put(f"{base_url}/api/settings", json={"tool_approval": {}}).raise_for_status()


def ask_about_tea(page: Any, base_url: str) -> tuple[Any, str]:
    """A chat with one reply: its message box and its URL."""
    from playwright.sync_api import expect

    expect(page.get_by_text("2 models detected")).to_be_visible()
    box = page.get_by_role("textbox", name="Message")
    box.fill("Where does tea come from?")
    box.press("Enter")
    expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
    expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
    [chat] = httpx.get(f"{base_url}/api/chats").json()
    return box, f"{base_url}/api/chats/{chat['id']}"


ADD = "Add files, tools and more"  # the composer's + button


def open_tools(place: Any) -> Any:
    """The tools in the + menu of the page's composer, or a side chat's."""
    menu = place.get_by_role("menu", name="Tools")
    if not menu.count():
        place.get_by_role("button", name=ADD).click()
        place.get_by_role("menuitem", name="Tools").click()
    return menu


def new_chat(page: Any) -> None:
    from playwright.sync_api import expect

    page.get_by_role("navigation").get_by_role("button", name="New chat").click()
    expect(page.get_by_role("article")).to_have_count(0)


def test_a_follow_up_waits_for_a_reply_that_is_prepared(
    base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        posts: list[Any] = []

        def post(route: Any) -> None:
            posts.append(route.request.post_data_json)
            route.abort()

        page.route("**/api/chats/*/messages", post)
        page.route("**/api/chats/*/withdraw", lambda r: r.abort())
        box.fill("And coffee?")
        box.press("Enter")
        expect(page.get_by_role("button", name="Check again")).to_be_visible(timeout=20_000)
        new_chat(page)

        # The request gets there late, and stops between the message and its reply.
        there, go = threading.Event(), threading.Event()
        real = chat_routes.history_for

        async def slow(*args: Any) -> Any:
            there.set()
            await asyncio.to_thread(go.wait, 20)
            return await real(*args)

        monkeypatch.setattr(chat_routes, "history_for", slow)
        late = threading.Thread(
            target=lambda: httpx.post(f"{url}/messages", json=posts[0], timeout=30)
        )
        late.start()
        try:
            assert there.wait(10)
            page.unroute("**/api/chats/*/withdraw")
            page.go_back()
            expect(page.get_by_text("And coffee?")).to_be_visible()
            box.fill("And milk?")
            box.press("Enter")
            expect(page.get_by_text("Not sent yet")).to_be_visible()
            expect(box).to_have_value("And milk?")
            assert len(posts) == 1
        finally:
            go.set()
            late.join(20)
        expect(page.get_by_role("article")).to_have_count(2)
        expect(page.get_by_text("Not sent yet")).to_have_count(0)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        expect(box).to_have_value("And milk?")
        page.unroute("**/api/chats/*/messages")
        box.press("Enter")
        expect(page.get_by_role("article")).to_have_count(3)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        messages = httpx.get(url).json()["messages"]
        assert len(messages) == 6
        assert [m["parent_id"] for m in messages] == [None, *(m["id"] for m in messages[:-1])]


def test_a_new_permission_stays_listed(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        patch = {"allow_tools": ["run_command"], "work_dir": str(work)}
        httpx.patch(url, json=patch).raise_for_status()
        page.reload()
        box.fill("Write a note")
        box.press("Enter")
        always = page.get_by_role("button", name="Always allow in this chat")
        expect(always).to_be_visible()

        reads: list[tuple[Any, Any]] = []

        def hold(route: Any) -> None:
            if route.request.method == "PATCH":
                route.fulfill(status=500, json={"detail": "No room on the disk"})
            else:
                reads.append((route, route.fetch()))  # as it is now; delivered later

        chat = re.compile(r"/api/chats/[0-9a-f]+$")
        page.route(chat, hold)
        page.get_by_role("button", name="Chat settings").click()
        command = page.get_by_role("button", name="Ask before running run_command")
        file = page.get_by_role("button", name="Ask before running write_file")
        command.click()
        panel = page.get_by_role("complementary", name="Chat settings")
        expect(panel.get_by_text("No room on the disk")).to_be_visible()
        page.get_by_role("button", name="Close chat settings").click()
        until(page, lambda: len(reads) == 1)
        always.click()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        page.get_by_role("button", name="Chat settings").click()
        expect(file).to_be_visible()
        [(route, answer)] = reads
        assert unasked(answer.json()) == ["run_command"]  # from before it was allowed
        route.fulfill(response=answer)
        page.wait_for_timeout(200)
        expect(file).to_be_visible()
        expect(command).to_be_visible()
        page.unroute(chat)
        file.click()
        expect(file).to_have_count(0)
        assert unasked(httpx.get(url).json()) == ["run_command"]


def until(page: Any, done: Any) -> None:
    for _ in range(300):  # 15 seconds: other tests may run at the same time
        if done():
            return
        page.wait_for_timeout(50)
    raise AssertionError("It never came")


@pytest.mark.parametrize("known", ["before", "after"])
def test_a_refused_message_comes_back_once(base_url: str, known: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        posts: list[Any] = []
        checks: list[Any] = []
        page.route("**/api/chats/*/messages", posts.append)
        page.route("**/api/chats/*/withdraw", checks.append)
        box.fill("One draft")
        box.press("Enter")
        until(page, lambda: posts)
        new_chat(page)
        busy = "A reply is already being written in this chat"
        posts[0].fulfill(status=409, json={"detail": busy})
        until(page, lambda: checks)
        if known == "before":
            checks[0].continue_()
            page.wait_for_timeout(300)
        page.go_back()
        expect(page.get_by_role("article")).to_have_count(1)
        if known == "after":
            expect(box).to_have_value("")
            checks[0].continue_()
        expect(box).to_have_value("One draft")
        page.wait_for_timeout(300)
        expect(box).to_have_value("One draft")
        assert len(posts) == 1


@pytest.mark.parametrize("then", ["saved", "refused"])
def test_a_chat_whose_keeping_is_unknown_is_not_called_temporary(base_url: str, then: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        page.get_by_role("button", name="Temporary chat").click()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        kept: list[Any] = []

        def lose(route: Any) -> None:
            if then == "saved":
                kept.append(route.fetch().json())
            route.abort()

        page.route("**/keep", lose)
        page.get_by_role("button", name="Keep this chat").click()
        expect(page.get_by_text("This chat may have been saved")).to_be_visible()
        if shots := os.environ.get("E2E_RELIABILITY_SCREENSHOTS"):
            page.screenshot(path=f"{shots}/keep-unsure.png")
        box.fill("Something private")
        box.press("Enter")
        expect(box).to_have_value("Something private")
        expect(page.get_by_role("article")).to_have_count(1)
        page.get_by_role("navigation").get_by_role("button", name="New chat").click()
        expect(page.get_by_text("Leave this chat?")).to_be_visible()
        expect(page.get_by_role("button", name="Delete and leave")).to_have_count(0)
        page.get_by_role("button", name="Cancel").click()
        page.unroute("**/keep")
        if then == "refused":
            no = {"detail": "No room on the disk"}
            page.route("**/keep", lambda r: r.fulfill(status=507, json=no))
            expect(page.get_by_text("Not saved")).to_be_visible(timeout=10_000)
            expect(page.get_by_role("button", name="Keep this chat")).to_be_enabled()
            expect(page.get_by_text("This chat may have been saved")).to_have_count(0)
            assert httpx.get(f"{base_url}/api/chats").json() == []
            return
        expect(page.get_by_role("button", name="Chat options", exact=True)).to_be_visible(
            timeout=10_000
        )
        assert page.url.endswith(kept[0]["id"])
        expect(page.get_by_text("This chat may have been saved")).to_have_count(0)
        [chat] = httpx.get(f"{base_url}/api/chats").json()
        assert len(httpx.get(f"{base_url}/api/chats/{chat['id']}").json()["messages"]) == 2


@pytest.mark.parametrize("then", ["saved", "not saved"])
def test_a_permission_whose_answer_was_lost_stays_listed(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, then: str
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        httpx.patch(url, json={"work_dir": str(work)}).raise_for_status()
        page.reload()
        box.fill("Write a note")
        box.press("Enter")
        always = page.get_by_role("button", name="Always allow in this chat")
        expect(always).to_be_visible()
        asked: list[Any] = []

        def lose(route: Any) -> None:
            asked.append(route.request.post_data_json)
            route.abort()

        page.route("**/tool-approval", lose)
        always.click()
        until(page, lambda: asked)
        page.get_by_role("button", name="Chat settings").click()
        file = page.get_by_role("button", name="Ask before running write_file")
        maybe = page.get_by_text("maybe", exact=True)
        page.wait_for_timeout(500)  # the settings were looked up, too early
        assert unasked(httpx.get(url).json()) == []
        expect(file).to_be_visible()
        expect(maybe).to_be_visible()
        if shots := os.environ.get("E2E_RELIABILITY_SCREENSHOTS"):
            page.screenshot(path=f"{shots}/maybe-allowed.png")
        if then == "saved":  # it gets there after all
            httpx.post(f"{url}/tool-approval", json=asked[0]).raise_for_status()
        else:
            page.unroute("**/tool-approval")
            page.get_by_role("button", name="Skip", exact=True).click()
        expect(maybe).to_have_count(0)
        expect(file).to_have_count(1 if then == "saved" else 0)
        if then == "saved":
            file.click()
            expect(file).to_have_count(0)
            assert unasked(httpx.get(url).json()) == []


def test_a_chat_that_was_kept_is_not_called_unsaved(
    base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend saves the chat, and fails after that."""
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        page.get_by_role("button", name="Temporary chat").click()
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        real, tries = Chats.keep, []

        async def keep(self: Chats, chat_id: str) -> Any:
            tries.append(await real(self, chat_id))
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(Chats, "keep", keep)
        page.get_by_role("button", name="Keep this chat").click()
        expect(page.get_by_text("This chat may have been saved")).to_be_visible()
        expect(page.get_by_text("Not saved")).to_have_count(0)
        expect(page.get_by_role("button", name="Chat options", exact=True)).to_be_visible(
            timeout=10_000
        )
        assert len(tries) == 1 and page.url.endswith(tries[0].id)


@pytest.mark.parametrize("button", ["Ask before running write_file", "Ask again for all"])
def test_a_late_always_does_not_undo_asking_again(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, button: str
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        httpx.patch(url, json={"work_dir": str(work)}).raise_for_status()
        page.reload()
        box.fill("Write a note")
        box.press("Enter")
        always = page.get_by_role("button", name="Always allow in this chat")
        expect(always).to_be_visible()
        asked: list[Any] = []

        def lose(route: Any) -> None:
            asked.append(route.request.post_data_json)
            route.abort()

        page.route("**/tool-approval", lose)
        always.click()
        until(page, lambda: asked)
        page.get_by_role("button", name="Chat settings").click()
        maybe = page.get_by_text("maybe", exact=True)
        expect(maybe).to_be_visible()
        page.get_by_role("button", name=button).click()
        expect(maybe).to_have_count(0)
        assert httpx.post(f"{url}/tool-approval", json=asked[0]).status_code == 409
        assert unasked(httpx.get(url).json()) == []
        assert not (work / "notes.txt").exists()
        page.unroute("**/tool-approval")
        page.get_by_role("button", name="Close chat settings").click()
        page.get_by_role("button", name="Run", exact=True).click()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        first = (work / "notes.txt").read_text()
        box.fill("Write another note")
        box.press("Enter")
        expect(always).to_be_visible()
        assert (work / "notes.txt").read_text() == first
        always.click()  # which counts again
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        assert unasked(httpx.get(url).json()) == ["write_file"]


@pytest.mark.parametrize("then", ["saved", "not saved"])
def test_a_permission_that_fails_after_its_chat_was_left(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, then: str
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        httpx.patch(url, json={"work_dir": str(work)}).raise_for_status()
        page.reload()
        box.fill("Write a note")
        box.press("Enter")
        always = page.get_by_role("button", name="Always allow in this chat")
        expect(always).to_be_visible()
        asked: list[Any] = []
        page.route("**/tool-approval", asked.append)
        always.click()
        until(page, lambda: asked)
        new_chat(page)
        body = asked[0].request.post_data_json
        asked[0].abort()
        page.wait_for_timeout(300)
        page.go_back()
        expect(always).to_be_visible()
        page.get_by_role("button", name="Chat settings").click()
        file = page.get_by_role("button", name="Ask before running write_file")
        maybe = page.get_by_text("maybe", exact=True)
        expect(maybe).to_be_visible()
        if then == "saved":
            httpx.post(f"{url}/tool-approval", json=body).raise_for_status()
        else:
            page.unroute("**/tool-approval")
            page.get_by_role("button", name="Skip", exact=True).click()
        expect(maybe).to_have_count(0)
        expect(file).to_have_count(1 if then == "saved" else 0)
        if then == "saved":
            file.click()
            expect(file).to_have_count(0)
            assert unasked(httpx.get(url).json()) == []


def test_what_was_not_sent_comes_back(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        # Refused, and then the user goes elsewhere.
        no = {"detail": "Endpoint not found"}
        page.route("**/messages", lambda r: r.fulfill(status=404, json=no))
        box.fill("And coffee?")
        box.press("Enter")
        expect(page.get_by_text("Endpoint not found")).to_be_visible()
        new_chat(page)
        expect(box).to_have_value("")
        # Making a new chat hangs: Stop gives the message back.
        chats = re.compile(r"/api/chats$")
        held: list[Any] = []

        def hang(route: Any) -> None:
            if route.request.method == "POST":
                held.append(route)
            else:
                route.continue_()

        page.route(chats, hang)
        box.fill("And cocoa?")
        box.press("Enter")
        until(page, lambda: held)
        page.get_by_role("button", name="Stop generating").click()
        expect(box).to_have_value("And cocoa?")
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        page.unroute(chats)
        page.unroute("**/messages")
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(box).to_have_value("And coffee?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_have_count(2)
        messages = httpx.get(url).json()["messages"]
        assert [m["content"] for m in messages if m["role"] == "user"][1:] == ["And coffee?"]


def test_stop_while_a_chat_is_made_keeps_the_choice_and_the_text(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        held: list[tuple[Any, Any]] = []
        armed: list[bool] = []

        def hold(route: Any) -> None:
            if route.request.method == "POST" and armed:
                armed.clear()
                held.append((route, route.fetch()))  # it is made, but the answer is late
            else:
                route.continue_()

        def stopped(text: str) -> None:
            """Send it, and stop it while its chat is made."""
            armed.append(True)
            box.fill(text)
            box.press("Enter")
            until(page, lambda: held)
            page.get_by_role("button", name="Stop generating").click()
            expect(box).to_have_value(text)

        page.route(re.compile(r"/api/chats$"), hold)

        def answer() -> None:
            route, response = held.pop()
            route.fulfill(response=response)

        def saved() -> str:
            chats = httpx.get(f"{base_url}/api/chats").json()
            return str([httpx.get(f"{base_url}/api/chats/{c['id']}").json() for c in chats])

        mode = page.get_by_role("button", name="Temporary chat", exact=True)
        idle = page.get_by_role("button", name="Stop generating")
        # Meant to be saved, then not.
        new_chat(page)
        stopped("Public tea")
        mode.click()
        expect(mode).to_have_attribute("aria-pressed", "true")
        expect(box).to_have_value("Public tea")
        box.fill("Secret tea")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        answer()
        expect(idle).to_have_count(0)
        expect(page.get_by_role("button", name="Keep this chat")).to_be_visible()
        page.get_by_role("navigation").get_by_role("button", name="New chat").click()
        page.get_by_role("button", name="Delete and leave").click()
        expect(page.get_by_role("article")).to_have_count(0)
        assert "Secret tea" not in saved()
        # The other way round.
        mode.click()
        stopped("Secret tea")
        mode.click()
        expect(mode).to_have_attribute("aria-pressed", "false")
        box.fill("Public tea")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        answer()
        expect(idle).to_have_count(0)
        assert "Public tea" in saved() and "Secret tea" not in saved()
        # The text and files stay in the box when the chat comes late.
        new_chat(page)
        before = page.url
        stopped("Green tea")
        box.press_sequentially(", and black")
        page.locator("input[type=file]").set_input_files(
            {"name": "tea.txt", "mimeType": "text/plain", "buffer": b"leaves"}
        )
        files = page.get_by_role("list", name="Attached files")
        expect(files).to_contain_text("tea.txt")
        answer()
        until(page, lambda: page.url != before)
        expect(box).to_have_value("Green tea, and black")
        expect(files).to_contain_text("tea.txt")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        assert saved().count("Green tea, and black") >= 1 and "tea.txt" in saved()
        # Another chat has a box of its own.
        box.fill("Not sent")
        new_chat(page)
        expect(box).to_have_value("")


def test_an_edit_that_was_not_sent_is_there_again(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        nav = page.get_by_role("navigation")
        posts: list[Any] = []
        page.route("**/api/chats/*/messages", posts.append)

        def edit(text: str) -> None:
            page.locator("[data-edit-message]").last.click()
            field = page.get_by_role("textbox", name="Edit message")
            field.fill(text)
            field.press("Enter")

        edit("Where does coffee come from?")
        until(page, lambda: posts)
        new_chat(page)
        posts.pop().abort()
        page.unroute("**/api/chats/*/messages")
        page.wait_for_timeout(500)
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        expect(page.get_by_text("This edit wasn't sent")).to_be_visible()
        # Sent as it is.
        page.locator("[data-edit-message]").last.click()
        page.get_by_role("textbox", name="Edit message").press("Enter")
        expect(page.get_by_text("This edit wasn't sent")).to_have_count(0)
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        asked = [m for m in httpx.get(url).json()["messages"] if m["role"] == "user"]
        assert [m["content"] for m in asked][1:] == ["Where does coffee come from?"]
        assert asked[1]["parent_id"] == asked[0]["parent_id"]
        # A file that wasn't uploaded is, when the message is edited.
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        page.route("**/attachments", lambda r: r.abort())
        page.locator("input[type=file]").set_input_files(
            {"name": "source.txt", "mimeType": "text/plain", "buffer": b"leaves"}
        )
        box.fill("Read this")
        box.press("Enter")
        expect(page.get_by_text("Failed to fetch")).to_be_visible()
        page.unroute("**/attachments")
        edit("Read this file")
        expect(page.get_by_text("Failed to fetch")).to_have_count(0)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        last = [m for m in httpx.get(url).json()["messages"] if m["role"] == "user"][-1]
        assert "Read this file" in str(last["content"]) and "source.txt" in str(last["content"])


@pytest.mark.parametrize("read", ["read", "failed", "taken out"])
def test_a_file_that_is_read_stays_with_its_message(base_url: str, read: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        new_chat(page)
        made: list[Any] = []
        reads: list[Any] = []
        posts: list[Any] = []

        def make(route: Any) -> None:
            if route.request.method == "POST" and not made:
                made.append(route)
            else:
                route.continue_()

        page.route(re.compile(r"/api/chats$"), make)
        page.route("**/api/document-text", reads.append)
        page.on("request", lambda r: r.url.endswith("/messages") and posts.append(r))
        box.fill("Read this")
        box.press("Enter")
        until(page, lambda: made)
        pdf = {"name": "late.pdf", "mimeType": "application/pdf", "buffer": make_pdf("Leaves")}
        page.locator("input[type=file]").set_input_files(pdf)
        until(page, lambda: reads)
        page.get_by_role("button", name="Stop generating").click()
        expect(box).to_have_value("Read this")
        # The box has moved on the page, but it still waits for the file.
        expect(page.get_by_text("Reading the file…")).to_be_visible()
        send = page.get_by_role("button", name="Send", exact=True)
        expect(send).to_be_disabled()
        box.press("Enter")
        made[0].continue_()
        page.wait_for_timeout(300)
        expect(box).to_have_value("Read this")
        assert posts == []
        chips = page.get_by_role("list", name="Attached files")
        if read == "read":
            reads[0].continue_()
            expect(chips).to_contain_text("late.pdf")
        elif read == "failed":
            reads[0].fulfill(status=422, json={"detail": "It is damaged"})
            expect(page.get_by_text("late.pdf: It is damaged")).to_be_visible()
        else:
            page.get_by_role("button", name="Remove late.pdf").click()
            reads[0].continue_()
        expect(page.get_by_text("Reading the file…")).to_have_count(0)
        expect(send).to_be_enabled()
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(chips).to_have_count(0)
        assert len(posts) == 1
        chat = httpx.get(f"{base_url}/api/chats/{page.url.split('/')[-1]}").json()
        [asked] = [m for m in chat["messages"] if m["role"] == "user"]
        assert str(asked["content"]).count("late.pdf") == (1 if read == "read" else 0)
        # One that is read after the chat is left doesn't get into the next chat.
        page.locator("input[type=file]").set_input_files(pdf)
        until(page, lambda: len(reads) == 2)
        new_chat(page)
        reads[1].continue_()
        page.wait_for_timeout(300)
        expect(page.get_by_text("Reading the file…")).to_have_count(0)
        expect(chips).to_have_count(0)


def test_settings_changed_while_a_chat_is_made_are_not_lost(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        new_chat(page)
        made: list[Any] = []
        refuse = [True]

        def make(route: Any) -> None:
            if route.request.method == "POST" and not made:
                made.append(route)
            else:
                route.continue_()

        def save(route: Any) -> None:
            if route.request.method == "PATCH" and refuse:
                route.fulfill(status=500, json={"detail": "Disk error"})
            else:
                route.continue_()

        page.route(re.compile(r"/api/chats$"), make)
        page.route(re.compile(r"/api/chats/\w+$"), save)
        box.fill("Where does tea come from?")
        box.press("Enter")
        until(page, lambda: made)
        page.get_by_role("button", name="Chat settings").click()
        prompt = page.get_by_placeholder("None. {date} becomes")
        prompt.fill("Be brief")
        prompt.press("Tab")
        made[0].continue_()
        panel = page.get_by_role("complementary", name="Chat settings")
        failed = panel.get_by_text("Chat settings not saved: Disk error")
        expect(failed).to_be_visible()
        # The message waits for them.
        expect(box).to_have_value("Where does tea come from?")
        expect(page.get_by_role("article")).to_have_count(0)
        expect(prompt).to_have_value("Be brief")
        url = f"{base_url}/api/chats/{page.url.split('/')[-1]}"
        assert httpx.get(url).json()["system_prompt"] is None
        refuse.clear()
        panel.get_by_role("button", name="Retry", exact=True).click()
        expect(failed).to_have_count(0)
        expect(prompt).to_have_value("Be brief")
        assert httpx.get(url).json()["system_prompt"] == "Be brief"
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")


@pytest.mark.parametrize("answer", ["late", "refused", "lost"])
@pytest.mark.parametrize("chat", ["a new chat", "a chat"])
def test_a_message_waits_until_web_search_is_off(
    base_url: str, monkeypatch: pytest.MonkeyPatch, chat: str, answer: str
) -> None:
    from playwright.sync_api import expect

    searches: list[str] = []
    find = ws.search

    async def search(query: str, *more: Any) -> ws.Found:
        searches.append(query)
        return await find(query, *more)

    monkeypatch.setattr(ws, "search", search)
    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        assert len(searches) == 1
        made: list[Any] = []
        changes: list[Any] = []
        posts: list[Any] = []

        def make(route: Any) -> None:
            if route.request.method == "POST" and not made:
                made.append(route)
            else:
                route.continue_()

        def change(route: Any) -> None:
            if route.request.method == "PATCH" and not changes:
                changes.append(route)
            else:
                route.continue_()

        page.route(re.compile(r"/api/chats$"), make)
        page.route(re.compile(r"/api/chats/\w+$"), change)
        page.on("request", lambda r: r.url.endswith("/messages") and posts.append(r))

        def web() -> Any:
            return open_tools(page).get_by_role("menuitemcheckbox", name="web_search")

        if chat == "a new chat":
            new_chat(page)
            box.fill("And coffee?")
            box.press("Enter")
            until(page, lambda: made)
            web().click()
            made[0].continue_()
        else:
            web().click()
            box.fill("And coffee?")
            box.press("Enter")
        expect(web()).not_to_be_checked()
        until(page, lambda: changes)
        page.wait_for_timeout(300)
        assert posts == []
        if answer == "late":
            changes[0].continue_()
        elif answer == "lost":
            changes[0].fetch()
            changes[0].abort()
        else:
            changes[0].fulfill(status=500, json={"detail": "Disk error"})
            failed = page.get_by_text("Chat settings not saved: Disk error")
            expect(failed).to_be_visible()
            expect(box).to_have_value("And coffee?")
            expect(web()).not_to_be_checked()
            assert posts == []
            page.get_by_role("button", name="Retry", exact=True).click()
            expect(failed).to_have_count(0)
            box.press("Enter")
        until(page, lambda: posts)
        article = page.get_by_role("article").last
        expect(article).to_contain_text("Unknown tool")
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        assert len(searches) == 1 and len(posts) == 1
        expect(web()).not_to_be_checked()


def test_an_earlier_system_prompt_does_not_replace_a_newer_one(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        _, url = ask_about_tea(page, base_url)
        held: list[Any] = []
        hold = [True]

        def change(route: Any) -> None:
            if route.request.method == "PATCH" and hold:
                hold.clear()
                held.append(route)
            else:
                route.continue_()

        page.route(re.compile(r"/api/chats/\w+$"), change)
        page.get_by_role("button", name="Chat settings").click()
        prompt = page.get_by_placeholder("None. {date} becomes")

        def saved() -> Any:
            return httpx.get(url).json()["system_prompt"]

        # Still being typed when the first one is saved.
        prompt.fill("First")
        prompt.press("Tab")
        until(page, lambda: held)
        prompt.fill("Second")
        held[0].continue_()
        until(page, lambda: saved() == "First")
        page.wait_for_timeout(300)
        expect(prompt).to_have_value("Second")
        expect(prompt).to_be_focused()
        prompt.press("Tab")
        until(page, lambda: saved() == "Second")
        # Done before the first one is saved, and back to what it was.
        hold.append(True)
        prompt.fill("Third")
        prompt.press("Tab")
        until(page, lambda: len(held) == 2)
        prompt.fill("Second")
        prompt.press("Tab")
        page.wait_for_timeout(300)
        held[1].continue_()
        until(page, lambda: saved() == "Third")
        until(page, lambda: saved() == "Second")
        expect(prompt).to_have_value("Second")


def test_a_stuck_file_that_is_taken_out_holds_up_no_other(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, _ = ask_about_tea(page, base_url)
        reads: list[Any] = []
        ended: list[Any] = []
        page.route("**/api/document-text", reads.append)
        page.on("requestfailed", ended.append)
        page.locator("input[type=file]").set_input_files(
            [
                {"name": "stuck.pdf", "mimeType": "application/pdf", "buffer": make_pdf("x")},
                {"name": "tea.txt", "mimeType": "text/plain", "buffer": b"Leaves"},
            ]
        )
        until(page, lambda: reads)
        send = page.get_by_role("button", name="Send", exact=True)
        box.fill("Read this")
        expect(send).to_be_disabled()
        page.get_by_role("button", name="Remove stuck.pdf").click()
        chips = page.get_by_role("list", name="Attached files")
        expect(chips).to_contain_text("tea.txt")
        expect(chips).not_to_contain_text("stuck.pdf")
        expect(send).to_be_enabled()
        until(page, lambda: any("document-text" in r.url for r in ended))


def test_a_click_on_the_words_system_prompt_keeps_it(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        page.get_by_role("button", name="Chat settings").click()
        prompt = page.get_by_placeholder("None. {date} becomes")
        prompt.fill("Be brief")
        prompt.press("Tab")
        default = page.get_by_text("Use default", exact=True)
        expect(default).to_be_visible()
        words = page.get_by_text(re.compile("^System prompt"))
        words.click(position={"x": 5, "y": 5})
        page.wait_for_timeout(200)
        expect(prompt).to_have_value("Be brief")
        expect(prompt).to_be_focused()
        expect(page.get_by_role("textbox", name="System prompt")).to_have_value("Be brief")
        default.click()
        expect(prompt).to_have_value("")


URLS = """
  window.urls = new Set();
  const [make, drop] = [URL.createObjectURL, URL.revokeObjectURL];
  URL.createObjectURL = (b) => { const u = make.call(URL, b); window.urls.add(u); return u; };
  URL.revokeObjectURL = (u) => { window.urls.delete(u); drop.call(URL, u); };
"""


def test_pictures_are_let_go(base_url: str) -> None:
    from playwright.sync_api import expect

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(buffer, "PNG")
    image = {"name": "leaf.png", "mimeType": "image/png", "buffer": buffer.getvalue()}
    with open_app(base_url, URLS) as page:
        box, _ = ask_about_tea(page, base_url)
        chips = page.get_by_role("list", name="Attached files")
        shown = "img => img.complete && img.naturalWidth === 8"
        for n in range(1, 3):
            page.locator("input[type=file]").set_input_files(image)
            thumb = chips.locator("img")
            expect(thumb).to_have_count(1)
            until(page, lambda t=thumb: t.evaluate(shown))
            assert page.evaluate("urls.size") == 1
            box.fill(f"Look {n}")
            box.press("Enter")
            expect(page.get_by_role("article")).to_have_count(n + 1)
            expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
            sent = page.get_by_role("img", name="leaf.png")
            expect(sent).to_have_count(n)
            until(page, lambda s=sent: s.last.evaluate(shown))
            assert "/attachments/" in str(sent.last.get_attribute("src"))
            assert page.evaluate("urls.size") == 0
        # Also one that wasn't sent, and one that couldn't be: it is still shown when it is back.
        page.route("**/attachments", lambda r: r.abort())
        page.locator("input[type=file]").set_input_files(image)
        expect(chips.locator("img")).to_have_count(1)
        box.press("Enter")
        expect(page.get_by_text("Failed to fetch")).to_be_visible()
        until(page, lambda: page.get_by_role("img", name="leaf.png").last.evaluate(shown))
        assert page.evaluate("urls.size") == 1
        new_chat(page)
        assert page.evaluate("urls.size") == 0
        nav = page.get_by_role("navigation")
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        until(page, lambda: chips.locator("img").count() == 1)
        until(page, lambda: chips.locator("img").evaluate(shown))


def ask_to_write(page: Any, base_url: str, work: Path) -> tuple[Any, str]:
    """A chat that works in `work`, whose reply waits to write notes.txt: like `ask_about_tea`."""
    from playwright.sync_api import expect

    box, url = ask_about_tea(page, base_url)
    httpx.patch(url, json={"work_dir": str(work)}).raise_for_status()
    page.reload()
    box.fill("Write a note")
    box.press("Enter")
    expect(page.get_by_role("button", name="Run", exact=True)).to_be_enabled()
    return box, url


def pick_folder(page: Any, path: str) -> None:
    field = page.get_by_role("textbox", name="Working folder")
    if not field.is_visible():
        page.get_by_role("button", name="Chat settings", exact=True).click()
    field.fill(path)
    field.press("Enter")


@pytest.mark.parametrize("switches", [1, 3])
@pytest.mark.parametrize("known", [True, False])
def test_a_late_folder_check_does_not_make_a_temporary_chat_saved(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, switches: int, known: bool
) -> None:
    from playwright.sync_api import expect

    folder = str(tmp_path_factory.mktemp("work"))
    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        held: list[Any] = []
        page.route("**/api/folders/check", held.append)
        pick_folder(page, folder if known else folder + "-gone")
        until(page, lambda: held)
        temporary = page.get_by_role("button", name="Temporary chat", exact=True)
        for _ in range(switches):
            temporary.click()
        with page.expect_response("**/api/folders/check"):
            held[0].continue_()
        page.wait_for_timeout(300)
        expect(temporary).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_text("no such folder")).to_have_count(0)
        box = page.get_by_role("textbox", name="Message")
        box.fill("Where does tea come from?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        assert httpx.get(f"{base_url}/api/chats").json() == []


@pytest.mark.parametrize("then", ["saved", "another", "own", "refused", "stop"])
def test_the_folder_chosen_is_the_one_the_next_message_works_in(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, then: str
) -> None:
    from playwright.sync_api import expect

    a, b, c = (tmp_path_factory.mktemp(n) for n in "abc")
    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        httpx.patch(url, json={"work_dir": str(a)}).raise_for_status()
        page.reload()
        expect(page.get_by_role("article")).to_have_count(1)
        held: list[Any] = []

        def hold(route: Any) -> None:
            if route.request.method == "GET":
                route.continue_()
            else:
                held.append(route)

        page.route(url, hold)
        page.route("**/api/folders/check", hold)
        pick_folder(page, str(b / "gone" if then == "refused" else b))
        until(page, lambda: held)
        if then == "another":
            pick_folder(page, str(c))
        if then == "own":
            page.get_by_role("button", name="Use the chat's own folder").click()
        page.get_by_role("button", name="Close chat settings").click()
        box.fill("Write a note")
        box.press("Enter")
        run = page.get_by_role("button", name="Run", exact=True)
        page.wait_for_timeout(500)
        expect(run).to_have_count(0)
        if then == "stop":
            page.get_by_role("button", name="Stop generating").click()
            expect(box).to_have_value("Write a note")
        held[0].continue_()
        if then in ("another", "own"):
            until(page, lambda: len(held) == 2)
            held[1].continue_()
        if then == "refused":
            expect(page.get_by_text("Chat settings not saved").first).to_be_visible()
            expect(box).to_have_value("Write a note")
            page.unroute(url)
            pick_folder(page, str(c))
            page.get_by_role("button", name="Close chat settings").click()
        if then in ("stop", "refused"):
            until(page, lambda: httpx.get(url).json()["work_dir"] != str(a))
            assert len(httpx.get(url).json()["messages"]) == 2
            expect(page.get_by_text("Chat settings not saved")).to_have_count(0)
            box.press("Enter")
        run.click()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        written = [d for d in (a, b, c) if (d / "notes.txt").exists()]
        assert written == {"saved": [b], "stop": [b], "own": []}.get(then, [c])


def test_a_reply_keeps_its_folder_when_the_chat_gets_another(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    a, b = (tmp_path_factory.mktemp(n) for n in "ab")
    (b / "notes.txt").write_text("another file")
    with open_app(base_url) as page:
        _, url = ask_to_write(page, base_url, a)
        expect(page.get_by_text(f"In {a}", exact=True)).to_be_visible()
        pick_folder(page, str(b))
        expect(page.get_by_text("The chat works in another folder now")).to_be_visible()
        until(page, lambda: httpx.get(url).json()["work_dir"] == str(b))
        page.get_by_role("button", name="Close chat settings").click()
        page.get_by_role("button", name="Run", exact=True).click()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        assert (a / "notes.txt").read_text().startswith("note ")
        assert (b / "notes.txt").read_text() == "another file"
        show = page.get_by_role("button", name="Preview notes.txt")
        for _ in range(2):
            expect(show).to_be_disabled()
            title = show.get_attribute("title")
            assert str(a) in title and "another folder now" in title
            page.reload()
        expect(page.get_by_text("another file")).to_have_count(0)
        pick_folder(page, str(a))
        expect(show).to_be_enabled()
        page.get_by_role("button", name="Close chat settings").click()
        show.click()
        pane = page.get_by_role("complementary", name="Preview")
        expect(pane).to_contain_text(re.compile(r"note \d"))
        # Open already when the chat gets another folder.
        httpx.patch(url, json={"work_dir": str(b)}).raise_for_status()
        expect(pane).to_contain_text("The chat works in another folder now")
        expect(pane).not_to_contain_text("another file")


def test_files_are_sent_in_the_order_they_were_picked(base_url: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        reads: list[Any] = []
        page.route("**/api/document-text", reads.append)
        pdf = {"mimeType": "application/pdf", "buffer": make_pdf("One")}
        files = page.locator("input[type=file]")
        files.set_input_files([{"name": "first.pdf", **pdf}])
        until(page, lambda: reads)
        files.set_input_files([{"name": "second.txt", "mimeType": "text/plain", "buffer": b"Two"}])
        chips = page.get_by_role("list", name="Attached files")
        expect(chips).to_contain_text("second.txt")
        reads[0].continue_()
        send = page.get_by_role("button", name="Send", exact=True)
        box.fill("Read these")
        expect(send).to_be_enabled()
        expect(chips).to_contain_text(re.compile("first.pdf.*second.txt"))
        send.click()
        expect(page.get_by_role("article")).to_have_count(2)
        until(page, lambda: len(httpx.get(url).json()["messages"]) > 2)  # it shows before that
        message = httpx.get(url).json()["messages"][2]
        names = [p["name"] for p in message["content"] if p["type"] == "attachment"]
        assert names == ["first.pdf", "second.txt"]


@pytest.mark.parametrize("then", ["saved", "refused", "changed", "taken", "busy", "removed"])
def test_a_file_from_the_browser_goes_to_the_folder_on_screen(
    base_url: str,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    then: str,
) -> None:
    from playwright.sync_api import expect

    a, b, held_dir = (tmp_path_factory.mktemp(n) for n in ("a", "b", "held"))
    (held_dir / "x").write_text("1,2")
    offered = Download("x", "tea.csv", "", held_dir / "x", 3, 3)
    offered.done.set()
    waiting = [offered]
    real = ChatBrowser.ready
    loops: list[Any] = []

    async def ready(self: ChatBrowser) -> Any:
        """The page offers a file."""
        loops.append(asyncio.get_running_loop())
        tab = await real(self)
        while waiting:
            self.downloads.append(waiting.pop())
        return tab

    with open_app(base_url) as page:
        _, url = ask_about_tea(page, base_url)
        monkeypatch.setattr(ChatBrowser, "ready", ready)
        httpx.patch(url, json={"work_dir": str(a)}).raise_for_status()
        page.reload()
        page.get_by_role("button", name="Browser", exact=True).click()
        pane = page.get_by_role("complementary", name="Browser")
        save = pane.get_by_role("button", name="Save", exact=True)
        expect(save).to_be_enabled(timeout=20_000)
        expect(save).to_have_attribute("title", f"Save it in {a}")

        def files() -> list[bool]:
            return [(d / "tea.csv").exists() for d in (a, b)]

        if then in ("busy", "removed"):  # something of another chat runs in the folder
            started, end = threading.Event(), asyncio.Event()

            async def runs() -> None:
                async with workspace.claim(a, alone=True):
                    started.set()
                    await end.wait()

            ran = asyncio.run_coroutine_threadsafe(runs(), loops[0])
            assert started.wait(10)
            save.click()
            expect(pane).to_contain_text("Waiting for the folder…")
            expect(save).to_be_disabled()
            pane.get_by_role("button", name="New tab").click()  # it can be used meanwhile
            expect(pane.get_by_role("button", name=re.compile("^Close "))).to_have_count(3)
            if then == "removed":
                pane.get_by_role("button", name="Don't save tea.csv").click()
                expect(save).to_have_count(0)
            assert files() == [False, False]
            loops[0].call_soon_threadsafe(end.set)
            ran.result(10)
            if then == "busy":
                expect(pane.get_by_role("status")).to_contain_text(f"Saved tea.csv in {a}")
            page.wait_for_timeout(500)
            assert files() == [then == "busy", False]
            expect(save).to_have_count(0)
            return
        if then == "changed":  # after what is on screen
            httpx.patch(url, json={"work_dir": str(b)}).raise_for_status()
            save.click()
            expect(pane).to_contain_text(f"tea.csv wasn't saved: the chat works in {b} now")
            assert files() == [False, False]
            expect(save).to_be_enabled()
            return
        if then == "taken":  # by another file, just before it is written
            write = files_tool.put_in_place

            def late(path: Path, *args: Any, **kw: Any) -> None:
                if path.name == "tea.csv":
                    path.write_text("mine")
                    time.sleep(1)
                write(path, *args, **kw)

            monkeypatch.setattr(files_tool, "put_in_place", late)
            closed: list[Any] = []
            page.on("websocket", closed.append)  # the pane connects again
            save.click()
            expect(pane).to_contain_text("Saving…")  # by one at a time
            expect(save).to_be_disabled()
            expect(pane.get_by_role("button", name="Don't save tea.csv")).to_be_disabled()
            expect(pane.get_by_role("status")).to_contain_text(f"Saved tea (1).csv in {a}")
            assert (a / "tea.csv").read_text() == "mine"
            assert (a / "tea (1).csv").read_text() == "1,2"
            page.wait_for_timeout(2500)
            expect(save).to_have_count(0)
            assert not closed
            return
        held: list[Any] = []

        def hold(route: Any) -> None:
            if route.request.method == "PATCH":
                held.append(route)
            else:
                route.continue_()

        page.route(url, hold)
        pick_folder(page, str(b))
        page.get_by_role("button", name="Close chat settings").click()
        until(page, lambda: held)
        expect(save).to_be_disabled()
        if then == "refused":
            held[0].fulfill(status=422, json={"detail": "No such folder"})
            expect(page.get_by_text("Chat settings not saved")).to_be_visible()
            expect(save).to_be_disabled()
            page.unroute(url)
            page.get_by_role("button", name="Discard").click()
        else:
            held[0].continue_()
        expect(save).to_be_enabled()
        assert files() == [False, False]
        save.click()
        to = b if then == "saved" else a
        expect(pane.get_by_role("status")).to_contain_text(f"Saved tea.csv in {to}")
        assert files() == [then == "refused", then == "saved"]
        expect(save).to_have_count(0)


def test_a_file_that_is_undone_leaves_the_preview(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        ask_to_write(page, base_url, work)
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("button", name="Preview notes.txt").click()
        pane = page.get_by_role("complementary", name="Preview")
        old = re.compile(r"note \d")
        link = pane.get_by_role("link", name="Open in a new tab")
        expect(pane).to_contain_text(old)
        expect(link).to_be_visible()
        # Nobody knows: it stays, marked.
        page.route("**/preview?path=*", lambda route: route.abort())
        expect(pane).to_contain_text("This may be out of date")
        expect(pane).to_contain_text(old)
        page.unroute("**/preview?path=*")
        expect(pane).not_to_contain_text("This may be out of date")
        page.get_by_role("button", name="Undo file changes").click()
        page.get_by_role("dialog").get_by_role("button", name="Undo").click()
        expect(pane).to_contain_text("If it comes back, it shows here again")
        assert not (work / "notes.txt").exists()
        expect(pane).not_to_contain_text(old)
        expect(link).to_have_count(0)
        page.wait_for_timeout(2000)  # it is asked for again
        expect(pane).not_to_contain_text(old)
        (work / "notes.txt").write_text("other words")
        expect(pane).to_contain_text("other words")
        expect(pane).not_to_contain_text(old)
        expect(link).to_be_visible()


CHECKS = "**/preview?path=*"
TEXTS = "**/preview/*/*/notes.txt"


def preview_of_a_note(page: Any, base_url: str, work: Path) -> tuple[Any, Any, str]:
    """The pane with a new notes.txt, its link, and the chat's URL."""
    from playwright.sync_api import expect

    _, url = ask_to_write(page, base_url, work)
    page.get_by_role("button", name="Run", exact=True).click()
    page.get_by_role("button", name="Preview notes.txt").click()
    pane = page.get_by_role("complementary", name="Preview")
    expect(pane).to_contain_text(re.compile(r"note \d"))
    return pane, pane.get_by_role("link", name="Open in a new tab"), url


def test_a_preview_whose_check_hangs_goes_on(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        pane, link, _ = preview_of_a_note(page, base_url, work)
        held: list[Any] = []
        page.route(CHECKS, lambda r: r.continue_() if len(held) == 2 else held.append(r))
        until(page, lambda: held)
        (work / "notes.txt").unlink()
        expect(pane).to_contain_text("This may be out of date", timeout=12_000)
        expect(pane).to_contain_text("If it comes back, it shows here again", timeout=15_000)
        assert len(held) == 2
        expect(link).to_have_count(0)


@pytest.mark.parametrize("why", ["gone", "moved"])
def test_what_is_gone_stays_gone_while_nobody_knows(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, why: str
) -> None:
    from playwright.sync_api import expect

    work, other = tmp_path_factory.mktemp("work"), tmp_path_factory.mktemp("other")
    with open_app(base_url) as page:
        pane, link, url = preview_of_a_note(page, base_url, work)
        if why == "gone":
            (work / "notes.txt").unlink()
        else:
            httpx.patch(url, json={"work_dir": str(other)}).raise_for_status()
        said = "it shows here again" if why == "gone" else "works in another folder now"
        expect(pane).to_contain_text(said)
        failed: list[Any] = []

        def fail(route: Any) -> None:
            failed.append(route)
            if len(failed) % 2:
                route.fulfill(status=503, json={"detail": "Busy"})
            else:
                route.abort()

        page.route(CHECKS, fail)
        for n in range(1, 4):
            until(page, lambda n=n: len(failed) > n)
            page.wait_for_timeout(100)
            expect(link).to_have_count(0)
            expect(pane).to_contain_text(said)
            expect(pane).not_to_contain_text(re.compile(r"note \d"))
        page.unroute(CHECKS)
        if why == "gone":
            (work / "notes.txt").write_text("other words")
        else:
            httpx.patch(url, json={"work_dir": str(work)}).raise_for_status()
        expect(pane).to_contain_text("other words" if why == "gone" else re.compile(r"note \d"))
        expect(link).to_be_visible()


@pytest.mark.parametrize("kind", ["text", "picture"])
def test_content_that_fails_once_is_loaded_again(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, kind: str
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    Image.new("RGB", (30, 20), "red").save(work / "tea.png")
    with open_app(base_url) as page:
        pane, _, _ = preview_of_a_note(page, base_url, work)
        asked: list[Any] = []

        def twice(route: Any) -> None:
            asked.append(route)
            if len(asked) < 3:
                route.fulfill(status=503, body="Busy")
            else:
                route.continue_()

        page.route(TEXTS, twice)
        page.route("**/preview/*/*/tea.png*", twice)
        if kind == "text":
            (work / "notes.txt").write_text("other words")
        else:
            page.get_by_role("button", name="Open a file in the preview").click()
            page.get_by_role("option", name="tea.png").click()
        expect(pane).to_contain_text("can't be loaded right now. Trying again")
        if kind == "text":
            expect(pane).to_contain_text("other words", timeout=10_000)
        else:
            picture = pane.get_by_role("img", name="tea.png")
            expect(picture).to_have_js_property("naturalWidth", 30, timeout=10_000)
        expect(pane).not_to_contain_text("Trying again")
        assert len(asked) == 3


@pytest.mark.parametrize("kind", ["text", "picture"])
def test_a_file_that_comes_back_the_same_size_and_time_is_new(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, kind: str
) -> None:
    from playwright.sync_api import expect

    def picture(color: str) -> bytes:
        data = io.BytesIO()
        Image.new("RGB", (30, 20), color).save(data, "BMP")  # each colour is as long
        return data.getvalue()

    work = tmp_path_factory.mktemp("work")
    path = work / ("notes.txt" if kind == "text" else "tea.bmp")
    if kind == "picture":
        path.write_bytes(picture("red"))
    with open_app(base_url) as page:
        pane, _, _ = preview_of_a_note(page, base_url, work)
        shown = pane.get_by_role("img", name="tea.bmp")
        pixel = """img => {
            const c = document.createElement("canvas").getContext("2d");
            c.drawImage(img, 0, 0);
            return [...c.getImageData(5, 5, 1, 1).data].slice(0, 3);
        }"""
        if kind == "picture":
            page.get_by_role("button", name="Open a file in the preview").click()
            page.get_by_role("option", name="tea.bmp").click()
            expect(shown).to_have_js_property("naturalWidth", 30)
            assert shown.evaluate(pixel) == [255, 0, 0]
        old, times = path.read_bytes(), path.stat()
        path.unlink()
        expect(pane).to_contain_text("it shows here again")
        asked: list[Any] = []

        def fail(route: Any) -> None:
            asked.append(route)
            route.fulfill(status=503, body="Busy")

        files = f"**/preview/*/*/{path.name}*"
        page.route(files, fail)
        # What the user can see of the old one, at any time from here on.
        page.evaluate(
            """() => {
                window.seen = [];
                const pane = document.querySelector('[aria-label="Preview"]');
                const look = () => {
                    if (/note \\d/.test(pane.textContent)) window.seen.push("text");
                    if (pane.querySelector("img")) window.seen.push("picture");
                };
                new MutationObserver(look).observe(
                    pane, { childList: true, subtree: true, characterData: true });
            }"""
        )
        new = b"x" * len(old) if kind == "text" else picture("blue")
        made = work / "made"
        made.write_bytes(new)
        os.utime(made, ns=(times.st_atime_ns, times.st_mtime_ns))
        made.rename(path)
        assert (path.stat().st_size, path.stat().st_mtime_ns) == (len(old), times.st_mtime_ns)
        until(page, lambda: len(asked) >= 3)
        expect(pane).to_contain_text("Trying again")
        assert page.evaluate("window.seen") == []
        page.unroute(files)
        if kind == "text":
            expect(pane).to_contain_text(new.decode(), timeout=10_000)
            assert page.evaluate("window.seen") == []
        else:
            expect(shown).to_have_js_property("naturalWidth", 30, timeout=10_000)
            assert shown.evaluate(pixel) == [0, 0, 255]


@pytest.mark.parametrize("then", ["wait", "switch"])
def test_a_picture_that_hangs_is_asked_for_again(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, then: str
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    Image.new("RGB", (30, 20), "red").save(work / "tea.png")
    (work / "bad.png").write_bytes(b"not a picture")
    with open_app(base_url) as page:
        pane, _, _ = preview_of_a_note(page, base_url, work)
        held: list[Any] = []
        given_up: list[str] = []
        page.on("requestfailed", lambda r: given_up.append(r.url))
        page.route("**/preview/*/*/tea.png*", lambda r: r.continue_() if held else held.append(r))

        def pick(name: str) -> None:
            page.get_by_role("button", name="Open a file in the preview").click()
            page.get_by_role("option", name=name).click()

        pick("tea.png")
        until(page, lambda: held)
        assert not given_up
        if then == "switch":
            pick("notes.txt")
            expect(pane).to_contain_text(re.compile(r"note \d"))
            until(page, lambda: given_up)
            pick("bad.png")
            expect(pane).to_contain_text("bad.png can't be shown")
            Image.new("RGB", (9, 9)).save(work / "bad.png")
            shown = pane.get_by_role("img", name="bad.png")
            expect(shown).to_have_js_property("naturalWidth", 9)
            return
        shown = pane.get_by_role("img", name="tea.png")
        expect(shown).to_have_js_property("naturalWidth", 30, timeout=30_000)
        assert len(given_up) == 1 and "tea.png" in given_up[0]


def test_a_file_that_goes_on_changing_is_seen(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import Error, expect

    work = tmp_path_factory.mktemp("work")
    (work / "tea.html").write_text("<h1>page 0</h1>")
    with open_app(base_url) as page:
        pane, _, _ = preview_of_a_note(page, base_url, work)
        slow = """async () => {
            const real = window.fetch;
            window.running = window.most = window.asked = 0;
            window.fetch = async (url, init) => {
                if (!String(url).endsWith("notes.txt")) return real(url, init);
                window.asked++;
                window.most = Math.max(window.most, ++window.running);
                try {
                    await new Promise((yes, no) => {
                        setTimeout(yes, 2600);
                        init.signal.addEventListener("abort", () => no(init.signal.reason));
                    });
                    return await real(url, init);
                } finally { window.running--; }
            };
        }"""
        page.evaluate(slow)
        seen: set[str] = set()
        end, n = time.monotonic() + 10, 0
        while time.monotonic() < end:
            n += 1
            (work / "notes.txt").write_text(f"edit {n}.")
            page.wait_for_timeout(700)
            seen.update(re.findall(r"edit \d+\.", pane.inner_text()))
        assert len(seen) >= 2, seen
        expect(pane.get_by_role("status")).to_contain_text("Updating")
        expect(pane).to_contain_text(f"edit {n}.", timeout=10_000)
        expect(pane.get_by_role("status")).to_have_count(0)
        assert page.evaluate("window.most") == 1  # one at a time
        asked = page.evaluate("window.asked")
        page.wait_for_timeout(3500)  # it is still checked, but not loaded for nothing
        assert page.evaluate("window.asked") == asked
        # Another file is shown at once, also in the middle of a read.
        (work / "notes.txt").write_text("last")
        until(page, lambda: page.evaluate("window.running") == 1)
        page.get_by_role("button", name="Open a file in the preview").click()
        page.get_by_role("option", name="tea.html").click()
        frame = page.frame_locator("iframe[data-preview]")
        expect(frame.get_by_role("heading", name="page 0")).to_be_visible()
        until(page, lambda: page.evaluate("window.running") == 0)
        # A page in a frame that goes on changing.
        page.route(
            "**/preview/*/*/tea.html", lambda r: (page.wait_for_timeout(1000), r.continue_())
        )
        pages: set[str] = set()
        for n in range(1, 13):
            (work / "tea.html").write_text(f"<h1>page {n}</h1>")
            page.wait_for_timeout(700)
            for f in page.frames[1:]:
                with suppress(Error):  # the next version may take its place meanwhile
                    pages.update(re.findall(r"page \d+", f.locator("body").inner_text()))
        assert len(pages) >= 2, pages
        expect(frame.get_by_role("heading", name="page 12")).to_be_visible(timeout=15_000)


def test_another_file_in_its_place_is_seen(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        pane, link, _ = preview_of_a_note(page, base_url, work)
        asked: list[str] = []
        page.on("request", lambda r: asked.append(r.url) if r.url.endswith("notes.txt") else None)
        checks: list[int] = []
        page.on(
            "response", lambda r: checks.append(r.status) if "/preview?path=" in r.url else None
        )
        until(page, lambda: len(checks) >= 3)
        bodies = [u for u in asked if "/preview?path=" not in u]
        assert not bodies  # nothing changed, so it isn't loaded again
        path, other = work / "notes.txt", work / "other"
        at = path.stat()
        other.write_bytes(b"Z" * at.st_size)
        os.utime(other, ns=(at.st_atime_ns, at.st_mtime_ns))
        other.replace(path)
        assert (path.stat().st_size, path.stat().st_mtime_ns) == (at.st_size, at.st_mtime_ns)
        expect(pane).to_contain_text("Z" * at.st_size)
        expect(link).to_be_visible()
        assert set(checks) == {200}
        assert len([u for u in asked if "/preview?path=" not in u]) == 1


def test_a_page_whose_stylesheet_goes_is_seen(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    css = work / "theme.css"
    css.write_text("h1 { color: rgb(123, 45, 67) }")
    os.utime(css, (10**9, 10**9))  # older than the page
    (work / "tea.html").write_text('<link rel=stylesheet href="theme.css"><h1>Tea</h1>')
    with open_app(base_url) as page:
        preview_of_a_note(page, base_url, work)
        checks: list[int] = []
        page.on("response", lambda r: "/preview?path=tea" in r.url and checks.append(r.status))
        page.get_by_role("button", name="Open a file in the preview").click()
        page.get_by_role("option", name="tea.html").click()
        title = page.frame_locator("iframe[data-preview]").get_by_role("heading", name="Tea")
        expect(title).to_have_css("color", "rgb(123, 45, 67)")
        # Each version gets a frame of its own. (Requests don't say it: a page that began before its
        # frame had a size loads again by itself.)
        frame = page.locator("iframe[data-preview]")
        frame.evaluate("f => f.dataset.same = '1'")
        first = len(checks)
        until(page, lambda: len(checks) >= first + 3)
        expect(frame).to_have_attribute("data-same", "1")  # nothing changed
        kept = work.parent / "kept.css"
        css.replace(kept)
        expect(title).to_have_css("color", "rgb(0, 0, 0)")
        expect(frame).not_to_have_attribute("data-same", "1")
        kept.replace(css)
        expect(title).to_have_css("color", "rgb(123, 45, 67)")


def test_a_message_with_too_many_files_waits_until_some_are_removed(base_url: str) -> None:
    from playwright.sync_api import expect

    def texts(start: int, many: int) -> list[Any]:
        names = [f"f{i:02}.txt" for i in range(start, start + many)]
        return [{"name": n, "mimeType": "text/plain", "buffer": n.encode()} for n in names]

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        box = page.get_by_role("textbox", name="Message")
        held: list[Any] = []
        uploads: list[str] = []

        def hold(route: Any) -> None:
            if route.request.method == "POST":
                held.append(route)
            else:
                route.continue_()

        page.route(re.compile(r"/api/chats$"), hold)
        page.on("request", lambda r: r.url.endswith("/attachments") and uploads.append(r.url))
        files = page.locator("input[type=file]")
        send = page.get_by_role("button", name="Send", exact=True)
        files.set_input_files(texts(0, 10))
        box.fill("Read these")
        expect(send).to_be_enabled()
        send.click()
        until(page, lambda: held)
        files.set_input_files(texts(10, 2))
        chips = page.get_by_role("list", name="Attached files").get_by_role("listitem")
        expect(chips).to_have_count(2)
        page.get_by_role("button", name="Stop generating").click()
        expect(chips).to_have_count(12)
        expect(page.get_by_text("12 files, but a message can have 10. Remove 2")).to_be_visible()
        expect(send).to_be_disabled()
        box.press("Enter")
        page.wait_for_timeout(300)
        expect(box).to_have_value("Read these")
        for route in held:
            route.continue_()
        page.unroute(re.compile(r"/api/chats$"))
        page.get_by_role("button", name="Remove f00.txt").click()
        expect(send).to_be_disabled()
        page.get_by_role("button", name="Remove f11.txt").click()
        assert not uploads
        send.click()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        [chat] = httpx.get(f"{base_url}/api/chats").json()
        message = httpx.get(f"{base_url}/api/chats/{chat['id']}").json()["messages"][0]
        names = [p["name"] for p in message["content"] if p["type"] == "attachment"]
        assert names == [f"f{i:02}.txt" for i in range(1, 11)] and len(uploads) == 10


def test_a_late_permission_for_a_question_asked_again_stays_listed(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    note = work / "notes.txt"
    with open_app(base_url) as page:
        box, url = ask_to_write(page, base_url, work)
        note.write_text("my own words")
        page.get_by_role("button", name="Run", exact=True).click()
        expect(page.get_by_text("This changed after you were asked")).to_be_visible()
        always = page.get_by_role("button", name="Always allow in this chat")
        expect(always).to_be_enabled()
        asked: list[Any] = []

        def lose(route: Any) -> None:
            asked.append(route.request.post_data_json)
            route.abort()

        page.route("**/tool-approval", lose)
        always.click()
        until(page, lambda: asked)
        settings = page.get_by_role("button", name="Chat settings", exact=True)
        settings.click()
        maybe = page.get_by_text("maybe", exact=True)
        file = page.get_by_role("button", name="Ask before running write_file")
        expect(maybe).to_be_visible()
        new_chat(page)
        page.go_back()
        expect(always).to_be_enabled()  # what the first answer led to was replayed
        page.wait_for_timeout(500)
        if not file.count():
            settings.click()
        expect(maybe).to_be_visible()
        assert note.read_text() == "my own words"
        httpx.post(f"{url}/tool-approval", json=asked[0]).raise_for_status()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        expect(maybe).to_have_count(0)
        expect(file).to_be_visible()
        file.click()
        expect(file).to_have_count(0)
        assert unasked(httpx.get(url).json()) == []
        first = note.read_text()
        page.get_by_role("button", name="Close chat settings").click()
        box.fill("Write another note")
        box.press("Enter")
        expect(always).to_be_visible()
        assert note.read_text() == first


@pytest.mark.parametrize("button", ["Run", "Skip"])
@pytest.mark.parametrize("got_there", [False, True])
def test_an_answer_that_hangs_does_not_leave_the_card_stuck(
    base_url: str, tmp_path_factory: pytest.TempPathFactory, button: str, got_there: bool
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    note = work / "notes.txt"
    with open_app(base_url) as page:
        ask_to_write(page, base_url, work)
        sent: list[Any] = []

        def hang(route: Any) -> None:
            sent.append(route.fetch() if got_there else route)

        page.route("**/tool-approval", hang)
        run = page.get_by_role("button", name="Run", exact=True)
        page.get_by_role("button", name=button, exact=True).click()
        stop = page.get_by_role("button", name="Stop generating")
        if got_there:
            expect(stop).to_have_count(0)
            before = note.read_text() if button == "Run" else ""
            page.wait_for_timeout(16_000)
            expect(run).to_have_count(0)
            assert note.exists() == (button == "Run") and len(sent) == 1
            assert not before or note.read_text() == before
            return
        expect(page.get_by_text("Sending your answer")).to_be_visible()
        expect(run).to_have_count(0)
        if shots := os.environ.get("E2E_RELIABILITY_SCREENSHOTS"):
            page.screenshot(path=f"{shots}/sending-answer.png")
        expect(run).to_be_enabled(timeout=20_000)
        expect(page.get_by_text("Your answer didn't get through")).to_be_visible()
        if shots:
            page.screenshot(path=f"{shots}/answer-lost.png")
        assert len(sent) == 1 and not note.exists()  # nothing was sent again by itself
        page.unroute("**/tool-approval")
        run.click()
        expect(stop).to_have_count(0)
        assert note.exists()


def test_a_late_answer_to_asking_again_does_not_hide_a_newer_permission(
    base_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from playwright.sync_api import expect

    work = tmp_path_factory.mktemp("work")
    with open_app(base_url) as page:
        _, url = ask_to_write(page, base_url, work)
        page.route("**/tool-approval", lambda route: route.abort())
        always = page.get_by_role("button", name="Always allow in this chat")
        always.click()
        page.get_by_role("button", name="Chat settings", exact=True).click()
        file = page.get_by_role("button", name="Ask before running write_file")
        expect(page.get_by_text("maybe", exact=True)).to_be_visible()
        expect(always).to_be_enabled()
        page.unroute("**/tool-approval")
        late: list[Any] = []

        def hold(route: Any) -> None:
            if route.request.method == "PATCH":
                late.append((route, route.fetch()))
            elif late:
                route.abort()  # it can't be looked up either
            else:
                route.continue_()

        page.route(f"**/{url.rsplit('/', 1)[1]}", hold)
        file.click()
        until(page, lambda: late)
        page.wait_for_timeout(300)  # the question's new `always_id` came with the reply
        page.get_by_role("button", name="Close chat settings").click()
        always.click()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        page.get_by_role("button", name="Chat settings", exact=True).click()
        assert unasked(httpx.get(url).json()) == ["write_file"]
        expect(file).to_be_visible()
        [(route, response)] = late
        route.fulfill(response=response)
        for _ in range(10):
            page.wait_for_timeout(50)
            assert file.is_visible()
        expect(page.get_by_text("maybe", exact=True)).to_have_count(0)


def test_a_follow_up_waits_for_a_reply_that_others_sent_for(
    base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)
        there, go = threading.Event(), threading.Event()
        real = chat_routes.history_for

        async def slow(*args: Any) -> Any:
            there.set()
            await asyncio.to_thread(go.wait, 20)
            return await real(*args)

        monkeypatch.setattr(chat_routes, "history_for", slow)
        body = {"content": "And coffee?"}  # without an id
        other = threading.Thread(target=lambda: httpx.post(f"{url}/messages", json=body))
        other.start()
        try:
            assert there.wait(10)
            page.reload()
            expect(page.get_by_text("And coffee?")).to_be_visible()
            box.fill("And milk?")
            box.press("Enter")
            expect(page.get_by_text("Not sent yet")).to_be_visible()
        finally:
            go.set()
            other.join(20)
        expect(page.get_by_role("article")).to_have_count(2)
        expect(page.get_by_text("Not sent yet")).to_have_count(0)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        box.press("Enter")
        expect(page.get_by_role("article")).to_have_count(3)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        messages = httpx.get(url).json()["messages"]
        assert len(messages) == 6
        assert [m["parent_id"] for m in messages] == [None, *(m["id"] for m in messages[:-1])]


@pytest.mark.parametrize("body", ["busy", "none"])
def test_a_message_sent_twice_does_not_come_back(base_url: str, body: str) -> None:
    from playwright.sync_api import expect

    with open_app(base_url) as page:
        box, url = ask_about_tea(page, base_url)

        def twice(route: Any) -> None:
            assert route.fetch().status == 200
            again = route.fetch()
            assert again.status == 409
            if body == "busy":
                route.fulfill(response=again, json={"detail": chat_routes.BUSY})
            else:
                route.fulfill(status=409, body="")

        page.route("**/api/chats/*/messages", twice)
        box.fill("And coffee?")
        box.press("Enter")
        expect(page.get_by_role("article")).to_have_count(2)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        page.wait_for_timeout(300)
        expect(box).to_have_value("")
        assert len(httpx.get(url).json()["messages"]) == 4


def side_chats_top_right(page: Any) -> None:
    """At the top left, the default, they would cover the replies' buttons."""
    page.evaluate(
        "localStorage.setItem('yudus.appearance',"
        " JSON.stringify({state: {sideCorner: 'top-right'}, version: 0}))"
    )
    page.reload()


def in_front(*popups: Any) -> int:
    """Which of these popups is seen where they all overlap."""
    boxes = [p.bounding_box() for p in popups]
    x = max(b["x"] for b in boxes) + 20
    y = max(b["y"] for b in boxes) + 100
    seen = [
        p.evaluate("(e, [x, y]) => e.contains(document.elementFromPoint(x, y))", [x, y])
        for p in popups
    ]
    assert seen.count(True) == 1
    return seen.index(True)


def inside(outer: Any, inner: Any) -> None:
    a, b = outer.bounding_box(), inner.bounding_box()
    assert a["x"] <= b["x"] and b["x"] + b["width"] <= a["x"] + a["width"]
    assert a["y"] <= b["y"]


def test_choosing_an_endpoints_models(base_url: str) -> None:
    from playwright.sync_api import expect

    def saved() -> list[list[str]]:
        return [e["models"] for e in httpx.get(f"{base_url}/api/endpoints").json()]

    with open_app(base_url) as page:
        expect(page.get_by_text("2 models detected")).to_be_visible()
        [endpoint] = httpx.get(f"{base_url}/api/endpoints").json()
        page.get_by_role("button", name="Settings", exact=True).click()
        field = page.get_by_role("combobox", name="Models (optional)")
        listed = page.get_by_role("listbox", name="The server's models").get_by_role("option")
        chosen = page.get_by_role("list", name="Chosen models").get_by_role("listitem")

        # Picked from the list: only that one is offered, and chats use it.
        page.get_by_role("button", name="Show the server's models").click()
        expect(listed).to_have_count(2)
        listed.filter(has_text="other-model").click()
        expect(page.get_by_text("Online · 1 model ·")).to_be_visible()
        page.get_by_role("button", name="Back to chat").click()
        expect(page.get_by_role("button", name="other-model")).to_be_visible()

        # The list stays open to pick more, one right after the other.
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("button", name="Show the server's models").click()
        listed.filter(has_text="fake-model").click()
        listed.filter(has_text="other-model").click()
        listed.filter(has_text="other-model").click()
        expect(chosen).to_have_text(["fake-model", "other-model"])
        expect(page.get_by_text("Online · 2 models ·")).to_be_visible()

        # Typed, and not in the server's list.
        field.fill("typed-model")
        expect(page.get_by_text("No models match.")).to_be_visible()
        field.press("Enter")
        expect(page.get_by_text("doesn't list “typed-model”")).to_be_visible()
        assert saved() == [["fake-model", "other-model", "typed-model"]]
        page.get_by_role("button", name="Remove other-model").click()
        expect(page.get_by_text("Online · 2 models ·")).to_be_visible()

        # The form for a new endpoint asks the server before it is added. Enter picks a model or
        # adds a name and doesn't send the form; a name left in the field isn't lost unseen.
        page.get_by_role("button", name="Add endpoint").click()
        form = page.locator("form")
        form.get_by_label("Base URL").fill(endpoint["base_url"])
        field = form.get_by_role("combobox", name="Models (optional)")
        field.fill("fake")
        expect(form.get_by_role("option", name="fake-model")).to_be_visible()
        field.press("ArrowDown")
        field.press("Enter")
        field.press("Escape")
        expect(field).to_have_value("")
        field.fill("mine")
        form.get_by_role("button", name="Add", exact=True).click()
        expect(form.get_by_text("Not added yet")).to_be_visible()
        field.press("Enter")
        expect(form.get_by_role("listitem")).to_have_text(["fake-model", "mine"])
        form.get_by_role("button", name="Add", exact=True).click()
        expect(form).to_have_count(0)
        assert saved() == [["fake-model", "typed-model"], ["fake-model", "mine"]]
