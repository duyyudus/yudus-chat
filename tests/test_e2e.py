"""One pass through the real app: built frontend, backend, fake model server, real browser.

    uv run --group e2e pytest -m e2e

Build the frontend first. Uses the installed Edge; set E2E_BROWSER=chrome for Chrome.
"""

import io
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
from openpyxl import Workbook

from test_tools import make_pdf
from yudus_chat import desktop, main
from yudus_chat.tools import web_search as ws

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


def inside(outer: Any, inner: Any) -> None:
    a, b = outer.bounding_box(), inner.bounding_box()
    assert a["x"] <= b["x"] and b["x"] + b["width"] <= a["x"] + a["width"]
    assert a["y"] <= b["y"]
