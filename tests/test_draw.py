"""The draw tool: cleaning, rendering, and showing the result to models that take images."""

# ruff: noqa: F811

import base64
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_chats import FakeLLM, delta
from test_tools import call_chunks, chat, client, llm, send  # noqa: F401 (fixtures)
from yudus_chat.tools import draw
from yudus_chat.tools.registry import ArgumentError, CallRunner, ToolContext

BOX = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200">'
    '<rect width="400" height="200" fill="#eef"/>'
    '<text x="20" y="100" font-family="sans-serif" font-size="32">Hello</text></svg>'
)


def test_clean_svg_takes_out_active_and_external_parts() -> None:
    svg, removed = draw.clean_svg(
        '<svg viewBox="0 0 10 10" onload="alert(1)"><script>alert(2)</script>'
        "<foreignObject><div>x</div></foreignObject>"
        '<a href="javascript:alert(3)"><rect width="5" height="5" onclick="x()"/></a>'
        '<use href="#r"/><image href="https://evil.test/a.png"/>'
        '<rect style="fill: url(https://evil.test/f)" width="1" height="1"/>'
        "<style>@import url(https://evil.test/s.css); rect { fill: red }</style></svg>"
    )
    for bad in ("script", "alert", "foreignObject", "onclick", "evil.test", "@import"):
        assert bad not in svg, bad
    assert 'href="#r"' in svg and "fill: red" in svg
    assert svg.startswith("<svg") and 'xmlns="http://www.w3.org/2000/svg"' in svg
    assert "onload attribute" in removed and "<script>" in removed


def test_clean_svg_strips_doctype_entities_and_fences() -> None:
    svg, _ = draw.clean_svg(
        '```svg\n<!DOCTYPE svg [<!ENTITY a "aaaa">]><svg viewBox="0 0 1 1"/>\n```'
    )
    assert svg.startswith("<svg")


@pytest.mark.parametrize(
    "source", ["not xml", "<html><body/></html>", "<svg><rect></svg>", "<svg>" + "x" * 500_000]
)
def test_clean_svg_rejects(source: str) -> None:
    with pytest.raises(ArgumentError):
        draw.clean_svg(source)


def test_size_of() -> None:
    assert draw.size_of('<svg width="300px" height="100" viewBox="0 0 30 10"/>') == (300, 100)
    assert draw.size_of('<svg width="100%" viewBox="0,0,800,600"/>') == (800, 600)
    assert draw.size_of("<svg/>") is None


