"""`task`: a helper agent that looks things up in the chat's folder or on the web and reports back.

The helper is the same model with a conversation of its own, so what it reads doesn't fill the
chat's context: only its report does. It can look but not change anything: list, read and search
files, git's read-only commands that run without asking, and search the web and read pages. So it
never has to ask the user, and several can work at the same time. helper.py runs it; the idea is
opencode's `task` tool.

With `save_to` the app saves the report as a file in the chat's folder when the helper is done, so
the model doesn't have to write it all out again. That is a change like `write_file`'s: the same
permission, asked for before the helper starts, and the same undo.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import files
from .registry import (
    ArgumentError,
    PlanChangedError,
    Preview,
    Report,
    Tool,
    ToolContext,
    ToolResult,
    error_text,
)

DESCRIPTION = """\
Give a helper agent something to find out {where}. It works on its own, with its own \
context, and answers with a report. What it reads doesn't take room in this conversation.

{uses} Don't use it to read {small}, or for one search: that is quicker yourself.

- The helper sees nothing of this conversation. Put in the prompt everything it needs: what to \
find out, where to look, what you know already, and exactly what to report (paths with line \
numbers, exact quotes).
- It can only {does}. It can't change anything or ask the user.{saving}
- Start several in one round when the questions don't depend on each other: they work at the \
same time.
- The user doesn't read its report: say what matters in your answer. It can be wrong: check what \
looks doubtful or what much depends on, but don't look everything up again."""

SAVING = """
- To have its report as a file, give the path as `save_to`: the app saves it word for word, with \
its sources, when the helper is done. Do that whenever the user or a skill wants what a helper \
finds or writes in a file, instead of telling the helper to write one, and don't write the report \
out again yourself."""

FILE_USES = """\
Use it for questions that take reading or searching many files when you only need the \
conclusion: how something works across the code, where something is used, what a set of documents \
says."""

WEB_USES = """\
Use it for research on the web in depth, with one helper for each part that stands on its own \
and takes many searches and pages: each product of a thorough comparison, each side of a \
question. A few facts about each of several things are quicker to look up yourself, with all the \
searches in one round."""


def describe(files: bool, web: bool, saves: bool = False) -> str:
    """The description for helpers that can read the folder's `files`, the `web`, or both.
    `saves`: their reports can be saved."""

    def each(in_files: str, on_web: str, join: str) -> str:
        return join.join(t for t, has in ((in_files, files), (on_web, web)) if has)

    return DESCRIPTION.format(
        where=each("in the folder", "on the web", " or "),
        uses=each(FILE_USES, WEB_USES, " "),
        small=each("a file or two", "a page or two", " or "),
        does=each("list, read and search files", "search the web and read pages", ", and "),
        saving=SAVING if saves else "",
    )


async def run(args: dict[str, Any], ctx: ToolContext, report: Report | None = None) -> ToolResult:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ArgumentError("prompt must say what to find out")
    if ctx.run_task is None:
        return ToolResult("Error: helpers aren't available here.", summary="Failed", ok=False)
    if not args.get("save_to"):
        return await ctx.run_task(prompt, report, None)
    if ctx.side:  # its tools are described as the main chat's are, but the folder is only to read
        return ToolResult(
            "Error: files can't be changed in a side chat. Send the helper without save_to.",
            summary="Not in a side chat",
            ok=False,
        )
    # What would keep it from being saved is found now, not after the helper's work.
    folder, path, before = await asyncio.to_thread(_target, args, ctx)
    if ctx.approved is not None and ctx.approved != (str(path), before):
        raise PlanChangedError(folder.rel(path))
    result = await ctx.run_task(prompt, report, folder.rel(path))
    if not result.ok:
        result.text += f"\n\nNothing was saved as {folder.rel(path)}."
        return result
    return await _save(result, ctx, folder, path, before)


def _target(args: dict[str, Any], ctx: ToolContext) -> tuple[files.Folder, Path, str | None]:
    """Where the report goes, and the hash of the file that is there now."""
    folder = files.Folder.of(ctx)
    path = folder.resolve(args.get("save_to"))
    files.check_target(folder, path)
    return folder, path, files.state(path)


