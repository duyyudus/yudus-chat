"""The browser tools, on pages served by the test itself, in the Chrome or Edge installed here."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
import websockets

from yudus_chat import workspace
from yudus_chat.browser import Browsers, find_browser, local
from yudus_chat.browser.cdp import Cdp, CdpError
from yudus_chat.browser.session import (
    IDLE_SECONDS,
    MAX_HELD,
    BrowserError,
    ChatBrowser,
    Download,
    Tab,
    Viewer,
    file_name,
    key_events,
)
from yudus_chat.checkpoints import Checkpoint, plan_undo, undo_file
from yudus_chat.routes.browser import _file
from yudus_chat.tools import browser as tool
from yudus_chat.tools import files as ft
from yudus_chat.tools import run_python
from yudus_chat.tools.registry import CallRunner, PlanChangedError, ToolContext

pytestmark = pytest.mark.skipif(find_browser() is None, reason="no Chrome or Edge here")

# ruff: noqa: E501
SHOP = """<title>Shop</title><style>.x{display:none}</style>
<h1>Welcome</h1><p>Hello <b>there</b>, see <a href="/prices?a=1">the prices</a>.</p>
<p class=x>never shown</p><script>var secret = 'not text'</script>
<form action="/order" method="post">
<label for=n>Your name</label><input id=n name=n required>
<label>Country <select name=c><option>Spain<option>France<option>Italy</select></label>
<label><input type=checkbox name=news> Send news</label>
<label>Day <input type=date name=d></label>
<label>Password <input type=password name=p></label>
<button>Order now</button></form>
<table><tr><th>Item<th>Price</tr><tr><td>Tea<td>3.50</tr></table>
<ul><li>One</li><li>Two</li></ul>
<div style="cursor:pointer" onclick="document.getElementById('o').textContent='You clicked'">Tile</div>
<p id=o></p><a href="/prices" target=_blank>In a new tab</a>
<button onclick="this.nextSibling.textContent = confirm('Really delete?') ? 'Deleted' : 'Kept'">Delete</button><span></span>
<button onclick="alert('Saved!')">Save</button>
<div id=host></div><script>host.attachShadow({mode:'open'}).innerHTML='<button>In the shadow</button>'</script>
<iframe srcdoc="<button onclick=&quot;this.textContent='Inner done'&quot;>Inner</button>"></iframe>"""
LATE = """<title>Late</title><p id=p>Loading</p><script>setTimeout(() => {
p.textContent = 'Prices: 42'; }, 250)</script>"""
COVER = """<title>Cover</title><button>Under</button><div role=dialog aria-modal=true
style="position:fixed;inset:0;background:#fff"><p>We use cookies</p>
<button onclick="this.parentNode.remove()">Refuse all</button></div>"""

# On another site: "localhost" for a page on 127.0.0.1.
NOTICE = """<title>Notice</title><p>We value your privacy</p>
<select id=s><option>All<option>Some</select><input placeholder=Reason>
<button onclick="parent.postMessage(s.value + ' ' + document.querySelector('input').value, '*')">Refuse all</button>
<iframe src="http://127.0.0.1:PORT/deep" width=300 height=80></iframe>"""
FRAMED = """<title>Framed</title><h1>News</h1><p>First story</p><div style="height:3000px"></div>
<iframe id=ad src="http://localhost:PORT/ad" width=300 height=100></iframe>
<iframe src="http://localhost:PORT/recaptcha/box" width=300 height=100></iframe>
<iframe id=n src="http://localhost:PORT/notice" style="position:fixed;left:50px;top:300px;width:600px;height:400px;background:#fff"></iframe>
<script>onmessage = e => { n.remove(); document.querySelector('p').textContent = 'Chosen: ' + e.data }</script>"""


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
    except asyncio.IncompleteReadError:  # opened ahead of time and not used
        writer.close()
        return
    path = head.split(" ")[1]
    size = re.search(r"content-length: (\d+)", head, re.IGNORECASE)
    body = (await reader.readexactly(int(size.group(1)))).decode() if size else ""
    extra = ""
    pages = {"/": SHOP, "/late": LATE, "/cover": COVER, "/order": f"<title>Ok</title>Got {body}"}
    port = writer.get_extra_info("sockname")[1]
    pages |= {
        "/details": "<title>One</title><button onclick=\"this.textContent='Shown'\">Show details"
        "</button><ul><li>Tea <button onclick=\"this.textContent='Gone'\">Remove</button></ul>"
        "<a id=a href=/prices>More</a>",
        "/list": "<title>List</title><button onclick=\"document.querySelector('li').firstChild.data"
        " = 'Coffee '\">Refresh</button><ul><li>Tea <button onclick=\"this.textContent='Gone'\">"
        "Remove</button></ul><div><div>Milk</div><div><button>Edit</button><button>Drop</button>"
        "</div></div>",
        "/spa": "<title>Items</title><button onclick=\"history.pushState(0,'','/item/2')\">Next"
        "</button><button onclick=\"this.textContent='Applied '+location.pathname\">Apply</button>",
        "/plans": "<title>Plans</title><button onclick=\"p.innerHTML='<option>None<option value=x>"
        "Basic Plus'\">More</button><select id=p aria-label=Plan><option>None<option value=b>Basic"
        "</select>",
        "/count": '<title>Count</title><p id=n>0</p><button onclick="n.textContent++">Add'
        "</button><button onclick=\"this.textContent='Shown'\">Show</button>",
        "/confirm": "<title>Two</title><button onclick=\"this.textContent='Ordered'\">Confirm "
        "order</button>",
        "/export": "<title>Late</title><button onclick=\"setTimeout(()=>{location='/file'},"
        '2500)">Export</button>',
        "/framed": FRAMED,
        "/notice": NOTICE,
        "/deep": "<button onclick=\"this.textContent='Deep done'\">Deep</button>",
        "/ad": "<a href=/prices>Buy now</a>",
    }
    pages = {k: v.replace("PORT", str(port)) for k, v in pages.items()}
    if path == "/long":
        page = "<title>Long</title>" + "".join(
            f"<p>Line {i} {'word ' * 20}</p>" for i in range(400)
        )
    elif path == "/files":
        page = (
            "<title>Files</title><a href=/file>Data</a> <a href=/guide.pdf>Guide</a> "
            "<a href=/prices>Prices</a> <a href=/setup.exe download>Setup</a>"
            "<button onclick=\"const a=document.createElement('a');a.download='made.csv';"
            "a.href=window.URL.createObjectURL(new Blob(['a,b']));a.click()\">Export</button>"
            "<a href=/file target=_blank>Other tab</a>"
        )
    elif path.startswith("/guide"):
        page, extra = "%PDF-1.4 guide", "Content-Type: application/pdf\r\n"
    elif path == "/setup.exe":
        page, extra = "MZ", "Content-Type: application/octet-stream\r\n"
    elif path.startswith("/file"):
        page, extra = "data", "Content-Disposition: attachment; filename=data.csv\r\n"
    else:
        page = pages.get(path, f"<title>Prices</title><h2>Prices</h2>At {path}")
    data = page.encode()
    writer.write(
        "HTTP/1.1 200 OK\r\n"
        f"{'' if 'Content-Type' in extra else 'Content-Type: text/html; charset=utf-8'}"
        f"{'' if 'Content-Type' in extra else chr(13) + chr(10)}{extra}"
        f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
        + data
    )
    await writer.drain()
    writer.close()


@pytest_asyncio.fixture
async def site() -> AsyncIterator[str]:
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    server.close()


@pytest_asyncio.fixture
async def ctx(tmp_path: Path) -> AsyncIterator[ToolContext]:
    browsers = Browsers(tmp_path, guard=False)
    async with httpx.AsyncClient() as http:
        yield ToolContext(http=http, settings={}, browser=browsers.of("c1"))
    await browsers.close()


def ref(text: str, name: str) -> int:
    found = re.search(rf"\[[\w ]+ (\d+): {re.escape(name)}", text)
    assert found, f"{name} not in:\n{text}"
    return int(found.group(1))


async def act(ctx: ToolContext, *steps: dict[str, Any]) -> tool.ToolResult:
    return await tool.browser_act({"steps": list(steps)}, ctx)


async def test_a_page_as_text_and_a_form(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site}, ctx)).text
    assert "Page: Shop" in text and "# Welcome" in text
    assert re.search(r"Hello there, see \[link \d+: the prices → /prices\?a=1\]", text)
    assert "never shown" not in text and "not text" not in text
    assert "Item | Price\nTea | 3.50" in text and "- One\n- Two" in text
    assert 'Country = "Spain"; options: Spain | France | Italy' in text
    assert "In the shadow" in text and "Inner" in text

    # A password is for the user.
    with pytest.raises(BrowserError, match="ask the user"):
        await tool.preview(
            {"steps": [{"ref": ref(text, "Password"), "action": "type", "text": "x"}]}, ctx
        )
    refused = await act(ctx, {"ref": ref(text, "Password"), "action": "type", "text": "x"})
    assert not refused.ok and "ask the user" in refused.text

    steps = [
        {"ref": ref(text, "Your name"), "action": "type", "text": "Zoë Nguyễn"},
        {"ref": ref(text, "Country"), "action": "select", "text": "france"},
        {"ref": ref(text, "Send news"), "action": "click"},
        {"ref": ref(text, "Day"), "action": "type", "text": "2026-12-31"},
        {"ref": ref(text, "Order now"), "action": "click"},
    ]
    shown = await tool.preview({"steps": steps}, ctx)
    assert shown["steps"][0] == "Type “Zoë Nguyễn” into textbox “Your name”"
    assert await tool.unasked({"steps": steps}, ctx) is None
    res = await act(ctx, *steps)
    assert res.ok and "Page: Ok" in res.text
    assert "n=Zo%C3%AB+Nguy%E1%BB%85n&c=France&news=on&d=2026-12-31&p=" in res.text


async def test_what_changed_dialogs_tabs_and_frames(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site}, ctx)).text
    res = await act(ctx, {"ref": ref(text, "Tile"), "action": "click"})
    assert "New on the page" in res.text and res.text.endswith("You clicked")
    assert "Welcome" not in res.text

    res = await act(ctx, {"ref": ref(text, "Delete"), "action": "click"})
    assert "The page asks: Really delete?" in res.text
    assert "waits until this is answered" in (await tool.browser_read({}, ctx)).text
    assert "Kept" in (await act(ctx, {"action": "dismiss"})).text
    res = await act(ctx, {"ref": ref(text, "Delete"), "action": "click"}, {"action": "accept"})
    assert "Deleted" in res.text
    assert (
        "showed a message: Saved!"
        in (await act(ctx, {"ref": ref(text, "Save"), "action": "click"})).text
    )

    res = await act(ctx, {"ref": ref(text, "Inner"), "action": "click"})
    assert "Inner done" in res.text

    # A link to another page needs no asking; a new tab is followed.
    link = {"steps": [{"ref": ref(text, "In a new tab"), "action": "click"}]}
    run = await tool.unasked(link, ctx)
    assert run is not None
    res = await run()
    assert "Page: Prices" in res.text and "2. Prices (this one)" in res.text
    res = await act(ctx, {"action": "close_tab"})
    assert "Page: Shop" in res.text
    res = await act(ctx, {"ref": 9999, "action": "click"})
    assert not res.ok and "nothing numbered 9999" in res.text


async def approving(ctx: ToolContext, name: str, args: dict, *meanwhile: Any) -> tuple[Any, list]:
    """Run a call; each time the user is asked, one of `meanwhile` happens before they agree."""
    asked: list[dict[str, Any]] = []
    left = list(meanwhile)

    async def approve(_id: str, _tool: Any, _args: Any, preview: dict[str, Any]) -> bool:
        asked.append(preview)
        if left:
            await left.pop(0)()
        return True

    return await CallRunner(tool.TOOLS, ctx, approve).run("a", name, args), asked


async def test_a_click_is_only_for_what_the_user_was_shown(ctx: ToolContext, site: str) -> None:
    browser = ctx.browser
    assert browser is not None

    async def fresh() -> str:
        return (await tool.browser_open({"url": site + "/details"}, ctx)).text

    async def script(code: str) -> None:
        assert browser.tab is not None
        await browser.send(browser.tab, "Runtime.evaluate", expression=code)

    text = await fresh()
    first = browser.tab
    show = {"steps": [{"ref": ref(text, "Show details"), "action": "click"}]}

    # Another tab, where the same number is another button.
    async def other_tab() -> None:
        await tool.browser_open({"url": site + "/confirm", "new_tab": True}, ctx)

    outcome, asked = await approving(ctx, "browser_act", show, other_tab)
    assert [a["steps"] for a in asked] == [
        ["Click button “Show details”"],
        ["Click button “Confirm order”"],  # asked anew, about what it would click now
    ]
    assert asked[1]["asked_again"] and "Ordered" in outcome.result.text
    assert first is not None
    await browser.pick(first)
    assert "Show details" in (await tool.browser_read({}, ctx)).text

    # Another page in the same tab; numbers start again there.
    async def other_page() -> None:
        await tool.browser_open({"url": site + "/confirm"}, ctx)

    _, asked = await approving(ctx, "browser_act", show, other_page)
    assert len(asked) == 2 and asked[1]["steps"] == ["Click button “Confirm order”"]

    # The same button with another label, or in a row that is about something else now.
    for name, code in (
        ("Show details", "document.querySelector('button').textContent = 'Pay'"),
        ("Remove", "document.querySelector('li').firstChild.data = 'Coffee '"),
    ):
        text = await fresh()
        args = {"steps": [{"ref": ref(text, name), "action": "click"}]}
        _, asked = await approving(ctx, "browser_act", args, lambda code=code: script(code))
        assert len(asked) == 2, name

    # A question of the page that wasn't there. What came doesn't matter to a call once asked.
    text = await fresh()
    await script("setTimeout(() => confirm('Pay now?'), 300)")

    async def question() -> None:
        assert browser.tab is not None
        await asyncio.wait_for(browser.tab.asked.wait(), 5)

    accept = {"steps": [{"ref": ref(text, "Show details"), "action": "click"}]}
    outcome, asked = await approving(ctx, "browser_act", accept, question)
    assert len(asked) == 2 and asked[1]["question"] == "Pay now?"
    await act(ctx, {"action": "dismiss"})

    # Nothing changed, or only something else on the page: asked once.
    text = await fresh()
    _, asked = await approving(
        ctx,
        "browser_act",
        {"steps": [{"ref": ref(text, "Show details"), "action": "click"}]},
        lambda: script("document.title = 'x'; document.querySelector('a').textContent = 'y'"),
    )
    assert len(asked) == 1


async def test_a_later_step_is_only_for_the_item_that_was_shown(
    ctx: ToolContext, site: str
) -> None:
    text = (await tool.browser_open({"url": site + "/list"}, ctx)).text
    steps = [
        {"ref": ref(text, "Refresh"), "action": "click"},
        {"ref": ref(text, "Remove"), "action": "click"},
    ]
    outcome, asked = await approving(ctx, "browser_act", {"steps": steps})
    assert [a["steps"] for a in asked] == [
        ["Click button “Refresh”", "Click button “Remove” (in “Tea”)"]
    ]
    assert "Stopped at step 2 of 2" in outcome.result.text and "in “Coffee”" in outcome.result.text
    assert outcome.result.meta["steps"] == ["Click button “Refresh”"]
    assert "Remove" in (await tool.browser_read({}, ctx)).text  # it wasn't clicked
    # Items that aren't in a list or table have a name too.
    drop = {"steps": [{"ref": ref(text, "Drop"), "action": "click"}]}
    assert (await tool.preview(drop, ctx))["steps"] == ["Click button “Drop” (in “Milk”)"]


@pytest.mark.parametrize("before", [0, 1])
async def test_a_click_that_was_not_confirmed_is_not_made_again_unasked(
    ctx: ToolContext, site: str, monkeypatch: pytest.MonkeyPatch, before: int
) -> None:
    browser = ctx.browser
    assert browser is not None
    text = (await tool.browser_open({"url": site + "/count"}, ctx)).text
    add = {"ref": ref(text, "Add"), "action": "click"}
    show = {"ref": ref(text, "Show"), "action": "click"}
    steps = [show, add] if before else [add]
    asked: list[bool] = []

    async def approve(_id: str, _tool: Any, _args: Any, preview: dict[str, Any]) -> bool:
        if preview.get("always_asks"):  # the chat allows the tool, so nothing else asks
            asked.append(preview["uncertain"])
        return True

    runner = CallRunner(tool.TOOLS, ctx, approve)
    real, clicks = browser.click, []

    async def lossy(*args: Any) -> None:
        await real(*args)
        clicks.append(1)
        if len(clicks) == before + 1:
            raise CdpError("The browser didn't answer in 30 seconds")

    monkeypatch.setattr(browser, "click", lossy)
    outcome = await runner.run("a", "browser_act", {"steps": steps})
    assert outcome.status == "unknown" and len(outcome.result.meta["steps"]) == before
    assert "didn't confirm it" in outcome.result.text and not asked
    # Again, in other words: only the step that may not have been done.
    outcome = await runner.run("b", "browser_act", {"steps": [add]})
    assert asked == [True] and outcome.status == "done" and outcome.confirmed
    await runner.run("c", "browser_act", {"steps": [add]})
    assert asked == [True]
    assert "\n3\n" in (await tool.browser_read({}, ctx)).text


@pytest.mark.parametrize("by", ["retry", "user"])
async def test_only_the_same_step_or_the_user_settles_an_unknown_one(
    ctx: ToolContext, site: str, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    from yudus_chat import generation as gm
    from yudus_chat.chat_store import Message

    browser = ctx.browser
    assert browser is not None
    text = (await tool.browser_open({"url": site + "/count"}, ctx)).text
    add, show = (
        {"steps": [{"ref": ref(text, name), "action": "click"}]} for name in ("Add", "Show")
    )
    asked: list[list[str]] = []
    says: Any = True

    async def approve(_id: str, _tool: Any, _args: Any, preview: dict[str, Any]) -> bool | str:
        if preview.get("always_asks"):
            asked.append(preview["unsettled"])
        return says

    calls: list[dict[str, Any]] = []

    async def run(args: dict[str, Any], reload: bool = False) -> int:
        """Whether it asked. `reload`: in a new reply, which knows the last ones from the chat."""
        if reload:
            m = Message(
                "m", "c", None, "assistant", "", "2026-12-23", tool_calls=[{"calls": calls}]
            )
            ctx.uncertain[:] = gm._as_run(gm.uncertain_calls([m]), tool.TOOLS)
        before = len(asked)
        o = await CallRunner(tool.TOOLS, ctx, approve).run(str(len(calls)), "browser_act", args)
        calls.append(
            {
                "name": o.name,
                "arguments": o.arguments,
                "status": o.status,
                "ok": o.result.ok,
                "meta": json.loads(json.dumps(o.result.meta)),
                "confirmed": o.confirmed,
                "settled": o.settled,
            }
        )
        return len(asked) - before

    real = browser.click

    async def lossy(*args: Any) -> None:
        await real(*args)
        raise CdpError("The browser didn't answer in 30 seconds")

    with monkeypatch.context() as m:
        m.setattr(browser, "click", lossy)
        assert await run(add) == 0
    assert calls[0]["status"] == "unknown"
    assert await run(show) == 1  # allowed and done, which says nothing about Add
    assert await run(show) == 1
    assert await run(show, reload=True) == 1
    assert asked[-1] == ["Click button “Add”"]
    if by == "user":
        says = "settled"
        assert await run(show) == 1
    else:
        assert await run(add, reload=True) == 1
    says = True
    assert await run(add) == 0
    assert await run(add, reload=True) == 0


async def test_later_steps_stay_on_the_address_that_was_shown(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site + "/spa#first"}, ctx)).text
    steps = [{"ref": ref(text, name), "action": "click"} for name in ("Next", "Apply")]
    outcome, asked = await approving(ctx, "browser_act", {"steps": steps})
    assert len(asked) == 1 and "Stopped at step 2 of 2" in outcome.result.text
    assert "/item/2" in outcome.result.text and "Applied" not in outcome.result.text
    outcome, _ = await approving(ctx, "browser_act", {"steps": steps[1:]})
    assert "Applied /item/2" in outcome.result.text


async def test_a_step_on_another_route_does_not_settle_an_unknown_one(
    ctx: ToolContext, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = ctx.browser
    assert browser is not None
    asked: list[Any] = []

    async def approve(_id: str, _tool: Any, _args: Any, preview: dict[str, Any]) -> bool:
        asked.append(preview.get("unsettled"))
        return True

    runner = CallRunner(tool.TOOLS, ctx, approve)

    async def add(route: str) -> str:
        text = (await tool.browser_open({"url": f"{site}/count#{route}"}, ctx)).text
        steps = [{"ref": ref(text, "Add"), "action": "click"}]
        return (await runner.run(str(len(asked)), "browser_act", {"steps": steps})).status

    real = browser.click

    async def lossy(*args: Any) -> None:
        await real(*args)
        raise CdpError("The browser didn't answer in 30 seconds")

    with monkeypatch.context() as m:
        m.setattr(browser, "click", lossy)
        assert await add("first") == "unknown"
    warning = ["Click button “Add”"]
    assert [await add(r) for r in ("second", "first", "first")] == ["done"] * 3
    assert asked == [None, warning, warning, None]


async def test_only_the_option_that_was_shown_is_chosen(ctx: ToolContext, site: str) -> None:
    async def page() -> str:
        return (await tool.browser_open({"url": site + "/plans"}, ctx)).text

    async def chosen() -> str:
        assert ctx.browser and ctx.browser.tab
        return str(await ctx.browser.on(ctx.browser.tab, "valueOf", ref(text, "Plan")))

    async def options(html: str) -> None:
        assert ctx.browser and ctx.browser.tab
        await ctx.browser.send(
            ctx.browser.tab, "Runtime.evaluate", expression=f"p.innerHTML = {json.dumps(html)}"
        )

    text = await page()
    step = {"ref": ref(text, "Plan"), "action": "select", "text": "basic"}
    for html, now in (
        ("<option>None<option value=x>Basic Plus", "Basic Plus"),  # only a part of the name now
        ("<option>None<option value=b>Basic Trial", "Basic Trial"),  # the same value
        ("<option>None<option value=c>Basic", "Basic"),  # the same name
    ):
        text = await page()

        async def swap(html: str = html) -> None:
            await options(html)

        outcome, asked = await approving(ctx, "browser_act", {"steps": [step]}, swap)
        assert [a["steps"] for a in asked] == [
            ["Choose “Basic” in select “Plan”"],
            [f"Choose “{now}” in select “Plan”"],
        ]
        assert outcome.result.ok and f"Choose “{now}”" in outcome.result.text
    # The step before it changes the options.
    text = await page()
    more = {"ref": ref(text, "More"), "action": "click"}
    outcome, asked = await approving(ctx, "browser_act", {"steps": [more, step]})
    assert len(asked) == 1 and "“Basic Plus” now" in outcome.result.text
    assert await chosen() in ("None", "")
    # It brings the option: only one of just that name will do.
    for wanted, works in (("plus", False), ("basic plus", True)):
        text = await page()
        outcome, asked = await approving(
            ctx, "browser_act", {"steps": [more, {**step, "text": wanted}]}
        )
        assert len(asked) == 1 and ("Stopped" not in outcome.result.text) is works


async def test_steps_that_were_done_count_even_if_the_page_can_not_be_read(
    ctx: ToolContext, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = ctx.browser
    assert browser is not None
    text = (await tool.browser_open({"url": site + "/count"}, ctx)).text

    async def broken(*_: Any) -> None:
        raise BrowserError("The page couldn't be read.")

    with monkeypatch.context() as m:
        m.setattr(browser, "settle", broken)
        m.setattr(browser, "read", broken)
        res = await act(ctx, {"ref": ref(text, "Add"), "action": "click"})
    assert res.ok and "Done: Click button “Add”" in res.text and "couldn't be read" in res.text


@pytest.mark.parametrize("slow", ["late", "too late", "broken"])
async def test_a_new_tab_is_waited_for(
    ctx: ToolContext, site: str, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    from yudus_chat.browser import session

    browser = ctx.browser
    assert browser is not None
    text = (await tool.browser_open({"url": site}, ctx)).text
    real = browser._attach_frames

    async def attach(of: str) -> None:
        await asyncio.sleep(1.3)
        if slow == "broken":
            raise CdpError("No answer")
        await real(of)

    monkeypatch.setattr(browser, "_attach_frames", attach)
    if slow == "too late":
        monkeypatch.setattr(session, "POPUP_SECONDS", 0.3)
    link = {"ref": ref(text, "In a new tab"), "action": "click"}
    res = await act(ctx, link)
    if slow == "late":
        assert "Page: Prices" in res.text and "2. Prices (this one)" in res.text
        return
    assert "Page: Shop" in res.text
    if slow == "broken":
        assert "couldn't be used: No answer" in res.text and len(browser.tabs) == 1
        return
    assert "isn't ready yet" in res.text
    monkeypatch.setattr(session, "POPUP_SECONDS", 10)
    assert "Page: Prices" in (await tool.browser_read({}, ctx)).text


async def test_later_steps_and_links_are_checked_too(ctx: ToolContext, site: str) -> None:
    browser = ctx.browser
    assert browser is not None
    text = (await tool.browser_open({"url": site + "/details"}, ctx)).text
    more, show = ref(text, "More"), ref(text, "Show details")
    # After the first step the page is another one, with its own numbers.
    steps = [{"ref": more, "action": "click"}, {"ref": show, "action": "click"}]
    outcome, asked = await approving(ctx, "browser_act", {"steps": steps})
    assert len(asked) == 1 and "Stopped at step 2" in outcome.result.text
    assert "the page is another one now" in outcome.result.text

    # A link is followed without asking, unless it leads elsewhere by then.
    text = (await tool.browser_open({"url": site + "/details"}, ctx)).text
    link = {"steps": [{"ref": ref(text, "More"), "action": "click"}]}
    run = await tool.unasked(link, ctx)
    assert run is not None and browser.tab is not None
    code = "document.getElementById('a').href = '/order'"
    await browser.send(browser.tab, "Runtime.evaluate", expression=code)
    with pytest.raises(PlanChangedError):
        await run()
    outcome, asked = await approving(ctx, "browser_act", link)
    assert not asked and "/order" in outcome.result.text


async def test_saving_is_only_what_the_user_was_shown(
    ctx: ToolContext, site: str, saving: Path
) -> None:
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text

    async def other_page() -> None:
        await tool.browser_open({"url": site + "/details"}, ctx)

    args = {"ref": ref(text, "Data")}
    outcome, asked = await approving(ctx, "browser_save", args, other_page)
    assert len(asked) == 2 and "Data" in asked[0]["what"] and "Data" not in asked[1]["what"]
    await tool.browser_open({"url": site + "/files"}, ctx)
    outcome, asked = await approving(ctx, "browser_save", args)
    assert len(asked) == 1 and outcome.result.meta["path"] == "data.csv"


def _all_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("case", ["renamed", "folder", "file", "same", "slash"])
async def test_a_place_means_what_the_user_was_shown(
    ctx: ToolContext,
    site: str,
    saving: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    late: bool,
) -> None:
    """What is at the path changes while the user is asked, or (`late`) just before the write."""
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    reports, exact = saving / "reports", saving / "exact.csv"
    if case in ("renamed", "slash"):
        reports.mkdir()
    path = {"renamed": "reports", "slash": "reports/"}.get(case, "exact.csv")

    def change() -> None:
        if case in ("renamed", "slash"):
            reports.rename(saving / "archive")
        elif case == "folder":
            exact.mkdir()
        elif case == "file":
            exact.write_text("mine")

    async def meanwhile() -> None:
        if not late:
            change()

    real, tries = ft.put_in_place, []

    def write(*args: Any, **kw: Any) -> None:
        tries.append(args)
        if late and len(tries) == 1:
            change()
        real(*args, **kw)

    monkeypatch.setattr(ft, "put_in_place", write)
    args = {"ref": ref(text, "Data"), "path": path}
    outcome, asked = await approving(ctx, "browser_save", args, meanwhile)
    result = outcome.result
    there = _all_in(saving)
    shown = [a["into"] for a in asked]
    if case == "same":
        assert result.ok and there == ["exact.csv"] and shown == ["exact.csv"]
    elif case == "slash" or (case == "renamed" and late):  # it goes where it was said
        assert result.ok and there == ["archive", "reports", "reports/data.csv"]
        assert shown == ["reports/"]
    elif case == "file":
        assert not result.ok and "there already" in result.text
        assert there == ["exact.csv"] and exact.read_text() == "mine"
    elif late:
        assert not result.ok and "Nothing was saved" in result.text
        assert there == ["exact.csv"] and exact.is_dir() and shown == ["exact.csv"]
    elif case == "renamed":  # asked anew, about what it means now
        assert shown == ["reports/", "reports (with the file's ending added)"]
        assert there == ["archive", "reports.csv"]
    else:
        assert shown == ["exact.csv", "exact.csv/"]
        assert there == ["exact.csv", "exact.csv/data.csv"]


async def test_a_place_that_changes_during_the_download(
    ctx: ToolContext, site: str, saving: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = ctx.browser
    assert chat is not None
    (saving / "reports").mkdir()
    fetch = chat.fetch

    async def slow(url: str) -> Any:
        got = await fetch(url)
        (saving / "reports").rename(saving / "archive")
        return got

    monkeypatch.setattr(chat, "fetch", slow)
    args = {"url": site + "/file", "path": "reports"}
    for asks in (True, False):  # also if it runs without asking
        if asks:
            outcome, asked = await approving(ctx, "browser_save", args)
            assert len(asked) == 1 and "was to be a folder" in outcome.result.text
        else:
            (saving / "archive").rename(saving / "reports")
            with pytest.raises(BrowserError, match="was to be a folder"):
                await tool.browser_save(args, ctx)
        assert os.listdir(saving) == ["archive"] and not os.listdir(saving / "archive")


async def test_waiting_covering_searching_and_files(ctx: ToolContext, site: str) -> None:
    assert "Prices: 42" in (await tool.browser_open({"url": site + "/late"}, ctx)).text
    text = (await tool.browser_open({"url": site + "/cover"}, ctx)).text
    assert text.index("We use cookies") < text.index("Under")
    res = await act(ctx, {"ref": ref(text, "Under"), "action": "click"})
    assert not res.ok and "is covered by" in res.text and "We use cookies" in res.text
    res = await act(
        ctx,
        {"ref": ref(text, "Refuse"), "action": "click"},
        {"ref": ref(text, "Under"), "action": "click"},
    )
    assert res.ok and "Stopped" not in res.text

    long = await tool.browser_open({"url": site + "/long"}, ctx)
    assert "Part 1 of" in long.text and len(long.text) < 13_000
    second = await tool.browser_read({"part": 2}, ctx)
    assert "Part 2 of" in second.text and "Line 0 " not in second.text
    found = await tool.browser_read({"find": "line 250 "}, ctx)
    assert "Line 250 " in found.text and "Line 252 " in found.text and "Line 253 " not in found.text

    picture = await tool.browser_read({"picture": True}, ctx)
    assert picture.model_images[0].startswith("data:image/jpeg;base64,/9j/")

    res = await tool.browser_open({"url": site + "/file"}, ctx)
    assert "offered the file 'data.csv'" in res.text


async def test_the_pane_sees_and_uses_the_same_page(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site}, ctx)).text
    chat = ctx.browser
    assert chat is not None and chat.tab is not None
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    viewer = Viewer(chat, send)
    pump = asyncio.create_task(viewer.pump())
    await viewer.handle(json.dumps({"type": "size", "width": 500, "height": 600}))
    assert viewer.size == (1000, 1200)
    chat.viewer = viewer
    await viewer.follow(None, chat.tab)
    place = await chat.locate(chat.tab, ref(text, "Your name"))
    at = {"x": place["x"] / 1000, "y": place["y"] / 1200}
    for action in ("down", "up"):
        await viewer.handle(json.dumps({"type": "mouse", "action": action, **at}))
    for part in ("H", "i", " ", "Việt"):
        await viewer.handle(json.dumps({"type": "text", "text": part}))
    await viewer.handle(json.dumps({"type": "key", "key": "Backspace"}))
    assert 'Your name = "Hi Việ"' in (await tool.browser_read({}, ctx)).text
    for _ in range(100):
        if any(isinstance(m, bytes) for m in sent):
            break
        await asyncio.sleep(0.05)
    assert any(isinstance(m, bytes) and m.startswith(b"\xff\xd8") for m in sent)
    state = next(m for m in reversed(sent) if isinstance(m, dict) and m["type"] == "state")
    assert state["title"] == "Shop" and len(state["tabs"]) == 1

    # A select's menu isn't in the picture, so the pane gets its options.
    place = await chat.locate(chat.tab, ref(text, "Country"))
    at = {"x": place["x"] / 1000, "y": place["y"] / 1200}
    await viewer.handle(json.dumps({"type": "mouse", "action": "down", **at}))
    await asyncio.sleep(0.2)
    menu = next(m for m in sent if isinstance(m, dict) and m["type"] == "list")
    assert menu["options"] == ["Spain", "France", "Italy"] and menu["value"] == "Spain"
    pump.cancel()


async def test_private_addresses_and_other_schemes(tmp_path: Path, site: str) -> None:
    browsers = Browsers(tmp_path)
    chat = browsers.of("c1")
    async with httpx.AsyncClient() as http:
        ctx = ToolContext(http=http, settings={}, browser=chat)
        runner = CallRunner(tool.TOOLS, ctx)
        for url in (site, "http://localhost:1/", "http://192.168.0.1/", "chrome://version"):
            out = await runner.run("1", "browser_open", {"url": url})
            assert not out.result.ok, url
        # Not from a page either: the browser itself goes through the guard.
        tab = await chat.ready()
        await chat.send(tab, "Page.navigate", url=site)
        await chat.settle()
        assert "Welcome" not in json.dumps(await chat.read(tab))
        with pytest.raises(BrowserError):
            await chat.go("file:///C:/Windows/win.ini")
    await browsers.close()


async def test_local_files_and_servers(tmp_path: Path, site: str) -> None:
    folder, data = tmp_path / "work", tmp_path / "data"
    folder.mkdir()
    data.mkdir()
    secret, app = tmp_path / "secret.html", data / "app.html"
    secret.write_text("<p>Hidden words")
    app.write_text("<p>App data")
    (folder / "my map.html").write_text(
        "<title>Map</title><p>The map<script>document.write(6*7)</script>"
    )
    (folder / "link.html").write_text(f"<a href='{secret.as_uri()}'>Go</a>")
    (folder / "frame.html").write_text(f"<p>Framed<iframe src='{secret.as_uri()}'></iframe>")
    browsers = Browsers(data)
    chat = browsers.of("c1")
    chat.use_folder(folder, None, data, 1)
    asked: list[tuple[str, bool]] = []
    allow = False

    async def approve(_id: str, _tool: Any, _args: Any, preview: dict[str, Any]) -> bool:
        asked.append((preview["local"], preview["always_asks"]))
        return allow

    async with httpx.AsyncClient() as http:
        ctx = ToolContext(http=http, settings={}, browser=chat)
        runner = CallRunner(tool.TOOLS, ctx, approve)

        async def read(url: str) -> tuple[bool, str]:
            out = await runner.run("1", "browser_open", {"url": url})
            return out.result.ok, out.result.text

        # In the chat's folder: by its path or address, without asking.
        for url in ("my map.html", (folder / "my map.html").as_uri()):
            ok, text = await read(url)
            assert ok and "The map" in text and "42" in text
            assert "Address: my map.html" in text and tmp_path.name not in text
        assert not asked
        # A page there can't lead out of it.
        ok, text = await read("frame.html")
        assert "Hidden" not in text
        ok, text = await read("link.html")
        ok, text = True, (await act(ctx, {"ref": ref(text, "Go"), "action": "click"})).text
        assert "Hidden" not in text
        await asyncio.sleep(0.3)
        assert "Hidden" not in (await tool.browser_read({}, ctx)).text
        # Elsewhere the user is asked, once.
        assert not (await read(str(secret)))[0] and asked == [("file", True)]
        port = int(site.rsplit(":", 1)[1])
        assert not (await read(site))[0] and asked[1:] == [("server", True)]
        allow = True
        for url in (str(secret), site, f"localhost:{port}", str(secret)):
            ok, text = await read(url)
            assert ok and ("Hidden words" in text or "Welcome" in text), text
        assert len(asked) == 4
        # Never: the app itself, its data, the browser's own controls, other computers.
        browsers.own_ports.add(port)
        chat.local.ports.clear()
        controls = max(browsers.own_ports - {port, 1})
        for url in (site, str(app), f"http://localhost:{controls}/json", "file://server/x/a.html"):
            assert not (await read(url))[0], url
        assert len(asked) == 4
        # Nobody to ask: no.
        alone = await CallRunner(tool.TOOLS, ctx).run("1", "browser_open", {"url": "localhost:1"})
        assert not alone.result.ok and "allow" in alone.result.text

        # The user types what they want in the pane.
        async def send(message: Any) -> None:
            pass

        viewer = Viewer(chat, send)
        chat.local.files.clear()
        await viewer.handle(json.dumps({"type": "go", "url": secret.as_uri()}))
        await chat.settle()
        assert "Hidden words" in (await tool.browser_read({}, ctx)).text
        with pytest.raises(BrowserError, match="this app"):
            await viewer.handle(json.dumps({"type": "go", "url": site}))
    await browsers.close()


async def test_stopping_restarting_and_clearing(ctx: ToolContext, site: str) -> None:
    chat = ctx.browser
    assert chat is not None
    with pytest.raises(BrowserError, match="No page is open"):
        await tool.browser_read({}, ctx)
    await tool.browser_open({"url": site + "/late"}, ctx)
    await chat.browsers.stop()
    assert chat.tab is None
    assert "Page: Late" in (await tool.browser_read({}, ctx)).text  # opened again
    private = chat.browsers.of("temp", private=True)
    await private.ready()
    await private.go(site)
    await chat.browsers.forget("temp")
    assert private.tab is None and len(chat.tabs) == 1
    await chat.browsers.clear()
    assert not chat.browsers.profile.exists()


def test_keys() -> None:
    down, up = key_events("ctrl+a")
    assert down["type"] == "rawKeyDown" and down["commands"] == ["selectAll"]
    assert down["modifiers"] == 2 and up["type"] == "keyUp"
    assert key_events("Enter")[0]["text"] == "\r"
    with pytest.raises(BrowserError):
        key_events("hyper+x")


def test_only_the_app_may_connect_to_the_pane() -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from yudus_chat.main import create_app

    with TestClient(create_app(static_dir=None), base_url="http://127.0.0.1") as client:
        chat = client.post("/api/chats", json={}).json()["id"]
        path = f"/api/chats/{chat}/browser"
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(path, headers={"Origin": "https://evil.example"}),
        ):
            pass
        with client.websocket_connect("/api/chats/nope/browser") as ws:
            with pytest.raises(WebSocketDisconnect) as gone:
                ws.receive_text()
            assert gone.value.code == 4004
        with client.websocket_connect(path) as ws:
            ws.send_text('{"type": "size", "width": 600, "height": 500}')
            assert ws.receive_json()["type"] == "state"
            while (message := ws.receive()).get("bytes") is None:  # until a picture
                assert json.loads(message["text"])["type"] == "state"
        assert client.get("/api/browser").json()["found"]


async def test_a_browser_left_over_from_a_crash_is_closed(tmp_path: Path, site: str) -> None:
    crashed, again = Browsers(tmp_path, guard=False), Browsers(tmp_path, guard=False)
    old = await crashed.start()
    chat = again.of("c1")
    await chat.ready()
    await chat.go(site)
    assert old.closed.is_set() and chat.tab is not None
    await again.close()
    await crashed.close()


async def test_frames_from_other_sites(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site + "/framed"}, ctx)).text
    # What lies over the page comes first, though it is last in the document.
    assert (
        text.index("We value your privacy") < text.index("The page behind it") < text.index("News")
    )
    numbers = [int(n) for n in re.findall(r"\[\w+ (\d+):", text)]
    assert len(numbers) == len(set(numbers)) == 5
    assert "only the user can do it" in text and "recaptcha" not in text

    res = await act(ctx, {"ref": ref(text, "Deep"), "action": "click"})
    assert "Deep done" in res.text, res.text
    text = (await tool.browser_read({}, ctx)).text
    steps = [
        {"ref": ref(text, ""), "action": "select", "text": "Some"},
        {"ref": ref(text, "Reason"), "action": "type", "text": "Zoë"},
    ]
    res = await act(ctx, *steps)
    assert '= "Zoë"' in res.text and "Stopped" not in res.text, res.text
    res = await act(ctx, {"ref": ref(text, "Refuse all"), "action": "click"})
    assert "Chosen: Some Zoë" in res.text, res.text
    gone = await act(ctx, {"ref": ref(text, "Refuse all"), "action": "click"})
    assert not gone.ok

    # Far down the page, so it has to be scrolled to.
    res = await act(ctx, {"ref": ref(text, "Buy now"), "action": "click"})
    assert "At /prices" in res.text, res.text


async def test_the_users_list_in_a_frame(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site + "/framed"}, ctx)).text
    chat = ctx.browser
    assert chat is not None and chat.tab is not None
    place = await chat.locate(chat.tab, ref(text, ""))
    found, frame = await chat.list_at(chat.tab, place["x"], place["y"])
    assert found is not None and found["options"] == ["All", "Some"] and found["x"] > 50
    await chat.call(chat.tab, "choose", 0, "Some", frame=frame)
    assert '= "Some"' in (await tool.browser_read({}, ctx)).text


async def test_closing_does_not_wait_for_open_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yudus_chat.tools import fetch_page

    never = asyncio.Event()

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await never.wait()
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def connect(host: str, port: int) -> Any:
        return await asyncio.open_connection("127.0.0.1", port)

    monkeypatch.setattr(fetch_page, "_connect_public", connect)
    proxy = await fetch_page.GuardedProxy().__aenter__()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(f"CONNECT site.test:{port} HTTP/1.1\r\n\r\n".encode())
    assert b"200" in await reader.readline()
    async with asyncio.timeout(5):
        await proxy.__aexit__()
    writer.close()
    never.set()
    server.close()


@pytest.fixture
def saving(ctx: ToolContext, tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    ctx.work_dir = work
    assert ctx.browser is not None
    ctx.browser.has_folder = True
    return work


async def test_saving_files(ctx: ToolContext, site: str, saving: Path, tmp_path: Path) -> None:
    ctx.checkpoint = Checkpoint(tmp_path / "chat", "r1", saving)
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    assert ctx.browser is not None

    # A link to a file, named by the site; then again, beside the first.
    args = {"ref": ref(text, "Data")}
    shown = await tool.preview_save(args, ctx)
    assert "Data" in shown["what"] and shown["source"] == site + "/file" and not shown["into"]
    res = await tool.browser_save(args, ctx)
    assert res.ok and res.meta["path"] == "data.csv" and "untrusted" in res.text
    assert (saving / "data.csv").read_text() == "data"
    if sys.platform == "win32":
        assert "ZoneId=3" in (saving / "data.csv:Zone.Identifier").read_text()
    assert (await tool.browser_save(args, ctx)).meta["path"] == "data (1).csv"
    with pytest.raises(BrowserError, match="there already"):
        await tool.browser_save({**args, "path": "data.csv"}, ctx)

    # A PDF, which the browser would show; a folder that isn't there yet; an ending added.
    res = await tool.browser_save({"ref": ref(text, "Guide"), "path": "papers/"}, ctx)
    assert (saving / "papers/guide.pdf").read_bytes().startswith(b"%PDF")
    res = await tool.browser_save({"url": site + "/guide.pdf", "path": "papers/mine"}, ctx)
    assert res.meta["path"] == "papers/mine.pdf"

    # Made by the page's own script, so only a click gives it.
    res = await tool.browser_save({"ref": ref(text, "Export")}, ctx)
    assert res.ok and res.meta["path"] == "made.csv", res.text
    assert (saving / "made.csv").read_text() == "a,b"

    # Offered after a click of the model's, also from another tab.
    res = await act(ctx, {"ref": ref(text, "Other tab"), "action": "click"}, {"action": "wait"})
    assert "offers the file 'data.csv'" in res.text and "browser_save" in res.text
    assert not (saving / "data (2).csv").exists()
    assert (await tool.browser_save({}, ctx)).meta["path"] == "data (2).csv"
    assert not ctx.browser.downloads and not list(ctx.browser.browsers.held.iterdir())

    with pytest.raises(BrowserError, match="a web page, not a file"):
        await tool.browser_save({"url": site + "/prices"}, ctx)
    text = (await tool.browser_read({}, ctx)).text
    with pytest.raises(BrowserError, match="program"):
        await tool.browser_save({"ref": ref(text, "Setup")}, ctx)
    with pytest.raises(BrowserError, match="outside"):
        await tool.browser_save({"url": site + "/file", "path": "../x.csv"}, ctx)
    res = await tool.browser_save({"ref": ref(text, "Prices")}, ctx)
    assert not res.ok and "no file came" in res.text and "At /prices" in res.text

    plan = plan_undo(tmp_path / "chat", "r1")
    assert plan is not None and len(plan.files) == 6
    for f in plan.files:
        undo_file(f)
    assert os.listdir(saving) == []


def test_names_of_saved_files() -> None:
    names = {
        "../../.env": "env",
        "a/b\\c.csv": "c.csv",
        "Q3: figures?.xlsx": "Q3_ figures_.xlsx",
        "AGENTS.md": "saved AGENTS.md",
        "con.txt": "saved con.txt",
        "invoice\u202efdp.exe": "invoice_fdp.exe",
        "  ": "file",
        "Báo cáo.pdf": "Báo cáo.pdf",
    }
    for given, name in names.items():
        assert tool.safe_name(given) == name
    assert len(tool.safe_name("x" * 400 + ".csv")) == 154
    header = "attachment; filename=\"x.pdf\"; filename*=UTF-8''B%C3%A1o%20c%C3%A1o.pdf"
    assert file_name(header, "http://a/b", "") == "Báo cáo.pdf"
    assert file_name("", "http://a/b%20c?x=1", "text/csv") == "b c.csv"


async def _allowed(ctx: ToolContext, args: dict[str, Any]) -> tuple[tool.ToolResult, int]:
    """browser_save with "Always allow": (what it says, how often the user was asked)."""
    asked = []

    async def approve(*_: Any) -> bool:
        asked.append(1)
        return True

    save = replace(next(t for t in tool.TOOLS if t.name == "browser_save"), needs_approval=False)
    return (await CallRunner([save], ctx, approve).run("a", "browser_save", args)).result, len(
        asked
    )


@pytest.mark.parametrize("source", ["offer", "url", "ref"])
async def test_no_way_to_write_a_path_makes_it_a_program(
    ctx: ToolContext, site: str, saving: Path, source: str
) -> None:
    chat, _, _ = await _offer(ctx, site)
    chat.downloads[0].name = "payload"  # nothing in its own name to go by
    data = ref((await tool.browser_read({}, ctx)).text, "Data")
    args = {"offer": {"offer": "payload"}, "url": {"url": site + "/file"}, "ref": {"ref": data}}
    waiting = [d.name for d in chat.downloads]
    for path in (
        "a.bat",
        "a.bat ",
        "a.sh\t",
        '"a.ps1"',
        "'a.exe'",
        ' "sub/a.cmd" ',
        "a.BaT",
        "a.bat.",
        "a.bat. .",
        "sub/a.vbs...",
        "a.bat::$DATA",
        "a.txt:b.bat",
        "a.csv:b",
        ".bat",
    ):
        said, _ = await _allowed(ctx, {**args[source], "path": path})
        assert not said.ok and not os.listdir(saving), f"{path!r}: {said.text}"
        assert re.search("program or script|can't be used as a path", said.text), said.text
        assert [d.name for d in chat.downloads] == waiting  # and nothing was clicked for it
    said, asked = await _allowed(ctx, {**args[source], "path": ' "sub/my.batch.csv" '})
    assert said.ok and not asked and said.meta["path"] == "sub/my.batch.csv"


@pytest.mark.parametrize("source", ["offer", "url", "ref"])
async def test_no_way_to_write_a_path_keeps_the_user_from_being_asked(
    ctx: ToolContext, site: str, saving: Path, source: str
) -> None:
    chat, _, _ = await _offer(ctx, site)
    data = ref((await tool.browser_read({}, ctx)).text, "Data")
    args = {"offer": {"offer": "f.txt"}, "url": {"url": site + "/file"}, "ref": {"ref": data}}
    for path, real in (
        ("AGENTS.md", "AGENTS.md"),
        ("'\"CLAUDE.md\"'", "CLAUDE.md"),
        ("\"'skill.md'\"", "skill.md"),
        ("' \"server.pem\" '", "server.pem"),
        ('"\' " credentials.json" \'"', "credentials.json"),
        ("'\".claude/note.txt\"'", ".claude/note.txt"),
        ("' \".env\" '", ".env"),
    ):
        if source == "offer":
            assert chat.tab is not None
            d = Download("f", "f.txt", site, saving.parent / "f", tab=chat.tab.target)
            d.path.write_text("data")
            d.done.set()
            chat.downloads.append(d)
        said, asked = await _allowed(ctx, {**args[source], "path": path})
        assert said.ok and asked == 1, f"{path}: {said.text}"
        assert said.meta["path"].startswith(real)  # .env has no ending of its own
        folder = ft.Folder.of(ctx)  # the other tools read it the same way
        assert folder.resolve(path) == folder.root / real == tool.Place.of(folder, path).path
        assert ft.is_private_change({"path": path}, ctx) == ft.is_private(Path(real))


async def test_an_added_ending_makes_no_name_with_a_meaning(
    ctx: ToolContext, site: str, saving: Path
) -> None:
    chat, _, _ = await _offer(ctx, site)
    [d] = chat.downloads
    for name, path, whole in (
        ("a.md", "AGENTS", "AGENTS.md"),
        ("a.MD", "sub/skill", "sub/skill.MD"),
        ("a.pem", "server", "server.pem"),
    ):
        d.name = name
        said, asked = await _allowed(ctx, {"offer": name, "path": path})
        assert not said.ok and not asked and f"would be {whole}" in said.text
        assert not os.listdir(saving) and chat.downloads == [d]
    said, asked = await _allowed(ctx, {"offer": "a.pem", "path": "server.pem"})
    assert said.ok and asked == 1
    said, asked = await _allowed(ctx, {"url": site + "/file", "path": ".notes/mine"})
    assert said.ok and asked == 1 and said.meta["path"] == ".notes/mine.csv"
    said, _ = await _allowed(ctx, {"url": site + "/prices", "path": '"page.html"'})
    assert said.ok and said.meta["path"] == "page.html"  # a page, as the path asks for one


async def test_a_chat_without_a_folder_keeps_no_files(ctx: ToolContext, site: str) -> None:
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    res = await act(ctx, {"ref": ref(text, "Data"), "action": "click"}, {"action": "wait"})
    assert "wasn't saved: this chat has no folder" in res.text
    assert ctx.browser is not None and not ctx.browser.downloads


async def test_the_user_saves_a_file_from_the_pane(
    ctx: ToolContext, site: str, saving: Path
) -> None:
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    chat = ctx.browser
    assert chat is not None and chat.tab is not None

    async def send(message: Any) -> None:
        pass

    viewer = Viewer(chat, send)
    for save in (True, False):
        await chat.click(chat.tab, **await _middle(chat, ref(text, "Data")))
        for _ in range(100):
            if chat.downloads and chat.downloads[0].ready:
                break
            await asyncio.sleep(0.05)
        offered = chat.state()["files"][0]
        assert offered["name"] == "data.csv" and offered["size"] == 4 and offered["ready"]
        kind = "save_file" if save else "drop_file"
        what = {"type": kind, "id": offered["id"], "folder": "a"}
        if save:  # it was meant for another folder
            with pytest.raises(BrowserError, match="wasn't saved: the chat works in b"):
                await _file(viewer, what, str(saving), None, "b")
            assert chat.state()["files"] and not os.listdir(saving)
        await _file(viewer, what, str(saving), None, "a")
        assert not chat.state()["files"]
    assert os.listdir(saving) == ["data.csv"]
    assert (
        "The user saved data.csv from the page into a." in (await tool.browser_read({}, ctx)).text
    )


async def _offer(ctx: ToolContext, site: str) -> tuple[Any, Viewer, dict[str, Any]]:
    """data.csv waits: the chat's browser, its viewer and what the pane sends to save it."""
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    chat = ctx.browser
    assert chat is not None and chat.tab is not None

    async def send(message: Any) -> None:
        pass

    await chat.click(chat.tab, **await _middle(chat, ref(text, "Data")))
    for _ in range(100):
        if chat.downloads and chat.downloads[0].ready:
            break
        await asyncio.sleep(0.05)
    what = {"type": "save_file", "id": chat.state()["files"][0]["id"], "folder": "a"}
    return chat, Viewer(chat, send), what


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("then", ["save", "rename", "drop"])
async def test_the_model_hears_once_what_the_user_did_with_a_file(
    ctx: ToolContext, site: str, saving: Path, told: bool, then: str
) -> None:
    _, viewer, what = await _offer(ctx, site)
    if then == "rename":
        (saving / "data.csv").write_text("mine")
    if told:
        assert "call browser_save" in (await tool.browser_read({}, ctx)).text
    with pytest.raises(BrowserError, match="wasn't saved"):
        await _file(viewer, what, str(saving), None, "b")
    said = "The user "
    assert said not in (await tool.browser_read({}, ctx)).text  # nothing was saved
    if not told:
        viewer.chat.downloads[0].told = False
    await _file(
        viewer, what | ({"type": "drop_file"} if then == "drop" else {}), str(saving), None, "a"
    )
    expected = {
        "save": "The user saved data.csv from the page into a.",
        "rename": "The user saved data.csv from the page into a, as data (1).csv.",
        "drop": "The user didn't want data.csv" if told else None,
    }[then]
    text = (await tool.browser_read({}, ctx)).text
    assert (expected in text) if expected else (said not in text)
    assert said not in (await tool.browser_read({}, ctx)).text


