"""Development mode: the app from source, following code changes while it stays open.

    uv run python scripts/dev.py              the desktop window
    uv run python scripts/dev.py --browser    a browser tab instead

Vite serves the frontend, on the app's usual port so the page keeps its localStorage, and
swaps changed modules in place. It passes `/api` to the backend, a process of its own that is
restarted when a Python file changes. The window is a third process, which uses this server
the way it would use any app that already has the data folder (see `desktop.open_backend`).

All three stop when their stdin closes. Unlike a signal, that works the same on
Windows, and also when this process is killed.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

import httpx
from watchfiles import PythonFilter, watch

from yudus_chat.data_lock import DataLock

HOST = "127.0.0.1"
ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
BACKEND = ROOT / "backend" / "yudus_chat"
VITE = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
# Loaded into Vite's process, so it stops like the other children do.
EXIT_WITH_STDIN = "data:text/javascript,process.stdin.on('end',()=>process.exit()).resume()"


def say(message: str) -> None:
    print(f"[dev] {message}", flush=True)


# --- children -----------------------------------------------------------------------------


def on_stdin_closed(callback: Callable[[], object]) -> None:
    # Read a private copy, and leave nothing on stdin itself: on Windows, programs started
    # from here (MCP servers, run_python) could hang on inheriting a pipe that is being read.
    pipe = os.dup(0)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)

    def wait() -> None:
        while os.read(pipe, 1024):
            pass
        callback()

    threading.Thread(target=wait, name="dev-stdin", daemon=True).start()


def run_backend(port: int, data_dir: Path) -> None:
    import uvicorn

    from yudus_chat.main import create_app

    app = create_app(static_dir=None, data_dir=data_dir)
    # A reply that is still streaming must not hold up the restart.
    config = uvicorn.Config(
        app, host=HOST, port=port, log_level="warning", timeout_graceful_shutdown=1
    )
    server = uvicorn.Server(config)
    on_stdin_closed(lambda: setattr(server, "should_exit", True))
    server.run()


def run_window(port: int, data_dir: Path) -> None:
    import webview

    from yudus_chat import desktop

    def close() -> None:
        for window in list(webview.windows):
            window.destroy()

    def no_backend() -> NoReturn:
        raise SystemExit("The dev server isn't running")

    # The window needn't look out for a lost backend: this one always comes back. Its checks
    # would fill the console with Vite's proxy errors, burying the one that matters.
    desktop.BackendKeeper.start = lambda self: None
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False  # F12 opens them
    on_stdin_closed(close)
    desktop.run(no_backend, HOST, port, data_dir, debug=True)


# --- supervisor ---------------------------------------------------------------------------


class Dev:
    def __init__(self, port: int, data_dir: Path, browser: bool) -> None:
        self.port = port
        self.data_dir = data_dir
        self.browser = browser
        self.url = f"http://{HOST}:{port}"
        self.backend_port = free_port()
        self.backend: subprocess.Popen[bytes] | None = None
        self.window: subprocess.Popen[bytes] | None = None
        self.vite: subprocess.Popen[bytes] | None = None
        self.opened = False

    def run(self) -> None:
        try:
            self.start_vite()
            self.backend = self.child("backend", self.backend_port)
            for changes in watch(
                BACKEND, watch_filter=PythonFilter(), rust_timeout=500, yield_on_timeout=True
            ):
                if self.vite is not None and self.vite.poll() is not None:
                    raise SystemExit("Vite stopped; see its message above")
                if self.window is not None and self.window.poll() is not None:
                    return  # the window was closed
                if changes:
                    self.reload({Path(path) for _, path in changes})
                self.check_backend()
                if not self.opened and self.healthy():
                    self.open()
        finally:
            # The window first: while the data folder is ours it won't start its own backend.
            for process in (self.window, self.backend, self.vite):
                stop(process)

    def start_vite(self) -> None:
        node = shutil.which("node")
        if node is None:
            raise SystemExit("node not found: install Node.js 22 or newer")
        if not VITE.is_file():
            raise SystemExit("Frontend packages missing: run `npm ci` in frontend/")
        address = ["--host", HOST, "--port", str(self.port), "--strictPort"]
        self.vite = subprocess.Popen(
            [node, "--import", EXIT_WITH_STDIN, str(VITE), *address],
            cwd=FRONTEND,
            env={**os.environ, "YUDUS_BACKEND": f"http://{HOST}:{self.backend_port}"},
            stdin=subprocess.PIPE,
        )

    def child(self, role: str, port: int) -> subprocess.Popen[bytes]:
        args = ["--role", role, "--port", str(port), "--data-dir", str(self.data_dir)]
        return subprocess.Popen([sys.executable, __file__, *args], stdin=subprocess.PIPE)

    def reload(self, paths: set[Path]) -> None:
        say(f"{', '.join(sorted(p.name for p in paths))} changed: restarting the backend")
        stop(self.backend)
        self.backend = self.child("backend", self.backend_port)
        if self.window is not None and BACKEND / "desktop.py" in paths:
            say("Opening the window again")
            stop(self.window)
            self.window = None
            self.opened = False

    def check_backend(self) -> None:
        if self.backend is not None and self.backend.poll() is not None:
            say("The backend stopped (see above). It starts again when you save a Python file.")
            self.backend = None

    def healthy(self) -> bool:
        try:
            # Directly first: Vite prints an error when the backend isn't up yet.
            for port in (self.backend_port, self.port):
                httpx.get(f"http://{HOST}:{port}/api/health", timeout=1).raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    def open(self) -> None:
        self.opened = True
        if self.browser:
            say(f"Running at {self.url}. Ctrl+C stops it.")
            webbrowser.open(self.url)
        else:
            say("Running. Closing the window stops it.")
            self.window = self.child("window", self.port)


def stop(process: subprocess.Popen[bytes] | None) -> None:
    if process is None:
        return
    assert process.stdin is not None
    with contextlib.suppress(OSError):
        process.stdin.close()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def main() -> None:
    from yudus_chat.main import DEFAULT_PORT, _default_data_dir

    parser = argparse.ArgumentParser(description="Run Yudus Chat from source, with live reload.")
    parser.add_argument("--browser", action="store_true", help="a browser tab, not the window")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=_default_data_dir(),
        help="where chats and settings are stored (default: the same as the app)",
    )
    parser.add_argument("--role", choices=["backend", "window"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    data_dir: Path = args.data_dir.resolve()

    logging.basicConfig(format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("yudus_chat").setLevel(logging.INFO)
    if args.role == "backend":
        return run_backend(args.port, data_dir)
    if args.role == "window":
        return run_window(args.port, data_dir)

    data_dir.mkdir(parents=True, exist_ok=True)
    lock = DataLock(data_dir)
    if not lock.acquire():
        raise SystemExit(
            f"Yudus Chat is already running on {data_dir}. Close it first, or use --data-dir."
        )
    try:
        dev = Dev(args.port, data_dir, args.browser)
        lock.set_url(dev.url)
        dev.run()
    finally:
        lock.release()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        main()
