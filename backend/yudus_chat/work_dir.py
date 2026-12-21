"""The folder a chat works in ("Work in folder").

A saved chat can be given one folder on the computer. Tools that work on files (run_python,
run_command, the file tools) work there instead of in the chat's own folder (chat_files.py),
which keeps the chat's attachments and tools' images either way. Temporary chats can't have
one: nothing of them is meant to stay on disk.
"""

from __future__ import annotations

from pathlib import Path


class FolderError(ValueError):
    """The path can't be a chat's folder; the message says why, for the user."""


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
