"""A folder per saved chat, in `<data dir>/chats/<chat id>`:

    uploads/       files attached to messages
    tool-images/   images tools returned (charts, screenshots)
    workspace/     the chat's own working folder, unless the user picked another (work_dir.py)
    anything else  files run_python wrote before chats had a workspace; moved there when it is made

The database keeps the names. Temporary chats have no folder: their files stay in memory.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import aiosqlite

from .atomic import is_temporary
from .documents import kind_of

log = logging.getLogger("yudus_chat.files")

FOLDER = "chats"
UPLOADS = "uploads"
TOOL_IMAGES = "tool-images"
WORKSPACE = "workspace"
# What the app itself keeps in a chat's folder; anything else there was made for the user.
OWN_NAMES = {UPLOADS, TOOL_IMAGES, "checkpoints", "folder-context.json", "last-prompt.json"}
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
_EXTENSIONS = {mime: ext for ext, mime in IMAGE_TYPES.items() if ext != ".jpeg"}
_IMAGE_FILE = re.compile(r"[0-9a-f]{32}(\.[a-z]+)")
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)


def is_own(name: str) -> bool:
    """Whether something in a chat's folder is the app's own. Its files are written beside
    themselves first, also while the chat is copied."""
    return name.lower() in OWN_NAMES or is_temporary(name)


def safe_name(name: str, mime: str = "") -> str:
    """`name` as a file name that works on every system."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", name).strip().rstrip(". ") or "file"
    if _RESERVED.fullmatch(name):
        name = "_" + name
    suffix = Path(name).suffix[:20]
    name = Path(name).stem[: 100 - len(suffix)] + suffix
    # Only a document's text is kept (see documents.py): don't pass it off as the document.
    return name + ".txt" if mime == "text/plain" and kind_of(name) else name


def write_upload(folder: Path, name: str, mime: str, data: bytes) -> str:
    """Write a file to `folder` under its own name, or `name (2)`… Returns the name used."""
    folder.mkdir(parents=True, exist_ok=True)
    base = Path(safe_name(name, mime))
    n = 1
    while True:
        path = folder / (base.name if n == 1 else f"{base.stem} ({n}){base.suffix}")
        try:
            with path.open("xb") as f:
                f.write(data)
            return path.name
        except FileExistsError:
            n += 1


def image_type(file: Any) -> str | None:
    """The type of a file in `tool-images`, or None if that can't be one (from an import, say)."""
    m = _IMAGE_FILE.fullmatch(file) if isinstance(file, str) else None
    return IMAGE_TYPES.get(m[1]) if m else None


def store_images(folder: Path, images: list[Any]) -> list[Any]:
    """Move images' base64 data to files. One that can't be moved stays as it is."""
    out: list[Any] = []
    for img in images:
        ext = _EXTENSIONS.get(str(img.get("mime_type"))) if isinstance(img, dict) else None
        if ext is None or not img.get("data"):
            out.append(img)
            continue
        file = uuid.uuid4().hex + ext
        try:
            raw = base64.b64decode(img["data"], validate=True)
            (folder / TOOL_IMAGES).mkdir(parents=True, exist_ok=True)
            (folder / TOOL_IMAGES / file).write_bytes(raw)
        except (OSError, binascii.Error, ValueError, TypeError) as exc:
            log.warning("Couldn't store a tool's image as a file: %s", exc)
            out.append(img)
            continue
        out.append({**{k: v for k, v in img.items() if k != "data"}, "file": file})
    return out


def load_images(folder: Path, images: list[Any]) -> list[Any]:
    """The reverse, for an export. Images whose file is gone are left out."""
    out: list[Any] = []
    for img in images:
        if not isinstance(img, dict) or "file" not in img:
            out.append(img)
            continue
        if image_type(img["file"]) is None:
            continue
        try:
            raw = (folder / TOOL_IMAGES / img["file"]).read_bytes()
        except OSError:
            continue
        data = base64.b64encode(raw).decode()
        out.append({**{k: v for k, v in img.items() if k != "file"}, "data": data})
    return out


def map_images(
    rounds: list[dict[str, Any]] | None, change: Callable[[list[Any]], list[Any]]
) -> list[dict[str, Any]] | None:
    """A message's tool rounds, with `change` applied to each call's list of images."""

    def call(c: Any) -> Any:
        meta = c.get("meta") if isinstance(c, dict) else None
        images = meta.get("images") if isinstance(meta, dict) else None
        if not isinstance(images, list):
            return c
        return {**c, "meta": {**meta, "images": change(images)}}

    if not rounds:
        return rounds
    return [
        {**r, "calls": [call(c) for c in r["calls"]]}
        if isinstance(r, dict) and isinstance(r.get("calls"), list)
        else r
        for r in rounds
    ]


def _links(folder: str, names: list[str]) -> set[str]:
    """What isn't copied with a workspace, on Windows: junctions, as all that is behind one would
    be copied, wherever that is; and symlinks, as making one needs rights the app may not have."""
    if os.name != "nt":
        return set()
    paths = {n: os.path.join(folder, n) for n in names}
    return {n for n, p in paths.items() if os.path.isjunction(p) or os.path.islink(p)}


