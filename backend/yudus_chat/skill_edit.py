"""Change the app's own skills (skills.py): make, edit and delete them from Settings.

A skill is named here by its folder's name inside the app's skills folder, as a folder whose
SKILL.md is broken has no other name, and Settings is where to mend it. A folder that is a link
is edited where it leads, but deleting it only removes the link.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from . import skills

MAX_NAME = 64
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# Names Windows keeps for devices, whatever comes after a dot.
_DEVICE = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")


class SkillError(Exception):
    """What went wrong, for the user. `status` is the HTTP status it goes out with."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def is_device_name(name: str) -> bool:
    return _DEVICE.fullmatch(name) is not None


def check_name(name: str) -> str:
    """A name for a new skill, as the format wants it. Raises SkillError."""
    name = name.strip()
    if not _NAME.fullmatch(name) or len(name) > MAX_NAME:
        raise SkillError(
            f"A skill's name has small letters, digits and single hyphens (up to {MAX_NAME}), "
            "like release-notes."
        )
    if is_device_name(name):
        raise SkillError(f"Windows doesn't allow a folder named {name}. Pick another name.")
    return name


def slug(name: str) -> str:
    """A folder name for a skill whose own name may not do."""
    s = re.sub(r"[^a-z0-9]+", "-", name.lower())[:MAX_NAME].strip("-") or "skill"
    return f"{s}-skill" if is_device_name(s) else s


def folder_of(data_dir: Path, name: str) -> Path:
    """The folder `name` in the app's skills folder. Only one that's really listed there, so a
    name can't lead anywhere else."""
    base = skills.app_dir(data_dir)
    try:
        listed = os.listdir(base)
    except OSError:
        listed = []
    if name not in listed or name.startswith(".") or not (base / name).is_dir():
        raise SkillError("That skill is no longer there.", 404)
    return base / name


def named(data_dir: Path, name: str) -> Path | None:
    """The folder of the app's skill called `name`."""
    base = skills.app_dir(data_dir)
    for s, folder in skills.app_folders(data_dir):
        if s.name == name:
            return base / folder
    return None


def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _read(folder: Path) -> bytes:
    path = folder / skills.FILENAME
    try:
        if path.stat().st_size > skills.MAX_SKILL_BYTES:
            raise SkillError(f"Its {skills.FILENAME} is too big to edit here.")
        return path.read_bytes()
    except FileNotFoundError:
        return b""
    except OSError as e:
        raise SkillError(f"Its {skills.FILENAME} can't be read ({e.strerror}).") from None


def read(data_dir: Path, name: str) -> dict[str, Any]:
    """A skill's fields for the editor. `problem` says what couldn't be read of them."""
    folder = folder_of(data_dir, name)
    data = _read(folder)
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    problem = None
    try:
        meta, body = skills.parse(text)
    except ValueError as e:
        front = skills.FRONT.match(text)
        meta, body = {}, text[front.end() :] if front else text
        problem = f"The skill can't be used: {e}. Saving writes it again from these fields."
    return {
        "dir": name,
        "name": str(meta.get("name") or name).strip(),
        "description": " ".join(str(meta.get("description") or "").split()),
        "instructions": body.strip("\n"),
        "version": _version(data),
        "problem": problem,
    }


def compose(meta: dict[str, Any], body: str) -> str:
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=1_000_000)
    return f"---\n{front}---\n\n{body.strip()}\n"


def _write(folder: Path, text: str) -> None:
    data = text.encode("utf-8")
    if len(data) > skills.MAX_SKILL_BYTES:
        raise SkillError(f"The skill is over {skills.MAX_SKILL_BYTES // 1000} kB.")
    tmp = folder / f".{skills.FILENAME}.{secrets.token_hex(4)}"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, folder / skills.FILENAME)
    except OSError as e:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise SkillError(f"Couldn't write the skill ({e.strerror}).") from None


