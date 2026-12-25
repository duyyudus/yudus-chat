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
