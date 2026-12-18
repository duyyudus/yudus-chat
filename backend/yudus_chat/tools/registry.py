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
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_RESULT_LIMIT = 12_000


@dataclass(slots=True)
class ToolResult:
    text: str  # what the model gets
    summary: str = ""  # one line for the tool card
    meta: dict[str, Any] = field(default_factory=dict)  # structured data for the UI
    ok: bool = True


@dataclass(slots=True)
class ToolContext:
    """What a tool may use while it runs. One per reply."""

    http: httpx.AsyncClient
    settings: dict[str, Any]
    # Search results are numbered across the conversation, so `[n]` citations stay unique.
    next_cite: int = 1


class ArgumentError(ValueError):
    """The model's arguments couldn't be used; the message goes back to the model."""


@dataclass(slots=True)
class Tool:
    name: str
    title: str  # short label for the UI
    description: str
    parameters: dict[str, Any]
    run: Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]
    # alias (lowercase) → parameter name
    aliases: dict[str, str] = field(default_factory=dict)
    timeout: float = 30.0
    needs_approval: bool = False
    # On in a chat unless the chat turns it off.
    default_on: bool = True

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


class Registry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.add(t)

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def enabled(self, settings: dict[str, Any], chat_tools: dict[str, Any] | None) -> list[Tool]:
        """Tools available app-wide (Settings) and on in this chat (composer)."""
        available: dict[str, Any] = settings.get("tools_enabled") or {}
        chat_tools = chat_tools or {}
        return [
            t
            for t in self._tools.values()
            if available.get(t.name, True) and chat_tools.get(t.name, t.default_on)
        ]


class CallRunner:
    """Runs one reply's tool calls. Identical calls within the reply reuse the first result."""

    def __init__(self, tools: list[Tool], ctx: ToolContext) -> None:
        self.tools = {t.name: t for t in tools}
        self.ctx = ctx
        self._cache: dict[str, ToolResult] = {}

    @property
    def limit(self) -> int:
        return int(self.ctx.settings.get("tool_result_limit") or DEFAULT_RESULT_LIMIT)

    async def run(self, call_id: str, name: str, raw_args: Any) -> CallOutcome:
        started = time.perf_counter()

        def done(result: ToolResult, args: Any, cached: bool = False) -> CallOutcome:
            if not cached:
                result.text = truncate(result.text, self.limit)
            ms = round((time.perf_counter() - started) * 1000)
            return CallOutcome(call_id, name, args, result, ms, cached)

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
        if key in self._cache:
            return done(self._cache[key], args, cached=True)
        try:
            result = await asyncio.wait_for(tool.run(args, self.ctx), tool.timeout)
        except TimeoutError:
            result = ToolResult(
                f"Error: {name} timed out after {tool.timeout:.0f}s.",
                summary="Timed out",
                ok=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            result = ToolResult(f"Error: {exc}", summary=str(exc)[:200], ok=False)
        if result.ok:
            self._cache[key] = result
        return done(result, args)
