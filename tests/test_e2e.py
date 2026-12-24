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
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import Workbook
from PIL import Image

from test_tools import make_pdf
from yudus_chat import desktop, main
from yudus_chat.chat_files import ChatFiles
from yudus_chat.chat_store import Chats
from yudus_chat.routes import chats as chat_routes
from yudus_chat.tools import browser as browser_tools
from yudus_chat.tools import web_search as ws
from yudus_chat.tools.registry import Preview, ToolResult

pytestmark = pytest.mark.e2e


# Stands in for a plot, so the test needs no matplotlib.
CHART = """s = '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"><circle/></svg>'
open("chart.svg", "w").write(s)"""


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
        side = "<passage>" in str(req["messages"])
        if req["messages"][-1]["role"] == "tool":
            text = "It means **Yunnan** [2]." if side else "Tea comes from **China** [1]."
            if "chart.svg" in req["messages"][-1]["content"]:
                text = "Here it is:\n\n![My chart](chart.svg)\n\nIt went up."
            delta, reason = {"content": text}, "stop"
        elif "chart" in str(req["messages"][-1]["content"]):
            fn = {"name": "run_python", "arguments": json.dumps({"code": CHART})}
            delta = {"tool_calls": [{"index": 0, "id": "c3", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "note" in str(req["messages"][-1]["content"]):
            text = f"note {len(req['messages'])}\n"
            args = json.dumps({"path": "notes.txt", "content": text})
            fn = {"name": "write_file", "arguments": args}
            delta = {"tool_calls": [{"index": 0, "id": "c5", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "press" in str(req["messages"][-1]["content"]):
            args = '{"steps": [{"action": "press", "text": "Enter"}]}'
            fn = {"name": "browser_act", "arguments": args}
            delta = {"tool_calls": [{"index": 0, "id": "c6", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "timer" in str(req["messages"][-1]["content"]):
            code = "import time; time.sleep(8)"
            fn = {"name": "run_python", "arguments": json.dumps({"code": code})}
            delta = {"tool_calls": [{"index": 0, "id": "c4", "type": "function", "function": fn}]}
            reason = "tool_calls"
        elif "python" in str(req["messages"][-1]["content"]):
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
        expect(page.get_by_role("button", name="Tools")).to_be_visible()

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


def test_side_question(base_url: str) -> None:
    from playwright.sync_api import expect

    body = {"tools_enabled": {"run_python": True}}
    httpx.put(f"{base_url}/api/settings", json=body).raise_for_status()
    with open_app(base_url) as page:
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
        tools = popup.get_by_role("button", name=re.compile("^Tools"))
        tools.click()
        menu = popup.get_by_role("menu")
        inside(popup, menu)
        python = menu.get_by_role("menuitemcheckbox", name=re.compile("run_python"))
        expect(python).to_be_checked()
        tools.press("Escape")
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

        # Another chat doesn't show it; back in this one it's as it was left.
        nav = page.get_by_role("navigation")
        ask.fill("And then")
        nav.get_by_role("button", name="New chat").click()
        expect(popup).to_have_count(0)
        nav.get_by_role("button", name=re.compile("^Tea origins")).click()
        expect(answer).to_have_count(2)
        expect(ask).to_have_value("And then")
        assert popup.bounding_box() == after

        # Other text asks before replacing it.
        reply = page.locator("main").get_by_role("article")
        reply.get_by_text("China", exact=True).dblclick()
        button.click()
        page.get_by_role("button", name="Cancel").click()
        expect(answer).to_have_count(2)

        ask.press("Escape")
        expect(popup).to_have_count(0)
        expect(box).to_be_focused()
        page.reload()
        expect(reply).to_contain_text("Tea comes from China")
        expect(page.get_by_text("Yunnan")).to_have_count(0)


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
        page.keyboard.press("Escape")
        expect(viewer).to_have_count(0)
        if path := os.environ.get("E2E_CHART_SCREENSHOT"):
            page.screenshot(path=path)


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
        expect(page.get_by_text("No room on the disk")).to_be_visible()
        expect(command).to_be_visible()
        command.click()
        expect(command).to_have_count(0)
        assert httpx.get(url).json()["allow_tools"] == []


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
        expect(page.get_by_text("No room on the disk")).to_be_visible()
        page.get_by_role("button", name="Close chat settings").click()
        until(page, lambda: len(reads) == 1)
        always.click()
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        page.get_by_role("button", name="Chat settings").click()
        expect(file).to_be_visible()
        [(route, answer)] = reads
        assert answer.json()["allow_tools"] == ["run_command"]  # from before it was allowed
        route.fulfill(response=answer)
        page.wait_for_timeout(200)
        expect(file).to_be_visible()
        expect(command).to_be_visible()
        page.unroute(chat)
        file.click()
        expect(file).to_have_count(0)
        assert httpx.get(url).json()["allow_tools"] == ["run_command"]


def until(page: Any, done: Any) -> None:
    for _ in range(100):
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
        assert httpx.get(url).json()["allow_tools"] == []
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
            assert httpx.get(url).json()["allow_tools"] == []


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
        assert httpx.get(url).json()["allow_tools"] == []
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
        assert httpx.get(url).json()["allow_tools"] == ["write_file"]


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
            assert httpx.get(url).json()["allow_tools"] == []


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
        failed = page.get_by_text("Chat settings not saved: Disk error")
        expect(failed).to_be_visible()
        expect(page.get_by_role("article")).to_contain_text("Tea comes from China")
        expect(prompt).to_have_value("Be brief")
        url = f"{base_url}/api/chats/{page.url.split('/')[-1]}"
        assert httpx.get(url).json()["system_prompt"] is None
        refuse.clear()
        page.get_by_role("button", name="Retry", exact=True).click()
        expect(failed).to_have_count(0)
        expect(prompt).to_have_value("Be brief")
        assert httpx.get(url).json()["system_prompt"] == "Be brief"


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
        assert httpx.get(url).json()["allow_tools"] == []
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
        assert httpx.get(url).json()["allow_tools"] == ["write_file"]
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


def inside(outer: Any, inner: Any) -> None:
    a, b = outer.bounding_box(), inner.bounding_box()
    assert a["x"] <= b["x"] and b["x"] + b["width"] <= a["x"] + a["width"]
    assert a["y"] <= b["y"]
