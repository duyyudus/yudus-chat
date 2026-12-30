"""`widget`: a small interactive page the model writes, shown in the reply itself.

For what is better tried than looked at: a calculator with sliders, a simulation, steps to click
through. The page stays in the call's arguments, and the chat runs it from there in a sandboxed
frame that reaches neither the app nor the network (frontend: `features/chat/widgetPage.ts`), so
the tool doesn't ask first. Nothing of it runs here.

The model can't see what it made. So what would surely fail is refused, for it to mend: files from
the web, which the frame won't load, and scripts that don't parse.
"""

from __future__ import annotations

import asyncio
import re
from html.parser import HTMLParser
from typing import Any

from .registry import ArgumentError, Tool, ToolContext, ToolResult

MAX_HTML = 200_000  # characters
PARSE_SECONDS = 5
PARSE_MEMORY = 128 * 1024 * 1024

# Attributes that load something, by tag. The page's policy (widgetPage.ts) lets pictures and sound
# be part of the page (`data:`), but not scripts, styles, frames and the like.
_MEDIA = {
    "img": ("src", "srcset"),
    "source": ("src", "srcset"),
    "audio": ("src",),
    "video": ("src", "poster"),
    "image": ("href", "xlink:href"),
    "feimage": ("href", "xlink:href"),
    "use": ("href", "xlink:href"),
}
_NEVER = {"script": "src", "link": "href", "iframe": "src", "embed": "src", "object": "data"}
_INLINE = ("data:", "blob:", "#")
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_CSS_LOAD = re.compile(r"@import\b|url\(\s*(?!['\"]?\s*(?:data:|blob:|#|['\"]?\s*\)))", re.I)
# One address of a `srcset`, which may have commas in it, and what follows it.
_SRCSET = re.compile(r"[\s,]*([^\s,]\S*?)(?:,+(?=\s|$)|\s+[^,]*(?:,|$)|$)")
_JS_LOAD = r"\bimport\s*\(\s*['\"`]|\bfetch\s*\(\s*['\"`]"
# Only a module can have these.
_MODULE_LOAD = r"\bimport\s*['\"]|\b(?:import|export)\b[^;'\"()]*?\bfrom\s*['\"]"
# Comments and texts, which may only speak of loading, are passed over whole.
_JS_WORDS = r"""/\*.*?\*/|//[^\n]*|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`"""
_SCRIPT = re.compile(f"{_JS_WORDS}|(?P<load>{_JS_LOAD})", re.S)
_MODULE = re.compile(f"{_JS_WORDS}|(?P<load>{_JS_LOAD}|{_MODULE_LOAD})", re.S)
_FENCE = re.compile(r"\s*```(?:html)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*", re.S | re.I)
# Script types a browser runs as a plain script.
_PLAIN = {"", "text/javascript", "application/javascript"}


def _loads(tag: str, given: dict[str, str]) -> str | None:
    """The attribute of a tag that wants something the page's policy refuses."""
    if name := _NEVER.get(tag):
        address = given.get(name, "").strip().lower()
        icon = tag == "link" and "icon" in given.get("rel", "").lower().split()
        styles = tag == "link" and "stylesheet" in given.get("rel", "").lower().split()
        fine = (
            not address
            or (tag == "iframe" and address == "about:blank")
            or (icon and not styles and address.startswith(_INLINE))
        )
        return None if fine else name
    for name in _MEDIA.get(tag, ()):
        text = given.get(name, "").strip().lower()
        addresses = _SRCSET.findall(text) if name == "srcset" else [text] if text else []
        if any(not a.startswith(_INLINE) for a in addresses):
            return name
    return None


def _script_load(text: str, module: bool) -> str | None:
    """The first line of a script that loads something."""
    for found in (_MODULE if module else _SCRIPT).finditer(text):
        if found["load"]:
            return text[found.start() :].splitlines()[0].strip()
    return None


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements = 0
        self.loads: list[str] = []  # what it wants from outside
        self.scripts: list[tuple[str, bool]] = []  # (code, whether it is a module)
        self._inside = ""  # script | module | style
        self._text: list[str] = []

    @property
    def cut_off(self) -> bool:
        return bool(self._inside)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements += 1
        given = {k: v or "" for k, v in attrs}
        if name := _loads(tag, given):
            self.loads.append(f'<{tag} {name}="{given[name].strip()[:120]}">')
        if _CSS_LOAD.search(given.get("style", "")):
            self.loads.append(f"url(…) in the style of <{tag}>")
        if tag == "style":
            self._inside = "style"
        elif tag == "script":
            kind = given.get("type", "").strip().lower()
            self._inside = "script" if kind in _PLAIN else "module" if kind == "module" else ""
        self._text = []

    def handle_data(self, data: str) -> None:
        if self._inside:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag not in ("script", "style") or not self._inside:
            return
        inside, self._inside = self._inside, ""
        text = "".join(self._text)
        if inside == "style":
            text = _CSS_COMMENT.sub("", text)
            found = _CSS_LOAD.search(text)
            line = text[found.start() :].splitlines()[0].strip() if found else None
        else:
            line = _script_load(text, inside == "module")
            if text.strip():
                self.scripts.append((text, inside == "module"))
        if line:
            self.loads.append(line[:120])


