"""Which commit the app was made from, to tell one build from another.

The number is the count of commits up to it, so a higher one is newer; the hash names the exact
commit. From source it is asked of git. The packaged app has no git: `yudus-chat.spec` saves it
in `build.txt` instead.
"""

from __future__ import annotations

import subprocess
from functools import cache
from pathlib import Path

from . import __version__

PACKAGE = Path(__file__).resolve().parent
SAVED = "build.txt"


@cache
def build() -> str | None:
    """Like "120 (b29714d)" or "120 (b29714d, modified)"; None when it isn't known.

    Kept from the first call, since the running code doesn't change with a later commit."""
    try:
        return (PACKAGE / SAVED).read_text("utf-8").strip() or None
    except OSError:
        return from_git(PACKAGE.parent.parent)


def full_version() -> str:
    number = build()
    return f"{__version__} build {number}" if number else __version__


def from_git(root: Path) -> str | None:
    # Installed as a package, there is no checkout around it, or only someone else's.
    if not (root / ".git").exists():
        return None
    try:
        number = _git(root, "rev-list", "--count", "HEAD")
        commit = _git(root, "rev-parse", "--short=7", "HEAD")
        changed = _git(root, "status", "--porcelain", "--untracked-files=no")
    except (OSError, subprocess.SubprocessError):
        return None
    return f"{number} ({commit}{', modified' if changed else ''})"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=10,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.strip()
