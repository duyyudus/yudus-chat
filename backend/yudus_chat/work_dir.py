"""The folder a chat works in.

Tools that work on files (run_python, run_command, the file tools) work in it. It is the folder
on the computer that the user picked for the chat ("Work in folder"), else the chat's own
workspace (chat_files.py). Temporary chats have none: nothing of them is meant to stay on disk.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .chat_files import ChatFiles
    from .chat_store import Chat


class FolderError(ValueError):
    """The path can't be a chat's folder; the message says why, for the user."""


def has_folder(chat: Chat, files: ChatFiles | None) -> bool:
    return not chat.temporary and bool(chat.work_dir or files)


def folder_of(chat: Chat, files: ChatFiles | None) -> Path | None:
    """The folder the chat works in; its own is made if needed. None: it has none."""
    if chat.temporary:
        return None
    if chat.work_dir:
        return Path(chat.work_dir)
    return files.workspace(chat.id) if files else None


def show_folder(folder: Path) -> None:
    """Open the folder in the system's file manager, or OSError."""
    if sys.platform == "win32":
        # With the separator at the end, `site` can't start a `site.exe` or `site.bat` beside it.
        os.startfile(os.path.join(folder, ""))
        return
    subprocess.Popen(
        ["open" if sys.platform == "darwin" else "xdg-open", str(folder)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def check_folder(path: str, data_dir: Path | None = None) -> str:
    """`path` as the absolute, resolved path of an existing folder, or FolderError.

    The app's data folder and folders inside it are refused: the chats' files and the
    database are there.
    """
    raw = path.strip().strip('"').strip()
    if not raw:
        raise FolderError("Give a folder")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise FolderError("Give the folder's full path, starting from a drive or /")
    try:
        p = p.resolve(strict=True)
    except (OSError, RuntimeError):
        raise FolderError(f"There's no folder {raw}") from None
    if not p.is_dir():
        raise FolderError(f"{raw} is a file, not a folder")
    if data_dir is not None:
        own = data_dir.resolve()
        if p == own or own in p.parents:
            raise FolderError("That's the app's own data folder, which keeps its chats")
    return str(p)
