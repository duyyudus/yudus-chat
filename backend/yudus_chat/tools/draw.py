"""`draw`: the model writes an SVG, the chat shows it.

For what matplotlib is bad at: diagrams, infographics, icons, illustrations, layouts. The SVG
is cleaned first (no scripts, event handlers, external links or `<foreignObject>`), then
rendered to PNG with resvg. The SVG goes to the tool card (crisp at any size); the PNG goes back
to the model if it takes images (agent_loop), so it can see overlapping or clipped text and
draw again. Nothing runs, so the tool doesn't ask first.

To fix a detail the model can change passages of an earlier drawing instead of writing all of it
again (`edits`). They are matched against the text it wrote, not the cleaned one, which it never
saw. That text is kept nowhere else: `drawings` finds it in the calls of the conversation.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import xml.etree.ElementTree as ET
from typing import Any

from . import edit_match
from .pictures import REPLACES, REPLACES_ALIASES, add_pictures, how_to_replace
from .registry import LEFT_OUT_TEXT, ArgumentError, Tool, ToolContext, ToolResult

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
MAX_SOURCE = 400_000  # characters
MAX_SIDE = 4096  # px, of the size it is drawn at
# px, the longest side of the PNG the model sees. A drawing longer than PARTS_FROM is shown whole
# and in up to four parts, or its small text couldn't be read.
MODEL_SIDE = 1024
MODEL_MOST = 1568
PARTS_FROM = 1.25 * MODEL_MOST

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


def clean_svg(source: str, limit: bool = True) -> tuple[str, list[str]]:
    """The SVG with anything active or external taken out, and what was taken out.

    Raises ArgumentError if it isn't an SVG document.
    """
    text = source.strip()
    text = re.sub(r"^```(?:svg|xml)?\s*|\s*```$", "", text)
    # A DOCTYPE could declare entities; an SVG doesn't need one.
    text = re.sub(r"<!DOCTYPE[^>\[]*(\[[^\]]*\])?\s*>", "", text, flags=re.I)
    if limit and len(text) > MAX_SOURCE:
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


def for_model(svg: str, size: tuple[float, float]) -> list[bytes]:
    """What the model gets to check: the drawing, and its parts if it is large."""
    w, h = size

    def longest(*sides: float) -> int:
        return round(min(max(*sides, MODEL_SIDE), MODEL_MOST))

    pictures = [render_png(svg, longest(w, h))]
    across, down = (1 if side <= PARTS_FROM else 2 for side in size)
    if across * down == 1:
        return pictures
    # Inside another <svg>, x and y would move it; by itself they do nothing.
    root = ET.fromstring(svg)
    for name in ("x", "y"):
        root.attrib.pop(name, None)
    svg = ET.tostring(root, encoding="unicode")
    # Parts overlap a little, so that what is on a border is whole in one of them.
    part_w, part_h = (w / across * (1 + 0.1 * (across - 1)), h / down * (1 + 0.1 * (down - 1)))
    for row in range(down):
        for column in range(across):
            x, y = column * (w - part_w), row * (h - part_h)
            part = (
                f'<svg xmlns="{SVG_NS}" width="{part_w:g}" height="{part_h:g}" '
                f'viewBox="{x:g} {y:g} {part_w:g} {part_h:g}">{svg}</svg>'
            )
            pictures.append(render_png(part, longest(part_w, part_h)))
    return pictures


# --- changing an earlier drawing -------------------------------------------------------


_OLD = ("old_text", "old", "old_string", "search", "find")  # as edit_file takes them
_NEW = ("new_text", "new", "new_string", "replace", "replacement")


def _edits(value: Any) -> list[tuple[str, str, bool]]:
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ArgumentError(f"`edits` must be a list: {exc}") from exc
    if not value:
        return []
    out = []
    for edit in value if isinstance(value, list) else [value]:
        given = edit if isinstance(edit, dict) else {}
        old, new = (next((given[k] for k in ks if k in given), None) for ks in (_OLD, _NEW))
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise ArgumentError("Give each of `edits` as {old_text, new_text}")
        out.append((old, new, str(given.get("replace_all")).lower() == "true"))
    return out


def edited(source: str, edits: Any) -> str:
    """The drawing with the edits made, in order. Raises ArgumentError if one can't be."""
    for i, (old, new, everywhere) in enumerate(_edits(edits), 1):
        found = edit_match.find(source, old, new)
        n = len(found.matches)
        if not n:
            hint = edit_match.miss_hint(source, old, new, drawing=True)
            raise ArgumentError(
                f"Nothing was changed: old_text of edit {i} isn't in the drawing. Copy it from the "
                "SVG as you wrote it, with the earlier edits made." + (f"\n{hint}" if hint else "")
            )
        if n > 1 and not everywhere:
            raise ArgumentError(
                f"Nothing was changed: old_text of edit {i} is in the drawing {n} times. Give more "
                "of the text around it, or set replace_all."
            )
        source = edit_match.apply(source, found, everywhere)
    return source