def _document(meta: dict[str, Any]) -> str:
    """The report as a file: with the sources its numbers stand for, which the chat links."""
    text = str(meta["report"]).strip() + "\n"
    if sources := meta.get("results"):
        lines = "\n".join(f"- [{s['n']}] {s['title']} — {s['url']}" for s in sources)
        text += f"\n## Sources\n\n{lines}\n"
    return text


async def _save(
    result: ToolResult, ctx: ToolContext, folder: files.Folder, path: Path, before: str | None
) -> ToolResult:
    """Save the report. If that fails the model still gets it, and is told."""
    rel = folder.rel(path)

    def plan(folder: files.Folder, path: Path, content: str) -> files.Planned:
        # Nobody has agreed to replace what came there while the helper worked.
        if files.state(path) != before:
            raise files.FileToolError("something else has changed that file meanwhile")
        return files.plan_write(folder, path, content)

    try:
        made = await files.change(
            replace(ctx, approved=None), plan, folder, path, _document(result.meta)
        )
    except (files.FileToolError, files.HalfWrittenError, PlanChangedError, OSError) as exc:
        why = "the file kept changing" if isinstance(exc, PlanChangedError) else error_text(exc)
        result.text += f"\n\n[From the app: this report could NOT be saved as {rel}: {why}]"
        result.summary += ", not saved"
        return result
    # Not the diff: the card has the report.
    result.meta |= {k: v for k, v in made.meta.items() if k not in ("diff", "added", "removed")}
    result.text += (
        f"\n\n[From the app: this report is saved as {rel}, with its sources. Don't write it out "
        "again.]"
    )
    if result.meta.get("cut_off"):
        result.text += (
            "\n[It reached the token limit, so it ends in the middle, in the file too: have the "
            "rest written.]"
        )
    return result


async def preview(args: dict[str, Any], ctx: ToolContext) -> Preview:
    """For the card that asks: whether saving the report replaces a file."""
    if not args.get("save_to"):
        return Preview({})
    _, path, before = await asyncio.to_thread(_target, args, ctx)
    return Preview({"replaces": before is not None}, approves=(str(path), before))


def _is_private(args: dict[str, Any], ctx: ToolContext) -> bool:
    to = args.get("save_to")
    return bool(to) and not ctx.side and files.is_private_change({"path": to}, ctx)


def fitted(tool: Tool, files: bool, web: bool, write: Tool | None) -> Tool:
    """The tool for helpers that can look there. `write` is the reply's write_file: with it their
    reports can be saved."""
    tool = replace(tool, description=describe(files, web, write is not None))
    if write is None:
        return tool
    params = tool.parameters
    return replace(
        tool,
        parameters={**params, "properties": {**params["properties"], "save_to": SAVE_TO}},
        aliases=tool.aliases | dict.fromkeys(SAVE_ALIASES, "save_to"),
        preview=preview,
        always_ask=_is_private,
        asks_as=lambda args: write if args.get("save_to") else None,
    )


SAVE_TO = {
    "type": "string",
    "description": "Save the report as this text file, relative to the chat's folder, e.g. "
    "notes/prices.md. Leave it out if no file is wanted.",
}
SAVE_ALIASES = ("path", "file", "file_path", "filename", "save_as", "output", "output_path")


TOOL = Tool(
    name="task",
    title="Helper agent",
    description=describe(files=True, web=True),
    parameters={
        "type": "object",
        "properties": {
            "description": {"type": "string", "description": "What it's for, in 3 to 6 words"},
            "prompt": {"type": "string", "description": "The whole task for the helper"},
        },
        "required": ["prompt"],
    },
    aliases={
        "title": "description",
        "name": "description",
        "task": "prompt",
        "instructions": "prompt",
        "question": "prompt",
        "query": "prompt",
    },
    run=run,
    reports=True,
    # Each request to the model has its own time limits, and the helper a limit of rounds.
    timeout=None,
    cache=False,
    own_limits=True,
)
