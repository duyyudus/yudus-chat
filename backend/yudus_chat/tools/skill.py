"""`skill`: give the model one skill's instructions, or another file of the skill (skills.py).

The system prompt lists the skills by name and description; this loads one when a task fits
it. The result has the instructions (SKILL.md without its front matter), the skill's folder
and the files in it, so the model can read a reference it points to (`file`) or run one of its
scripts with run_command or run_python. Only given to a reply when there is a skill to load.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from .. import skills
from .registry import Tool, ToolContext, ToolResult

MAX_FILE_BYTES = 500_000
MAX_LISTED = 100
_SKIP = {"__pycache__", "node_modules", ".git", ".venv", "venv"}


def _files(folder: Path) -> tuple[list[str], bool]:
    """The skill's files, relative and sorted, past SKILL.md; and whether the list stopped."""
    out: list[str] = []
    for root, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP and not d.startswith("."))
        for n in sorted(names):
            rel = Path(root, n).relative_to(folder).as_posix()
            if rel == skills.FILENAME:
                continue
            if len(out) >= MAX_LISTED:
                return out, True
            out.append(rel)
    return out, False


def _read_text(path: Path) -> str:
    """A text file of the skill. Raises ValueError for one that can't be shown as text."""
    try:
        size = path.stat().st_size
    except OSError:
        raise ValueError("there's no such file in the skill") from None
    if size > MAX_FILE_BYTES:
        raise ValueError(f"it is over {MAX_FILE_BYTES // 1000} kB")
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        raise ValueError("it isn't a text file")
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


def with_message(skill: skills.Skill) -> dict[str, str]:
    """The part of a user message that has the skill the user picked for it. The text is kept
    with the message, so later changes to the skill don't change the conversation. Raises
    ValueError."""
    text, _ = load(skill, None)
    return {
        "type": "skill",
        "name": skill.name,
        "text": f"[The user picked the skill {skill.name} for this message by starting it with "
        f"/{skill.name}. Follow its instructions, which are here in full, so don't load it "
        f"again.]\n{text}",
    }


def load(skill: skills.Skill, file: str | None) -> tuple[str, str]:
    """(what the model gets, what the card shows) for the skill or one of its files.
    Raises ValueError."""
    if not file or file.strip() in (".", skills.FILENAME):
        _, body = skills.parse(_read_text(skill.folder / skills.FILENAME))
        files, more = _files(skill.folder)
        listing = ""
        if files:
            listing = "\n\nOther files in the skill's folder (read one with `file`):\n" + "\n".join(
                f"- {f}" for f in files
            )
            if more:
                listing += f"\n- … (only the first {MAX_LISTED} are listed)"
        text = (
            f'<skill name="{skill.name}" folder="{skill.folder}">\n{body.strip()}\n</skill>'
            f"{listing}\n\nPaths in the skill are relative to its folder, which is on this "
            f"computer: {skill.folder}\nThe working directory is another one, so run a script of "
            "the skill by its full path in that folder."
        )
        return text, body.strip()
    raw = file.strip().replace("\\", "/").lstrip("/")
    path = Path(os.path.realpath(skill.folder / raw))
    if path != skill.folder and skill.folder not in path.parents:
        raise ValueError("that file is outside the skill's folder")
    if path.is_dir():
        inside = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())
        listing = "\n".join(f"- {raw.rstrip('/')}/{n}" for n in inside[:MAX_LISTED])
        return f"{raw} is a folder of the skill. In it:\n{listing}", listing
    content = _read_text(path)
    return (
        f'<skill-file skill="{skill.name}" path="{raw}" full-path="{path}">\n{content}\n'
        "</skill-file>"
    ), content


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    name = str(args.get("name") or "").strip()
    file = args.get("file")
    found = await asyncio.to_thread(
        skills.find, ctx.data_dir, ctx.work_dir, skills.off_of(ctx.settings)
    )
    by_name = {s.name: s for s in found}
    skill = by_name.get(name) or by_name.get(name.lower())
    if skill is None:
        names = ", ".join(by_name) or "none"
        return ToolResult(
            f"Error: there's no skill named {name!r}. The skills are: {names}.",
            summary="No such skill",
            ok=False,
        )
    try:
        text, shown = await asyncio.to_thread(load, skill, str(file) if file else None)
    except ValueError as e:
        return ToolResult(f"Error: couldn't read {file}: {e}.", summary=str(e), ok=False)
    meta = {"name": skill.name, "source": skill.source, "file": file or None, "text": shown}
    summary = f"Read {file}" if file else "Loaded"
    return ToolResult(text, summary=summary, meta=meta)


TOOL = Tool(
    name="skill",
    title="Use a skill",
    description=(
        "Load a skill: instructions for a kind of task, listed in the system prompt under "
        "Skills. Call it with the skill's name when a request matches its description, before "
        "starting the task, then follow the instructions. With `file`, read another file of "
        "the skill that its instructions point to (a reference, a template)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The skill's name, as listed"},
            "file": {
                "type": "string",
                "description": "A file of the skill to read, relative to its folder. Leave it "
                "out to load the skill's instructions.",
            },
        },
        "required": ["name"],
    },
    run=run,
    aliases={
        "skill": "name",
        "skill_name": "name",
        "id": "name",
        "path": "file",
        "filename": "file",
        "reference": "file",
    },
)
