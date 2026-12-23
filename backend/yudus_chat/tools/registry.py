"""Tools the model can call: their specs, argument clean-up, and running them.

Each tool is a plain OpenAI function definition plus an async `run`. Local models are loose
with arguments, so before a tool runs its arguments are repaired (broken JSON), renamed
(`q` → `query`) and coerced (`"5"` → 5). Whatever goes wrong comes back to the model as the
tool's result, never as an error that ends the reply.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from ..chat_files import store_images
from ..checkpoints import Checkpoint

if TYPE_CHECKING:
    from ..browser import ChatBrowser

DEFAULT_RESULT_LIMIT = 12_000


@dataclass(slots=True)
class ToolResult:
    text: str  # what the model gets
    summary: str = ""  # one line for the tool card
    meta: dict[str, Any] = field(default_factory=dict)  # structured data for the UI
    ok: bool = True
    # Images for the model to look at (data URLs), sent after this round's results if it takes
    # images. Not kept with the reply: later turns get the text only.
    model_images: list[str] = field(default_factory=list)


# What a call that takes long has done so far, for its card (it replaces the card's meta).
Report = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(slots=True)
class ToolContext:
    """What a tool may use while it runs. One per reply."""

    http: httpx.AsyncClient
    settings: dict[str, Any]
    # Search results are numbered across the conversation, so `[n]` citations stay unique.
    next_cite: int = 1
    # The app's data directory (run_python keeps its venv there). None in tests.
    data_dir: Path | None = None
    # The chat's folder (chat_files.py). None for temporary chats: nothing of them is kept on
    # disk, so their files are here instead: (name, MIME type, data).
    folder: Path | None = None
    uploads: list[tuple[str, str, bytes]] = field(default_factory=list)
    # The folder the chat works in (work_dir.py), if it has one. Tools that work on files work
    # there; images still go to `folder`.
    work_dir: Path | None = None
    # It is the chat's own workspace, not a folder the user picked.
    own_folder: bool = False
    # Keeps files as they were before this reply changed them, for undo (checkpoints.py).
    # None when there's nowhere to keep them (temporary chats, tests).
    checkpoint: Checkpoint | None = None
    # Instruction files in subfolders the model has been given in this chat (read_file adds
    # them to its result the first time, folder_context.nested).
    instructions_shown: set[str] = field(default_factory=set)
    # Files as the model last read or wrote them in this chat: a hash by path (files.py). One
    # that has changed since must be read again before it is changed.
    files_seen: dict[str, str] = field(default_factory=dict)
    # Runs a helper agent: (prompt, report) → its result (helper.py). None: no helpers.
    run_task: Callable[[str, Report | None], Awaitable[ToolResult]] | None = None
    # The chat's tabs in the app's browser (browser/). None: no browser.
    browser: ChatBrowser | None = None


class ArgumentError(ValueError):
    """The model's arguments couldn't be used; the message goes back to the model."""


@dataclass(slots=True)
class Tool:
    name: str
    title: str  # short label for the UI
    description: str
    parameters: dict[str, Any]
    run: Callable[..., Awaitable[ToolResult]]  # (arguments, ToolContext[, Report])
    # Works out what a call that asks first would do, without doing it (a file change's diff).
    # Its dict goes to the card with the question; if it fails, the call fails without asking.
    preview: Callable[[dict[str, Any], ToolContext], Awaitable[dict[str, Any]]] | None = None
    # For a call that would ask: a way to run it that needs no asking, or None to ask. It is
    # what runs then, not `run`, so it can be stricter about how.
    unasked: (
        Callable[
            [dict[str, Any], ToolContext],
            Awaitable[Callable[[], Awaitable[ToolResult]] | None],
        ]
        | None
    ) = None
    # alias (lowercase) → parameter name
    aliases: dict[str, str] = field(default_factory=dict)
    timeout: float | None = 30.0  # seconds; None: the tool has limits of its own
    # Ask the user before each run (unless the chat allows it). Settings can override this.
    needs_approval: bool = False
    # Whether this call asks even if the settings or the chat let the tool run without asking.
    always_ask: Callable[[dict[str, Any], ToolContext], bool] | None = None
    # The call is a question to the user: `preview` is what the card shows, and `run` gets the
    # answer as the argument `answer`.
    asks_user: bool = False
    # `run` takes a third argument, to report on its work while it runs.
    reports: bool = False
    # On in a chat unless the chat turns it off.
    default_on: bool = True
    # Available app-wide unless Settings turns it off. Tools that can harm stay off until
    # the user turns them on.
    default_available: bool = True
    # The MCP server this tool comes from; None for built-in tools.
    server: str | None = None
    # Shown under this heading in the composer's Tools menu (built-in tools that go together).
    group: str | None = None
    # Only given to the model in chats that work in a folder (work_dir.py).
    needs_folder: bool = False
    # An identical call within a reply reuses the first result. Off for tools whose result
    # can change during the reply (reading a file that a later call edits).
    cache: bool = True
    # The tool keeps its results to a size of its own; the app-wide result limit is for
    # web pages and the like.
    own_limits: bool = False

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "needs_approval": self.needs_approval,
            "default_on": self.default_on,
            "server": self.server,
            "group": self.group,
            "needs_folder": self.needs_folder,
        }


# --- arguments -------------------------------------------------------------------------


def _close_json(s: str) -> str:
    """Close an unterminated string and unbalanced brackets, and drop trailing commas."""
    stack: list[str] = []
    in_str = escaped = False
    for ch in s:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        s += '"'
    s = s.rstrip().rstrip(",")
    s += "".join(reversed(stack))
    return re.sub(r",\s*([}\]])", r"\1", s)


def parse_arguments(raw: Any) -> dict[str, Any]:
    """The model's arguments as a dict. Raises ArgumentError if they can't be read."""
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    s = str(raw).strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    if not s:
        return {}
    value: Any
    try:
        value = json.loads(s)
    except ValueError:
        try:
            value = json.loads(_close_json(s))
        except ValueError as exc:
            raise ArgumentError(f"The arguments are not valid JSON: {s[:200]}") from exc
    # Some models encode the object twice.
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            value = json.loads(value)
    if not isinstance(value, dict):
        raise ArgumentError("The arguments must be a JSON object")
    return value


def normalize_arguments(tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    """Map aliases to parameter names, drop unknown keys, coerce simple types."""
    props: dict[str, Any] = tool.parameters.get("properties", {})
    if not props:
        # A schema that names no parameters (some MCP tools): pass the arguments through.
        return dict(args)
    out: dict[str, Any] = {}
    for key, value in args.items():
        name = key if key in props else tool.aliases.get(key.lower().replace("-", "_"))
        if name is None and key.lower() in props:
            name = key.lower()
        if name and name not in out:
            out[name] = value
    for name, value in list(out.items()):
        kind = props.get(name, {}).get("type")
        if kind == "integer" and not isinstance(value, int):
            try:
                out[name] = int(float(str(value).strip()))
            except ValueError as exc:
                raise ArgumentError(f"'{name}' must be an integer") from exc
        elif kind == "boolean" and not isinstance(value, bool):
            text = str(value).strip().lower()
            if text in ("true", "yes", "1", "on"):
                out[name] = True
            elif text in ("false", "no", "0", "off", "", "none", "null"):
                out[name] = False
            else:
                raise ArgumentError(f"'{name}' must be true or false")
        elif kind == "string" and not isinstance(value, str):
            if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
                out[name] = value[0]
            else:
                out[name] = json.dumps(value) if isinstance(value, dict | list) else str(value)
    missing = [p for p in tool.parameters.get("required", []) if p not in out]
    if missing:
        raise ArgumentError(f"Missing required argument: {', '.join(missing)}")
    return out


def truncate(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + f"\n\n[Result cut off at {limit} characters]"


# --- registry --------------------------------------------------------------------------


@dataclass(slots=True)
class CallOutcome:
    """A finished call, as stored with the reply and sent to the UI."""

    id: str
    name: str
    arguments: dict[str, Any] | str
    result: ToolResult
    duration_ms: int
    cached: bool = False
    skipped: bool = False  # the user chose not to run it

    @property
    def status(self) -> str:
        return "skipped" if self.skipped else "done" if self.result.ok else "error"


# Asked before a tool that needs approval runs: (call id, tool, arguments) → run it?
# (call_id, tool, arguments, what the tool's preview found) → whether to run it.
Approve = Callable[[str, "Tool", dict[str, Any], dict[str, Any]], Awaitable[bool]]
# The same for a tool that asks the user something: their answer, or None if they skip it.
Ask = Callable[[str, "Tool", dict[str, Any], dict[str, Any]], Awaitable[str | None]]

# Stands for the long texts of old file calls once they are left out (context_fit.py).
LEFT_OUT_TEXT = (
    "[This text was left out to make room in the context. Read the file for what it says now. "
    "This note is not file text: never write it.]"
)
SKIPPED_TEXT = (
    "The user chose not to run this tool call. Don't call it again with the same arguments; "
    "continue without it or ask the user what they want."
)

UNANSWERED_TEXT = (
    "The user chose not to answer. Don't ask again: go on with the most sensible choice and say "
    "what you assumed, or stop and say what you need."
)


class Registry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.add(t)

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def remove_server(self, server: str) -> None:
        """Drop every tool that came from one MCP server."""
        for name in [n for n, t in self._tools.items() if t.server == server]:
            del self._tools[name]

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def available(self, tool: Tool, settings: dict[str, Any]) -> bool:
        return bool((settings.get("tools_enabled") or {}).get(tool.name, tool.default_available))

    def needs_approval(self, tool: Tool, settings: dict[str, Any]) -> bool:
        """Settings' `tool_approval` ("ask" | "auto") overrides a built-in tool's default."""
        policy = (settings.get("tool_approval") or {}).get(tool.name)
        if tool.server is None and policy in ("ask", "auto"):
            return policy == "ask"
        return tool.needs_approval

    def enabled(
        self, settings: dict[str, Any], chat_tools: dict[str, Any] | None, folder: bool = False
    ) -> list[Tool]:
        """Tools available app-wide (Settings) and on in this chat (composer). Tools that need
        a folder only if the chat has one (`folder`)."""
        chat_tools = chat_tools or {}
        return [
            replace(t, needs_approval=self.needs_approval(t, settings))
            for t in self._tools.values()
            if self.available(t, settings)
            and chat_tools.get(t.name, t.default_on)
            and (folder or not t.needs_folder)
        ]


class CallRunner:
    """Runs one reply's tool calls. Identical calls within the reply reuse the first result."""

    def __init__(
        self,
        tools: list[Tool],
        ctx: ToolContext,
        approve: Approve | None = None,
        ask: Ask | None = None,
        report: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.tools = {t.name: t for t in tools}
        self.ctx = ctx
        self.approve = approve
        self.ask = ask
        self.report = report
        self._cache: dict[str, ToolResult] = {}

    @property
    def limit(self) -> int:
        return int(self.ctx.settings.get("tool_result_limit") or DEFAULT_RESULT_LIMIT)

    async def run(self, call_id: str, name: str, raw_args: Any) -> CallOutcome:
        started = time.perf_counter()

        def done(
            result: ToolResult, args: Any, cached: bool = False, skipped: bool = False
        ) -> CallOutcome:
            if not cached and not (tool and tool.own_limits):
                result.text = truncate(result.text, self.limit)
            ms = round((time.perf_counter() - started) * 1000)
            return CallOutcome(call_id, name, args, result, ms, cached, skipped)

        tool = self.tools.get(name)
        if tool is None:
            names = ", ".join(self.tools) or "none"
            return done(
                ToolResult(
                    f"Error: there is no tool named '{name}'. Available tools: {names}.",
                    summary="Unknown tool",
                    ok=False,
                ),
                raw_args,
            )
        try:
            args = normalize_arguments(tool, parse_arguments(raw_args))
        except ArgumentError as exc:
            return done(ToolResult(f"Error: {exc}", summary=str(exc), ok=False), raw_args)

        key = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
        if tool.cache and key in self._cache:
            return done(self._cache[key], args, cached=True)
        run = partial(tool.run, args, self.ctx)
        if tool.reports and self.report is not None:
            run = partial(run, partial(self.report, call_id))
        if tool.asks_user:
            if self.ask is None or tool.preview is None:
                nobody = "Error: the user can't be asked here."
                return done(ToolResult(nobody, summary="Nobody to ask", ok=False), args)
            try:
                shown = await tool.preview(args, self.ctx)
            except ArgumentError as exc:
                return done(ToolResult(f"Error: {exc}", summary=str(exc), ok=False), args)
            answer = await self.ask(call_id, tool, args, shown)
            if answer is None:
                unanswered = ToolResult(UNANSWERED_TEXT, summary="Skipped", meta=shown, ok=False)
                return done(unanswered, args, skipped=True)
            run = partial(tool.run, {**args, "answer": answer}, self.ctx)
            started = time.perf_counter()
        must_ask = False
        if tool.always_ask is not None:
            # An argument it can't make sense of fails when the tool runs.
            with contextlib.suppress(Exception):
                must_ask = tool.always_ask(args, self.ctx)
        unasked = None
        if (
            not must_ask
            and tool.needs_approval
            and self.approve is not None
            and tool.unasked is not None
        ):
            # If this can't be worked out, the user is asked.
            with contextlib.suppress(Exception):
                unasked = await asyncio.wait_for(tool.unasked(args, self.ctx), 30)
        if unasked is not None:
            run = unasked
        elif (must_ask or tool.needs_approval) and self.approve is not None:
            preview: dict[str, Any] = {}
            if tool.preview is not None:
                # A change that can't be made fails now, rather than after the user allowed it.
                try:
                    preview = await asyncio.wait_for(tool.preview(args, self.ctx), 30)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    error = ToolResult(f"Error: {exc}", summary=str(exc)[:200], ok=False)
                    return done(error, args)
            if must_ask:
                preview["always_asks"] = True
            if not await self.approve(call_id, tool, args, preview):
                skipped = ToolResult(SKIPPED_TEXT, summary="Skipped", ok=False)
                return done(skipped, args, skipped=True)
            # Time spent waiting for the user isn't the tool's run time.
            started = time.perf_counter()
        try:
            result = await asyncio.wait_for(run(), tool.timeout)
            if self.ctx.folder and result.meta.get("images"):
                result.meta["images"] = await asyncio.to_thread(
                    store_images, self.ctx.folder, result.meta["images"]
                )
        except TimeoutError:
            result = ToolResult(
                f"Error: {name} timed out after {tool.timeout or 0:.0f}s.",
                summary="Timed out",
                ok=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            result = ToolResult(f"Error: {exc}", summary=str(exc)[:200], ok=False)
        if result.ok and tool.cache:
            self._cache[key] = result
        return done(result, args)
