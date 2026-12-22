"""Undo per reply: files as they were before a reply changed them.

Before a file tool first changes a file in a reply, the file is copied to
`<chat folder>/checkpoints/<reply id>/` (chat_files.py), with a `manifest.json` that says what
each copy is. A file the reply made has no copy: undoing it deletes the file, and the folders
made for it if they are empty. Each change also records a hash of what it wrote, so undo can
tell when a file was changed since, outside this chat.

Undo goes back to a reply: it also undoes every later reply of the chat that changed one of
the same files (and replies that changed those replies' other files, and so on). Restoring
only the older copy would silently wipe the later changes. Each file gets the copy from the
earliest of those replies that changed it. The checkpoints of undone replies are deleted.

Only the file tools keep copies. What `run_python` and `run_command` change in the folder isn't
covered.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FOLDER = "checkpoints"
MANIFEST = "manifest.json"
# A file bigger than this isn't changed: its copy would take too much room.
MAX_COPY = 200 * 1024 * 1024


class CheckpointError(ValueError):
    """The change can't be made, because its file can't be kept for undo."""


def file_hash(path: Path) -> str | None:
    """The SHA-256 of a file, or None if there's no file."""
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None
    return h.hexdigest()


def _key(path: Path | str) -> str:
    """A file's key: its absolute path, in the case the system compares names in."""
    return os.path.normcase(str(path))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


class Checkpoint:
    """The copies one reply keeps. Calls of a round run in threads at once, hence the lock."""

    def __init__(self, chat_folder: Path, reply_id: str, root: Path) -> None:
        self.dir = chat_folder / FOLDER / reply_id
        self.reply_id = reply_id
        self.root = root
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            try:
                self._data = json.loads((self.dir / MANIFEST).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._data = {
                    "reply_id": self.reply_id,
                    "root": str(self.root),
                    "started": time.time_ns(),
                    "files": {},
                }
        return self._data

    def before(self, path: Path) -> None:
        """Keep `path` as it is now, if this reply hasn't changed it yet."""
        with self._lock:
            data = self._load()
            files = data["files"]
            key = _key(path)
            if key in files:
                return
            self.dir.mkdir(parents=True, exist_ok=True)
            entry: dict[str, Any] = {"path": str(path), "rel": self._rel(path)}
            if path.is_file():
                if path.stat().st_size > MAX_COPY:
                    raise CheckpointError(
                        f"{entry['rel']} is too big to keep a copy of for undo, so it isn't "
                        "changed by these tools."
                    )
                copy = str(len(files) + 1)
                shutil.copy2(path, self.dir / copy)
                entry.update(existed=True, copy=copy)
            else:
                # Folders made for a new file are deleted again by undo, if empty.
                made: list[str] = []
                parent = path.parent
                while parent != self.root and self.root in parent.parents and not parent.exists():
                    made.append(str(parent))
                    parent = parent.parent
                entry.update(existed=False, made_dirs=made)
            entry["before"] = entry["after"] = file_hash(path)
            files[key] = entry
            _write_json(self.dir / MANIFEST, data)

    def after(self, path: Path, data: bytes | None = None) -> None:
        """Record what the reply wrote to `path` (looked up if not given)."""
        with self._lock:
            manifest = self._load()
            entry = manifest["files"].get(_key(path))
            if entry is not None:
                entry["after"] = (
                    file_hash(path) if data is None else hashlib.sha256(data).hexdigest()
                )
                _write_json(self.dir / MANIFEST, manifest)

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)


# --- undo ------------------------------------------------------------------------------


@dataclass(slots=True)
class FileUndo:
    path: Path
    rel: str
    existed: bool
    copy: Path | None  # the copy to put back, if the file existed
    made_dirs: list[Path]
    unchanged: bool  # the file is as it was already
    changed_since: bool  # changed after the last of these replies, outside this chat

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.rel,
            "action": "unchanged" if self.unchanged else "restore" if self.existed else "delete",
            "changed_since": self.changed_since,
        }


@dataclass(slots=True)
class UndoPlan:
    replies: list[str]  # oldest first; the first is the reply asked for
    files: list[FileUndo] = field(default_factory=list)
    dirs: list[Path] = field(default_factory=list)  # checkpoint folders to delete after


def read_manifest(d: Path) -> dict[str, Any]:
    return json.loads((d / MANIFEST).read_text(encoding="utf-8"))


def _manifests(chat_folder: Path) -> list[tuple[Path, dict[str, Any]]]:
    out = []
    root = chat_folder / FOLDER
    if not root.is_dir():
        return out
    for d in root.iterdir():
        try:
            data = read_manifest(d)
        except (OSError, ValueError):
            continue
        if data.get("files"):
            out.append((d, data))
    out.sort(key=lambda x: x[1].get("started", 0))
    return out


def plan_undo(chat_folder: Path, reply_id: str) -> UndoPlan | None:
    """What undoing `reply_id` does, or None if it kept no copies (nothing to undo)."""
    found = _manifests(chat_folder)
    start = next((i for i, (d, _) in enumerate(found) if d.name == reply_id), None)
    if start is None:
        return None
    chosen = [found[start]]
    keys = set(found[start][1]["files"])
    for d, data in found[start + 1 :]:
        if keys & set(data["files"]):
            chosen.append((d, data))
            keys |= set(data["files"])
    plan = UndoPlan(replies=[d.name for d, _ in chosen], dirs=[d for d, _ in chosen])
    for key in sorted(keys, key=lambda k: _first(chosen, k)["rel"].lower()):
        first, last = _first(chosen, key), _last(chosen, key)
        d = next(d for d, data in chosen if key in data["files"])
        path = Path(first["path"])
        now = file_hash(path)
        plan.files.append(
            FileUndo(
                path=path,
                rel=first["rel"],
                existed=first["existed"],
                copy=d / first["copy"] if first["existed"] else None,
                made_dirs=[Path(p) for p in first.get("made_dirs", [])],
                unchanged=now == first["before"],
                changed_since=now != last["after"],
            )
        )
    # A new folder is noted with the first file made in it, but the last one undone empties it.
    made = {d for f in plan.files for d in f.made_dirs}
    for f in plan.files:
        if not f.existed:
            f.made_dirs = [d for d in f.path.parents if d in made]
    return plan


def _first(chosen: list[tuple[Path, dict[str, Any]]], key: str) -> dict[str, Any]:
    return next(data["files"][key] for _, data in chosen if key in data["files"])


def _last(chosen: list[tuple[Path, dict[str, Any]]], key: str) -> dict[str, Any]:
    return next(data["files"][key] for _, data in reversed(chosen) if key in data["files"])


def undo_file(f: FileUndo) -> None:
    """Put one file back as it was. Safe to run again after a failure."""
    if f.unchanged:
        return
    if f.existed:
        assert f.copy is not None
        f.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.path.with_name(f".{f.path.name}.undo")
        shutil.copy2(f.copy, tmp)
        os.replace(tmp, f.path)
        return
    f.path.unlink(missing_ok=True)
    for d in f.made_dirs:  # deepest first
        try:
            d.rmdir()
        except OSError:
            break  # not empty, or gone: leave it and its parents


def forget(plan: UndoPlan) -> None:
    """Delete the checkpoints of undone replies."""
    for d in plan.dirs:
        shutil.rmtree(d, ignore_errors=True)