class ChatFiles:
    def __init__(self, data_dir: Path) -> None:
        self.root = data_dir / FOLDER

    def folder(self, chat_id: str) -> Path:
        # Imported chats bring their own ids: one is only used as a path if it looks like ours.
        if not re.fullmatch(r"[0-9a-f]{32}", chat_id):
            chat_id = hashlib.sha256(chat_id.encode()).hexdigest()[:32]
        return self.root / chat_id

    def workspace(self, chat_id: str) -> Path:
        """The chat's own working folder, made if it isn't there. Files from before chats had one
        move in; one that can't be moved (it is open, say) stays, and can still be downloaded."""
        folder = self.folder(chat_id)
        work = folder / WORKSPACE
        if work.is_dir():
            return work
        found = list(folder.iterdir()) if folder.is_dir() else []
        old = [p for p in found if not is_own(p.name)]
        work.mkdir(parents=True, exist_ok=True)
        for p in old:
            try:
                p.rename(work / p.name)
            except OSError as exc:
                log.warning("Couldn't move %s to the chat's workspace: %s", p, exc)
        return work

    def fork(
        self, source: str, chat_id: str, uploads: Iterable[str], images: Iterable[str]
    ) -> None:
        """Give a new chat copies of these files of `source`, under the same names, and of its
        whole workspace as it is now, if it has one. Files that are gone are left out."""
        old, new = self.folder(source), self.folder(chat_id)
        if not old.is_dir():
            return
        for sub, names in ((UPLOADS, uploads), (TOOL_IMAGES, images)):
            for name in set(names):
                if (old / sub / name).is_file():
                    (new / sub).mkdir(parents=True, exist_ok=True)
                    shutil.copy2(old / sub / name, new / sub / name)
        # From before chats had a workspace, there may be files that belong in it.
        if any(not is_own(p.name) for p in old.iterdir()):
            work = self.workspace(source)
            shutil.copytree(work, new / WORKSPACE, symlinks=True, ignore=_links)

    def made(self, chat_id: str, path: str) -> Path | None:
        """A file made in the chat's own working folder, by its path there, or None."""
        folder = self.folder(chat_id)
        return self._made(folder / WORKSPACE, path) or self._made(folder, path)

    @staticmethod
    def _made(root: Path, path: str) -> Path | None:
        root = root.resolve()
        try:
            real = (root / path).resolve(strict=True)
            inside = real.relative_to(root)
        except (OSError, ValueError):
            return None
        if not real.is_file() or is_own(inside.parts[0]):
            return None
        return real

    def uploads(self, chat_id: str) -> Path:
        return self.folder(chat_id) / UPLOADS

    # On Windows a folder can't be deleted while a program has a file in it open. A marker next
    # to it says to try again at the next start. Folders are never deleted just because the
    # database doesn't know them: it may be the database that is wrong.

    def delete(self, chat_ids: Iterable[str]) -> None:
        for folder in [self.folder(i) for i in chat_ids]:
            if folder.exists():
                self._purge(folder)

    def finish_deletes(self) -> None:
        for marker in list(self.root.glob("*.deleted")):
            self._purge(marker.with_suffix(""))

    def _purge(self, folder: Path) -> None:
        marker = folder.with_name(folder.name + ".deleted")
        try:
            marker.touch()
            for wait in (0.1, 0.3, 0.6, 0):  # a stopped snippet may take a moment to end
                shutil.rmtree(folder, ignore_errors=True)
                if not folder.exists():
                    marker.unlink(missing_ok=True)
                    return
                time.sleep(wait)
        except OSError as exc:
            log.warning("Deleting %s: %s", folder, exc)
        log.warning("Couldn't delete %s yet; it is tried again at the next start", folder)


async def move_in(db: aiosqlite.Connection, files: ChatFiles) -> None:
    """Move files still in the database (from before chats had folders) to the folders.

    Each is written before its row changes, so an interruption loses nothing; whatever is left
    is moved at the next start.
    """
    async with db.execute("SELECT id FROM attachments WHERE path IS NULL") as cur:
        ids = [r[0] for r in await cur.fetchall()]
    for i in ids:
        async with db.execute("SELECT * FROM attachments WHERE id = ?", (i,)) as cur:
            r = await cur.fetchone()
        if r is None:
            continue
        try:
            path = write_upload(files.uploads(r["chat_id"]), r["name"], r["mime"], bytes(r["data"]))
        except OSError as exc:
            log.warning("Couldn't move an attachment out of the database: %s", exc)
            continue
        await db.execute("UPDATE attachments SET path = ?, data = x'' WHERE id = ?", (path, i))
        await db.commit()

    async with db.execute(
        'SELECT id FROM messages WHERE tool_calls_json LIKE \'%"images": [{%"data": "%\''
    ) as cur:
        ids = [r[0] for r in await cur.fetchall()]
    for i in ids:
        async with db.execute(
            "SELECT chat_id, tool_calls_json FROM messages WHERE id = ?", (i,)
        ) as cur:
            r = await cur.fetchone()
        if r is None:
            continue
        folder = files.folder(r["chat_id"])
        before = json.loads(r["tool_calls_json"])
        after = map_images(before, lambda images, f=folder: store_images(f, images))
        if after != before:
            await db.execute(
                "UPDATE messages SET tool_calls_json = ? WHERE id = ?",
                (json.dumps(after, ensure_ascii=False), i),
            )
            await db.commit()
