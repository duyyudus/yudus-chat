"""Desktop shell: the same app in a native window (pywebview, Edge WebView2 on Windows).

The backend runs in a thread of this process and the window loads it over HTTP, exactly like
a browser tab would. The only thing the window adds is `DesktopApi`: save dialogs and the like.
"""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import uvicorn

from . import __version__
from .data_lock import DataLock

log = logging.getLogger("yudus_chat.desktop")

TITLE = "Yudus Chat"
DEFAULT_SIZE = (1280, 840)
MIN_SIZE = (720, 520)
BACKGROUND = "#10141c"  # default theme's `bg`, so there is no white flash before the first paint
STATE_FILE = "window.json"


# --- window state -------------------------------------------------------------------------


def load_window_state(data_dir: Path, screens: list[Any] | None = None) -> dict[str, Any]:
    """Saved size, position and maximized flag; a position off every screen is dropped."""
    try:
        raw = json.loads((data_dir / STATE_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}

    def num(key: str) -> int | None:
        v = raw.get(key)
        return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

    width, height = num("width"), num("height")
    state: dict[str, Any] = {
        "width": max(width, MIN_SIZE[0]) if width else DEFAULT_SIZE[0],
        "height": max(height, MIN_SIZE[1]) if height else DEFAULT_SIZE[1],
        "x": num("x"),
        "y": num("y"),
        "maximized": raw.get("maximized") is True,
    }
    if state["x"] is None or state["y"] is None or not _on_screen(state, screens):
        state["x"] = state["y"] = None
    return state


def _on_screen(state: dict[str, Any], screens: list[Any] | None) -> bool:
    """True if the window's title bar would be at least partly visible on some screen."""
    if not screens:
        return True  # nothing to check against: trust the saved position
    x, y, w = state["x"], state["y"], state["width"]
    for s in screens:
        sx, sy = getattr(s, "x", 0), getattr(s, "y", 0)
        if x + w > sx + 100 and x < sx + s.width - 100 and sy <= y < sy + s.height - 40:
            return True
    return False


def save_window_state(data_dir: Path, state: dict[str, Any]) -> None:
    try:
        (data_dir / STATE_FILE).write_text(json.dumps(state), "utf-8")
    except OSError as exc:
        log.warning("Couldn't save the window state: %s", exc)


class WindowTracker:
    """Follows the window's normal (not maximized or minimized) bounds while it is open."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = dict(state)
        self.maximized = bool(state.get("maximized"))
        self.minimized = False

    def attach(self, window: Any) -> None:
        ev = window.events
        ev.resized += lambda width, height: self._bounds(window, size=(width, height))
        ev.moved += lambda x, y: self._bounds(window, pos=(x, y))
        ev.maximized += self._on_maximized
        ev.minimized += self._on_minimized
        ev.restored += self._on_restored

    def _on_maximized(self) -> None:
        self.maximized, self.minimized = True, False

    def _on_minimized(self) -> None:
        self.minimized = True

    def _on_restored(self) -> None:
        # Restoring from minimized keeps the maximized flag; from maximized it clears it.
        if self.minimized:
            self.minimized = False
        else:
            self.maximized = False

    def _bounds(
        self, window: Any, size: tuple[int, int] | None = None, pos: tuple[int, int] | None = None
    ) -> None:
        if self.maximized or self.minimized:
            return
        # The event payloads are physical pixels on some platforms; the properties are the
        # logical values `create_window` takes, so read those.
        with contextlib.suppress(Exception):
            if size is not None:
                self.state["width"], self.state["height"] = window.width, window.height
            if pos is not None:
                x, y = window.x, window.y
                if x > -10000 and y > -10000:  # Windows parks minimized windows at -32000
                    self.state["x"], self.state["y"] = x, y

    def capture(self, window: Any) -> None:
        self._bounds(window, size=(0, 0), pos=(0, 0))

    def snapshot(self) -> dict[str, Any]:
        return {**self.state, "maximized": self.maximized}


# --- the bridge -------------------------------------------------------------------------------


# The zoom steps of Chromium's own Ctrl and + or -.
ZOOM_LEVELS = (
    0.25,
    0.33,
    0.5,
    0.67,
    0.75,
    0.8,
    0.9,
    1.0,
    1.1,
    1.25,
    1.5,
    1.75,
    2.0,
    2.5,
    3.0,
    4.0,
    5.0,
)


class DesktopApi:
    """Exposed to the page as `window.pywebview.api`. Only file dialogs, the
    taskbar and the zoom go through here: everything else stays on HTTP so browser mode is the
    same app."""

    def __init__(self, base_url: str, token: str | None = None) -> None:
        self._base_url = base_url
        self._headers = _auth(token)
        self._window: Any = None

    def version(self) -> str:
        return __version__

    def save_text(self, filename: str, text: str) -> str | None:
        """Ask where to save `text`; returns the path, or None if cancelled."""
        path = self._ask_path(filename)
        if path is None:
            return None
        Path(path).write_text(text, "utf-8", newline="")
        return path

    def save_url(self, filename: str, url_path: str) -> str | None:
        """Ask where to save, then download one of this app's own `/api/` URLs there."""
        if not isinstance(url_path, str) or not url_path.startswith("/api/") or ".." in url_path:
            raise ValueError("Only this app's /api/ URLs can be saved")
        path = self._ask_path(filename)
        if path is None:
            return None
        tmp = Path(path + ".part")
        try:
            with (
                httpx.stream(
                    "GET", self._base_url + url_path, headers=self._headers, timeout=300
                ) as res,
                tmp.open("wb") as f,
            ):
                res.raise_for_status()
                for chunk in res.iter_bytes():
                    f.write(chunk)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        return path

    def pick_folder(self, start: str = "") -> str | None:
        """Ask for a folder (a chat's working folder); returns its path, or None if cancelled."""
        import webview

        directory = start if isinstance(start, str) and start and Path(start).is_dir() else ""
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=directory)
        if not result:
            return None
        return result if isinstance(result, str) else result[0]

    def pick_file(self, start: str = "") -> str | None:
        """Ask for a file to show in the preview; returns its path, or None if cancelled."""
        import webview

        directory = start if isinstance(start, str) and start and Path(start).is_dir() else ""
        result = self._window.create_file_dialog(webview.FileDialog.OPEN, directory=directory)
        if not result:
            return None
        return result if isinstance(result, str) else result[0]

    def attention(self) -> None:
        """Flash the taskbar button until the window is brought to the front (Windows).

        Does nothing if it is in front already. The page can't tell: in WebView2,
        `document.hasFocus()` doesn't always follow the window."""
        if sys.platform != "win32" or self._window is None:
            return
        import ctypes
        from ctypes import wintypes

        class FlashInfo(ctypes.Structure):
            _fields_ = (
                ("cbSize", wintypes.UINT),
                ("hwnd", wintypes.HWND),
                ("dwFlags", wintypes.DWORD),
                ("uCount", wintypes.UINT),
                ("dwTimeout", wintypes.DWORD),
            )

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = self._window.native.Handle.ToInt64()
        if user32.GetForegroundWindow() == hwnd:
            return
        tray_until_foreground = 0x2 | 0xC
        info = FlashInfo(ctypes.sizeof(FlashInfo), hwnd, tray_until_foreground, 3, 0)
        user32.FlashWindowEx(ctypes.byref(info))

    def zoom(self) -> float | None:
        """The page's zoom factor (1.0 is 100%), or None where it can't be read."""
        return self._on_webview(lambda view: float(view.ZoomFactor))

    def reset_zoom(self) -> float | None:
        """Back to 100%, like Ctrl+0. Returns the zoom factor now."""

        def reset(view: Any) -> float:
            view.ZoomFactor = 1.0
            return float(view.ZoomFactor)

        return self._on_webview(reset)

    def step_zoom(self, up: bool) -> float | None:
        """One step in or out. The page asks for it on Ctrl and + or -: pywebview turns the
        browser's own shortcut keys off."""

        def step(view: Any) -> float:
            now = float(view.ZoomFactor)
            if up:
                view.ZoomFactor = next((z for z in ZOOM_LEVELS if z > now + 0.01), ZOOM_LEVELS[-1])
            else:
                view.ZoomFactor = next(
                    (z for z in reversed(ZOOM_LEVELS) if z < now - 0.01), ZOOM_LEVELS[0]
                )
            return float(view.ZoomFactor)

        return self._on_webview(step)

    def _on_webview(self, fn: Callable[[Any], float]) -> float | None:
        """Run `fn` with the WebView2 control, on the window's own thread (Windows only)."""
        if sys.platform != "win32" or self._window is None:
            return None
        from System import Func, Object  # pythonnet, loaded by pywebview

        form = self._window.native
        return form.Invoke(Func[Object](lambda: fn(form.webview)))

    def _ask_path(self, filename: str) -> str | None:
        import webview

        name = Path(str(filename or "download")).name or "download"
        ext = Path(name).suffix.lstrip(".")
        types = (f"{ext.upper()} files (*.{ext})", "All files (*.*)") if ext else ()
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE, save_filename=name, file_types=types
        )
        if not result:
            return None
        return result if isinstance(result, str) else result[0]