@pytest.mark.parametrize("times", [1, 100])
async def test_a_name_taken_at_the_last_moment_is_left_alone(
    ctx: ToolContext, site: str, saving: Path, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    chat, viewer, what = await _offer(ctx, site)
    real, taken = ft.put_in_place, []

    def late(path: Path, *args: Any, **kw: Any) -> None:
        if len(taken) < times:
            path.write_text("mine")
            taken.append(path)
        real(path, *args, **kw)

    monkeypatch.setattr(ft, "put_in_place", late)
    if times == 1:
        await _file(viewer, what, str(saving), None, "a")
        assert sorted(os.listdir(saving)) == ["data (1).csv", "data.csv"]
        assert (saving / "data (1).csv").read_text() != "mine"
        assert "as data (1).csv" in (await tool.browser_read({}, ctx)).text
    else:
        with pytest.raises(BrowserError, match="its name was taken"):
            await _file(viewer, what, str(saving), None, "a")
        assert chat.state()["files"][0]["ready"]  # it can be tried again
    assert all(p.read_text() == "mine" for p in taken)


SLOW_EXPORT = """(() => {
  const b = [...document.querySelectorAll('button')].find(b => b.textContent == 'Export');
  const real = b.onclick;
  window.clicks = 0;
  b.onclick = () => { window.clicks++; WHAT };
})()"""


async def _two_tabs(ctx: ToolContext, site: str, what: str) -> tuple[Any, str]:
    """The Files page in two tabs. In the one shown, Export does `what`."""
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    chat = ctx.browser
    assert chat is not None
    first = chat.tab
    await tool.browser_open({"url": site + "/files", "new_tab": True}, ctx)
    await chat.pick(first)
    await _script(chat, chat.tab, SLOW_EXPORT.replace("WHAT", what))
    return chat, text


async def _script(chat: Any, tab: Any, code: str) -> Any:
    said = await chat.send(tab, "Runtime.evaluate", expression=code, userGesture=True)
    return said["result"].get("value")


async def _until(check: Any) -> None:
    for _ in range(300):  # 15 seconds: other tests may run at the same time
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("It never came")


@pytest.mark.parametrize(
    ("case", "what"),
    [
        ("other first", "setTimeout(() => real.call(b), 1200)"),
        ("own first", "real.call(b)"),
        ("popup", "setTimeout(() => window.open('/file2'), 600)"),
        ("only other", ""),
        ("two", "real.call(b); setTimeout(() => { location = '/file' }, 60)"),
        ("two, slowly", "real.call(b); setTimeout(() => { location = '/file' }, 1300)"),
    ],
)
async def test_a_click_saves_the_file_of_its_own_tab(
    ctx: ToolContext, site: str, saving: Path, case: str, what: str
) -> None:
    chat, text = await _two_tabs(ctx, site, what)
    shown, other = chat.tabs
    elsewhere = "[...document.links].find(a => a.textContent == 'Data').click()"

    async def in_the_other_tab() -> None:
        async def clicked() -> bool:
            return bool(await _script(chat, shown, "window.clicks"))

        await _until(clicked)
        if not case.startswith("two"):
            await _script(chat, other, elsewhere)

    race = asyncio.create_task(in_the_other_tab())
    args = {"ref": ref(text, "Export"), "path": "report.csv"}
    outcome, asked = await approving(ctx, "browser_save", args)
    await race
    said = outcome.result
    assert len(asked) == 1 and await _script(chat, shown, "window.clicks") == 1

    async def offered() -> bool:
        return (
            len(chat.downloads) == (2 if case.startswith("two") else 1) and chat.downloads[0].ready
        )

    await _until(offered)
    waiting = sorted(d.name for d in chat.downloads)
    if case == "only other" or case.startswith("two"):
        assert not said.ok and not os.listdir(saving)
    else:
        assert said.ok, said.text
        saved = (saving / "report.csv").read_text()
        assert saved == ("data" if case == "popup" else "a,b")
    if case.startswith("two"):
        assert "2 files came" in said.text and waiting == ["data.csv", "made.csv"]
        with pytest.raises(BrowserError, match="Several files wait"):
            await tool.browser_save({}, ctx)
        assert (await tool.browser_save({"offer": "made.csv"}, ctx)).meta["path"] == "made.csv"
        assert (saving / "made.csv").read_text() == "a,b"
        return
    assert waiting == ["data.csv"]
    if case == "only other":
        assert "no file came" in said.text
    else:
        said = await tool.browser_read({}, ctx)
    assert "Tab 2 offers the file 'data.csv'" in said.text


async def _press(chat: Any, tab: Any) -> None:
    """The user presses a key in a tab, in the pane."""

    async def send(message: Any) -> None:
        pass

    await chat.pick(tab)
    await Viewer(chat, send).handle('{"type": "key", "key": "ArrowDown"}')


@pytest.mark.parametrize(
    "when",
    [
        "while writing",
        "later",
        "after another click",
        "after a key",
        "after a key in another tab",
        "after a click in another tab",
        "after opening a page in another tab",
    ],
)
async def test_a_file_that_comes_after_one_was_saved_is_told(
    ctx: ToolContext, site: str, saving: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    chat, text = await _two_tabs(ctx, site, "real.call(b)")
    loop, real = asyncio.get_running_loop(), ft.put_in_place

    async def second() -> None:
        had = len(chat.downloads)
        await _script(chat, chat.tabs[0], "location = '/file'")

        async def there() -> bool:
            return len(chat.downloads) > had and chat.downloads[-1].ready

        await _until(there)

    def slow(*args: Any, **kw: Any) -> None:
        asyncio.run_coroutine_threadsafe(second(), loop).result(20)
        real(*args, **kw)

    if when == "while writing":
        monkeypatch.setattr(ft, "put_in_place", slow)
    args = {"ref": ref(text, "Export"), "path": "report.csv"}
    said = (await approving(ctx, "browser_save", args))[0].result
    assert said.ok and (saving / "report.csv").read_text() == "a,b"
    if when != "while writing":
        assert "also offers" not in said.text
        if when == "after another click":
            await act(ctx, {"ref": ref(text, "Prices"), "action": "press", "text": "Shift"})
        elif when.startswith("after a key"):
            await _press(chat, chat.tabs["another" in when])
        elif when == "after a click in another tab":
            other = {"ref": ref(text, "Prices"), "action": "press", "text": "Shift"}
            await chat.pick(chat.tabs[1])
            await tool.browser_read({}, ctx)
            await act(ctx, other)
        elif when == "after opening a page in another tab":
            await tool.browser_open({"url": site + "/late", "new_tab": True}, ctx)
        await chat.pick(chat.tabs[0])
        await second()
        said = await tool.browser_read({}, ctx)
    assert "file 'data.csv'" in said.text or "waits now: 'data.csv', from the page." in said.text
    late = "It came after 'made.csv', which was saved, and maybe from the same click on button"
    assert (late in said.text) == (when not in ("after another click", "after a key"))
    assert [d.name for d in chat.downloads] == ["data.csv"]


@pytest.mark.parametrize("case", ["only old", "old first", "own first", "only own"])
async def test_waiting_for_a_file_leaves_those_of_older_popups(
    ctx: ToolContext, site: str, saving: Path, case: str
) -> None:
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    chat = ctx.browser
    assert chat is not None
    shown = chat.tab
    await _script(chat, shown, "window.old = window.open('/prices'); 1")

    async def two() -> bool:
        return len(chat.tabs) == 2 and not chat.opening

    await _until(two)
    old = next(t for t in chat.tabs if t is not shown)
    assert chat.browsers.openers[old.target] == shown.target
    await chat.pick(shown)
    assert "Export" in text
    export = "[...document.querySelectorAll('button')].find(b => b.textContent == 'Export').click()"
    after = {"only old": (500, 0), "old first": (500, 900), "own first": (900, 500)}
    theirs, own = after.get(case, (0, 500))
    if theirs:
        await _script(chat, old, f"setTimeout(() => {{ location = '/file' }}, {theirs}); 1")
    if own:
        await _script(chat, shown, f"setTimeout(() => {{ {export} }}, {own}); 1")
    outcome, _ = await approving(ctx, "browser_save", {"path": "orders.csv"})
    said = outcome.result
    if own:
        assert said.ok, said.text
        assert (saving / "orders.csv").read_text() == "a,b"
    else:
        assert not said.ok and not os.listdir(saving)
        assert "Other tabs do: 'data.csv'" in said.text
    assert [d.name for d in chat.downloads] == (["data.csv"] if theirs else [])


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("at", ["before", "after"])
@pytest.mark.parametrize("second", ["save_file", "drop_file", "model"])
async def test_a_file_is_saved_by_one_at_a_time(
    ctx: ToolContext,
    site: str,
    saving: Path,
    monkeypatch: pytest.MonkeyPatch,
    second: str,
    at: str,
    fails: bool,
) -> None:
    chat, viewer, what = await _offer(ctx, site)
    chat.downloads[0].told = True
    real, held, go = ft.put_in_place, threading.Event(), threading.Event()

    def slow(*args: Any, **kw: Any) -> None:
        if held.is_set():
            return real(*args, **kw)
        if at == "after" and not fails:
            real(*args, **kw)
        held.set()
        assert go.wait(20)
        if fails:
            raise OSError("The disk is full")
        if at == "before":
            real(*args, **kw)

    monkeypatch.setattr(ft, "put_in_place", slow)

    def model() -> Any:
        return approving(ctx, "browser_save", {"offer": "data.csv"})

    pane = _file(viewer, what, str(saving), None, "a") if second == "model" else None
    first = asyncio.create_task(pane or model())

    async def writing() -> bool:
        return held.is_set()

    await _until(writing)
    assert chat.state()["files"][0]["taken"]
    if second == "model":
        other = asyncio.create_task(model())
        await asyncio.sleep(0.5)
        assert not other.done()
        go.set()
        if fails:
            with pytest.raises(BrowserError, match="disk is full"):
                await first
        else:
            await first
        said = (await other)[0].result
        assert said.ok == fails
        assert (
            fails
            or "the user has just saved or removed it" in said.text
            or ("No page offers a file called" in said.text)
        )
    else:
        with pytest.raises(BrowserError, match="is being saved right now"):
            await _file(viewer, what | {"type": second}, str(saving), None, "a")
        go.set()
        said = (await first)[0].result
        assert said.ok != fails
        if fails:  # it can be saved or removed again
            assert "still waits" in said.text and not chat.state()["files"][0]["taken"]
            await _file(viewer, what | {"type": second}, str(saving), None, "a")
        else:
            assert "The user" not in (await tool.browser_read({}, ctx)).text
    kept = not (fails and second == "drop_file")
    assert os.listdir(saving) == (["data.csv"] if kept else [])
    assert not chat.downloads


class Running:
    """Something of another chat runs in a folder, which it has to itself."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.end = folder, asyncio.Event()

    async def __aenter__(self) -> Running:
        started = asyncio.Event()

        async def runs() -> None:
            async with workspace.claim(self.folder, alone=True):
                started.set()
                await self.end.wait()

        self.task = asyncio.create_task(runs())
        await started.wait()
        return self

    async def __aexit__(self, *_: Any) -> None:
        self.end.set()
        await self.task


@pytest.mark.parametrize("where", ["same folder", "another folder", "disk full"])
async def test_what_the_user_saves_is_not_taken_for_what_a_run_made(
    ctx: ToolContext, site: str, saving: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    chat, viewer, what = await _offer(ctx, site)
    chat.downloads[0].name = "manual.png"
    folder = saving if where != "another folder" else saving.parent / "b"
    folder.mkdir(exist_ok=True)
    other = ToolContext(http=ctx.http, settings={}, work_dir=folder, own_folder=True)
    go = saving.parent / "go"
    before, listed, real = run_python.image_files, threading.Event(), ft.put_in_place

    def listing(*args: Any) -> Any:
        found = before(*args)
        listed.set()
        return found

    fails = [where == "disk full"]

    def full(*args: Any, **kw: Any) -> None:
        if fails.pop() if fails else False:
            raise OSError("The disk is full")
        real(*args, **kw)

    monkeypatch.setattr(run_python, "image_files", listing)
    monkeypatch.setattr(ft, "put_in_place", full)
    code = f"import os, time\nwhile not os.path.exists({str(go)!r}): time.sleep(0.05)\nprint(2 + 2)"
    run = asyncio.create_task(run_python.run({"code": code}, other))
    assert await asyncio.to_thread(listed.wait, 20)
    save = asyncio.create_task(_file(viewer, what, str(saving), None, "a"))
    await asyncio.sleep(0.5)
    if where == "another folder":
        await save
    else:
        assert not save.done() and not os.listdir(saving)
        assert chat.state()["files"][0]["waiting"]
        await _file(viewer, what, str(saving), None, "a")  # asked twice
    go.write_text("")
    said = await run
    assert said.ok and "4" in said.text and not said.model_images
    assert "images" not in said.meta and "files" not in said.meta
    if where == "disk full":
        with pytest.raises(BrowserError, match="disk is full"):
            await save
        [f] = chat.state()["files"]
        assert f["ready"] and not f["waiting"] and not f["taken"]
        await _file(viewer, what, str(saving), None, "a")
    else:
        await save
    assert os.listdir(saving) == ["manual.png"] and not chat.downloads


@pytest.mark.parametrize("then", ["removed", "saved by the model", "browser closed", "folder gone"])
async def test_a_save_that_waits_looks_again(
    ctx: ToolContext, site: str, saving: Path, then: str
) -> None:
    chat, viewer, what = await _offer(ctx, site)
    d = chat.downloads[0]
    async with Running(saving):
        if then == "saved by the model":  # it asked first
            model = asyncio.create_task(tool.browser_save({"path": "ok.csv"}, ctx))
            await asyncio.sleep(0.2)
        save = asyncio.create_task(_file(viewer, what, str(saving), None, "a"))
        await asyncio.sleep(0.1)
        assert d.waiting and not chat.idle(time.monotonic() + 10**6)
        if then == "removed":
            await _file(viewer, what | {"type": "drop_file"}, str(saving), None, "a")
        elif then == "browser closed":
            chat.stopped()
        elif then == "folder gone":
            os.rmdir(saving)
    if then == "removed":
        await save
        assert not viewer._replies
    else:
        why = {
            "saved by the model": "the model has saved it already",
            "browser closed": "the browser was closed",
            "folder gone": "isn't there anymore",
        }[then]
        with pytest.raises(BrowserError, match=why):
            await save
    if then == "saved by the model":
        assert (await model).ok
    assert not d.waiting and not d.taken
    assert bool(chat.downloads) == (then == "folder gone")
    there = {"saved by the model": ["ok.csv", "work"], "folder gone": []}.get(then, ["work"])
    found = [n for _, dirs, names in os.walk(saving.parent) for n in (*dirs, *names)]
    assert [n for n in ("ok.csv", "work") if n in found] == there
    assert "data.csv" not in found


@pytest.mark.parametrize("second", ["same tab", "older popup", "none"])
@pytest.mark.parametrize("how", ["wait", "click", "offer"])
async def test_a_second_file_while_the_folder_is_busy(
    ctx: ToolContext, site: str, saving: Path, how: str, second: str
) -> None:
    chat, text = await _two_tabs(ctx, site, "real.call(b)")
    shown = chat.tabs[0]
    old = await _popup(chat, shown, "/prices")
    await chat.pick(shown)
    export = "[...document.querySelectorAll('button')].find(b => b.textContent == 'Export').click()"

    async def made(name: str) -> None:
        async def there() -> bool:
            return any(d.name == name and d.ready for d in chat.downloads)

        await _until(there)

    async with Running(saving):
        if how == "offer":
            await _script(chat, shown, export)
            await made("made.csv")
        args = {"wait": {}, "click": {"ref": ref(text, "Export")}, "offer": {"offer": "made.csv"}}
        call = asyncio.create_task(tool.browser_save({"path": "r.csv"} | args[how], ctx))
        if how == "wait":
            await asyncio.sleep(0.3)
            await _script(chat, shown, export)

        async def queued() -> bool:
            return len(workspace._claims) == 2

        await _until(queued)
        if second != "none":
            await _script(chat, shown if second == "same tab" else old, "location = '/file'")
            await made("data.csv")
    said = await call
    if second == "same tab" and how != "offer":
        assert not said.ok and "2 files came" in said.text and not os.listdir(saving)
        assert ("Don't click it again" in said.text) == (how == "click")
        assert sorted(d.name for d in chat.downloads) == ["data.csv", "made.csv"]
        said = await tool.browser_save({"path": "r.csv", "offer": "made.csv"}, ctx)
    assert said.ok and (saving / "r.csv").read_text() == "a,b"
    assert [d.name for d in chat.downloads] == ([] if second == "none" else ["data.csv"])


def _long_after(chat: ChatBrowser) -> bool:
    """Whether the browser would be stopped as idle, if the last call began long ago."""
    chat.used -= IDLE_SECONDS + 1
    return chat.idle(time.monotonic())


@pytest.mark.parametrize("how", ["offer", "click", "wait"])
async def test_a_call_that_waits_keeps_its_browser_and_its_file(
    ctx: ToolContext, site: str, saving: Path, how: str
) -> None:
    chat, _, _ = await _offer(ctx, site)
    assert chat.tab is not None
    text = (await tool.browser_read({}, ctx)).text
    assert _long_after(chat)
    if how != "offer":
        await chat.drop(chat.downloads[0])
    args = {"offer": {"offer": "data.csv"}, "click": {"ref": ref(text, "Export")}, "wait": {}}
    async with Running(saving):
        call = asyncio.create_task(tool.browser_save({"path": "r.csv"} | args[how], ctx))
        if how == "wait":
            await asyncio.sleep(0.3)
            await _script(chat, chat.tab, "location = '/file'")

        async def queued() -> bool:
            return len(workspace._claims) == 2 or call.done()

        await _until(queued)
        [d] = chat.downloads
        assert not d.waiting and not chat.state()["files"][0]["waiting"]  # not the pane's
        for n in range(MAX_HELD + 3):
            chat.offered({"guid": f"{n}", "suggestedFilename": f"{n}.csv"}, "elsewhere")
            chat.progress({"guid": f"{n}", "state": "completed"})
        assert d in chat.downloads and len(chat.downloads) == MAX_HELD
        assert not _long_after(chat)
    said = await call
    assert said.ok and (saving / "r.csv").read_text() == ("a,b" if how == "click" else "data")
    assert time.monotonic() - chat.used < 60  # the next call finds the browser too
    assert _long_after(chat) and not chat.wanted


async def test_a_call_that_acts_keeps_its_browser(ctx: ToolContext, site: str) -> None:
    await tool.browser_open({"url": site + "/late"}, ctx)
    chat = ctx.browser
    assert chat is not None
    call = asyncio.create_task(act(ctx, {"action": "wait", "text": "1"}))
    await asyncio.sleep(0.3)
    assert not call.done() and not _long_after(chat)
    assert (await call).ok and time.monotonic() - chat.used < 60


async def test_a_download_that_goes_on_keeps_its_browser(tmp_path: Path) -> None:
    chat = Browsers(tmp_path).of("c")
    chat.has_folder = True
    _long_after(chat)
    chat.offered({"guid": "a", "suggestedFilename": "big.zip"}, "A")
    assert not chat.idle(time.monotonic())
    for state, size, goes_on in (
        ("inProgress", 5, True),
        ("inProgress", 5, False),  # nothing comes any more
        ("inProgress", 9, True),
        ("completed", 9, True),  # there is time to save it
    ):
        assert _long_after(chat)
        chat.progress({"guid": "a", "state": state, "receivedBytes": size})
        assert chat.idle(time.monotonic()) != goes_on
    assert chat.downloads[0].ready


@pytest.mark.parametrize("key", ["none", "same tab", "other tab"])
@pytest.mark.parametrize("how", ["click", "wait"])
async def test_a_second_file_is_not_pushed_out_while_the_folder_is_busy(
    ctx: ToolContext, site: str, saving: Path, how: str, key: str
) -> None:
    chat, text = await _two_tabs(ctx, site, "real.call(b)")
    shown = chat.tab
    async with Running(saving):
        args = {"ref": ref(text, "Export")} if how == "click" else {}
        call = asyncio.create_task(tool.browser_save({"path": "r.csv"} | args, ctx))
        if how == "wait":
            await asyncio.sleep(0.3)
            await _script(chat, shown, "location = '/file'")

        async def queued() -> bool:
            return len(workspace._claims) == 2

        await _until(queued)
        if key != "none":  # the user does something meanwhile
            await _press(chat, shown if key == "same tab" else chat.tabs[1])
        for name, tab in (("second.csv", shown.target), *[("x.csv", "elsewhere")] * 13):
            guid = f"{len(chat.downloads)}{time.monotonic_ns()}"
            chat.offered({"guid": guid, "suggestedFilename": name}, tab)
            chat.progress({"guid": guid, "state": "completed"})
        assert len(chat.downloads) == MAX_HELD
    said = await call
    assert not said.ok and "2 files came" in said.text and "second.csv" in said.text
    assert not os.listdir(saving)


@pytest.mark.parametrize(
    ("what", "comes", "waits"),
    [
        ("nothing", None, 100),
        ("a tab opens", 150, 170),
        ("a tab opens", None, 200),
        ("its tab loads", 150, 170),
        ("another tab loads", None, 100),
    ],
)
async def test_how_long_a_call_waits_for_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, comes: int | None, waits: int
) -> None:
    browsers = Browsers(tmp_path)
    chat = browsers.of("c")
    chat.has_folder = True
    chat.tabs = [Tab("A", "sA"), Tab("B", "sB"), Tab("P", "sP")]
    chat.tab = chat.tabs[0]
    browsers.openers = {"P": "A", "new": "A"}
    chat.tabs[1].loading = what == "another tab loads"
    chat.tabs[2].loading = what == "its tab loads"
    if what == "a tab opens":
        chat.opening["new"] = None  # type: ignore[assignment]
    times = 0

    async def pause(_: float) -> None:
        nonlocal times
        times += 1
        if times == comes:
            chat.opening.clear()
            chat.tabs[2].loading = False
            chat.offered({"guid": "a", "suggestedFilename": "a.csv"}, "P")
            chat.progress({"guid": "a", "state": "completed"})

    monkeypatch.setattr(tool, "_pause", pause)
    came = await tool._came(chat, chat.tab, [], ())
    assert len(came) == (comes is not None) and waits <= times <= waits + 2


@pytest.mark.parametrize("closes", ["at once", "a little later"])
async def test_a_popup_that_closes_while_it_is_taken_over_leaves_nothing(
    tmp_path: Path, closes: str
) -> None:
    """Over a real connection, in which the answer and the news come together."""

    async def browser(ws: Any) -> None:
        async for raw in ws:
            m = json.loads(raw)
            method, target = m["method"], m["params"].get("targetId", "")
            if method == "Target.closeTarget":
                closed.append(target)
            if method == "Target.createTarget":
                target = "T"
            answer: dict[str, Any] = {"result": {}}
            gone = {"method": "Target.targetDestroyed", "params": {"targetId": "P"}}
            if method == "Target.createTarget":
                answer = {"result": {"targetId": target}}
            elif method == "Target.attachToTarget":
                answer = {"result": {"sessionId": "s" + target}}
            elif m.get("sessionId") in ("sT", "sU"):  # it fails, with no news of its end
                answer = {"error": {"message": "Target closed"}}
            elif method == "Page.getFrameTree":
                frame = {"id": "x", "url": "http://a/"}
                answer = {"result": {"frameTree": {"frame": frame}}}
            elif m.get("sessionId") == "sP":
                if closes == "a little later" and method == "Page.enable":
                    await ws.send(json.dumps(gone))
                answer = {"error": {"message": "Session with given id not found."}}
            await ws.send(json.dumps({"id": m["id"], **answer}))
            if closes == "at once" and method == "Target.attachToTarget" and target == "P":
                await ws.send(json.dumps(gone))

    closed: list[str] = []
    browsers = Browsers(tmp_path, guard=False)
    chat = browsers.of("c")
    chat.has_folder = True
    chat.tabs = [Tab("A", "sA", frame="A"), Tab("B", "sB", frame="B")]
    chat.tab = chat.tabs[0]

    async def opens(name: str, opener: str) -> None:
        info = {"targetId": name, "type": "page", "openerId": opener}
        browsers._event("Target.targetCreated", {"targetInfo": info}, None)
        file = {"guid": f"of {name}", "frameId": name, "suggestedFilename": f"{name}.csv"}
        browsers._event("Browser.downloadWillBegin", file, None)
        assert await chat.opened()
        await asyncio.sleep(0.3)

    async with websockets.serve(browser, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        browsers.cdp = await Cdp.connect(f"ws://127.0.0.1:{port}", browsers._event)
        await opens("P", "A")
        assert [t.target for t in chat.tabs] == ["A", "B"] and chat.tab is chat.tabs[0]
        assert not browsers.sessions and not chat._adopting and not chat.notes
        said = "a tab that is closed by now, opened by the page"
        assert tool._from(chat, chat.downloads[0]) == said
        await opens("G", "P")
        assert chat.tab is not None and chat.tab.target == "G"
        chat.lost("G")
        assert chat.tab is chat.tabs[0]
        with pytest.raises((BrowserError, CdpError)):
            await chat.adopt("P")  # a new tab of the app's own can end like that too
        assert len(chat.tabs) == 2 and not chat.notes
        await opens("U", "A")
        assert "couldn't be used: Target closed" in "".join(chat.notes)
        with pytest.raises(CdpError):
            await chat._new_tab()
        await asyncio.gather(*browsers._tasks)
        assert len(chat.tabs) == 2 and chat.tab is chat.tabs[0] and not browsers.sessions
        assert closed[-2:] == ["U", "T"]  # nobody could see them
        await browsers.cdp.close()
        browsers.cdp = None


async def _popup(chat: Any, opener: Any, address: str) -> Any:
    """A tab that a page opens, once it is there."""
    had = list(chat.tabs)
    await _script(chat, opener, f"window.open('{address}'); 1")

    async def there() -> bool:
        return len(chat.tabs) == len(had) + 1 and not chat.opening

    await _until(there)
    return next(t for t in chat.tabs if t not in had)


@pytest.mark.parametrize("order", ["last first", "first first", "at once", "no opener left"])
async def test_after_nested_popups_the_nearest_page_shows(
    ctx: ToolContext, site: str, order: str
) -> None:
    chat, _ = await _two_tabs(ctx, site, "")
    a, b = chat.tabs
    child = await _popup(chat, a, "/prices")
    grandchild = await _popup(chat, child, "/late")
    assert chat.tab is grandchild

    async def shows(tab: Any) -> None:
        assert chat.tab is tab
        await asyncio.sleep(0.2)  # that it is picked comes later
        assert chat.tab is tab

    if order == "last first":
        await chat.close_tab(grandchild)
        await shows(child)
        await chat.close_tab(child)
    elif order == "at once":
        chat.lost(grandchild.target)
        chat.lost(child.target)
    else:
        if order == "no opener left":
            await chat.close_tab(a)
        await chat.close_tab(child)
        await shows(grandchild)
        await chat.close_tab(grandchild)
    await shows(b if order == "no opener left" else a)
    if order != "no opener left":
        assert "1. Files (this one)" in (await tool.browser_read({}, ctx)).text


@pytest.mark.parametrize("shown", ["parent", "child", "other"])
@pytest.mark.parametrize("closed", [False, True])
async def test_the_model_hears_which_tab_offers_a_file(
    ctx: ToolContext, site: str, saving: Path, shown: str, closed: bool
) -> None:
    chat, _ = await _two_tabs(ctx, site, "")
    parent, other = chat.tabs
    child = await _popup(chat, parent, "/prices")
    await _script(chat, child, "location = '/file'")

    async def there() -> bool:
        return bool(chat.downloads) and chat.downloads[0].ready

    await _until(there)
    assert chat.downloads[0].tab == child.target
    await chat.pick({"parent": parent, "child": child, "other": other}[shown])
    if closed:
        await chat.close_tab(child)  # its opener shows then, if it was shown
    said = (await tool.browser_read({}, ctx)).text
    who = {
        (False, "parent"): "Tab 3 offers",
        (False, "child"): "The page offers",
        (False, "other"): "Tab 3 offers",
        (True, "parent"): "A tab that is closed by now, opened by the page, offers",
        (True, "child"): "A tab that is closed by now, opened by the page, offers",
        (True, "other"): "A tab that is closed by now, opened by tab 1, offers",
    }[closed, shown]
    assert f"{who} the file 'data.csv'" in said
    assert (await tool.browser_save({"offer": "data.csv"}, ctx)).ok
    assert (saving / "data.csv").read_text() == "data"


async def test_after_a_popup_its_opener_shows_again(ctx: ToolContext, site: str) -> None:
    chat, _ = await _two_tabs(ctx, site, "")
    shown, other = chat.tabs

    async def closes() -> None:
        async def there() -> bool:
            return len(chat.tabs) == 3 and chat.tab not in (shown, other) and not chat.opening

        await _until(there)
        await chat.close_tab(chat.tab)

    await _script(chat, shown, "window.open('/prices'); 1")
    await closes()
    assert chat.tab is shown
    await chat.close_tab(shown)  # one that no page opened
    assert chat.tab is other


@pytest.mark.parametrize("late", [False, True])
async def test_a_popup_of_a_popup_that_is_not_a_tab_yet(tmp_path: Path, late: bool) -> None:
    browsers = Browsers(tmp_path, guard=False)
    chat = browsers.of("c")
    chat.has_folder = True
    chat.tabs = [Tab("A", "sA", frame="A")]
    chat.tab = chat.tabs[0]
    gate, cancelled = asyncio.Event(), []

    class Fake:
        closed = asyncio.Event()

        async def send(self, method: str, *_: Any, **params: Any) -> dict[str, Any]:
            if method == "Target.attachToTarget":
                await gate.wait()
                return {"sessionId": "s" + params["targetId"]}
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "x", "url": "http://a/"}}}
            if method == "Browser.cancelDownload":
                cancelled.append(params["guid"])
            return {}

    browsers.cdp = Fake()  # type: ignore[assignment]

    def opens(name: str, opener: str) -> None:
        info = {"targetId": name, "type": "page", "openerId": opener}
        browsers._event("Target.targetCreated", {"targetInfo": info}, None)

    opens("child", "A")
    if late:
        gate.set()
        await asyncio.sleep(0.05)
    opens("grandchild", "child")
    opens("stranger", "unknown")
    for name in ("grandchild", "stranger"):
        browsers._event(
            "Browser.downloadWillBegin",
            {"guid": f"of {name}", "frameId": name, "suggestedFilename": "x.csv"},
            None,
        )
    gate.set()
    await asyncio.gather(*browsers._tasks)
    assert [d.id for d in chat.downloads] == ["of grandchild"] and cancelled == ["of stranger"]
    assert chat.offers(chat.tabs[0], chat.downloads[0])
    browsers.cdp = None
    await browsers.forget("c")
    assert not browsers._popups and not browsers.openers


@pytest.mark.parametrize("times", [1, 20, 100])
async def test_names_that_are_taken_do_not_click_again(
    ctx: ToolContext, site: str, saving: Path, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    chat, text = await _two_tabs(ctx, site, "real.call(b)")
    real, taken = ft.put_in_place, []

    def late(path: Path, *args: Any, **kw: Any) -> None:
        if len(taken) < times:
            path.write_text("mine")
            taken.append(path)
        real(path, *args, **kw)

    monkeypatch.setattr(ft, "put_in_place", late)
    outcome, asked = await approving(ctx, "browser_save", {"ref": ref(text, "Export")})
    said = outcome.result
    assert await _script(chat, chat.tab, "window.clicks") == 1 and len(asked) == 1
    if times == 1:
        assert said.ok and said.meta["path"] == "made (1).csv" and not chat.downloads
    else:
        assert not said.ok and "Clicked button “Export”" in said.text
        assert "still waits in the browser" in said.text and "made.csv" in said.text
        assert [d.name for d in chat.downloads] == ["made.csv"] and chat.downloads[0].ready
        monkeypatch.setattr(ft, "put_in_place", real)
        outcome, _ = await approving(ctx, "browser_save", {"offer": "made.csv", "path": "ok.csv"})
        assert outcome.result.ok and (saving / "ok.csv").read_text() == "a,b"
    assert all(p.read_text() == "mine" for p in taken)


async def _middle(chat: Any, number: int) -> dict[str, float]:
    place = await chat.locate(chat.tab, number)
    return {"x": place["x"], "y": place["y"]}


async def test_a_click_that_changes_nothing_may_give_a_file_later(
    ctx: ToolContext, site: str, tmp_path: Path
) -> None:
    async def click(name: str) -> str:
        return (await act(ctx, {"action": "click", "ref": ref(text, name)})).text

    ctx = replace(ctx, work_dir=tmp_path, own_folder=True)
    ctx.browser.has_folder = True
    text = (await tool.browser_open({"url": site + "/export"}, ctx)).text
    assert tool.MAYBE_LATER in await click("Export")
    res = await tool.browser_save({}, ctx)
    assert res.ok and (tmp_path / "data.csv").read_text() == "data", res.text
    text = (await tool.browser_open({"url": site + "/files"}, ctx)).text
    said = await click("Export")
    assert "made.csv" in said and tool.MAYBE_LATER not in said
    # Without a folder there is no browser_save to call.
    ctx = replace(ctx, work_dir=None)
    ctx.browser.has_folder = False
    text = (await tool.browser_open({"url": site + "/export"}, ctx)).text
    said = await click("Export")
    assert tool.UNCHANGED in said and tool.MAYBE_LATER not in said


def test_the_chats_files_are_shown_without_their_full_path(tmp_path: Path) -> None:
    chat = tmp_path / "chats" / "c"
    own, uploads, picked = chat / "workspace", chat / "uploads", tmp_path / "picked"
    for folder in (own, uploads, picked):
        folder.mkdir(parents=True)
        (folder / "a b#1.html").write_text("x")
    browser = Browsers(tmp_path).of("c")
    shown = browser.local.shown

    browser.use_folder(own, uploads, tmp_path, None)
    for folder, name in ((own, "a b#1.html"), (uploads, "../uploads/a b#1.html")):
        url = Path(os.path.realpath(folder / "a b#1.html")).as_uri()
        for more in ("", "#part", "?q=1#part"):
            assert shown(url + more) == name + more
            # What is shown opens the same file.
            again = tool._url(name + more, browser)
            assert local.path_of(again) == local.path_of(url) and again.endswith(more)
    with pytest.raises(local.LocalError) as e:
        browser.local.check((own / "none.html").as_uri())
    assert str(e.value) == "There's no file none.html."
    with pytest.raises(tool.StepError) as said:
        tab = Tab("t", "s", url=(own / "a.html").as_uri() + "#2")
        sight = tool.Sight(tab.target, tab.pages, (own / "a.html").as_uri() + "#1", None, [None])
        sight.check(0, tab, {"action": "click", "ref": 1}, None, shown=shown)
    assert "(a.html#2)" in str(said.value) and "about a.html#1" in str(said.value)

    # From a picked folder only the full path leads to attached files.
    browser.use_folder(picked, uploads, tmp_path, None)
    url = Path(os.path.realpath(uploads / "a b#1.html")).as_uri()
    assert shown(url) == url and shown("https://a.example/x") == "https://a.example/x"
