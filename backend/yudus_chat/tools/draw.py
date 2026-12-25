"""`draw`: the model writes an SVG, the chat shows it.

For what matplotlib is bad at: diagrams, infographics, icons, illustrations, layouts. The SVG
is cleaned first (no scripts, event handlers, external links or `<foreignObject>`), then
rendered to PNG with resvg. The SVG goes to the tool card (crisp at any size); the PNG goes back
to the model if it takes images (agent_loop), so it can see overlapping or clipped text and
draw again. Nothing runs, so the tool doesn't ask first.
"""

from __future__ import annotations

import asyncio
import base64
import re
import xml.etree.ElementTree as ET
from typing import Any

from .pictures import REPLACES, REPLACES_ALIASES, add_pictures, how_to_replace
from .registry import ArgumentError, Tool, ToolContext, ToolResult

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
MAX_SOURCE = 400_000  # characters
MAX_SIDE = 4096  # px, of the size it is drawn at
MODEL_SIDE = 1024  # px, the longest side of the PNG the model sees

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

# Elements that run code or pull in other documents.
DROPPED = {"script", "foreignObject", "iframe", "object", "embed", "audio", "video", "handler"}
# url(...) and @import in CSS that lead outside the document.
_EXTERNAL_CSS = re.compile(r"@import[^;]*;?|url\(\s*(['\"]?)(?!#|data:image/)[^)]*\1\s*\)", re.I)
_LENGTH = re.compile(r"^\s*([0-9.]+)\s*(px)?\s*$")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _safe_href(value: str) -> bool:
    v = value.strip().lower()
    return v.startswith("#") or v.startswith("data:image/")


def clean_svg(source: str) -> tuple[str, list[str]]:
    """The SVG with anything active or external taken out, and what was taken out.

    Raises ArgumentError if it isn't an SVG document.
    """
    text = source.strip()
    text = re.sub(r"^```(?:svg|xml)?\s*|\s*```$", "", text)
    # A DOCTYPE could declare entities; an SVG doesn't need one.
    text = re.sub(r"<!DOCTYPE[^>\[]*(\[[^\]]*\])?\s*>", "", text, flags=re.I)
    if len(text) > MAX_SOURCE:
        raise ArgumentError(f"The SVG is too long ({len(text)} characters, at most {MAX_SOURCE})")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ArgumentError(f"The SVG isn't well-formed XML: {exc}") from exc
    if _local(root.tag) != "svg":
        raise ArgumentError("The document must start with an <svg> element")
    if not root.tag.startswith("{"):
        # Written without xmlns: give every element the SVG namespace.
        for el in root.iter():
            if isinstance(el.tag, str) and not el.tag.startswith("{"):
                el.tag = f"{{{SVG_NS}}}{el.tag}"

    removed: list[str] = []

    def walk(el: ET.Element) -> None:
        for child in list(el):
            if not isinstance(child.tag, str):
                continue
            if _local(child.tag) in DROPPED:
                el.remove(child)
                removed.append(f"<{_local(child.tag)}>")
                continue
            walk(child)
        for name, value in list(el.attrib.items()):
            local = _local(name).lower()
            if local.startswith("on"):
                del el.attrib[name]
                removed.append(f"{local} attribute")
            elif local == "href" and not _safe_href(value):
                del el.attrib[name]
                removed.append(f"link to {value[:60]}")
            elif local == "style" and _EXTERNAL_CSS.search(value):
                el.attrib[name] = _EXTERNAL_CSS.sub("none", value)
                removed.append("external CSS")
        if _local(el.tag) == "style" and el.text and _EXTERNAL_CSS.search(el.text):
            el.text = _EXTERNAL_CSS.sub("none", el.text)
            removed.append("external CSS")

    walk(root)
    return ET.tostring(root, encoding="unicode"), sorted(set(removed))


def size_of(svg: str) -> tuple[float, float] | None:
    """The size the SVG is drawn at: width/height, else its viewBox."""
    root = ET.fromstring(svg)
    w, h = (_LENGTH.match(root.get(k) or "") for k in ("width", "height"))
    if w and h:
        return float(w[1]), float(h[1])
    box = (root.get("viewBox") or "").replace(",", " ").split()
    if len(box) == 4:
        try:
            return float(box[2]), float(box[3])
        except ValueError:
            return None
    return None


