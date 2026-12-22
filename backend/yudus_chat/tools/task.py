"""`task`: a helper agent that looks things up in the chat's folder and reports back.

The helper is the same model with a conversation of its own, so the files it reads don't fill the
chat's context: only its report does. It can look but not change anything: list, read and search
files, and git's read-only commands that run without asking. So it never has to ask the user, and
several can work at the same time. helper.py runs it; the idea is opencode's `task` tool.
"""

from __future__ import annotations

from typing import Any

from .registry import ArgumentError, Report, Tool, ToolContext, ToolResult

DESCRIPTION = """\
Give a helper agent something to find out in the folder. It works on its own, with its own \
context, and answers with a report. The files it reads don't take room in this conversation.

Use it for questions that take reading or searching many files when you only need the \
conclusion: how something works across the code, where something is used, what a set of documents \
says. Don't use it to read a file or two, or for one search: that is quicker yourself.

- The helper sees nothing of this conversation. Put in the prompt everything it needs: what to \
find out, where to look, what you know already, and exactly what to report (paths with line \
numbers, exact quotes).
- It can only read: list, read and search files. It can't change files or ask the user.
- Start several in one round when the questions don't depend on each other.
- The user doesn't read its report: say what matters in your answer. It can be wrong, so check \
what you build on."""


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
    description=DESCRIPTION,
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
    needs_folder=True,
    cache=False,
    own_limits=True,
)