async def test_draw_renders_for_the_card_and_the_model() -> None:
    runner = CallRunner([draw.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    out = await runner.run("c1", "draw", {"svg": BOX, "title": "Hello box"})
    assert out.result.ok, out.result.text
    assert out.result.summary == "Hello box"
    [image] = out.result.meta["images"]
    assert image["mime_type"] == "image/svg+xml" and image["name"] == "hello-box.svg"
    shown = base64.b64decode(image["data"]).decode()
    # A size of its own, or the card's <img> collapses.
    assert "Hello" in shown and 'width="400"' in shown and 'height="200"' in shown
    [url] = out.result.model_images
    png = base64.b64decode(url.removeprefix("data:image/png;base64,"))
    assert png.startswith(b"\x89PNG")
    # 400x200 drawn at 1024 wide.
    assert int.from_bytes(png[16:20], "big") == draw.MODEL_SIDE
    assert int.from_bytes(png[20:24], "big") == draw.MODEL_SIDE // 2


async def test_a_drawing_can_take_the_place_of_an_earlier_one() -> None:
    ctx = ToolContext(http=None, settings={}, next_picture=5)  # type: ignore[arg-type]
    runner = CallRunner([draw.TOOL], ctx)

    async def drawn(title: str, **args: Any) -> tuple[int, Any]:
        out = (await runner.run("c", "draw", {"svg": BOX, "title": title, **args})).result
        assert out.ok, out.text
        return out.meta["images"][0]["number"], out.meta.get("replaces")

    first = await runner.run("c", "draw", {"svg": BOX, "title": "a"})
    assert "picture 5" in first.result.text and "`replaces` to [5]" in first.result.text
    # Another picture hides nothing, nor does a number from an earlier reply or its own.
    assert await drawn("b") == (6, None)
    assert await drawn("c", replaces=[2, 7]) == (7, None)
    assert await drawn("d", replaces=[5, 6]) == (8, [5, 6])
    # What loose models give.
    assert await drawn("e", replaces=8) == (9, [8])
    assert await drawn("f", replace="picture 9") == (10, [9])
    bad = await runner.run("c", "draw", {"svg": "<svg/>", "replaces": [10]})
    assert not bad.result.ok and "replaces" not in bad.result.meta


async def test_a_drawing_can_be_changed_in_part() -> None:
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    runner = CallRunner([draw.TOOL], ctx)

    async def call(**args: Any) -> Any:
        return (await runner.run("c", "draw", args)).result

    def shown(result: Any) -> str:
        return base64.b64decode(result.meta["images"][0]["data"]).decode()

    def edit(old: str, new: str, **more: Any) -> dict[str, Any]:
        return {"old_text": old, "new_text": new, **more}

    assert "no drawing" in (await call(edits=[edit("a", "b")])).text
    first = await call(svg=BOX)
    # The last drawing, if none is named. It takes the first one's place.
    second = await call(edits=[edit(">Hello<", ">Hi<"), edit('fill="#eef"', 'fill="#fee"')])
    assert second.ok, second.text
    assert ">Hi<" in shown(second) and "#fee" in shown(second)
    assert second.meta["replaces"] == [1] and second.meta["edited"] == 1
    # An earlier one, by number.
    third = await call(picture=1, edits=[edit("Hello", "Hey")])
    assert ">Hey<" in shown(third) and "#eef" in shown(third)

    for args, said in (
        ({"edits": [edit("nowhere", "x")]}, "isn't in the drawing"),
        ({"edits": [edit("00", "11")]}, "times"),
        ({"edits": [edit("</svg>", "")]}, "well-formed"),
        ({"picture": 9, "edits": [edit("a", "b")]}, "Picture 9"),
        ({"svg": BOX, "edits": [edit("a", "b")]}, "not both"),
        ({}, "Give `svg`"),
    ):
        bad = await call(**args)
        assert not bad.ok and said in bad.text, bad.text
    assert max(ctx.drawings) == 3

    # The next reply finds them in the conversation.
    calls = [
        {"name": "draw", "arguments": a, "meta": r.meta}
        for a, r in (
            ({"svg": BOX}, first),
            ({"edits": [edit(">Hello<", ">Hi<"), edit('fill="#eef"', 'fill="#fee"')]}, second),
            ({"edits": [edit("Hello", "Hey")]}, third),
        )
    ]
    assert draw.drawings(calls) == ctx.drawings


def test_a_large_drawing_is_shown_to_the_model_in_parts_too() -> None:
    def sizes(w: int, h: int) -> list[tuple[int, int]]:
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"/>'
        pngs = draw.for_model(svg, (w, h))
        return [(int.from_bytes(p[16:20], "big"), int.from_bytes(p[20:24], "big")) for p in pngs]

    assert sizes(400, 200) == [(1024, 512)]
    assert sizes(1500, 750) == [(1500, 750)]
    # Hardly smaller than it is: parts would show nothing more.
    assert sizes(1900, 1900) == [(1568, 1568)]
    whole, *parts = sizes(3000, 1000)
    assert max(whole) == draw.MODEL_MOST and len(parts) == 2
    assert len(sizes(3000, 3000)) == 5


async def test_the_model_hears_what_its_picture_leaves_out() -> None:
    runner = CallRunner([draw.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    for style, told in (
        ("fill:var(--c)", True),
        ("transform:rotate(3deg)", True),
        ("FILL:VAR( --c)", True),
        ("fill:red; transform : none", True),
        ("fill:red", False),
        ("/* transform: none */ fill:red", False),
    ):
        svg = f'<svg viewBox="0 0 9 9"><g transform="scale(2)" style="{style}"/></svg>'
        out = (await runner.run("c", "draw", {"svg": svg})).result
        assert ("CSS variables" in out.text) is told, style


async def test_draw_errors_go_back_to_the_model() -> None:
    runner = CallRunner([draw.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    no_size = await runner.run("c1", "draw", {"svg": "<svg><rect/></svg>"})
    huge = await runner.run("c2", "draw", {"svg": '<svg viewBox="0 0 9000 10"/>'})
    for out in (no_size, huge):
        assert not out.result.ok and out.result.text.startswith("Error:")
        assert not out.result.model_images


def _image_messages(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        m
        for m in request["messages"]
        if m["role"] == "user"
        and isinstance(m["content"], list)
        and any(p.get("type") == "image_url" for p in m["content"])
    ]


@pytest.mark.parametrize("vision", [True, False])
def test_the_model_sees_the_drawing_only_with_vision(
    client: TestClient, llm: FakeLLM, chat: dict, vision: bool
) -> None:
    r = client.put(f"/api/models/{chat['endpoint_id']}/m", json={"caps": {"vision": vision}})
    assert r.status_code == 200, r.text
    llm.reply(*call_chunks(("c1", "draw", {"svg": BOX, "title": "Box"})))
    llm.reply(delta(content="Here it is."))
    send(client, chat["id"], "draw a box")
    after = llm.requests[1]
    shown = _image_messages(after)
    assert len(shown) == (1 if vision else 0)
    message = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]
    [call] = message["tool_calls"][0]["calls"]
    # The chat waits with it only if the model looks at it.
    assert bool(call["meta"].get("checked")) is vision
    assert call["meta"]["images"][0]["number"] == 1
    if vision:
        # Right after the tool result it belongs to.
        assert after["messages"][-1] is shown[0] or after["messages"][-1] == shown[0]
        assert after["messages"][-2]["role"] == "tool"
        assert shown[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    # Nothing of the PNG is kept with the reply: the next turn sends the text only.
    llm.reply(*call_chunks(("c1", "draw", {"svg": BOX, "title": "Another"})))
    llm.reply(delta(content="ok"))
    send(client, chat["id"], "thanks")
    # Numbered on from the reply before.
    message = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]
    assert message["tool_calls"][0]["calls"][0]["meta"]["images"][0]["number"] == 2
    assert not _image_messages(llm.requests[2])
    assert "base64" not in str(client.get(f"/api/chats/{chat['id']}").json())


def test_words_in_a_drawing_are_not_css() -> None:
    def told(inside: str) -> bool:
        return draw.only_in_browsers(f"<svg>{inside}</svg>")

    assert not told("<text>Extract &amp; transform: step 2; transform: var(--x)</text>")
    assert told('<rect fill="var(--c)"/>') and told("<style>g { transform: scale(2) }</style>")


def test_parts_of_a_large_drawing_are_not_moved_by_its_x_and_y() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" {}width="3000" height="1000">'
        '<rect width="3000" height="1000" fill="#123456"/></svg>'
    )
    size = (3000.0, 1000.0)
    moved = draw.for_model(svg.format('x="900" y="400" '), size)
    assert moved == draw.for_model(svg.format(""), size)


async def test_null_is_an_argument_left_out() -> None:
    runner = CallRunner([draw.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    whole = {"svg": BOX, "picture": None, "edits": None, "title": None, "replaces": None}
    first = (await runner.run("c", "draw", whole)).result
    assert first.ok and first.meta["images"][0]["name"] == "drawing.svg"
    edits = [{"old": "Hello", "new_string": "Hi"}]  # names as edit_file takes them
    second = (await runner.run("c", "draw", {"svg": None, "picture": 1, "edits": edits})).result
    assert second.ok, second.text
    for nothing in ([], "[]", ""):
        bad = (await runner.run("c", "draw", {"edits": nothing})).result
        assert not bad.ok and "Give `svg`" in bad.text


async def test_the_same_edit_of_the_last_drawing_is_made_each_time() -> None:
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    runner = CallRunner([draw.TOOL], ctx)
    edit = {"edits": [{"old_text": "#eef", "new_text": "#fee"}]}
    await runner.run("c", "draw", {"svg": BOX})
    await runner.run("c", "draw", edit)
    await runner.run("c", "draw", {"svg": BOX.replace("Hello", "Other")})
    out = await runner.run("c", "draw", edit)
    assert not out.cached and out.result.meta["edited"] == 3
    assert "Other" in ctx.drawings[4] and "#fee" in ctx.drawings[4]
    # Of a drawing it names, or a whole one, the first result will do.
    named = {"picture": 1, **edit}
    await runner.run("c", "draw", named)
    assert (await runner.run("c", "draw", named)).cached
    assert (await runner.run("c", "draw", {"svg": BOX})).cached


async def test_a_missed_edit_speaks_of_the_drawing() -> None:
    runner = CallRunner([draw.TOOL], ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    await runner.run("c", "draw", {"svg": BOX.replace("><", ">\n<")})
    old = '<rect width="400" height="200" fill="#eef"/>\n<text>gone</text>'
    out = (await runner.run("c", "draw", {"edits": [{"old_text": old, "new_text": "x"}]})).result
    assert "closest lines in the drawing" in out.text and "read_file" not in out.text