def with_size(svg: str, size: tuple[float, float]) -> str:
    """The SVG with width and height in px. With only a viewBox an <img> of it has no size of
    its own, and collapses to nothing in the tool card."""
    root = ET.fromstring(svg)
    if all(_LENGTH.match(root.get(k) or "") for k in ("width", "height")):
        return svg
    root.set("width", f"{size[0]:g}")
    root.set("height", f"{size[1]:g}")
    return ET.tostring(root, encoding="unicode")


def render_png(svg: str, longest: int) -> bytes:
    """The SVG as a PNG whose longest side is `longest` px, on white."""
    import resvg_py  # imported here: the app starts faster

    size = size_of(svg)
    kwargs: dict[str, Any] = {}
    if size and size[0] > 0 and size[1] > 0:
        if size[0] >= size[1]:
            kwargs["width"] = longest
        else:
            kwargs["height"] = longest
    return resvg_py.svg_to_bytes(svg_string=svg, background="#ffffff", **kwargs)


def _title(args: dict[str, Any]) -> str:
    return str(args.get("title") or "").strip()[:120]


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    svg, removed = clean_svg(str(args.get("svg") or ""))
    size = size_of(svg)
    if size is None:
        raise ArgumentError("Give the <svg> a viewBox (or width and height) so it has a size")
    if max(size) > MAX_SIDE:
        raise ArgumentError(f"The SVG is too large ({size[0]:g}x{size[1]:g}; at most {MAX_SIDE})")
    svg = with_size(svg, size)
    try:
        png = await asyncio.to_thread(render_png, svg, MODEL_SIDE)
    except ValueError as exc:
        raise ArgumentError(f"The SVG couldn't be drawn: {exc}") from exc

    title = _title(args)
    name = (re.sub(r"[^\w-]+", "-", title).strip("-").lower() or "drawing")[:60] + ".svg"
    image = {
        "name": name,
        "mime_type": "image/svg+xml",
        "data": base64.b64encode(svg.encode("utf-8")).decode("ascii"),
    }
    old = add_pictures(args, ctx, [image], ok=True)
    lines = [
        f"Drew {title or 'the SVG'} ({size[0]:g}x{size[1]:g}) as picture {image['number']}; "
        "the chat shows it to the user."
    ]
    if removed:
        lines.append("Taken out (not allowed): " + ", ".join(removed) + ".")
    lines.append(
        "Don't embed or link it in your answer: it already shows. "
        "If a rendered image follows, check it for overlapping, clipped or overflowing text "
        f"and draw it again if needed: {how_to_replace([image])}."
    )
    meta = {"images": [image], "width": size[0], "height": size[1]}
    if old:
        meta["replaces"] = old
    return ToolResult(
        text=" ".join(lines),
        summary=title or f"{size[0]:g}x{size[1]:g}",
        meta=meta,
        model_images=["data:image/png;base64," + base64.b64encode(png).decode("ascii")],
    )


DESCRIPTION = (
    "Draw a picture as SVG and show it in the chat: diagrams, flowcharts, infographics, "
    "timelines, comparisons, icons, illustrations, layouts. Not for data charts or maps of real "
    "places: you would be guessing where things go. Write one complete <svg> with a viewBox "
    "(around 800-1200 wide works well). SVG text doesn't wrap: break long text into <tspan> "
    "lines yourself and leave room for it. Use generic font families (sans-serif, serif, "
    "monospace). No scripts, external images or <foreignObject>."
)

TOOL = Tool(
    name="draw",
    title="Draw",
    description=DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "svg": {"type": "string", "description": "The SVG document, starting with <svg"},
            "title": {"type": "string", "description": "A short name for the picture"},
            "replaces": REPLACES,
        },
        "required": ["svg"],
    },
    aliases={
        "source": "svg",
        "code": "svg",
        "content": "svg",
        "name": "title",
        **REPLACES_ALIASES,
    },
    run=run,
)
