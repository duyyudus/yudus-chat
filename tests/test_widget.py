"""The `widget` tool: which pages it takes, and what it tells the model."""

# ruff: noqa: F811

import json

import pytest
from fastapi.testclient import TestClient

from test_chats import FakeLLM, delta
from test_tools import call_chunks, chat, client, llm, send  # noqa: F401 (fixtures)
from yudus_chat.context_fit import LEFT_OUT_PAGE, _short_arguments
from yudus_chat.tools import widget
from yudus_chat.tools.registry import ArgumentError, CallRunner, ToolContext

GOOD = """<style>p { color: var(--accent) }</style>
<label>Rate <input type="range" id="r" oninput="show()"></label><p id="out"></p>
<svg xmlns="http://www.w3.org/2000/svg"><use href="#a"/></svg><img src="data:image/gif;base64,R0">
<script type="application/json">{not js}</script>
<script>
  const out = document.getElementById("out");
  function show() { out.textContent = `${r.value ?? 0}% </p> // http://a.example`; }
  show();
</script>"""


async def call(args: dict) -> "widget.ToolResult":
    runner = CallRunner([widget.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    return (await runner.run("c1", "widget", args)).result


async def test_a_page_that_works() -> None:
    out = await call({"html": GOOD, "title": " Interest "})
    assert out.ok, out.text
    assert out.meta == {"title": "Interest"}
    assert "Interest" in out.text and "<script>" not in out.text
    assert (await call({"code": GOOD})).ok  # a loose model's name for it


@pytest.mark.parametrize(
    ("html", "said"),
    [
        ("  ", "Give the page"),
        ("Just words", "no HTML elements"),
        ('<script src="https://cdn.example/d3.js"></script>', "cdn.example/d3.js"),
        ('<script src="chart.js"></script>', "chart.js"),
        ('<link rel="stylesheet" href="//fonts.example/a.css">', "fonts.example"),
        ('<img src="https://a.example/b.png">', "b.png"),
        ("<style>@import 'x.css';</style>", "@import"),
        ("<style>p { background: url(https://a.example/b.png) }</style>", "a.example"),
        ('<p style="background: url(//a.example/b)">', "style of <p>"),
        ('<script type="module">import x from "https://a.example/x.js"</script>', "x.js"),
        ('<script>fetch("https://a.example/data")</script>', "a.example/data"),
        ('<script src="data:text/javascript,1"></script>', "script src"),
        ('<iframe src="data:text/html,hi"></iframe>', "iframe src"),
        ('<link rel="stylesheet" href="data:text/css,p{}">', "link href"),
        ('<img srcset="https://a.example/b.png 2x">', "img srcset"),
        ('<img srcset="data:image/gif;base64,R0//x 1x, b.png 2x">', "img srcset"),
        ('<img srcset="data:image/gif;base64,R0, //a.example/b.png 2x">', "img srcset"),
        ('<script src="about:blank"></script>', "script src"),
        ('<link rel="stylesheet icon" href="data:,">', "link href"),
        ("<p>a</p><script>const s = 'a'; fetch('b.json')</script>", "fetch('b.json')"),
        ('<video poster="b.png"></video>', "video poster"),
        ('<svg><image xlink:href="b.png"/></svg>', "image xlink:href"),
        ("<style>p { background: url(b.png) }</style>", "url(b.png)"),
        ("<p>Hi</p><script>return 1</script>", "SyntaxError"),
        ('<script type="module">let a = ;</script>', "SyntaxError"),
        ("<p>Hi</p><script>let a = 1;", "cut off"),
        ("<p>Hi</p><script>let a = ;</script>", "SyntaxError"),
        ("<script>let a = 1</script><script>function (</script>", "script 2"),
        ("<p>" + "x" * widget.MAX_HTML, "too long"),
    ],
)
async def test_a_page_that_cannot_work_goes_back_to_the_model(html: str, said: str) -> None:
    out = await call({"html": html})
    assert not out.ok and said in out.text


async def test_nothing_of_it_runs_here() -> None:
    assert (await call({"html": "<p>a</p><script>while (true) {}</script>"})).ok


@pytest.mark.parametrize(
    "html",
    [
        '<p>a</p><script>// data from "https://a.example"\nconst from = "x"</script>',
        """<p>a</p><script>const s = 'copied from "https://a.example"'</script>""",
        "<p>a</p><script>\n  // once: fetch('https://a.example')\n</script>",
        "<p>a</p><script>/* fetch('a') */ const s = \"use fetch('b')\", t = `import('c')`</script>",
        '<iframe src="about:blank"></iframe><link rel="shortcut icon" href="data:,">',
        "<style>/* url(a.png) */ p { fill: url(#g); background: url('data:image/gif;,') }</style>",
        '<img srcset="data:image/gif;base64,R0//x 2x"><link rel="icon" href="data:,">',
        '<p>a</p><script type="module">const a = await 1; export {}</script>',
    ],
)
async def test_what_only_looks_like_loading_is_fine(html: str) -> None:
    out = await call({"html": html})
    assert out.ok, out.text


@pytest.mark.parametrize("end", ["\n", "\r\n"])
async def test_a_fence_around_the_page_goes(end: str) -> None:
    runner = CallRunner([widget.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    fenced = {"html": f"```html{end}<p>Hi</p>{end}```"}
    first = await runner.run("c1", "widget", dict(fenced))
    again = await runner.run("c2", "widget", dict(fenced))
    assert first.result.ok and first.arguments == {"html": "<p>Hi</p>"}
    # Also when it comes again: the chat tells by its page that it is the same one.
    assert again.cached and again.arguments == first.arguments
    ends = {"html": f"<pre>{end}```{end}a{end}```"}  # a page that only ends with one
    assert (await runner.run("c3", "widget", dict(ends))).arguments == ends


def test_the_chat_gets_the_mended_arguments(client: TestClient, llm: FakeLLM, chat: dict) -> None:
    llm.reply(*call_chunks(("c1", "widget", {"code": "<p>Hi</p>", "name": "Greeting"})))
    llm.reply(delta(content="There."))
    [result] = [d for e, d in send(client, chat["id"], "hi") if e == "tool_result"]
    assert result["arguments"] == {"html": "<p>Hi</p>", "title": "Greeting"}
    llm.reply(*call_chunks(("c1", "widget", {"html": "<p>Ho</p>"})))
    llm.reply(delta(content="There."))
    [result] = [d for e, d in send(client, chat["id"], "hi") if e == "tool_result"]
    assert "arguments" not in result  # they were right


def test_an_old_page_can_be_left_out_of_a_request() -> None:
    page = json.dumps({"title": "Loan", "html": "<p>" + "x" * 2000})
    short = json.loads(_short_arguments("widget", page) or "")
    assert short == {"title": "Loan", "html": LEFT_OUT_PAGE}
    with pytest.raises(ArgumentError):
        widget.check(LEFT_OUT_PAGE)
