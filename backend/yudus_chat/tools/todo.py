"""`todo_write`: the model's task list, which the user sees pinned above the message box.

Each call sends the whole list, which replaces the one before; the app keeps nothing else: the
list is the last call's arguments, saved with the reply like any call. Nothing on disk changes,
so it doesn't ask first. Only given in chats with a folder, where tasks run long.

Ported from opencode's `todowrite` (packages/core/src/tool/plugin/todo.ts and todowrite.txt),
MIT License, Copyright (c) 2025 opencode: the description and the one-line result.
"""

from __future__ import annotations

import json
from typing import Any

from .registry import ArgumentError, Tool, ToolContext, ToolResult

STATUSES = ("pending", "in_progress", "completed", "cancelled")
MAX_ITEMS = 50
MAX_TEXT = 300

# What local models write instead.
_STATUS = {
    "todo": "pending",
    "not_started": "pending",
    "open": "pending",
    "in progress": "in_progress",
    "in-progress": "in_progress",
    "inprogress": "in_progress",
    "active": "in_progress",
    "doing": "in_progress",
    "started": "in_progress",
    "done": "completed",
    "complete": "completed",
    "finished": "completed",
    "canceled": "cancelled",
    "skipped": "cancelled",
    "dropped": "cancelled",
}

DESCRIPTION = """\
Create and update a task list for the current work. The user sees it, pinned above the \
message box, as your working plan.

Use it proactively when a task has 3 or more distinct steps, or when the user gives several \
tasks or asks for a task list: write the list first, before the work. Skip it for a single \
simple task or a purely conversational request. When in doubt, use it.

- Send the full list on every call; it replaces the previous one.
- Mark an item in_progress when you start it, and completed as soon as it's actually done. \
Mark items you won't do cancelled.
- Only call it when the list changes."""


def clean(raw: Any) -> list[dict[str, str]]:
    """The list as the model sent it, made regular, or ArgumentError."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ArgumentError("todos must be a list of {content, status}") from None
    if isinstance(raw, dict) and isinstance(raw.get("todos"), list):
        raw = raw["todos"]
    if not isinstance(raw, list):
        raise ArgumentError("todos must be a list of {content, status}")
    if len(raw) > MAX_ITEMS:
        raise ArgumentError(f"Keep the list to {MAX_ITEMS} items at most")
    todos = []
    for item in raw:
        if isinstance(item, str):
            item = {"content": item}
        if not isinstance(item, dict):
            raise ArgumentError("Each item must be {content, status}")
        content = item.get("content") or item.get("task") or item.get("text") or item.get("title")
        if not isinstance(content, str) or not content.strip():
            raise ArgumentError("Each item needs content: a short description of the task")
        status = str(item.get("status") or "pending").strip().lower()
        status = _STATUS.get(status, status.replace(" ", "_"))
        if status not in STATUSES:
            raise ArgumentError(f"status must be one of {', '.join(STATUSES)}")
        todos.append({"content": " ".join(content.split())[:MAX_TEXT], "status": status})
    return todos


def summarize(todos: list[dict[str, str]]) -> str:
    """The result the model gets: counts, and what's in progress."""
    if not todos:
        return "Task list cleared."

    def count(status: str) -> int:
        return sum(1 for t in todos if t["status"] == status)

    parts = [f"{count('completed')}/{len(todos)} completed"] + [
        f"{count(s)} {s.replace('_', ' ')}"
        for s in ("in_progress", "pending", "cancelled")
        if count(s)
    ]
    active = [json.dumps(t["content"]) for t in todos if t["status"] == "in_progress"]
    return f"Task list updated: {', '.join(parts)}" + (
        f". In progress: {', '.join(active)}." if active else "."
    )


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    todos = clean(args.get("todos"))
    done = sum(1 for t in todos if t["status"] == "completed")
    return ToolResult(
        summarize(todos),
        summary=f"{done} of {len(todos)} done" if todos else "Cleared",
        meta={"todos": todos},
    )


TOOL = Tool(
    name="todo_write",
    title="Task list",
    description=DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "description": "The whole updated list",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {
                            "type": "string",
                            "description": "Brief description of the task",
                        },
                        "status": {"type": "string", "enum": list(STATUSES)},
                    },
                    "required": ["content", "status"],
                },
            }
        },
        "required": ["todos"],
    },
    aliases={"items": "todos", "tasks": "todos", "list": "todos", "todo": "todos"},
    run=run,
    needs_folder=True,
    cache=False,
)