# --- server ------------------------------------------------------------------------------------


def _auth(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _is_yudus(base_url: str, token: str | None = None) -> bool:
    try:
        res = httpx.get(base_url + "/api/health", headers=_auth(token), timeout=1.5)
        return res.status_code == 200 and res.json().get("status") == "ok"
    except (httpx.HTTPError, ValueError):
        return False


def _bind(host: str, port: int) -> socket.socket | None:
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        return None
    sock.set_inheritable(True)
    return sock


def _browser_host(host: str) -> str:
    return "127.0.0.1" if host in ("", "0.0.0.0", "::") else host


def start_server(app: Any, host: str, port: int) -> tuple[uvicorn.Server, threading.Thread, str]:
    """Run the backend in a thread. Takes `port` when free, else any free port."""
    sock = _bind(host, port) or _bind(host, 0)
    if sock is None:
        raise SystemExit(f"Couldn't listen on {host}")
    actual = sock.getsockname()[1]
    if actual != port:
        log.warning("Port %s is busy; using %s", port, actual)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, name="yudus-server", daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if not thread.is_alive():
            raise SystemExit("The backend failed to start; see the log")
        if time.monotonic() > deadline:
            raise SystemExit("The backend took too long to start")
        time.sleep(0.05)
    return server, thread, f"http://{_browser_host(host)}:{actual}"


@dataclass
class Backend:
    """What the window talks to: our own server, or (server None) an app already running."""

    base_url: str
    lock: DataLock | None = None
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None

    def stop(self) -> None:
        if self.server is not None and self.thread is not None:
            self.server.should_exit = True
            self.thread.join(timeout=15)  # lets the lifespan close the DB and stop MCP servers
        if self.lock is not None:
            self.lock.release()


def open_backend(
    app_factory: Any, host: str, port: int, data_dir: Path, token: str | None = None
) -> Backend:
    """Start the server, or use the app that already has this data folder (on any port)."""
    lock = DataLock(data_dir)
    if not lock.acquire():
        url = lock.running_url()
        if url and _is_yudus(url, token):
            log.info("Using the Yudus Chat already running at %s", url)
            return Backend(url)
        raise SystemExit(
            f"Yudus Chat is already running on {data_dir}"
            + (f" at {url}, but didn't let this window in" if url else "")
            + ". Close it first."
        )
    try:
        server, thread, base_url = start_server(app_factory(), host, port)
    except BaseException:
        lock.release()
        raise
    lock.set_url(base_url)
    return Backend(base_url, lock, server, thread)


WATCH_INTERVAL = 1.0


class BackendKeeper:
    """Keeps a window that uses another app's server going after that app is closed.

    Then this process takes the data folder over with a server of its own (or, if yet another
    window was faster, uses that one), on the same port if possible: the page's localStorage
    belongs to its address. `on_change` is called with the address to load again.
    """

    def __init__(
        self,
        backend: Backend,
        reopen: Callable[[int], Backend],
        on_change: Callable[[str], None],
        data_dir: Path,
        token: str | None = None,
    ) -> None:
        self.backend = backend
        self._reopen = reopen
        self._on_change = on_change
        self._token = token
        self._lock = DataLock(data_dir)  # only read
        self._stamp = self._lock.stamp()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.backend.server is None:
            self._thread = threading.Thread(target=self._watch, name="yudus-keeper", daemon=True)
            self._thread.start()

    def _watch(self) -> None:
        while self.backend.server is None and not self._stopping.wait(WATCH_INTERVAL):
            url = self.backend.base_url
            if self._lock.stamp() == self._stamp and _is_yudus(url, self._token):
                continue
            try:
                self.backend = self._reopen(urlsplit(url).port or 0)
            except SystemExit as exc:  # e.g. the other app is still shutting down
                log.info("No backend yet: %s", exc)
                continue
            except Exception:
                log.exception("Couldn't start the backend again")
                continue
            stamp = self._lock.stamp()
            if stamp == self._stamp:
                continue  # it was only slow to answer
            self._stamp = stamp
            log.info("The other app was closed; now using %s", self.backend.base_url)
            if not self._stopping.is_set():
                try:
                    self._on_change(self.backend.base_url)
                except Exception:
                    log.exception("Couldn't load the page again")

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(timeout=40)  # it may be starting a server, which has to be stopped
        self.backend.stop()


# --- entry point -------------------------------------------------------------------------------


def run(
    app_factory: Any,
    host: str,
    port: int,
    data_dir: Path,
    debug: bool = False,
    token: str | None = None,
) -> None:
    """Open the window. If another copy (a window or browser mode) already has this data
    folder, the window uses its server instead of starting a second one, until that closes."""
    try:
        import webview
    except ImportError as exc:  # e.g. Linux without GTK/Qt bindings
        raise SystemExit(f"The desktop window needs pywebview: {exc}") from exc

    backend = open_backend(app_factory, host, port, data_dir, token)
    base_url = backend.base_url

    try:
        screens = list(webview.screens)
    except Exception:
        screens = []
    state = load_window_state(data_dir, screens)
    tracker = WindowTracker(state)
    api = DesktopApi(base_url, token)

    # target=_blank links open in the system browser; other downloads get a save dialog.
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.settings["ALLOW_DOWNLOADS"] = True

    window = webview.create_window(
        TITLE,
        base_url + (f"/?token={token}" if token else ""),  # signs the window in (guard.py)
        js_api=api,
        width=state["width"],
        height=state["height"],
        x=state["x"],
        y=state["y"],
        maximized=state["maximized"],
        min_size=MIN_SIZE,
        background_color=BACKGROUND,
        text_select=True,
        zoomable=True,
    )
    api._window = window
    tracker.attach(window)

    def on_closing() -> None:
        tracker.capture(window)  # a window that was never moved sent no `moved` event
        save_window_state(data_dir, tracker.snapshot())

    window.events.closing += on_closing

    def reload(url: str) -> None:
        if url == api._base_url:
            window.evaluate_js("location.reload()")  # stays on the open chat
        else:
            api._base_url = url
            window.load_url(url + (f"/?token={token}" if token else ""))

    keeper = BackendKeeper(
        backend,
        lambda port: open_backend(app_factory, host, port, data_dir, token),
        reload,
        data_dir,
        token,
    )
    keeper.start()

    icon = _icon_path()
    try:
        webview.start(
            private_mode=False,  # keep localStorage (theme, font, drafts) between runs
            storage_path=str(data_dir / "webview"),
            debug=debug,
            icon=str(icon) if icon else None,
        )
    finally:
        keeper.stop()


def _icon_path() -> Path | None:
    p = Path(__file__).parent / "icon.ico"  # also right in a PyInstaller build
    return p if p.is_file() else None
