"""`question`: the model asks the user something in the middle of its work and waits.

The card shows the options as buttons, with a box for an answer of the user's own. The answer is
the call's result, so the reply goes on from there; without this tool the model can only ask by
ending its reply. The idea is opencode's tool of the same name; this one asks one thing per call.
"""

from __future__ import annotations

import json
from typing import Any

from .registry import ArgumentError, Tool, ToolContext, ToolResult

MAX_OPTIONS = 6
MAX_LABEL = 200
MAX_QUESTION = 2_000

DESCRIPTION = """\
Ask the user a question and wait for the answer, in the middle of your work. Use it when a \
decision is the user's to make and you can't sensibly go on without it: unclear requirements, or \
a choice between approaches that lead to different results. Don't ask what you can find out \
yourself, or whether you may go on; for small choices take the simplest and say so.

- Give 2 to 4 short options when you can, the one you recommend first. The user can always type \
an answer of their own, so don't add an "Other" option.
- One question per call. Ask what you need to know together, before the work, not bit by bit."""


def clean(args: dict[str, Any]) -> dict[str, Any]:
    """The question as the card shows it, or ArgumentError."""
    question = str(args.get("question") or "").strip()
    if not question:
        raise ArgumentError("question must say what you want to know")
    raw = args.get("options")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [line.strip(" -*") for line in raw.splitlines()]
    if raw is not None and not isinstance(raw, list):
        raise ArgumentError("options must be a list")
    options: list[dict[str, str]] = []
    for o in raw or []:
        if isinstance(o, dict):
            label = o.get("label") or o.get("title") or o.get("text") or o.get("value") or ""
            about = o.get("description") or ""
        else:
            label, about = o, ""
        label = " ".join(str(label).split())[:MAX_LABEL]
        if label and label not in [x["label"] for x in options]:
            options.append({"label": label, "description": str(about).strip()[: MAX_LABEL * 2]})
    if len(options) > MAX_OPTIONS:
        raise ArgumentError(f"Give at most {MAX_OPTIONS} options")
    return {
        "question": question[:MAX_QUESTION],
        "options": options,
        "multiple": bool(args.get("multiple")) and len(options) > 1,
    }


async def preview(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return clean(args)


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    """`answer` is put in by the CallRunner; the model can't give it."""
    answer = str(args.get("answer") or "").strip()
    return ToolResult(
        f"The user answered: {answer}",
        summary="Answered",
        meta={**clean(args), "answer": answer},
    )


TOOL = Tool(
    name="question",
    title="Ask you a question",
    description=DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "The whole question"},
            "options": {
                "type": "array",
                "description": "Answers to choose from",
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "description": "The answer, 1 to 5 words"},
                        "description": {
                            "type": "string",
                            "description": "What it means or leads to, in one line",
                        },
                    },
                    "required": ["label"],
                },
            },
            "multiple": {"type": "boolean", "description": "More than one may be chosen"},
        },
        "required": ["question"],
    },
    aliases={
        "prompt": "question",
        "text": "question",
        "message": "question",
        "choices": "options",
        "answers": "options",
        "multi_select": "multiple",
        "multiselect": "multiple",
    },
    run=run,
    preview=preview,
    asks_user=True,
    needs_folder=True,
    cache=False,
    own_limits=True,
)
