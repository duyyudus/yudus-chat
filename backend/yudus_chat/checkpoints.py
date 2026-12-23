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

import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import Any

from . import atomic

FOLDER = "checkpoints"
log = logging.getLogger(__name__)

AFTER_TRIES = 3
MANIFEST = "manifest.json"
# `<reply id>.kept` next to a reply's folder says which manifest there must be in it, by its hash:
# an entry that got lost, or an older version, would look whole.
KEPT = ".kept"
UNREADABLE = atomic.UNKNOWN
# What an undo does, while it is under way and until the chat has a note of it.
JOURNAL = "undoing.json"
LOOK = ""  # instead of a hash: look the file up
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
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
        f.flush()
        os.fsync(f.fileno())  # what comes next relies on it, also after a power cut
    os.replace(tmp, path)


class Checkpoint:
    """The copies one reply keeps. Calls of a round run in threads at once, hence the lock."""

    def __init__(self, chat_folder: Path, reply_id: str, root: Path) -> None:
        self.dir = chat_folder / FOLDER / reply_id
        self.reply_id = reply_id
        self.root = root
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None
        self._on_disk: str | None = None  # the hash of the manifest that is there

    def _commit(self, data: dict[str, Any]) -> None:
        """Write the manifest. The mark names the old and the new one until the new one is there,
        so that a crash in between leaves something valid."""
        new = _digest(data)
        _write_json(_mark(self.dir), {"manifests": [self._on_disk, new]})
        _write_json(self.dir / MANIFEST, data)
        self._on_disk = new
        try:
            _write_json(_mark(self.dir), {"manifests": [new]})
        except OSError as exc:  # it still allows this one
            log.warning("Marking %s: %s", self.dir, exc)

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            try:
                self._data = json.loads((self.dir / MANIFEST).read_text(encoding="utf-8"))
                self._on_disk = _digest(self._data)
            except ValueError as exc:
                raise CheckpointError("What is kept for undo can't be read.") from exc
            except FileNotFoundError:
                self._data = {
                    "reply_id": self.reply_id,
                    "root": str(self.root),
                    "started": time.time_ns(),
                    "files": {},
                }
        return self._data

    def before(self, path: Path) -> bool:
        """Keep `path` as it is now, if this reply hasn't changed it yet. False if it has. If this
        raises, nothing is kept, and the next try keeps the file as it is then."""
        with self._lock:
            data = self._load()
            files = data["files"]
            key = _key(path)
            if key in files:
                if file_hash(path) != files[key]["after"]:
                    self._keep_version(path, data, key)
                return False
            self.dir.mkdir(parents=True, exist_ok=True)
            entry: dict[str, Any] = {"path": str(path), "rel": self._rel(path)}
            copied: Path | None = None
            if path.is_file():
                if path.stat().st_size > MAX_COPY:
                    raise CheckpointError(
                        f"{entry['rel']} is too big to keep a copy of for undo, so it isn't "
                        "changed by these tools."
                    )
                copied = self.dir / secrets.token_hex(6)
                entry.update(existed=True, copy=copied.name)
            else:
                # Folders made for a new file are deleted again by undo, if empty.
                made: list[str] = []
                parent = path.parent
                while parent != self.root and self.root in parent.parents and not parent.exists():
                    made.append(str(parent))
                    parent = parent.parent
                entry.update(existed=False, made_dirs=made)
            try:
                if copied is not None:
                    shutil.copy2(path, copied)
                entry["before"] = entry["after"] = file_hash(copied or path)
                self._commit({**data, "files": {**files, key: entry}})
            except BaseException:
                if copied is not None:
                    with contextlib.suppress(OSError):
                        copied.unlink(missing_ok=True)
                raise
            files[key] = entry  # only now that it's on disk: else it would pass for kept
            return True

    def _keep_version(self, path: Path, data: dict[str, Any], key: str) -> None:
        """Someone else changed the file since this reply did, and now the reply changes it again.
        Undo goes back to before both, so it has to say so and be able to save their version."""
        entry = data["files"][key]
        if not path.is_file():
            entry["others"] = True
            return
        if path.stat().st_size > MAX_COPY:
            raise CheckpointError(
                f"{entry['rel']} is too big to keep a copy of for undo, so it isn't changed by "
                "these tools."
            )
        copied = self.dir / secrets.token_hex(6)
        try:
            shutil.copy2(path, copied)
            version = {"copy": copied.name, "hash": file_hash(copied)}
            new = {**entry, "others": True, "versions": [*entry.get("versions", []), version]}
            self._commit({**data, "files": {**data["files"], key: new}})
        except BaseException:
            with contextlib.suppress(OSError):
                copied.unlink(missing_ok=True)
            raise
        data["files"][key] = new

    def drop(self, path: Path) -> None:
        """Forget what `before` kept: the change wasn't made. Never raises: the caller has
        something to say already. On disk it may stay, as a file that wasn't changed."""
        with self._lock:
            data = self._load()
            entry = data["files"].pop(_key(path), None)
            if entry is None:
                return
            try:
                self._commit(data)
                if entry.get("copy"):
                    (self.dir / entry["copy"]).unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Forgetting a copy for undo: %s", exc)

    def after(self, path: Path, written: str | None = LOOK) -> None:
        """Record the hash of what the reply wrote to `path`, as the write gave it: by now it may
        have been changed. None: the file is gone. Never raises: the file
        is changed already, and a call that seems to have failed would be made again. If this
        can't be recorded, undo still works, but says that the file has changed since; the next
        change the reply makes records it after all."""
        with self._lock:
            manifest = self._load()
            entry = manifest["files"].get(_key(path))
            if entry is None:
                return
            for n in range(AFTER_TRIES):
                try:
                    entry["after"] = file_hash(path) if written == LOOK else written
                    self._commit(manifest)
                    return
                except OSError as exc:
                    if n == AFTER_TRIES - 1:
                        log.warning("Recording a change for undo: %s", exc)
                    else:
                        time.sleep(0.1)  # a virus scanner may have the file open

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
    changed_since: bool  # changed after these replies or between them, outside this chat
    now: str | None = None  # the hash of the file as it is; None if it isn't there
    before: str | None = None  # the hash the copy must have
    # Versions with changes of others that are lost otherwise: (a copy of it, or None for the file
    # as it is; its hash), the latest first.
    keeps: list[tuple[Path | None, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.rel,
            "action": "unchanged" if self.unchanged else "restore" if self.existed else "delete",
            "changed_since": self.changed_since,
            "keeps": len(self.keeps),
        }


@dataclass(slots=True)
class UndoPlan:
    replies: list[str]  # oldest first; the first is the reply asked for
    files: list[FileUndo] = field(default_factory=list)
    dirs: list[Path] = field(default_factory=list)  # checkpoint folders to delete after
    # The files each reply had changed, as the model knows them.
    own: dict[str, list[str]] = field(default_factory=dict)

    def token(self) -> str:
        """Says what this undo does to which files as they are now. The user confirms this: a
        plan made later with another token does something else, or to other contents."""
        files = [
            [
                str(f.path),
                f.existed,
                str(f.copy or ""),
                f.before,
                f.now,
                [digest for _, digest in f.keeps],
                f.to_json(),
                list(map(str, f.made_dirs)),
            ]
            for f in self.files
        ]
        return hashlib.sha256(json.dumps([self.replies, files]).encode()).hexdigest()


def _mark(d: Path) -> Path:
    return d.with_name(d.name + KEPT)


def _digest(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _read_json(path: Path) -> Any:
    """Tries again if another program has it open for a moment."""
    for n in range(AFTER_TRIES):
        try:
            return json.loads(path.read_text(encoding="utf-8") or "null")
        except PermissionError:
            if n == AFTER_TRIES - 1:
                raise
            time.sleep(0.1)


def _allowed(d: Path) -> list[str | None] | None:
    """The hashes of the manifests that may be in a reply's folder; None as one: it may be missing.
    An empty list: there must be one (from before they were noted). None: nothing says so."""
    try:
        mark = _read_json(_mark(d))
    except FileNotFoundError:
        return None
    if mark is None:
        return []
    if not isinstance(mark, dict) or not isinstance(mark.get("manifests"), list):
        raise ValueError("The mark of what was kept can't be read")
    return mark["manifests"]


def _check_entry(key: str, e: Any) -> None:
    """Raises ValueError if what undo needs to know of a file isn't there."""

    def need(ok: bool) -> None:
        if not ok:
            raise ValueError(f"The record of {key} is incomplete")

    def name(x: Any) -> bool:
        return isinstance(x, str) and x not in ("", ".", "..") and Path(x).name == x

    need(isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("path", "rel")))
    need(_key(e["path"]) == key and isinstance(e.get("existed"), bool))
    need("before" in e and "after" in e and isinstance(e["after"], str | None))
    if e["existed"]:
        need(isinstance(e["before"], str) and name(e.get("copy")))
    else:
        dirs = e.get("made_dirs")
        need(isinstance(dirs, list) and all(isinstance(d, str) for d in dirs))
        need(e["before"] is None)
    versions = e.get("versions", [])
    need(isinstance(versions, list))
    for v in versions:
        need(isinstance(v, dict) and name(v.get("copy")) and isinstance(v.get("hash"), str))


def read_manifest(d: Path) -> dict[str, Any]:
    """Raises ValueError if it isn't whole or not the one there should be, and FileNotFoundError if
    the reply kept nothing."""
    allowed = _allowed(d)
    try:
        data = _read_json(d / MANIFEST)
    except (FileNotFoundError, NotADirectoryError):
        if allowed is None or None in allowed:
            raise FileNotFoundError(0, "Nothing was kept", str(d)) from None
        raise ValueError("It is gone") from None
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        raise ValueError("Not a list of kept files")
    if type(data.get("started")) is not int or data["started"] <= 0:
        raise ValueError("It doesn't say when it was started")
    for key, e in data["files"].items():
        _check_entry(key, e)
    if allowed and _digest(data) not in allowed:
        raise ValueError("It isn't the one that was written last")
    return data


def _manifests(
    chat_folder: Path, older: Collection[str] = (), undone: Collection[str] = ()
) -> list[tuple[Path, dict[str, Any]]]:
    """What each reply kept, oldest first. Raises CheckpointError if that can't be read for one,
    except for those in `older`, which don't matter. Those in `undone` don't count: what is still
    there of them couldn't be deleted."""
    out = []
    root = chat_folder / FOLDER
    if not root.is_dir():
        return out
    dirs = {p.with_name(p.name.removesuffix(KEPT)) for p in root.iterdir()}
    for d in dirs:
        if d.name in undone:
            continue
        try:
            data = read_manifest(d)
        except FileNotFoundError:
            continue  # it ended before it had changed anything
        except (OSError, ValueError) as exc:
            if d.name in older:
                continue
            log.warning("Reading %s: %s", d / MANIFEST, exc)
            raise CheckpointError(
                "What was kept for undo is damaged or can't be read, for this reply or a later "
                "one, so it isn't known which files belong together. Nothing was changed. Try "
                "again; if it stays like this, the files have to be put back by hand."
            ) from exc
        if data.get("files"):
            out.append((d, data))
    out.sort(key=lambda x: x[1]["started"])
    return out


def _keeps(entries: list[tuple[Path, dict[str, Any]]], now: str | None) -> list[Any]:
    """`FileUndo.keeps`, from what each reply kept of the file (its folder, its entry)."""
    before = entries[0][1]["before"]
    found: list[tuple[Path | None, str]] = []
    last = None
    for d, e in entries:
        if last is not None and last["after"] != e["before"] and e["existed"]:
            found.append((d / e["copy"], e["before"]))
        found += [(d / v["copy"], v["hash"]) for v in e.get("versions", [])]
        last = e
    if now is not None:
        found.append((None, now))
    out: dict[str, tuple[Path | None, str]] = {}
    for copy, digest in reversed(found):
        if digest != before:
            out.setdefault(digest, (copy, digest))
    return list(out.values())


def plan_undo(
    chat_folder: Path, reply_id: str, older: Collection[str] = (), undone: Collection[str] = ()
) -> UndoPlan | None:
    """What undoing `reply_id` does, or None if it kept no copies (nothing to undo). `older`:
    replies known to be older; `undone`: those the chat has as undone. Raises CheckpointError if
    what later ones did can't be read."""
    found = _manifests(chat_folder, older, undone)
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
    plan.own = {d.name: sorted(e["rel"] for e in data["files"].values()) for d, data in chosen}
    for key in sorted(keys, key=lambda k: _first(chosen, k)["rel"].lower()):
        first, last = _first(chosen, key), _last(chosen, key)
        d = next(d for d, data in chosen if key in data["files"])
        path = Path(first["path"])
        try:
            now = file_hash(path)
        except OSError as exc:
            raise CheckpointError(
                f"{first['rel']} can't be read just now, so nothing was changed. Close the "
                "program that has it open, or try again later."
            ) from exc
        kept = [(d, data["files"][key]) for d, data in chosen if key in data["files"]]
        entries = [e for _, e in kept]
        changed_since = (
            now != last["after"]
            or any(e.get("others") for e in entries)
            # Each reply must have found the file as the one before it left it.
            or any(a["after"] != b["before"] for a, b in pairwise(entries))
        )
        plan.files.append(
            FileUndo(
                path=path,
                rel=first["rel"],
                existed=first["existed"],
                copy=d / first["copy"] if first["existed"] else None,
                made_dirs=[Path(p) for p in first.get("made_dirs", [])],
                unchanged=now == first["before"],
                changed_since=changed_since,
                now=now,
                before=first["before"],
                keeps=_keeps(kept, now) if changed_since else [],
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


class UndoConflictError(OSError):
    """A file isn't as it was when the undo was planned, so it was left alone."""


class DamagedCopyError(OSError):
    """The copy kept for undo isn't what the file was."""

    def __init__(self, what: str = "the copy kept of it is damaged or gone") -> None:
        super().__init__(0, what)


class DamagedVersionError(DamagedCopyError):
    def __init__(self) -> None:
        super().__init__(
            "a version with changes from outside this chat is damaged or gone, so no copy of it "
            "can be kept. It can be undone without keeping copies"
        )


def check_copy(f: FileUndo) -> None:
    """Raises DamagedCopyError if the file can't be put back as it was."""
    if f.existed and not f.unchanged and (f.copy is None or file_hash(f.copy) != f.before):
        raise DamagedCopyError


def check_versions(f: FileUndo) -> None:
    for copy, digest in f.keeps:
        if copy is not None and file_hash(copy) != digest:
            raise DamagedVersionError


def _check_same(f: FileUndo) -> None:
    if file_hash(f.path) != f.now:
        raise UndoConflictError(0, "it was changed just now, so it was left as it is")


def keep_aside(f: FileUndo, taken: set[str], kept: list[Path]) -> None:
    """Save what undoing the file loses of others' changes (`keeps`) beside it, and add the new
    files to `kept`. `taken`: files the undo changes itself (`_key`), whose names won't do."""
    for copy, digest in f.keeps:
        for n in range(1, 1000):
            mark = " (before undo)" if n == 1 else f" (before undo {n})"
            path = f.path.with_name(f.path.stem + mark + f.path.suffix)
            if _key(path) in taken:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                atomic.write(path, copy or f.path, new=True, expect=digest)
                kept.append(path)
                break
            except FileExistsError:
                if file_hash(path) == digest:
                    break  # from a try before
            except (atomic.SourceChangedError, FileNotFoundError):
                if copy is not None:
                    raise DamagedVersionError from None
                raise UndoConflictError(
                    0, "it was changed just now, so it was left as it is"
                ) from None
        else:
            raise OSError(0, "there are too many copies of it")


def undo_file(f: FileUndo) -> None:
    """Put one file back as it was. Safe to run again after a failure."""
    if f.unchanged:
        return

    if f.existed:
        assert f.copy is not None
        f.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            atomic.write(
                f.path, f.copy, new=f.now is None, check=partial(_check_same, f), expect=f.before
            )
        except (atomic.SourceChangedError, FileNotFoundError):
            raise DamagedCopyError from None
        with contextlib.suppress(OSError):  # it is back all the same
            shutil.copystat(f.copy, f.path)
        return
    _check_same(f)
    f.path.unlink(missing_ok=True)
    for d in f.made_dirs:  # deepest first
        try:
            d.rmdir()
        except OSError:
            break  # not empty, or gone: leave it and its parents


def _take_back(f: FileUndo, copy: Path | None, found: str | None) -> None:
    """Make a file as it was before `undo_file`. `copy`: what it was; None if it wasn't there.
    `found`: the hash of what the undo made of it."""

    def same() -> None:
        if file_hash(f.path) != found:
            raise UndoConflictError(0, "it was changed after it was put back")

    if copy is None:
        same()
        f.path.unlink(missing_ok=True)
        return
    f.path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write(f.path, copy, new=found is None, check=same, expect=f.now)
    with contextlib.suppress(OSError):
        shutil.copystat(copy, f.path)


@dataclass(slots=True)
class Undone:
    """How an undo went. Without `failed`, all is done."""

    failed: list[str] = field(default_factory=list)  # what went wrong, by file
    conflict: bool = False  # a file was changed meanwhile
    # Files that aren't as they were, although it failed: put back all the same; changed by
    # someone else after that; those that can't be read; and those a failed write has damaged.
    left: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    damaged: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # new files with changes of others
    saved: list[str] = field(default_factory=list)  # where the content of damaged files is


def undo_all(
    plan: UndoPlan, keep: bool = False, begins: Callable[[], None] = lambda: None
) -> Undone:
    """Undo all files or none. `keep`: first save files with changes of others beside themselves.
    Everything that can fail is tried before the first file is changed; if one fails after that,
    those done before it are made as they were. Copies it kept stay: they may be in use by then.
    `begins` is called when all copies are made, just before the first file is changed."""
    todo = [f for f in plan.files if not f.unchanged]
    out = Undone()
    for f in plan.files:
        try:
            check_copy(f)
            if keep:
                check_versions(f)
        except OSError as exc:
            out.failed.append(f"{f.rel}: {exc.strerror or exc}")
    if out.failed:
        return out
    # Not in a folder of a reply: those are deleted when it is undone.
    aside = plan.dirs[0].with_name(f"now-{secrets.token_hex(6)}")
    done: list[tuple[FileUndo, Path | None, str | None]] = []
    doing: tuple[FileUndo, Path | None] | None = None
    needed: set[Path] = set()  # copies in `aside` that nothing else has
    rel = ""
    try:
        for f in todo:
            rel = f.rel
            _check_same(f)
        taken = {_key(f.path) for f in plan.files}
        for f in plan.files if keep else []:
            rel = f.rel
            made: list[Path] = []
            try:
                keep_aside(f, taken, made)
            finally:
                out.kept += [Path(f.rel).with_name(p.name).as_posix() for p in made]
        aside.mkdir()
        now = [
            aside / f"{n} {f.path.name}" if f.now is not None else None for n, f in enumerate(todo)
        ]
        for f, was in zip(todo, now, strict=True):
            rel = f.rel
            if was is not None:
                shutil.copy2(f.path, was)
                if file_hash(was) != f.now:
                    _check_same(f)
                    raise OSError(0, "it couldn't be copied")
        rel = "the chat's own folder"
        begins()
        for f, was in zip(todo, now, strict=True):
            rel, doing = f.rel, (f, was)
            undo_file(f)
            done.append((f, was, f.before))
            doing = None
    except OSError as exc:
        out.failed.append(f"{rel}: {exc.strerror or exc}")
        out.conflict = isinstance(exc, UndoConflictError)
        if doing is not None and not out.conflict:
            f, was = doing
            found = _hash_or_unreadable(f.path)
            # Only then has the undo changed it. Anything else in it is someone else's.
            if isinstance(exc, atomic.PartialWriteError):
                done.append((f, was, exc.found))
            elif found == UNREADABLE:
                out.unknown.append(f.rel)
            elif found != f.now:
                (out.left if found == f.before else out.changed).append(f.rel)
        for f, was, found in reversed(done):
            try:
                _take_back(f, was, found)
            except OSError as again:
                log.warning("Taking back an undo of %s: %s", f.path, again)
                is_now = _hash_or_unreadable(f.path)
                if is_now == f.now:
                    continue
                if isinstance(again, atomic.PartialWriteError):
                    found = again.found
                if is_now == f.before:
                    where = out.left
                elif UNREADABLE in (is_now, found):  # whose content it is can't be told
                    where = out.unknown
                elif is_now == found:
                    where = out.damaged
                else:
                    where = out.changed
                where.insert(0, f.rel)
                # Unless someone else saved over the whole file, it is needed; and also then if
                # they may have done so because it was damaged.
                if was is not None and where is not out.left and found != f.before:
                    needed.add(was)
                    out.saved.insert(0, str(was))
    finally:
        if not needed:
            shutil.rmtree(aside, ignore_errors=True)
        else:
            for copy in aside.iterdir():
                if copy not in needed:
                    with contextlib.suppress(OSError):
                        copy.unlink()
    return out


def _hash_or_unreadable(path: Path) -> str | None:
    try:
        return file_hash(path)
    except OSError:
        return UNREADABLE


def how_files_are(
    chat_folder: Path, undone: Collection[str] = ()
) -> dict[str, tuple[list[str], list[str]]]:
    """For each reply that kept files, of those that aren't as it or a later reply left them:
    (those back as they were before it, the others). Replies whose record can't be read are left
    out."""
    replies: list[tuple[str, dict[str, Any]]] = []
    root = chat_folder / FOLDER
    for d in root.iterdir() if root.is_dir() else ():
        if d.name in undone:
            continue
        with contextlib.suppress(OSError, ValueError):
            replies.append((d.name, read_manifest(d)))
    replies.sort(key=lambda r: r[1]["started"])
    chains: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for rid, data in replies:
        for key, e in data["files"].items():
            chains.setdefault(key, []).append((rid, e))
    out: dict[str, tuple[list[str], list[str]]] = {rid: ([], []) for rid, _ in replies}
    for chain in chains.values():
        now = _hash_or_unreadable(Path(chain[0][1]["path"]))
        for n, (rid, e) in enumerate(chain):
            if now != UNREADABLE and now in [later["after"] for _, later in chain[n:]]:
                continue
            back = now in [earlier["before"] for _, earlier in chain[: n + 1]]
            out[rid][0 if back else 1].append(e["rel"])
    for back, others in out.values():
        back.sort()
        others.sort()
    return out


def undo(plan: UndoPlan, keep: bool, at: str) -> tuple[Undone, dict[str, Any]]:
    """`undo_all`, with a journal that stays until `forget`: if the chat can't be given a note of
    it, or the app ends, `unfinished` tells what is left to do. Returns the journal too."""
    path = plan.dirs[0].with_name(JOURNAL)
    journal: dict[str, Any] = {
        "at": at,
        "replies": {rid: plan.own[rid] for rid in plan.replies},
        "files": [{"path": str(f.path), "before": f.before, "was": f.now} for f in plan.files],
        "damaged": [],
        # Whether all copies are made that the user asked for, and files are being changed.
        "begun": False,
        "outcome": None,  # not known yet
    }
    try:
        _write_json(path, journal)
    except OSError as exc:
        out = Undone(failed=[f"the chat's own folder: {exc.strerror or exc}"])
        return out, {**journal, "outcome": NOTHING}
    out = undo_all(plan, keep, lambda: _write_json(path, {**journal, "begun": True}))
    partly = out.left or out.changed or out.unknown or out.damaged
    outcome = DONE if not out.failed else PARTLY if partly else NOTHING
    journal = {**journal, "outcome": outcome, "damaged": out.damaged}
    try:
        _write_json(path, journal)
    except OSError as exc:  # it is worked out from the files, if need be
        log.warning("Noting an undo in %s: %s", path, exc)
    return out, journal


# How an undo ended: all files are back, some have changed, none has.
DONE, PARTLY, NOTHING = "done", "partly", "nothing"


def unfinished(chat_folder: Path) -> dict[str, Any] | None:
    """The journal of an undo the chat has no note of yet. Raises OSError if it can't be read."""
    path = chat_folder / FOLDER / JOURNAL
    try:
        journal = _read_json(path)
        outcome, files = journal["outcome"], journal["files"]
        if outcome is None and not journal["begun"]:
            # The app ended before that. All that was kept stays, so it can be done again. The
            # files may be as they were before the replies even so.
            outcome = NOTHING
        elif outcome is None:  # the app ended meanwhile
            now = [_hash_or_unreadable(Path(f["path"])) for f in files]
            pairs = list(zip(files, now, strict=True))
            if all(is_now == f["before"] for f, is_now in pairs):
                outcome = DONE
            else:
                outcome = PARTLY if any(is_now != f["was"] for f, is_now in pairs) else NOTHING
        return {
            "at": str(journal["at"]),
            "replies": dict(journal["replies"]),
            "damaged": list(journal["damaged"]),
            "outcome": outcome,
        }
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as exc:
        log.warning("Reading %s: %s", path, exc)  # must not lock the chat for good
        return None


def forget(chat_folder: Path, journal: dict[str, Any]) -> None:
    """The chat has a note of an undo: delete the checkpoints of undone replies, and the journal."""
    root = chat_folder / FOLDER
    if journal["outcome"] == DONE:
        sweep(chat_folder, journal["replies"])
    try:
        (root / JOURNAL).unlink(missing_ok=True)
    except OSError as exc:  # done again next time, which changes nothing
        log.warning("Deleting the journal of an undo in %s: %s", root, exc)


def sweep(chat_folder: Path, undone: Collection[str]) -> None:
    """Delete what is still there of the checkpoints of undone replies. What another program has
    open stays until the next time."""
    for rid in undone:
        d = chat_folder / FOLDER / rid
        for file in (_mark(d), d / MANIFEST):
            with contextlib.suppress(FileNotFoundError, NotADirectoryError):
                try:
                    file.unlink()
                except OSError as exc:
                    log.warning("Deleting %s: %s", file, exc)
        shutil.rmtree(d, ignore_errors=True)