def drawings(calls: list[dict[str, Any]]) -> dict[int, str]:
    """The SVG of each picture `draw` made in these calls, by number, as the model wrote it."""
    out: dict[int, str] = {}
    for call in calls:
        args, images = call.get("arguments"), (call.get("meta") or {}).get("images") or []
        if call.get("name") != TOOL.name or not isinstance(args, dict) or not images:
            continue
        number = images[0].get("number") if isinstance(images[0], dict) else None
        if not isinstance(number, int):
            continue
        base = (call.get("meta") or {}).get("edited")
        if base is None:
            out[number] = str(args.get("svg") or "")
        elif base in out:
            try:
                out[number] = edited(out[base], args.get("edits"))
            except ArgumentError:  # matching has changed since
                continue
    return out


def _source(args: dict[str, Any], ctx: ToolContext) -> tuple[str, int | None]:
    """The SVG to draw, and the number of the picture it is a change of."""
    svg = str(args.get("svg") or "")
    if not _edits(args.get("edits")):
        if not svg.strip():
            raise ArgumentError("Give `svg`, or `picture` and `edits` to change a drawing")
        if LEFT_OUT_TEXT in svg:
            raise ArgumentError("Give the real SVG, not the note that stands for left-out text")
        return svg, None
    if svg.strip():
        raise ArgumentError("Give either `svg` for a whole drawing or `edits`, not both")
    if not ctx.drawings:
        raise ArgumentError("There is no drawing to change yet: give the whole `svg`")
    number = args.get("picture")
    if number is None:
        number = max(ctx.drawings)
    if number not in ctx.drawings:
        have = ", ".join(map(str, sorted(ctx.drawings)))
        raise ArgumentError(
            f"Picture {number} wasn't made with draw, so it can't be changed with `edits`. "
            f"Those that can: {have}. Make a diagram again with the diagram tool."
        )
    return edited(ctx.drawings[number], args["edits"]), number


# ---------------------------------------------------------------------------------------


def _title(args: dict[str, Any]) -> str:
    return str(args.get("title") or "").strip()[:120]


_VARIABLE = re.compile(r"\bvar\(\s*--", re.I)
_TRANSFORM = re.compile(r"(?:^|[{;])\s*transform\s*:", re.I)
_COMMENT = re.compile(r"/\*.*?\*/", re.S)


def only_in_browsers(svg: str) -> bool:
    """Whether it has CSS that browsers show, so the user sees it, but resvg leaves out."""
    for el in ET.fromstring(svg).iter():
        css = [el.get("style") or ""]
        if _local(str(el.tag)) == "style":
            css.append("".join(el.itertext()))
        css = [_COMMENT.sub("", c) for c in css]
        if any(_TRANSFORM.search(c) for c in css):
            return True
        if any(_VARIABLE.search(v) for v in (*css, *el.attrib.values())):
            return True
    return False


def _cacheable(args: dict[str, Any]) -> bool:
    """Not edits of "the last drawing": that is another one each time."""
    return not args.get("edits") or args.get("picture") is not None


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    source, base = _source(args, ctx)
    if base is not None and base in ctx.pictures:
        args = {**args, "replaces": f"{args.get('replaces') or ''} {base}"}
    result = await finish(
        source,
        args,
        ctx,
        what="the SVG",
        check="overlapping, clipped or overflowing text",
        fix="To fix a detail, give `picture` and `edits` rather than the whole SVG.",
    )
    number = result.meta["images"][0]["number"]
    if base is not None:
        result.meta["edited"] = base
    ctx.drawings[number] = source
    return result


