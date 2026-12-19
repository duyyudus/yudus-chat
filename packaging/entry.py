"""Entry point of the packaged app (PyInstaller).

Both executables run this. The windowed one (`yudus-chat.exe`) has no console, so
`sys.stdout` is None there: it opens the desktop window. The console one (`yudus-chat-browser.exe`)
is the usual command line, browser mode by default.

macOS always has a `sys.stdout`, so there the executable's name tells them apart. On Linux both
are the command line: the window needs GTK or Qt bindings, which the build doesn't include.
"""

import multiprocessing
import sys
from pathlib import Path

from yudus_chat.main import cli

if __name__ == "__main__":
    multiprocessing.freeze_support()
    windowed = sys.stdout is None or (
        sys.platform == "darwin" and Path(sys.executable).name == "yudus-chat"
    )
    cli(default_app=windowed)
