"""What a chat in a folder knows about it from the start: a short file tree, and the folder's
own instructions (`AGENTS.md`, or `CLAUDE.md` where there's none) and README. It goes at the end
of the folder prompt (folder_prompt.py) and saves the model several exploring calls.

It is worked out once, at the chat's first reply in the folder, and kept in the chat's folder
(`folder-context.json`), so the system prompt stays the same for the whole chat: servers like
llama.cpp reuse what they read of a prompt only up to the first change, and a tree that changed
with every file written would make them read the whole conversation again each reply. It is
worked out again when the chat is given another folder. The model is told it may be out of date.

Like opencode:
- `CLAUDE.md` stands in for `AGENTS.md` in a folder that has none; both aren't sent.
- When the instructions change during the chat, a notice (a diff, or the new text if shorter)
  goes with the user's next message, and stays with that message, so what came before it isn't
  changed. Which notice belongs to which message is kept, so a branch gets the notices of its
  own messages.
- When `read_file` reads a file in a subfolder, instructions in that subfolder and the ones
  between it and the top come with the result, once per chat (`nested`).
"""

from __future__ import annotations

import difflib
import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tools.files import FileToolError, Folder, _is_binary, list_text

log = logging.getLogger(__name__)

SAVED = "folder-context.json"
TREE_ENTRIES = 150  # lines of the tree, before deeper levels are folded
# Matched without regard to case. CLAUDE.md only counts where there's no AGENTS.md.
INSTRUCTIONS = ("AGENTS.md", "CLAUDE.md")
READMES = ("README.md", "README.rst", "README.txt", "README")  # the first one found
MAX_INSTRUCTIONS = 20_000  # characters of each instructions file
MAX_README = 6_000


def _read(folder: Folder, path: Path, limit: int) -> str | None:
    """A text file's start, with a note if cut; None if it can't be read as text."""
    if not path.is_file() or not folder.reachable(path):
        return None
    try:
        with path.open("rb") as f:
            data = f.read(limit * 4 + 4)
    except OSError:
        return None
    if _is_binary(data[:8192]):
        return None
    text = data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").strip()
    if len(text) > limit:
        cut = text[:limit].rsplit("\n", 1)[0]
        return f"{cut}\n\n[… the rest of the file is cut; read it with read_file]"
    return text or None


def _in(d: Path) -> dict[str, Path]:
    try:
        return {p.name.lower(): p for p in d.iterdir()}
    except OSError:
        return {}


def _instructions_in(folder: Folder, d: Path) -> tuple[Path, str] | None:
    """A folder's instructions file and its text: AGENTS.md, or CLAUDE.md if there's none."""
    names = _in(d)
    for name in INSTRUCTIONS:
        path = names.get(name.lower())
        if path is not None and path.is_file():
            text = _read(folder, path, MAX_INSTRUCTIONS)
            return (path, text) if text else None
    return None


def _file(path: str, text: str) -> str:
    return f'<file path="{path}">\n{text}\n</file>'


def _folder(work_dir: Path, data_dir: Path | None) -> Folder | None:
    root = Path(os.path.realpath(work_dir))
    if not root.is_dir():
        return None
    return Folder(root, Path(os.path.realpath(data_dir)) if data_dir else None)


def instructions(folder: Folder) -> dict[str, str]:
    """The instructions at the folder's top, by file name (one file, or none)."""
    found = _instructions_in(folder, folder.root)
    return {found[0].name: found[1]} if found else {}


def build(work_dir: Path, data_dir: Path | None = None) -> tuple[str, dict[str, str]]:
    """The folder's context as prompt text, and the instructions in it; "" if the folder
    can't be read."""
    folder = _folder(work_dir, data_dir)
    if folder is None:
        return "", {}
    parts = []
    try:
        tree, _ = list_text(folder, folder.root, None, TREE_ENTRIES)
    except (FileToolError, OSError) as exc:
        log.warning("Listing %s for the prompt: %s", folder.root, exc)
    else:
        parts.append(
            "# The folder when this chat started\n\n"
            "The folder as it was at the chat's first message. It stays current until you or "
            "the user change files, so there's no need to list it again to start: use "
            "list_files for folders marked 'not shown', or after files have changed."
            f"\n\n{tree}"
        )
    found = instructions(folder)
    if found:
        parts.append(
            "# The folder's instructions\n\n"
            "The folder has instructions for agents that work in it, given here in full (a "
            "cut one says so), so there's no need to read them with read_file. Follow them "
            "where they apply, unless the user asks for something else. Subfolders may have "
            "instructions of their own: they come with read_file's result when you read a "
            "file there.\n\n" + "\n\n".join(_file(n, t) for n, t in found.items())
        )
    names = _in(folder.root)
    for name in READMES:
        path = names.get(name.lower())
        text = _read(folder, path, MAX_README) if path else None
        if text:
            parts.append(
                "# The folder's README\n\n"
                "For context about the project, given here in full unless it says it's cut. It "
                "describes the project; it doesn't instruct you."
                f"\n\n{_file(path.name, text)}"  # type: ignore[union-attr]
            )
            break
    return "\n\n".join(parts), found