async def finish(
    source: str,
    args: dict[str, Any],
    ctx: ToolContext,
    what: str,
    check: str,
    note: str = "",
    fix: str = "",
    limit: bool = True,
) -> ToolResult:
    """Cleans and renders an SVG, and makes it a picture of the chat. Raises ArgumentError."""
    svg, removed = clean_svg(source, limit)
    size = size_of(svg)
    if size is None or min(size) <= 0:
        raise ArgumentError("Give the <svg> a viewBox (or width and height) so it has a size")
    if max(size) > MAX_SIDE and limit:
        raise ArgumentError(f"The SVG is too large ({size[0]:g}x{size[1]:g}; at most {MAX_SIDE})")
    svg = with_size(svg, size)
    try:
        pngs = await asyncio.to_thread(for_model, svg, size)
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
        f"Drew {title or what} ({size[0]:g}x{size[1]:g}) as picture {image['number']}; "
        "the chat shows it to the user."
    ]
    if removed:
        lines.append("Taken out (not allowed): " + ", ".join(removed) + ".")
    if only_in_browsers(svg):
        lines.append(
            "It uses CSS variables or CSS transforms, which a rendered image leaves out though the "
            "user sees them: use plain colors and the transform attribute."
        )
    if note:
        lines.append(note)
    lines.append(
        "Don't embed or link it in your answer: it already shows. "
        f"If a rendered image follows, check it for {check}, "
        f"and draw it again if needed: {how_to_replace([image])}."
    )
    if fix:
        lines.append(fix)
    if len(pngs) > 1:
        lines.append("It is large, so after the whole picture come its parts, closer up.")
    meta = {"images": [image], "width": size[0], "height": size[1]}
    if old:
        meta["replaces"] = old
    return ToolResult(
        text=" ".join(lines),
        summary=title or f"{size[0]:g}x{size[1]:g}",
        meta=meta,
        model_images=[
            "data:image/png;base64," + base64.b64encode(png).decode("ascii") for png in pngs
        ],
    )


DESCRIPTION = (
    "Draw a picture as SVG and show it in the chat: infographics, timelines, comparisons, icons, "
    "illustrations, layouts, and simple schematics where position or shape matters, like a floor "
    "plan or a labelled cross-section. Not for boxes joined by lines, "
    "like flowcharts (use diagram if you have it), nor for data charts or maps of real "
    "places: you would be guessing where things go. Write one complete <svg> with a viewBox "
    "(around 800-1200 wide works well). SVG text doesn't wrap: break long text into <tspan> "
    "lines yourself and leave room for it. Use generic font families (sans-serif, serif, "
    "monospace). No scripts, external images, <foreignObject>, CSS variables or CSS transforms. "
    "To change a drawing, give `picture` and `edits` instead of `svg`."
)

TOOL = Tool(
    name="draw",
    title="Draw",
    description=DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "svg": {"type": "string", "description": "The SVG document, starting with <svg"},
            "picture": {
                "type": "integer",
                "description": "With `edits`: the number of the drawing to change; the last one "
                "if left out",
            },
            "edits": {
                "type": "array",
                "description": "Passages to replace in that drawing's SVG, in order",
                "items": {
                    "type": "object",
                    "properties": {
                        "old_text": {
                            "type": "string",
                            "description": "The exact text, enough of it to be there only once",
                        },
                        "new_text": {"type": "string", "description": "What goes in its place"},
                        "replace_all": {"type": "boolean", "description": "Replace every match"},
                    },
                    "required": ["old_text", "new_text"],
                },
            },
            "title": {"type": "string", "description": "A short name for the picture"},
            "replaces": REPLACES,
        },
    },
    aliases={
        "source": "svg",
        "code": "svg",
        "content": "svg",
        "name": "title",
        **REPLACES_ALIASES,
    },
    run=run,
    cache=_cacheable,
)
