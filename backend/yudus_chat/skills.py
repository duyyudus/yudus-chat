"""Skills: instructions for a kind of task, which the model loads when a request fits one.

The open Agent Skills format (agentskills.io), as opencode and Claude read it: a folder per
skill holding `SKILL.md`, which starts with YAML front matter giving its `name` and
`description`, then the instructions in Markdown. The folder may hold other files the
instructions point to: references, templates, scripts.

Where skills come from:
- the app's own, in `<data dir>/skills/<name>/`, for every chat;
- in a chat that works in a folder (work_dir.py), the folder's, in `.agents/skills/`,
  `.claude/skills/` or `.opencode/skills/` (or `.opencode/skill/`) inside it. A skill of the folder
  takes the place of an app skill with the same name.

The system prompt lists each skill's name and description (`prompt_section`); the `skill` tool
(tools/skill.py) gives the model one skill's instructions, or another of its files, when it
needs them. Settings can turn skills off by name (`skills_off`), and a chat can switch any of
them on or off for itself (`Chat.skills`), which counts over Settings. The files of a folder's
skill can still be seen when it's off, so the prompt names those and says not to follow them.

The user can pick a skill by starting a message with `/<its name>` (`picked`). Its instructions
then go with that message (tools/skill.py's `with_message`), so it doesn't depend on the model
choosing to load it. skill_edit.py and skill_install.py change the app's own skills.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DIRNAME = "skills"
FILENAME = "SKILL.md"
FOLDER_DIRS = (".agents/skills", ".claude/skills", ".opencode/skills", ".opencode/skill")
MAX_SKILLS = 200  # per place
MAX_SKILL_BYTES = 500_000
MAX_DESCRIPTION = 1024
FRONT = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    folder: Path  # the skill's folder, links resolved
    source: str  # "app" or "folder" (the one the chat works in)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "folder": str(self.folder),
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class Problem:
    """A skill folder that couldn't be used, for Settings."""

    folder: Path
    message: str


def app_dir(data_dir: Path) -> Path:
    return data_dir / DIRNAME


def parse(text: str) -> tuple[dict[str, Any], str]:
    """(front matter, the rest) of a SKILL.md. Raises ValueError if the front matter is bad."""
    m = FRONT.match(text)
    if not m:
        return {}, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"its front matter isn't valid YAML ({e.__class__.__name__})") from None
    if not isinstance(meta, dict):
        raise ValueError("its front matter isn't a list of `key: value` lines")
    return meta, text[m.end() :]


def read_skill(folder: Path, source: str) -> Skill:
    """The skill in `folder`. Raises ValueError saying what's wrong with it."""
    path = folder / FILENAME
    try:
        size = path.stat().st_size
    except OSError:
        raise ValueError(f"it has no {FILENAME}") from None
    if size > MAX_SKILL_BYTES:
        raise ValueError(f"its {FILENAME} is over {MAX_SKILL_BYTES // 1000} kB")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise ValueError(f"its {FILENAME} can't be read ({e.strerror})") from None
    name, description = describe(text, folder.name)
    return Skill(name, description, Path(os.path.realpath(folder)), source)


def describe(text: str, fallback: str) -> tuple[str, str]:
    """(name, description) of a SKILL.md; `fallback` is its name if it gives none. Raises
    ValueError saying what's wrong with it."""
    meta, _ = parse(text)
    name = " ".join(str(meta.get("name") or fallback).split())
    description = " ".join(str(meta.get("description") or "").split())
    if not description:
        raise ValueError(
            f"its {FILENAME} has no `description` in its front matter, and the model chooses "
            "skills by their description"
        )
    if len(description) > MAX_DESCRIPTION:
        description = description[: MAX_DESCRIPTION - 1] + "…"
    return name, description