def _syntax_error(scripts: list[tuple[str, bool]]) -> str | None:
    """What is wrong with the first script that doesn't parse. None of them is run: all of a script
    is parsed before its first statement, which here ends it."""
    import quickjs

    for number, (script, module) in enumerate(scripts, 1):
        context = quickjs.Context()
        context.set_memory_limit(PARSE_MEMORY)
        context.set_time_limit(PARSE_SECONDS)
        try:
            (context.module if module else context.eval)("throw 0;" + script)
        except quickjs.JSException as exc:
            said = str(exc).strip()
            # Anything else (the 0, too deep, out of time) says nothing about the script.
            if said.startswith("SyntaxError"):
                where = f"script {number}" if len(scripts) > 1 else "the script"
                return f"{where} doesn't parse: {' '.join(said.split())[:300]}"
    return None


def check(html: str) -> None:
    """Raises ArgumentError for a page that can't work."""
    if not html.strip():
        raise ArgumentError("Give the page in `html`")
    if len(html) > MAX_HTML:
        raise ArgumentError(f"The page is too long ({len(html)} characters; at most {MAX_HTML})")
    page = _Page()
    page.feed(html)
    page.close()
    if page.cut_off:
        raise ArgumentError("The page is cut off: a <script> or <style> isn't closed")
    if not page.elements:
        raise ArgumentError(
            "`html` has no HTML elements. It must be the whole page itself, not a placeholder"
        )
    if page.loads:
        raise ArgumentError(
            "A widget can't load anything, so this wouldn't work: "
            + "; ".join(list(dict.fromkeys(page.loads))[:5])
            + ". Write the code yourself inline, and draw with SVG or <canvas>"
        )
    if error := _syntax_error(page.scripts):
        raise ArgumentError(error)


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    # The chat shows the call's own arguments, so they are what is mended.
    if fenced := _FENCE.fullmatch(args["html"]):
        args["html"] = fenced[1]
    await asyncio.to_thread(check, args["html"])
    title = str(args.get("title") or "").strip()[:120]
    return ToolResult(
        f"The chat shows the widget{f' {title!r}' if title else ''} to the user, right here. "
        "You can't see it or what they do in it. Don't repeat its code; say in a sentence or two "
        "what to try in it and what that shows. If you find a mistake in it, give the whole page "
        "again with the same title: it takes this one's place.",
        summary="",
        meta={"title": title},
    )


DESCRIPTION = (
    "Show a small interactive page in the chat, for what the user understands better by trying: "
    "a calculation with sliders, a simulation, a process to step through, a function to explore. "
    "Only when changing something teaches more than reading: otherwise answer in text, or use "
    "another tool for a still picture. Not for pages the user wants to keep as a file. Give HTML "
    "with inline <style> and <script>, one main idea, plain JavaScript. It has no network: no "
    "libraries, web fonts or outside images; draw with SVG or <canvas>. Also no links, "
    "localStorage, alert or downloads. It is about 700px wide (narrower on small windows) and as "
    "tall as its content: no vh units, no fixed or 100% page height. The app's look is there "
    "already for text, buttons, inputs and tables, on a dark or light background: don't set a "
    "page background or font, and take colors from the CSS variables --bg, --surface, --border, "
    "--text, --muted, --accent, --on-accent, --good, --warn, --bad, and for series --c1 (blue), "
    "--c2 (orange), --c3 (amber), --c4 (green), --c5 (violet), --c6 (pink). The others differ by "
    "theme, so never name their color to the user. "
    "In a canvas read them with getComputedStyle each time you draw, and redraw on the window's "
    "'themechange' event. Start with sensible values so it shows something at once, label "
    "controls with their value and unit, and don't repeat the title inside. Think through both "
    "ends of every slider: nothing may leave its drawing or overlap there. To change a widget, "
    "give the whole page again, with the same title."
)

TOOL = Tool(
    name="widget",
    title="Widget",
    description=DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "A short name, shown above it"},
            "html": {"type": "string", "description": "The page: HTML with its CSS and script"},
        },
        "required": ["html"],
    },
    aliases={
        "name": "title",
        "code": "html",
        "content": "html",
        "source": "html",
        "page": "html",
        "widget_code": "html",
    },
    run=run,
)
