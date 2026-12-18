"""Entry point of the packaged app (PyInstaller).

Both executables run this. The windowed one (`yudus-chat.exe`) has no console, so
`sys.stdout` is None there: it opens the desktop window. The console one (`yudus-chat-browser.exe`)
is the usual command line, browser mode by default.
"""

import multiprocessing
import sys

from yudus_chat.main import cli

if __name__ == "__main__":
    multiprocessing.freeze_support()
    cli(default_app=sys.stdout is None)