def _scan(
    base: Path, source: str, inside: Path | None
) -> tuple[list[tuple[Skill, str]], list[Problem]]:
    """The skills in `base`, one folder each, with the folder's name there. With `inside`, a
    folder that leads out of it (a link) is skipped."""
    found: list[tuple[Skill, str]] = []
    problems: list[Problem] = []
    try:
        entries = sorted(os.scandir(base), key=lambda e: e.name.lower())
    except OSError:
        return found, problems
    for e in entries:
        if len(found) >= MAX_SKILLS:
            break
        try:
            if not e.is_dir() or e.name.startswith("."):
                continue
        except OSError:
            continue
        folder = Path(e.path)
        if inside is not None:
            real = Path(os.path.realpath(folder))
            if real != inside and inside not in real.parents:
                continue
        try:
            found.append((read_skill(folder, source), e.name))
        except ValueError as err:
            if (folder / FILENAME).exists() or source == "app":
                problems.append(Problem(folder, f"Not used: {err}."))
    return found, problems


def find(
    data_dir: Path | None, work_dir: Path | None, off: set[str] | frozenset[str] = frozenset()
) -> list[Skill]:
    """The skills a chat can use, sorted by name: the app's, and the folder's in a chat
    that works in one (which win on a name clash). Skills named in `off` are left out."""
    # The first to have a name keeps it: the folder's places in order, then the app's.
    by_name: dict[str, Skill] = {}
    if work_dir is not None:
        root = Path(os.path.realpath(work_dir))
        for rel in FOLDER_DIRS:
            for s, _ in _scan(root / rel, "folder", root)[0]:
                by_name.setdefault(s.name, s)
    if data_dir is not None:
        for s, _ in _scan(app_dir(data_dir), "app", None)[0]:
            by_name.setdefault(s.name, s)
    return sorted((s for s in by_name.values() if s.name not in off), key=lambda s: s.name)


def app_skills(data_dir: Path) -> tuple[Path, list[tuple[Skill, str]], list[Problem]]:
    """For Settings: the app's skills folder (made if missing), its skills with their folders'
    names, and its problems."""
    base = app_dir(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    skills, problems = _scan(base, "app", None)
    return base, skills, problems


def app_folders(data_dir: Path) -> list[tuple[Skill, str]]:
    """The app's skills, each with its folder's name."""
    return _scan(app_dir(data_dir), "app", None)[0]


def picked(text: str, found: list[Skill]) -> Skill | None:
    """The skill a message starts with, as `/name`. Anything else after a slash (a path, say)
    is just text."""
    text = text.lstrip()
    if not text.startswith("/"):
        return None
    rest = text[1:].casefold()
    fits = [
        s
        for s in found
        if (n := s.name.casefold())
        and rest.startswith(n)
        and rest[len(n) : len(n) + 1].strip() == ""
    ]
    return max(fits, key=lambda s: len(s.name), default=None)


def off_of(settings: dict[str, Any]) -> frozenset[str]:
    return frozenset(str(n) for n in settings.get("skills_off") or [])


def off_in_chat(settings: dict[str, Any], switches: dict[str, bool] | None) -> frozenset[str]:
    """The skills a chat doesn't use: those off in Settings, changed by the chat's switches."""
    switches = switches or {}
    return frozenset(n for n in off_of(settings) if not switches.get(n)) | frozenset(
        n for n, on in switches.items() if not on
    )


SECTION = """\
# Skills
Skills are instructions for particular kinds of task, written by the user{folder}. When a \
request matches a skill's description, load it with the skill tool before you start, and \
follow it; it may point to other files of the skill, which the tool also reads. Load only the \
skills the task needs, and don't mention skills that don't apply.

Available skills:
{listing}"""


OFF = """\
The user switched off these skills of the folder: {names}. Don't follow them, even if you come \
across their files, unless the user asks you to."""


def prompt_section(skills: list[Skill], off: list[Skill] | None = None) -> str:
    """The system prompt's list of skills: names and descriptions only. `off` are the skills the
    chat doesn't use; the folder's are named, as the model can come across their files."""
    parts = []
    if skills:
        in_folder = any(s.source == "folder" for s in skills)
        listing = "\n".join(
            f"- {s.name}{' (this folder)' if s.source == 'folder' else ''}: {s.description}"
            for s in skills
        )
        parts.append(
            SECTION.format(folder=" or kept in this folder" if in_folder else "", listing=listing)
        )
    names = ", ".join(s.name for s in off or [] if s.source == "folder")
    if names:
        parts.append(("" if skills else "# Skills\n") + OFF.format(names=names))
    return "\n\n".join(parts)
