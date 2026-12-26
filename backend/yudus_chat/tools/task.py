"""`task`: a helper agent that looks things up in the chat's folder or on the web and reports back.

The helper is the same model with a conversation of its own, so what it reads doesn't fill the
chat's context: only its report does. It can look but not change anything: list, read and search
files, git's read-only commands that run without asking, and search the web and read pages. So it
never has to ask the user, and several can work at the same time. helper.py runs it; the idea is
opencode's `task` tool.
"""

from __future__ import annotations

from typing import Any

from .registry import ArgumentError, Report, Tool, ToolContext, ToolResult

DESCRIPTION = """\
Give a helper agent something to find out {where}. It works on its own, with its own \
context, and answers with a report. What it reads doesn't take room in this conversation.

{uses} Don't use it to read {small}, or for one search: that is quicker yourself.

- The helper sees nothing of this conversation. Put in the prompt everything it needs: what to \
find out, where to look, what you know already, and exactly what to report (paths with line \
numbers, exact quotes).
- It can only {does}. It can't change anything or ask the user.
- Start several in one round when the questions don't depend on each other: they work at the \
same time.
- The user doesn't read its report: say what matters in your answer. It can be wrong: check what \
looks doubtful or what much depends on, but don't look everything up again."""

FILE_USES = """\
Use it for questions that take reading or searching many files when you only need the \
conclusion: how something works across the code, where something is used, what a set of documents \
says."""

WEB_USES = """\
Use it for research on the web in depth, with one helper for each part that stands on its own \
and takes many searches and pages: each product of a thorough comparison, each side of a \
question. A few facts about each of several things are quicker to look up yourself, with all the \
searches in one round."""


def describe(files: bool, web: bool) -> str:
    """The description for helpers that can read the folder's `files`, the `web`, or both."""

    def each(in_files: str, on_web: str, join: str) -> str:
        return join.join(t for t, has in ((in_files, files), (on_web, web)) if has)

    return DESCRIPTION.format(
        where=each("in the folder", "on the web", " or "),
        uses=each(FILE_USES, WEB_USES, " "),
        small=each("a file or two", "a page or two", " or "),
        does=each("list, read and search files", "search the web and read pages", ", and "),
    )


async def run(args: dict[str, Any], ctx: ToolContext, report: Report | None = None) -> ToolResult:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ArgumentError("prompt must say what to find out")
    if ctx.run_task is None:
        return ToolResult("Error: helpers aren't available here.", summary="Failed", ok=False)
    return await ctx.run_task(prompt, report)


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