def _check_description(description: str) -> str:
    description = " ".join(description.split())
    if not description:
        raise SkillError("Write a description: the model chooses skills by it.")
    if len(description) > skills.MAX_DESCRIPTION:
        raise SkillError(f"The description is over {skills.MAX_DESCRIPTION} characters.")
    return description


def create(data_dir: Path, name: str, description: str, instructions: str) -> str:
    """Make a skill; its folder's name."""
    name = check_name(name)
    description = _check_description(description)
    base = skills.app_dir(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    if named(data_dir, name) or (base / name).exists():
        raise SkillError(f"There's already a skill named {name}.", 409)

    def fill(folder: Path) -> None:
        _write(folder, compose({"name": name, "description": description}, instructions))

    put_folder(base / name, fill)
    return name


def update(
    data_dir: Path, folder_name: str, name: str, description: str, instructions: str, version: str
) -> str:
    """Save an edited skill; its folder's name, which follows the skill's when they were the
    same. The front matter's other keys are kept."""
    folder = folder_of(data_dir, folder_name)
    data = _read(folder)
    if _version(data) != version:
        raise SkillError(
            "The skill's file changed since you opened it. Copy your text, close this and "
            "open the skill again.",
            409,
        )
    before = read(data_dir, folder_name)
    description = _check_description(description)
    name = name.strip()
    if name != before["name"]:
        name = check_name(name)
        if named(data_dir, name) not in (None, folder):
            raise SkillError(f"There's already a skill named {name}.", 409)
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    front = skills.FRONT.match(text)
    if front and name == before["name"] and description == before["description"]:
        # Only the instructions changed: the front matter stays as it was written.
        text = f"---\n{front.group(1)}\n---\n\n{instructions.strip()}\n"
    else:
        try:
            meta = skills.parse(text)[0]
        except ValueError:
            meta = {}
        text = compose({**meta, "name": name, "description": description}, instructions)
    _write(folder, text)
    if name != folder_name and folder_name == before["name"] and not _exists(folder.parent / name):
        # Only tidiness: the skill's name is the one in the file.
        with contextlib.suppress(OSError):
            os.rename(folder, folder.parent / name)
            return name
    return folder_name


def _exists(path: Path) -> bool:
    return os.path.lexists(path)


def _force(function: Callable[..., Any], path: str, _exc: BaseException) -> None:
    """Windows won't delete read-only files (a cloned repository has them)."""
    os.chmod(path, stat.S_IWRITE)
    function(path)


def _discard(folder: Path) -> None:
    """Delete a folder that was moved aside. What can't be deleted stays: it isn't seen."""
    with contextlib.suppress(OSError):
        if folder.is_symlink() or folder.is_junction():
            os.unlink(folder)
        else:
            shutil.rmtree(folder, onexc=_force)


def remove(folder: Path) -> None:
    """Delete a skill's folder, or only the link when it is one. All of it or nothing: it's
    moved aside first, which fails while a file in it is in use."""
    aside = folder.parent / f".deleted-{secrets.token_hex(4)}"
    try:
        os.rename(folder, aside)
    except OSError as e:
        raise SkillError(f"Couldn't delete {folder.name} ({e.strerror}).", 409) from None
    _discard(aside)


def put_folder(target: Path, fill: Callable[[Path], None]) -> None:
    """Make the folder `target` with what `fill` writes, taking the place of one that's there.
    It's built beside it first, so a failure leaves things as they were."""
    new = target.parent / f".new-{secrets.token_hex(4)}"
    old = target.parent / f".old-{secrets.token_hex(4)}"
    try:
        new.mkdir(parents=True)
        fill(new)
        if _exists(target):
            os.rename(target, old)
        try:
            os.rename(new, target)
        except OSError:
            if _exists(old):
                os.rename(old, target)
            raise
    except OSError as e:
        raise SkillError(f"Couldn't write {target.name} ({e.strerror}).") from None
    finally:
        if new.exists():
            shutil.rmtree(new, ignore_errors=True)
    if _exists(old):
        _discard(old)