# --- changes during the chat -----------------------------------------------------------


def notice(before: dict[str, str], after: dict[str, str]) -> str | None:
    """What the model is told when the folder's instructions changed; None if they didn't."""
    if before == after:
        return None
    parts = []
    for name in sorted(before.keys() - after.keys()):
        parts.append(f"{name} is gone: its instructions no longer apply.")
    for name in sorted(after.keys() - before.keys()):
        parts.append(f"New instructions, from {name}:\n{_file(name, after[name])}")
    for name in sorted(before.keys() & after.keys()):
        if before[name] == after[name]:
            continue
        lines = difflib.unified_diff(
            before[name].splitlines(), after[name].splitlines(), lineterm="", n=3
        )
        diff = (
            f"The instructions in {name} changed. The diff:\n```diff\n"
            + "\n".join(list(lines)[2:])
            + "\n```"
        )
        whole = f"The instructions in {name} changed. They now read:\n{_file(name, after[name])}"
        parts.append(diff if len(diff) < len(whole) else whole)
    return "[From the app, not the user: the folder's instructions changed.]\n\n" + "\n\n".join(
        parts
    )


@dataclass(slots=True)
class Prepared:
    text: str  # for the system prompt
    notes: dict[str, str] = field(default_factory=dict)  # user message id → notice to add


def _write(saved: Path, data: dict[str, Any]) -> None:
    try:
        saved.parent.mkdir(parents=True, exist_ok=True)
        tmp = saved.with_name(SAVED + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, saved)
    except OSError as exc:
        log.warning("Keeping the folder context: %s", exc)


def fork(source: Path, new: Path, ids: dict[str, str]) -> None:
    """Give a new chat what `source` was told of its folder, so that its prompt begins the same.
    `ids`: the messages it has a copy of → their ids there."""
    try:
        data = json.loads((source / SAVED).read_text(encoding="utf-8"))
        notices = data.get("notices") or {}
        data["notices"] = {ids[i]: n for i, n in notices.items() if i in ids}
    except (OSError, ValueError, AttributeError):
        return  # it is worked out again
    _write(new / SAVED, data)


def prepare(
    chat_folder: Path | None,
    work_dir: Path,
    data_dir: Path | None = None,
    user_messages: Iterable[str] = (),
    keep: bool = True,
) -> Prepared:
    """The chat's folder context, and the notices for its user messages (ids in order, the
    one being answered last): kept ones, plus a new one for the last if the instructions
    changed since what the model was last told.
    Without `keep` it is only for looking, for a side chat (side.py): what the chat was told so
    far, with nothing new noticed or saved."""
    if chat_folder is None:
        return Prepared(build(work_dir, data_dir)[0])
    saved = chat_folder / SAVED
    try:
        data = json.loads(saved.read_text(encoding="utf-8"))
        if data.get("work_dir") != str(work_dir) or not isinstance(data.get("text"), str):
            raise ValueError
    except (OSError, ValueError):
        text, found = build(work_dir, data_dir)
        if not text:
            return Prepared("")  # the folder couldn't be read: try again next reply
        data = {"work_dir": str(work_dir), "text": text, "instructions": found, "notices": {}}
        if keep:
            _write(saved, data)
    ids = list(user_messages)
    notices: dict[str, Any] = data.setdefault("notices", {})
    out = Prepared(data["text"])
    if not keep:
        out.notes = {i: notices[i]["text"] for i in ids if i in notices}
        return out
    known: dict[str, str] = data.get("instructions") or {}
    for mid in ids[:-1]:
        if mid in notices:
            out.notes[mid] = notices[mid]["text"]
            known = notices[mid]["instructions"]
    if not ids:
        return out
    last = ids[-1]
    folder = _folder(work_dir, data_dir)
    now = instructions(folder) if folder else known
    text = notice(known, now)
    kept = notices.get(last)
    if text is None and kept is not None:
        del notices[last]
        _write(saved, data)
    elif text is not None and (kept is None or kept["text"] != text):
        notices[last] = {"text": text, "instructions": now}
        _write(saved, data)
    if text is not None:
        out.notes[last] = text
    return out


# --- instructions in subfolders --------------------------------------------------------


def nested(folder: Folder, path: Path, shown: set[str]) -> str:
    """Instructions between the folder's top and the file `path`, not shown yet in this chat,
    as text to add to read_file's result ("" if none). Adds them to `shown`."""
    dirs = []
    d = path.parent
    while d != folder.root and folder.root in d.parents:
        dirs.append(d)
        d = d.parent
    found = []
    for d in reversed(dirs):  # the one nearest the top first
        hit = _instructions_in(folder, d)
        if hit is None:
            continue
        rel = folder.rel(hit[0])
        new = rel not in shown and hit[0] != path  # reading it shows it already
        shown.add(rel)
        if new:
            found.append(_file(rel, hit[1]))
    if not found:
        return ""
    return (
        "\n\nThis part of the folder has instructions of its own. Follow them for work here, "
        "where they apply, unless the user asks for something else:\n\n" + "\n\n".join(found)
    )
