"""One browser for the app, and each chat's tabs in it.

It is a Chrome or Edge that is already installed, started without a window and with a profile of
its own in the data folder: sign-ins made here stay here, and the user's own browser is not
touched. A temporary chat gets a private context that leaves nothing behind.

Everything the browser loads from the web goes through `GuardedProxy` (tools/fetch_page.py),
which only reaches public addresses, so neither the model nor a page can get at this computer's
or the network's own services. Files and ports of this computer are let through one by one
(browser/local.py); the app's own port never is. A file a page offers waits in the browser's own
folder until the model or the user has it saved (tools/browser.py).

The user sees the same tab in the pane (`Viewer`) and can use it at any time.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from .cdp import Cdp, CdpError
from .local import LocalAccess, LocalError, is_file_url

if TYPE_CHECKING:
    from ..tools.fetch_page import GuardedProxy

log = logging.getLogger(__name__)

BROWSER_ENV = "YUDUS_CHAT_BROWSER"
WORLD = "yudus"
PAGE_SCRIPT = (Path(__file__).parent / "page.js").read_text("utf-8")
SIZE = (1280, 900)  # of a page while no pane shows it
MIN_WIDTH = 1000  # a narrow pane shows a page this wide, made smaller, not its phone layout
MAX_TABS = 12
MAX_FILE = 500 * 1024 * 1024
MAX_HELD = 10  # files offered and not saved, in a chat
MAX_FRAMES, MAX_DEPTH = 15, 3  # of other sites' frames read in a page
FETCH_SECONDS = 120.0  # until a file starts to come
FRAME_SECONDS = 4.0  # for reading one
POPUP_SECONDS = 10.0  # how long a tab that a page opens may take to be there
LOAD_SECONDS = 20.0  # a page still loading after this is used as it is
IDLE_SECONDS = 20 * 60.0  # unused and not shown for this long: the browser is stopped
FLAGS = (
    "--headless=new",
    "--remote-debugging-port=0",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-extensions",
    "--disable-breakpad",
    "--hide-crash-restore-bubble",
    "--mute-audio",
    # This computer's own addresses go through the proxy too, which refuses most of them.
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
)

Send = Callable[[dict[str, Any] | bytes], Awaitable[None]]


def _address(frame: dict[str, Any]) -> str:
    """A frame's whole address: what follows the # comes on its own."""
    return str(frame.get("url") or "") + str(frame.get("urlFragment") or "")


class BrowserError(Exception):
    """Something the model or the user should be told."""

    nothing_done = True  # raised before a tool changes anything (tools/registry.py)


class DialogOpenError(BrowserError):
    """The page waits for an answer to its question, and does nothing until then."""


def find_browser() -> str | None:
    """The browser to use: Chrome, else Edge, else a relative of theirs."""
    chosen = os.environ.get(BROWSER_ENV)
    if chosen:
        return chosen if Path(chosen).is_file() else shutil.which(chosen)
    if sys.platform == "win32":
        roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]
        ends = [
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        paths = [Path(root) / end for end in ends for root in roots if root]
        return next((str(p) for p in paths if p.is_file()), None)
    if sys.platform == "darwin":
        names = ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser")
        paths = [Path(f"/Applications/{n}.app/Contents/MacOS/{n}") for n in names]
        return next((str(p) for p in paths if p.is_file()), None)
    names = ("google-chrome", "google-chrome-stable", "microsoft-edge", "chromium")
    found = (shutil.which(n) for n in (*names, "chromium-browser", "brave-browser"))
    return next((f for f in found if f), None)


@dataclass(eq=False)
class Click:
    """A click of browser_save's, or its wait for a file. One that comes after another was saved
    says so."""

    tab: Tab
    before: Collection[str]  # the tabs that pages had opened by then
    what: str  # what was clicked; "" for a wait
    saved: str = ""  # the name of the file that was saved


@dataclass(eq=False)
class Download:
    """A file a page offered, or one asked for by its address. Not in the chat's folder yet."""

    id: str
    name: str
    url: str
    path: Path
    size: int = 0
    total: int = 0
    tab: str = ""  # the tab whose page offered it, maybe one opened just for this
    told: bool = False  # the model knows of it
    waiting: bool = False  # the user wants it saved, once the folder is free
    taken: bool = False  # it is being saved right now, by the model or the user
    dropped: bool = False  # the user didn't want it
    click: Click | None = None  # the click that may have brought it
    problem: str = ""
    done: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def ready(self) -> bool:
        return self.done.is_set() and not self.problem


@dataclass(eq=False)
class Frame:
    """A frame from another site in a page. The page's script can't look into it, so it has the
    script in a world of its own, maybe in another process (`session`)."""

    frame: str
    session: str
    outer: Tab | Frame  # what it is in, and its number there (page.js)
    number: int
    world: int | None = None


@dataclass(eq=False)
class Tab:
    target: str
    session: str
    url: str = "about:blank"
    title: str = ""
    loading: bool = False
    frame: str = ""
    world: int | None = None  # the page script's execution context
    frames: list[Frame] = field(default_factory=list)  # as last read
    processes: dict[str, str] = field(default_factory=dict)  # frame → its own session, if any
    inner: set[str] = field(default_factory=set)  # the frames in it, as they come
    # What each frame's numbers are: (first, one past the last, frame). The rest are the page's.
    owners: list[tuple[int, int, Frame]] = field(default_factory=list)
    next_ref: int = 1
    pages: int = 0  # how many it has shown: on each, the numbers start again
    dialog: dict[str, Any] | None = None
    asked: asyncio.Event = field(default_factory=asyncio.Event)  # set while `dialog` is open

    def has(self, frame: str) -> bool:
        """Whether a frame is this tab's, or in it."""
        return (
            frame == self.frame
            or frame in self.processes
            or frame in self.inner
            or any(f.frame == frame for f in self.frames)
        )


def file_name(disposition: str, url: str, kind: str) -> str:
    """What a file is called: as the site says, else by its address, with an ending."""
    name = ""
    if found := re.search(r"filename\*\s*=\s*([\w-]*)'[^']*'([^;]+)", disposition, re.IGNORECASE):
        with contextlib.suppress(LookupError):
            name = unquote(found[2].strip().strip('"'), encoding=found[1] or "utf-8")
    if not name and (found := re.search(r'filename\s*=\s*("[^"]*"|[^;]+)', disposition, re.I)):
        name = found[1].strip().strip('"')
        with contextlib.suppress(UnicodeError):  # sent as UTF-8, read as Latin-1
            name = name.encode("latin-1").decode("utf-8")
    if not name:
        name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]) or "file"
    if not Path(name).suffix and kind and kind != "application/octet-stream":
        name += mimetypes.guess_extension(kind) or ""
    return name


class Browsers:
    """The browser process, started when first needed, and the chats using it."""

    def __init__(self, data_dir: Path | None, guard: bool = True) -> None:
        self.data_dir = data_dir
        self.guard = guard  # off only in tests, whose pages are on this computer
        self.chats: dict[str, ChatBrowser] = {}
        self.cdp: Cdp | None = None
        self.agent = ""
        self.sessions: dict[str, ChatBrowser] = {}
        self._popups: dict[str, ChatBrowser] = {}  # tabs that pages opened
        self.openers: dict[str, str] = {}  # and the tab that opened each
        self._process: subprocess.Popen[bytes] | None = None
        self._proxy: GuardedProxy | None = None
        # The app's port, the proxy's and the browser's own controls: a page that reached them
        # could do what the user can.
        self.own_ports: set[int] = set()
        self._lock = asyncio.Lock()
        self._idle: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._scratch: tempfile.TemporaryDirectory[str] | None = None

    @property
    def profile(self) -> Path:
        if self.data_dir is not None:
            return self.data_dir / "browser"
        if self._scratch is None:
            self._scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        return Path(self._scratch.name)

    @property
    def held(self) -> Path:
        """Where files wait that a page offered."""
        return self.profile / "offered-files"

    def of(self, chat_id: str, private: bool = False) -> ChatBrowser:
        if chat_id not in self.chats:
            self.chats[chat_id] = ChatBrowser(self, chat_id, private)
        return self.chats[chat_id]

    def open_port(self, port: int) -> None:
        """Let the browser reach a port of this computer, until it is stopped."""
        if self._proxy is not None and port not in self.own_ports:
            self._proxy.local.add(port)

    async def start(self) -> Cdp:
        async with self._lock:
            if self.cdp is not None and not self.cdp.closed.is_set():
                return self.cdp
            await self._stop()
            exe = await asyncio.to_thread(find_browser)
            if exe is None:
                raise BrowserError("No browser was found: Chrome or Edge has to be installed.")
            profile = self.profile
            await asyncio.to_thread(profile.mkdir, parents=True, exist_ok=True)
            await self._close_leftover(profile)
            await asyncio.to_thread(shutil.rmtree, self.held, ignore_errors=True)
            await asyncio.to_thread(self.held.mkdir, exist_ok=True)
            flags = [*FLAGS, f"--user-data-dir={profile}"]
            if self.guard:
                from ..tools.fetch_page import GuardedProxy  # it imports the tools, which use this

                self._proxy = await GuardedProxy().__aenter__()
                flags.append(f"--proxy-server={self._proxy.url}")
                self.own_ports.add(self._proxy.port)
            try:
                self._process = await asyncio.to_thread(
                    subprocess.Popen,
                    [exe, *flags, "about:blank"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                url = await self._address(profile, 20)
                self.own_ports.add(urlsplit(url).port or 0)
                self.cdp = await Cdp.connect(url, self._event)
                version = await self.cdp.send("Browser.getVersion")
                # The name the same browser gives itself with a window.
                self.agent = version["userAgent"].replace("HeadlessChrome", "Chrome")
                await self.cdp.send("Target.setDiscoverTargets", discover=True)
                await self._hold_downloads()
            except (OSError, CdpError, TimeoutError) as exc:
                await self._stop()
                raise BrowserError(f"The browser didn't start: {exc}") from exc
            self._idle = asyncio.create_task(self._watch_idle())
            return self.cdp

    async def _hold_downloads(self, context: str | None = None) -> None:
        assert self.cdp is not None
        extra = {"browserContextId": context} if context else {}
        await self.cdp.send(
            "Browser.setDownloadBehavior",
            behavior="allowAndName",
            downloadPath=str(self.held),
            eventsEnabled=True,
            **extra,
        )

    async def _address(self, profile: Path, seconds: float) -> str:
        file = profile / "DevToolsActivePort"
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError):
                lines = (await asyncio.to_thread(file.read_text)).split()
                if len(lines) >= 2:
                    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
            await asyncio.sleep(0.05)
        raise TimeoutError("it gave no address")

    async def _close_leftover(self, profile: Path) -> None:
        """A browser left running when the app was killed holds the profile: close it."""
        file = profile / "DevToolsActivePort"
        if not file.is_file():
            return
        with contextlib.suppress(Exception):
            url = await self._address(profile, 0.2)
            old = await asyncio.wait_for(Cdp.connect(url, lambda *_: None), 3)
            with contextlib.suppress(CdpError):
                await old.send("Browser.close", limit=5)
            await asyncio.wait_for(old.closed.wait(), 5)
            await asyncio.sleep(0.5)
        with contextlib.suppress(OSError):
            await asyncio.to_thread(file.unlink)

    def _event(self, method: str, params: dict[str, Any], session: str | None) -> None:
        if session is None:
            if method == "Target.targetCreated":
                info = params["targetInfo"]
                opener = info.get("openerId")
                if info.get("type") == "page" and opener and not info.get("attached"):
                    # The opener may be a pop-up itself that isn't one of the chat's tabs yet.
                    owner = self._popups.get(opener) or next(
                        (c for c in self.chats.values() if any(t.target == opener for t in c.tabs)),
                        None,
                    )
                    if owner is not None:
                        self._popups[info["targetId"]] = owner
                        self.openers[info["targetId"]] = opener
                        owner.popup(info["targetId"])
            elif method in ("Target.targetDestroyed", "Target.targetCrashed"):
                for chat in self.chats.values():
                    chat.lost(params["targetId"])
            elif method == "Browser.downloadWillBegin":
                frame, guid = params.get("frameId", ""), params["guid"]
                owner, tab = self._popups.get(frame), frame
                if owner is None:
                    owner, tab = next(
                        (
                            (c, t.target)
                            for c in self.chats.values()
                            for t in c.tabs
                            if t.has(frame)
                        ),
                        (None, ""),
                    )
                if owner is None or not owner.offered(params, tab):
                    self.later(self.cancel(guid))
            elif method == "Browser.downloadProgress":
                for chat in self.chats.values():
                    chat.progress(params)
            return
        chat = self.sessions.get(session)
        if chat is not None:
            chat.event(method, params, session)

    async def cancel(self, guid: str) -> None:
        if self.cdp is not None:
            await self.cdp.send("Browser.cancelDownload", guid=guid)

    def later(self, work: Any) -> asyncio.Task[None]:
        async def quietly() -> None:
            with contextlib.suppress(CdpError, BrowserError):
                await work

        task = asyncio.create_task(quietly())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _watch_idle(self) -> None:
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()
            if all(c.idle(now) for c in self.chats.values()):
                self.later(self.stop())
                return

    async def forget(self, chat_id: str) -> None:
        """The chat is gone: close its tabs."""
        chat = self.chats.pop(chat_id, None)
        if chat is not None:
            for target in [t for t, c in self._popups.items() if c is chat]:
                del self._popups[target], self.openers[target]
            with contextlib.suppress(CdpError):
                await chat.close()

    async def clear(self) -> None:
        """Delete the profile: cookies, sign-ins, history."""
        async with self._lock:
            await self._stop()
            for chat in self.chats.values():
                chat.last_url = None
            if self.data_dir is not None and self.profile.exists():
                await asyncio.to_thread(shutil.rmtree, self.profile)

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _stop(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        for chat in self.chats.values():
            chat.stopped()
        self.sessions.clear()
        self._popups.clear()
        self.openers.clear()
        cdp, process, proxy = self.cdp, self._process, self._proxy
        self.cdp = self._process = self._proxy = None
        if cdp is not None:
            with contextlib.suppress(CdpError):
                await cdp.send("Browser.close", limit=5)
            await cdp.close()
        if process is not None:
            try:
                await asyncio.to_thread(process.wait, 8 if cdp is not None else 0.1)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait)
        if proxy is not None:
            await proxy.__aexit__()

    async def close(self) -> None:
        await self.stop()
        for task in list(self._tasks):
            task.cancel()
        if self._scratch is not None:
            await asyncio.to_thread(self._scratch.cleanup)


class ChatBrowser:
    """One chat's tabs. The agent and the user work on the same one, `tab`."""

    def __init__(self, browsers: Browsers, chat_id: str, private: bool) -> None:
        self.browsers = browsers
        self.chat_id = chat_id
        self.private = private
        self.tabs: list[Tab] = []
        self.tab: Tab | None = None
        self.notes: list[str] = []  # what happened since the agent last looked
        self.downloads: list[Download] = []
        self.clicked: Click | None = None  # the last thing done to its tab, if it was one of these
        self.awaited: Click | None = None  # the one whose files the running call waits for
        self.has_folder = False  # to save files in
        self.local = LocalAccess()  # files and ports of this computer it may open
        self.refused = 0  # how often a page led to a file it may not open
        self._leaving = False
        self.last_url: str | None = None  # opened again after the browser was stopped
        self.viewer: Viewer | None = None
        self.used = time.monotonic()
        self.lock = asyncio.Lock()  # one tool call at a time (at_work)
        self.wanted: list[Download] = []  # what that call may save: kept however many files come
        self._adopting: set[str] = set()  # tabs that aren't in `tabs` yet, and still exist
        self.opening: dict[str, asyncio.Task[None]] = {}  # tabs that pages opened, until shown
        # The page as the agent last read it: (address, lines), to say what changed.
        self.seen: tuple[str, list[str]] | None = None
        self._context: str | None = None
        self._opening = asyncio.Lock()

    def use_folder(
        self,
        folder: Path | None,
        uploads: Path | None,
        data_dir: Path | None,
        app_port: int | None,
    ) -> None:
        """What the chat has now: its folder, its attached files, and where the app listens."""
        self.has_folder = folder is not None
        self.local.use([folder, uploads], data_dir)
        if app_port:
            self.browsers.own_ports.add(app_port)

    def idle(self, now: float) -> bool:
        """Whether the browser may be stopped. A download counts as use when more of it comes
        (progress)."""
        if self.viewer is not None or self.lock.locked():
            return False
        if any(d.waiting or d.taken for d in self.downloads):
            return False
        return now - self.used > IDLE_SECONDS

    @contextlib.asynccontextmanager
    async def at_work(self) -> AsyncIterator[None]:
        """Around a tool call: one at a time, and the browser isn't stopped as idle meanwhile."""
        async with self.lock:
            self.used = time.monotonic()
            try:
                yield
            finally:
                self.wanted, self.awaited = [], None
                self.used = time.monotonic()

    # --- tabs ---------------------------------------------------------------------------

    async def send(self, tab: Tab, method: str, **params: Any) -> dict[str, Any]:
        cdp = self.browsers.cdp
        if cdp is None:
            raise BrowserError("The browser was closed. Open the page again.")
        return await cdp.send(method, tab.session, **params)

    async def ready(self) -> Tab:
        """The current tab; a new one if there is none."""
        self.used = time.monotonic()
        async with self._opening:
            if self.tab is None or self.browsers.cdp is None or self.browsers.cdp.closed.is_set():
                tab = await self._new_tab()
                if self.last_url:
                    with contextlib.suppress(BrowserError):
                        await self.go(self.last_url)
                return tab
            return self.tab

    async def _new_tab(self) -> Tab:
        cdp = await self.browsers.start()
        if len(self.tabs) >= MAX_TABS:
            raise BrowserError(f"{MAX_TABS} tabs are open: close one first.")
        if self.private and self._context is None:
            made = await cdp.send("Target.createBrowserContext", disposeOnDetach=True)
            self._context = made["browserContextId"]
            await self.browsers._hold_downloads(self._context)
        extra = {"browserContextId": self._context} if self._context else {}
        target = (await cdp.send("Target.createTarget", url="about:blank", **extra))["targetId"]
        try:
            await self.adopt(target)
        except BaseException:
            self._shut(target)
            raise
        assert self.tab is not None
        return self.tab

    async def adopt(self, target: str) -> None:
        """Take over a tab (new, or one a page opened) and show it."""
        cdp = self.browsers.cdp
        if cdp is None or any(t.target == target for t in self.tabs):
            return
        if len(self.tabs) >= MAX_TABS:
            await cdp.send("Target.closeTarget", targetId=target)
            return
        self._adopting.add(target)
        try:
            await self._take_over(target, cdp)
        except BaseException:
            self._remove(target)
            raise
        finally:
            self._adopting.discard(target)

    def _shut(self, target: str) -> None:
        """Close a tab that couldn't be taken over: nobody could see or close it."""
        if self.browsers.cdp is not None:
            self.browsers.later(self.browsers.cdp.send("Target.closeTarget", targetId=target))

    async def _take_over(self, target: str, cdp: Cdp) -> None:
        answer = await cdp.send("Target.attachToTarget", targetId=target, flatten=True)
        if target not in self._adopting:  # it closed right after answering (lost)
            raise BrowserError("The tab closed at once.")
        session = answer["sessionId"]
        tab = Tab(target, session)
        self.browsers.sessions[session] = self
        self.tabs.append(tab)
        await self.send(tab, "Page.enable")
        await self._attach_frames(session)
        frame = (await self.send(tab, "Page.getFrameTree"))["frameTree"]["frame"]
        tab.frame, tab.url = frame["id"], _address(frame) or tab.url
        state = await self.send(tab, "Runtime.evaluate", expression="document.readyState")
        if state.get("result", {}).get("value") == "loading":
            tab.loading = True  # that it began was said before anyone listened
        self._check_file(tab, tab.url)
        await self.send(tab, "Emulation.setUserAgentOverride", userAgent=self.browsers.agent)
        await self.send(tab, "Emulation.setFocusEmulationEnabled", enabled=True)
        await self.pick(tab)

    def popup(self, target: str) -> None:
        """A page opened a tab. `opened` waits until it is there."""

        async def take() -> None:
            try:
                await self.adopt(target)
                tab = next((t for t in self.tabs if t.target == target), None)
                for _ in range(20):  # it starts empty, and goes to its page a moment later
                    if tab is None or tab.loading or tab.url != "about:blank":
                        break
                    await asyncio.sleep(0.05)
            except (BrowserError, CdpError) as exc:
                await asyncio.sleep(0.1)
                if target in self.opening:  # else it closed by itself, as after a download
                    self._shut(target)
                    self.notes.append(f"The page opened a new tab, which couldn't be used: {exc}.")
            finally:
                self.opening.pop(target, None)

        self.opening[target] = self.browsers.later(take())

    async def opened(self) -> bool:
        """Wait for tabs that pages have just opened. False if one takes too long."""
        deadline = time.monotonic() + POPUP_SECONDS
        while self.opening:
            if self.tab is not None and self.tab.dialog:
                return True  # the page is held up by its question
            if time.monotonic() >= deadline:
                return False
            await asyncio.wait(set(self.opening.values()), timeout=0.1)
        return True

    async def _attach_frames(self, session: str) -> None:
        """Have the browser report frames that run in a process of their own."""
        cdp = self.browsers.cdp
        if cdp is not None:
            await cdp.send(
                "Target.setAutoAttach",
                session,
                autoAttach=True,
                waitForDebuggerOnStart=False,
                flatten=True,
                filter=[{"type": "iframe"}],
            )

    async def pick(self, tab: Tab) -> None:
        if tab not in self.tabs:
            return  # it closed meanwhile
        old, self.tab = self.tab, tab
        if self.viewer is not None:
            await self.viewer.follow(old, tab)
        else:
            await self.resize(tab, *SIZE)

    async def resize(self, tab: Tab, width: int, height: int) -> None:
        await self.send(
            tab,
            "Emulation.setDeviceMetricsOverride",
            width=width,
            height=height,
            deviceScaleFactor=1,
            mobile=False,
        )

    async def close_tab(self, tab: Tab) -> None:
        cdp = self.browsers.cdp
        if cdp is not None:
            await cdp.send("Target.closeTarget", targetId=tab.target)
        self.lost(tab.target)

    def lost(self, target: str) -> None:
        """The browser says that a tab is gone."""
        self.opening.pop(target, None)
        self._adopting.discard(target)
        self._remove(target)

    def _remove(self, target: str) -> None:
        gone = next((t for t in self.tabs if t.target == target), None)
        if gone is None:
            return
        self.tabs.remove(gone)
        for session in (gone.session, *gone.processes.values()):
            self.browsers.sessions.pop(session, None)
        gone.asked.set()
        if self.tab is gone:
            # Back to the page that opened it, as after a pop-up that only brought a file.
            back = self.source(target) or (self.tabs[-1] if self.tabs else None)
            self.tab = back
            if back is not None:
                self.browsers.later(self._show(back))
            else:
                self.last_url = None
        self.tell()

    async def _show(self, tab: Tab) -> None:
        if self.tab is tab:  # else something else has been picked since
            await self.pick(tab)

    def source(self, target: str) -> Tab | None:
        """The tab, or if it isn't open, the nearest open one of those that it was opened from."""
        at: str | None = target
        while at is not None:
            if tab := next((t for t in self.tabs if t.target == at), None):
                return tab
            at = self.browsers.openers.get(at)
        return None

    def stopped(self) -> None:
        """The browser process ended: nothing of it can be used any more."""
        if self.tab is not None and self.tab.url.startswith(("http", "file:")):
            self.last_url = self.tab.url
        self.tabs, self.tab, self._context, self.seen = [], None, None, None
        self.opening.clear()
        self._adopting.clear()
        for d in self.downloads:
            d.problem = d.problem or "the browser was closed"
            d.done.set()
        self.downloads, self.clicked = [], None
        self.tell()

    async def close(self) -> None:
        cdp = self.browsers.cdp
        if cdp is None:
            return
        for d in list(self.downloads):
            await self.drop(d)
        for tab in list(self.tabs):
            await self.close_tab(tab)
        if self._context is not None:
            await cdp.send("Target.disposeBrowserContext", browserContextId=self._context)
            self._context = None

    # --- what the browser reports ---------------------------------------------------------

    def event(self, method: str, params: dict[str, Any], session: str) -> None:
        tab = next(
            (t for t in self.tabs if t.session == session or session in t.processes.values()), None
        )
        if tab is None:
            return
        if method == "Target.attachedToTarget":
            inner = params["sessionId"]
            tab.processes[params["targetInfo"]["targetId"]] = inner
            self.browsers.sessions[inner] = self
            self.browsers.later(self._attach_frames(inner))
            return
        if method == "Target.detachedFromTarget":
            inner = params["sessionId"]
            tab.processes = {f: s for f, s in tab.processes.items() if s != inner}
            self.browsers.sessions.pop(inner, None)
            return
        if session != tab.session:
            return
        if method == "Page.screencastFrame":
            if self.viewer is not None:
                self.viewer.frame(tab, params)
            return
        if method == "Page.frameAttached":
            tab.inner.add(params["frameId"])
            return
        if method == "Page.frameNavigated":
            frame = params["frame"]
            self._check_file(tab, frame["url"])
            if frame.get("parentId"):
                return
            tab.url, tab.world, tab.frame = _address(frame), None, frame["id"]
            tab.title = ""
            tab.frames, tab.owners, tab.next_ref = [], [], 1
            tab.pages += 1
            tab.inner.clear()
            self.browsers.later(self._title(tab))
        elif method == "Page.navigatedWithinDocument" and params["frameId"] == tab.frame:
            tab.url = params["url"]
            self.browsers.later(self._title(tab))
        elif method == "Page.frameStartedLoading" and params["frameId"] == tab.frame:
            tab.loading = True
        elif method == "Page.frameStoppedLoading" and params["frameId"] == tab.frame:
            tab.loading = False
            self.browsers.later(self._title(tab))
        elif method == "Page.javascriptDialogOpening":
            kind, message = params["type"], params.get("message", "")
            if kind in ("alert", "beforeunload"):  # nothing to decide
                if kind == "alert":
                    self.notes.append(f"The page showed a message: {message}")
                self.browsers.later(
                    self.send(tab, "Page.handleJavaScriptDialog", accept=True)  # type: ignore[arg-type]
                )
                return
            tab.dialog = {"kind": kind, "message": message, "default": params.get("defaultPrompt")}
            tab.asked.set()
        elif method == "Page.javascriptDialogClosed":
            tab.dialog = None
            tab.asked.clear()
        else:
            return
        self.tell()

    def _check_file(self, tab: Tab, url: str) -> None:
        """A page may lead to a file (a link, a frame), but only to one that may be opened."""
        if is_file_url(url) and not self.local.may_open(url):
            self.refused += 1
            self._leaving = True
            self.browsers.later(self._leave(tab, url))

    async def _leave(self, tab: Tab, url: str) -> None:
        try:
            await self.send(tab, "Page.navigate", url="about:blank")
        except (BrowserError, CdpError):
            await self.close_tab(tab)
        finally:
            self._leaving = False
        self.notes.append(
            f"The page led to the file {url}, which isn't in the chat's folder, so it was closed. "
            "browser_open can ask the user for it."
        )

    async def _title(self, tab: Tab) -> None:
        cdp = self.browsers.cdp
        if cdp is None:
            return
        info = (await cdp.send("Target.getTargetInfo", targetId=tab.target))["targetInfo"]
        if info.get("title") != tab.title:
            tab.title = info.get("title") or ""
            self.tell()

    def state(self) -> dict[str, Any]:
        tab = self.tab
        return {
            "type": "state",
            "url": tab.url if tab else "",
            "title": tab.title if tab else "",
            "loading": bool(tab and tab.loading),
            "dialog": tab.dialog if tab else None,
            "files": [
                {
                    "id": d.id,
                    "name": d.name,
                    "size": d.size,
                    "total": d.total,
                    "ready": d.ready,
                    "waiting": d.waiting,
                    "taken": d.taken,
                }
                for d in self.downloads
            ],
            "tabs": [
                {"id": t.target, "title": t.title, "url": t.url, "current": t is tab}
                for t in self.tabs
            ],
        }

    def tell(self) -> None:
        if self.viewer is not None:
            self.viewer.changed()

    # --- files that pages offer ------------------------------------------------------------

    def offered(self, params: dict[str, Any], tab: str) -> bool:
        """The page in `tab` starts a download. False if it isn't taken."""
        name = str(params.get("suggestedFilename") or "file")
        if not self.has_folder:
            self.notes.append(
                f"The page offered the file {name!r}, which wasn't saved: this chat has no folder, "
                "as it is a temporary one."
            )
            return False
        while len(self.downloads) >= MAX_HELD:
            free = (d for d in self.downloads if d.done.is_set() and d not in self.wanted)
            old = next((d for d in free if not d.taken and not d.waiting), None)
            if old is None:
                return False
            self.downloads.remove(old)
            self.browsers.later(self.drop(old))
        guid = params["guid"]
        url = str(params.get("url") or "")
        d = Download(guid, name, url, self.browsers.held / guid, tab=tab)
        if self.clicked is not None and self.offers(self.clicked.tab, d, self.clicked.before):
            d.click = self.clicked
        if self.awaited is not None and self.offers(self.awaited.tab, d, self.awaited.before):
            self.wanted.append(d)
        self.used = time.monotonic()
        self.downloads.append(d)
        self.tell()
        return True

    @contextlib.contextmanager
    def taking(self, d: Download) -> Iterator[None]:
        """While a file that waits is saved, nobody else saves or removes it. Only for one that
        isn't `taken`."""
        assert not d.taken
        d.taken = True
        self.tell()
        try:
            yield
        finally:
            d.taken = False
            self.tell()

    def offers(self, tab: Tab, d: Download, before: Collection[str] = ()) -> bool:
        """Whether a file comes from a tab, or from one that it opened, but not from any that was
        there `before`."""
        return self.comes_from(tab, d.tab, before)

    def touched(self) -> None:
        """Something is done to the tab shown. What it offers from now on, or a tab opened from it,
        may come from that and not from the last click there. Other tabs have nothing to do with
        it."""
        click = self.clicked
        if click and self.tab and self.comes_from(click.tab, self.tab.target, click.before):
            self.clicked = None

    def comes_from(self, tab: Tab, at: str, before: Collection[str] = ()) -> bool:
        """Whether a tab is this one, or was opened from it, but not through any `before`."""
        while at != tab.target:
            if at in before or at not in self.browsers.openers:
                return False
            at = self.browsers.openers[at]
        return True

    def progress(self, params: dict[str, Any]) -> None:
        d = next((d for d in self.downloads if d.id == params["guid"]), None)
        if d is None or d.done.is_set():
            return
        size, d.size = d.size, int(params.get("receivedBytes") or 0)
        d.total = int(params.get("totalBytes") or 0)
        state = params.get("state")
        if d.size != size or state == "completed":
            self.used = time.monotonic()
        if max(d.size, d.total) > MAX_FILE:
            d.problem = f"it is bigger than {MAX_FILE // 1024 // 1024} MB"
        elif state == "canceled":
            d.problem = "the download broke off"
        elif state != "completed":
            self.tell()
            return
        d.done.set()
        if d.problem:
            self.notes.append(f"The file {d.name!r} that the page offered was lost: {d.problem}.")
            self.browsers.later(self.drop(d))
        self.tell()

    async def drop(self, d: Download) -> None:
        """Forget a file that waited, or was saved by now."""
        if d in self.downloads:
            self.downloads.remove(d)
        self.tell()
        if not d.done.is_set():
            d.problem = "it was given up"
            d.done.set()
            with contextlib.suppress(CdpError):
                await self.browsers.cancel(d.id)
        with contextlib.suppress(OSError):
            await asyncio.to_thread(d.path.unlink, missing_ok=True)

    async def fetch(self, url: str) -> tuple[Download, bool]:
        """Get the file at an address as the page would, signed in as it is: (file, whether it
        is a web page)."""
        tab = await self.ready()
        cdp = self.browsers.cdp
        assert cdp is not None
        try:
            answer = await cdp.send(
                "Network.loadNetworkResource",
                tab.session,
                limit=FETCH_SECONDS,
                frameId=tab.frame,
                url=url,
                options={"disableCache": False, "includeCredentials": True},
            )
        except CdpError as exc:
            raise BrowserError(f"{self.local.shown(url)} couldn't be loaded: {exc}") from exc
        got = answer["resource"]
        stream, status = got.get("stream"), int(got.get("httpStatusCode") or 0)
        try:
            if status >= 400:
                raise BrowserError(f"{self.local.shown(url)} couldn't be loaded: HTTP {status}")
            if not got.get("success") or stream is None:
                why = explain(got.get("netErrorName") or "no answer")
                raise BrowserError(f"{self.local.shown(url)} couldn't be loaded: {why}")
            headers = {k.lower(): str(v) for k, v in (got.get("headers") or {}).items()}
            kind = headers.get("content-type", "").split(";")[0].strip().lower()
            handed = headers.get("content-disposition", "")
            name = file_name(handed, url, kind)
            number = uuid.uuid4().hex
            d = Download(number, name, url, self.browsers.held / number)
            file = await asyncio.to_thread(d.path.open, "wb")
            try:
                while True:
                    part = await cdp.send("IO.read", tab.session, handle=stream, size=1 << 20)
                    raw = part.get("data") or ""
                    data = base64.b64decode(raw) if part.get("base64Encoded") else raw.encode()
                    d.size += len(data)
                    if d.size > MAX_FILE:
                        raise BrowserError(
                            f"{self.local.shown(url)} is bigger than {MAX_FILE >> 20} MB, "
                            "so it isn't saved."
                        )
                    await asyncio.to_thread(file.write, data)
                    if part.get("eof"):
                        break
            except BaseException as exc:
                file.close()
                d.done.set()
                d.path.unlink(missing_ok=True)
                if isinstance(exc, CdpError):
                    raise BrowserError(
                        f"{self.local.shown(url)} couldn't be loaded: {exc}"
                    ) from exc
                raise
            file.close()
            d.done.set()
            page = kind in ("text/html", "application/xhtml+xml")
            return d, page and not handed.strip().lower().startswith("attachment")
        finally:
            if stream is not None:
                with contextlib.suppress(CdpError):
                    await cdp.send("IO.close", tab.session, handle=stream)

    # --- using a page ---------------------------------------------------------------------

    async def watch(self, tab: Tab, work: Awaitable[Any]) -> Any:
        """Do something that a question of the page would hold up; raises when one opens."""
        task = asyncio.ensure_future(work)
        asked = asyncio.ensure_future(tab.asked.wait())
        try:
            await asyncio.wait({task, asked}, return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                return task.result()
            if tab not in self.tabs:
                raise BrowserError("The tab was closed.")
            raise DialogOpenError("The page asks a question")
        finally:
            asked.cancel()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def call(self, tab: Tab, function: str, *args: Any, frame: Frame | None = None) -> Any:
        """Call a function of the page script, in the page or one of its frames. Tried again if
        the page changes meanwhile."""
        result = await self._run(tab, frame or tab, function, *args)
        return result.get("value")

    async def _run(
        self, tab: Tab, where: Tab | Frame, function: str, *args: Any, by_value: bool = True
    ) -> dict[str, Any]:
        last = 3 if where is tab else 1
        for attempt in range(4):
            cdp = self.browsers.cdp
            if cdp is None:
                raise BrowserError("The browser was closed. Open the page again.")
            try:
                if where.world is None:
                    made = await cdp.send(
                        "Page.createIsolatedWorld",
                        where.session,
                        frameId=where.frame,
                        worldName=WORLD,
                    )
                    world = made["executionContextId"]
                    await cdp.send(
                        "Runtime.evaluate",
                        where.session,
                        expression=PAGE_SCRIPT,
                        contextId=world,
                    )
                    where.world = world
                result = await self.watch(
                    tab,
                    cdp.send(
                        "Runtime.callFunctionOn",
                        where.session,
                        functionDeclaration=f"(...a) => yudus.{function}(...a)",
                        executionContextId=where.world,
                        arguments=[{"value": a} for a in args],
                        returnByValue=by_value,
                        awaitPromise=True,
                    ),
                )
            except CdpError as exc:
                where.world = None
                if attempt == last or self.browsers.cdp is None or tab not in self.tabs:
                    raise BrowserError(f"The page couldn't be read: {exc}") from exc
                await asyncio.sleep(0.2 * (attempt + 1))
                continue
            if "exceptionDetails" in result:
                error = result["exceptionDetails"]
                text = (error.get("exception") or {}).get("description") or error.get("text")
                raise BrowserError(f"The page couldn't be read: {str(text)[:300]}")
            return dict(result["result"])
        raise BrowserError("The page couldn't be read.")

    # Frames from other sites. What can be used in them is numbered on from the page's own.

    async def read(self, tab: Tab) -> dict[str, Any]:
        """The page's text and what it is (page.js), with its frames' texts in their places."""
        before = self._unrefused()
        known, tab.frames = tab.frames, []
        page = await self._read(tab, tab, known, 0)
        self._unrefused(before)
        return page

    def _unrefused(self, before: int | None = None) -> int:
        """Raises if the page shows a file it may not, or did since `before`."""
        if self._leaving or before not in (None, self.refused):
            raise BrowserError("The page led to a file that isn't in the chat's folder.")
        return self.refused

    async def _read(
        self, tab: Tab, where: Tab | Frame, known: list[Frame], depth: int
    ) -> dict[str, Any]:
        first = tab.next_ref
        frame = where if isinstance(where, Frame) else None
        page: dict[str, Any] = await self.call(tab, "read", first, frame is not None, frame=frame)
        tab.next_ref = max(first, page["next"])
        if frame is not None and page["next"] > first:
            tab.owners.append((first, page["next"], frame))
        lines, moved = page["lines"], 0
        for found in page["outer"] if depth < MAX_DEPTH else []:
            if len(tab.frames) >= MAX_FRAMES:
                break
            try:
                async with asyncio.timeout(FRAME_SECONDS):
                    inner = await self._frame(tab, where, found["number"], known)
                    text = (await self._read(tab, inner, known, depth + 1))["lines"]
            except (BrowserError, CdpError, TimeoutError) as exc:
                if isinstance(exc, DialogOpenError):
                    raise
                continue  # the line that says there is a frame stays
            at = found["line"] + moved
            if text:
                lines[at : at + 1] = text
                moved += len(text) - 1
        return page

    async def _frame(
        self, tab: Tab, outer: Tab | Frame, number: int, known: list[Frame] | None = None
    ) -> Frame:
        cdp = self.browsers.cdp
        element = await self._run(tab, outer, "frameElement", number, by_value=False)
        if cdp is None or "objectId" not in element:
            raise BrowserError("The frame is gone.")
        node = await cdp.send("DOM.describeNode", outer.session, objectId=element["objectId"])
        name = node["node"].get("frameId")
        if not name:
            raise BrowserError("The frame is gone.")
        session = tab.processes.get(name, outer.session)
        for old in [*(known or []), *tab.frames]:
            if (old.frame, old.session, old.outer) == (name, session, outer):
                break
        else:
            old = Frame(name, session, outer, number)
        old.number = number
        if old not in tab.frames:
            tab.frames.append(old)
        return old

    def owner(self, tab: Tab, ref: int | None) -> Frame | None:
        """The frame a number belongs to; None for the page itself."""
        if ref is None:
            return None
        return next((f for start, end, f in reversed(tab.owners) if start <= ref < end), None)

    async def on(self, tab: Tab, function: str, ref: int, *args: Any) -> Any:
        """Call a function of the page script about something numbered."""
        return await self.call(tab, function, ref, *args, frame=self.owner(tab, ref))

    async def locate(self, tab: Tab, ref: int) -> dict[str, Any]:
        """Scroll to something and say where it is on the page, and what covers it."""
        frame = self.owner(tab, ref)
        place: dict[str, Any] = await self.call(tab, "locate", ref, frame=frame)
        while frame is not None and not place.get("gone") and not place["covered"]:
            outer = frame.outer
            place = await self.call(
                tab,
                "inFrame",
                frame.number,
                place["x"],
                place["y"],
                frame=outer if isinstance(outer, Frame) else None,
            )
            frame = outer if isinstance(outer, Frame) else None
        return place

    async def list_at(
        self, tab: Tab, x: float, y: float
    ) -> tuple[dict[str, Any] | None, Frame | None]:
        """The drop-down list at a point of the page, and the frame it is in."""
        frame: Frame | None = None
        left, top = 0.0, 0.0
        for _ in range(MAX_DEPTH + 1):
            found = await self.call(tab, "listAt", x - left, y - top, frame=frame)
            if not found or "frame" not in found:
                break
            left, top = x - found["x"], y - found["y"]
            frame = await self._frame(tab, frame or tab, found["frame"])
        else:
            return None, None
        if found:
            found["x"] += left
            found["y"] += top
        return found, frame

    async def go(self, url: str) -> None:
        tab = self.tab
        assert tab is not None
        self.touched()
        if is_file_url(url):
            if not self.local.may_open(url):
                raise BrowserError(f"{self.local.shown(url)} can't be opened here.")
        elif not re.match(r"https?://[^/\s]", url, re.IGNORECASE) and url != "about:blank":
            raise BrowserError(f"{self.local.shown(url)} isn't a web address or a file.")
        elif (port := self.local.port_of(url)) in self.local.ports:
            assert port is not None
            await self.browsers.start()
            self.browsers.open_port(port)
        try:
            result = await self.watch(tab, self.send(tab, "Page.navigate", url=url))
        except CdpError as exc:
            raise BrowserError(f"{self.local.shown(url)} couldn't be opened: {exc}") from exc
        problem = result.get("errorText")
        if problem and problem != "net::ERR_ABORTED":  # that one is a download
            raise BrowserError(f"{self.local.shown(url)} couldn't be opened: {explain(problem)}")

    async def history(self, step: int) -> bool:
        tab = await self.ready()
        past = await self.send(tab, "Page.getNavigationHistory")
        at = past["currentIndex"] + step
        if not 0 <= at < len(past["entries"]):
            return False
        await self.send(tab, "Page.navigateToHistoryEntry", entryId=past["entries"][at]["id"])
        return True

    async def settle(self, still: int = 400, most: int = 3000) -> None:
        """Wait until the page has loaded and stopped changing, within limits."""
        await asyncio.sleep(0.12)  # a click's navigation starts a moment later
        if not await self.opened():
            self.notes.append(
                "The page opened a new tab that isn't ready yet. This is still the page before: "
                "use browser_read again for the new one."
            )
        deadline = time.monotonic() + LOAD_SECONDS
        for _ in range(2):  # once more if it went on to another page meanwhile
            while (tab := self.tab) is not None and tab.loading and time.monotonic() < deadline:
                if tab.dialog:
                    return
                await asyncio.sleep(0.05)
            if tab is None or tab.dialog:
                return
            waits = [self.call(tab, "settle", still, most, frame=f) for f in (None, *tab.frames)]
            for result in await asyncio.gather(*waits, return_exceptions=True):
                if isinstance(result, BaseException) and not isinstance(result, BrowserError):
                    raise result
            if self.tab is None or not self.tab.loading:
                return

    async def click(self, tab: Tab, x: float, y: float) -> None:
        at = {"x": x, "y": y, "button": "left"}
        await self.send(tab, "Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
            await self.watch(
                tab,
                self.send(
                    tab,
                    "Input.dispatchMouseEvent",
                    type=kind,
                    clickCount=1,
                    buttons=buttons,
                    **at,
                ),
            )

    async def key(self, tab: Tab, name: str, modifiers: int = 0) -> None:
        for event in key_events(name, modifiers):
            await self.watch(tab, self.send(tab, "Input.dispatchKeyEvent", **event))

    async def answer(self, tab: Tab, accept: bool, text: str | None = None) -> None:
        extra = {"promptText": text} if text is not None else {}
        await self.send(tab, "Page.handleJavaScriptDialog", accept=accept, **extra)
        tab.dialog = None
        tab.asked.clear()

    async def picture(self) -> bytes:
        tab = await self.ready()
        before = self._unrefused()
        shot = await self.watch(
            tab, self.send(tab, "Page.captureScreenshot", format="jpeg", quality=75)
        )
        self._unrefused(before)
        return base64.b64decode(shot["data"])


# --- keys ----------------------------------------------------------------------------------

# name → (key, code, Windows key code, the text it types)
KEYS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
}
KEY_ALIASES = {
    "return": "enter",
    "esc": "escape",
    "del": "delete",
    "up": "arrowup",
    "down": "arrowdown",
    "left": "arrowleft",
    "right": "arrowright",
    " ": "space",
}
ALT, CTRL, META, SHIFT = 1, 2, 4, 8
MODIFIERS = {"alt": ALT, "ctrl": CTRL, "control": CTRL, "meta": META, "cmd": META, "shift": SHIFT}
# Without the browser's own menus, these do nothing unless the command is named.
EDITING = {"a": "selectAll", "z": "undo", "y": "redo"}


def key_events(name: str, modifiers: int = 0) -> list[dict[str, Any]]:
    """The events of pressing a key: "Enter", "a", "ctrl+a"."""
    *held, last = name.split("+") if len(name) > 1 else [name]
    for m in held:
        flag = MODIFIERS.get(m.strip().lower())
        if flag is None:
            raise BrowserError(f"There is no key named {name!r}.")
        modifiers |= flag
    wanted = last.strip().lower() or last
    wanted = KEY_ALIASES.get(wanted, wanted)
    commands: list[str] = []
    if wanted in KEYS:
        key, code, number, text = KEYS[wanted]
    elif len(last) == 1:
        key, number, text = last, ord(last.upper()) if last.isascii() else 0, last
        code = f"Key{last.upper()}" if last.isascii() and last.isalpha() else ""
        if modifiers & (CTRL | META) and wanted in EDITING:
            commands = [EDITING[wanted]]
    else:
        raise BrowserError(f"There is no key named {name!r}.")
    if modifiers & (CTRL | META | ALT):
        text = ""
    base = {"key": key, "code": code, "windowsVirtualKeyCode": number, "modifiers": modifiers}
    down: dict[str, Any] = {"type": "keyDown" if text else "rawKeyDown", **base}
    if text:
        down["text"] = text
    if commands:
        down["commands"] = commands
    return [down, {"type": "keyUp", **base}]


PROBLEMS = {
    "ERR_NAME_NOT_RESOLVED": "there is no such site",
    "ERR_TUNNEL_CONNECTION_FAILED": "the site can't be reached, or its address is a private one",
    "ERR_CONNECTION_REFUSED": "the site refused the connection",
    "ERR_CONNECTION_TIMED_OUT": "the site didn't answer",
    "ERR_TIMED_OUT": "the site didn't answer",
    "ERR_INTERNET_DISCONNECTED": "there is no internet connection",
}


def explain(problem: str) -> str:
    name = problem.removeprefix("net::")
    return PROBLEMS.get(name, name.removeprefix("ERR_").replace("_", " ").lower())


# --- the pane --------------------------------------------------------------------------------


class Viewer:
    """The pane's side of a chat's browser: sends pictures and the state, passes on input."""

    def __init__(self, chat: ChatBrowser, send: Send) -> None:
        self.chat = chat
        self._send = send
        self.size = SIZE
        self._news = asyncio.Event()
        self._picture: tuple[Tab, dict[str, Any]] | None = None
        self._state = True
        self._replies: list[dict[str, Any]] = []
        self._list_frame: Frame | None = None  # where the list shown by the pane is

    def changed(self) -> None:
        self._state = True
        self._news.set()

    def frame(self, tab: Tab, params: dict[str, Any]) -> None:
        if tab is self.chat.tab:
            self._picture = (tab, params)
            self._news.set()

    def reply(self, message: dict[str, Any]) -> None:
        self._replies.append(message)
        self._news.set()

    async def follow(self, old: Tab | None, new: Tab) -> None:
        # `new` too: another window may have been showing it, and starting twice is refused.
        for tab in (old, new):
            if tab is not None and tab in self.chat.tabs:
                with contextlib.suppress(CdpError):
                    await self.chat.send(tab, "Page.stopScreencast")
        await self.chat.resize(new, *self.size)
        await self.chat.send(
            new, "Page.startScreencast", format="jpeg", quality=80, everyNthFrame=1
        )
        self.changed()

    async def pump(self) -> None:
        """Send what's new. A picture is only asked for once the last one has been sent, so a
        slow connection gets fewer of them rather than late ones."""
        while True:
            await self._news.wait()
            self._news.clear()
            if self._state:
                self._state = False
                await self._send(self.chat.state())
            replies, self._replies = self._replies, []
            for message in replies:
                await self._send(message)
            if self._picture is not None:
                (tab, params), self._picture = self._picture, None
                await self._send(base64.b64decode(params["data"]))
                with contextlib.suppress(CdpError, BrowserError):
                    await self.chat.send(
                        tab, "Page.screencastFrameAck", sessionId=params["sessionId"]
                    )

    async def handle(self, raw: str) -> None:
        """One message from the pane. Positions are shares (0 to 1) of the page's width and
        height, so they fit whatever size it is shown at."""
        m = json.loads(raw)
        kind, chat = m.get("type"), self.chat
        chat.used = time.monotonic()
        if kind in ("key", "text", "dialog", "reload") or m.get("action") == "down":
            chat.touched()
        if kind == "size":
            wide = max(200.0, float(m["width"]))
            width = round(min(2000.0, max(wide, MIN_WIDTH)))
            height = round(min(2400.0, max(200.0, float(m["height"]) * width / wide)))
            if (width, height) != self.size:
                self.size = (width, height)
                if chat.tab is not None:
                    await chat.resize(chat.tab, *self.size)
            return
        if kind == "go":
            await chat.ready()
            tab = chat.tab
            if tab is not None and tab.dialog:
                await chat.answer(tab, False)
            url = str(m["url"])
            try:
                # The user typed it, so it needs no asking.
                chat.local.allow(url, chat.browsers.own_ports)
            except LocalError as exc:
                raise BrowserError(str(exc)) from None
            await chat.go(url)
            return
        if kind == "new_tab":
            await chat._new_tab()
            return
        if kind in ("tab", "close_tab"):
            found = next((t for t in chat.tabs if t.target == m["id"]), None)
            if found is not None:
                await (chat.pick(found) if kind == "tab" else chat.close_tab(found))
            return
        tab = chat.tab
        if tab is None:
            return
        if kind == "dialog":
            if tab.dialog:
                await chat.answer(tab, bool(m["accept"]), m.get("text"))
        elif kind in ("back", "forward"):
            await chat.history(-1 if kind == "back" else 1)
        elif kind == "reload":
            await chat.send(tab, "Page.reload")
        elif kind == "stop":
            await chat.send(tab, "Page.stopLoading")
        elif kind == "mouse":
            await self._mouse(tab, m)
        elif kind == "key":
            for event in key_events(str(m["key"]), int(m.get("modifiers") or 0)):
                await chat.watch(tab, chat.send(tab, "Input.dispatchKeyEvent", **event))
        elif kind == "text":
            text = str(m["text"])
            if len(text) == 1 and text.isprintable():
                for event in key_events("space" if text == " " else text):
                    await chat.watch(tab, chat.send(tab, "Input.dispatchKeyEvent", **event))
            else:
                await chat.send(tab, "Input.insertText", text=text)
        elif kind == "copy":
            self.reply({"type": "copied", "text": await chat.call(tab, "selected")})
        elif kind == "choose":
            await chat.call(tab, "choose", 0, str(m["option"]), frame=self._list_frame)

    async def _list(self, tab: Tab, x: float, y: float) -> tuple[dict[str, Any] | None, Any]:
        try:
            return await self.chat.list_at(tab, x, y)
        except DialogOpenError:
            raise
        except (BrowserError, CdpError):  # then the click goes to the page as it is
            return None, None

    async def _mouse(self, tab: Tab, m: dict[str, Any]) -> None:
        x, y = float(m["x"]) * self.size[0], float(m["y"]) * self.size[1]
        action = m["action"]
        at: dict[str, Any] = {"x": x, "y": y, "modifiers": int(m.get("modifiers") or 0)}
        if action == "wheel":
            at |= {"type": "mouseWheel", "deltaX": m.get("dx") or 0, "deltaY": m.get("dy") or 0}
        else:
            button = {0: "left", 1: "middle", 2: "right"}.get(m.get("button") or 0, "left")
            held = int(m.get("buttons") or 0)
            if action == "down" and button == "left":
                found, self._list_frame = await self._list(tab, x, y)
                if found:
                    found["x"] /= self.size[0]
                    found["y"] /= self.size[1]
                    found["width"] /= self.size[0]
                    self.reply({"type": "list", **found})
                    return
            at |= {
                "type": {"down": "mousePressed", "up": "mouseReleased"}.get(action, "mouseMoved"),
                "button": button if action != "move" or held else "none",
                "buttons": held,
                "clickCount": int(m.get("clicks") or 1) if action != "move" else 0,
            }
        await self.chat.watch(tab, self.chat.send(tab, "Input.dispatchMouseEvent", **at))
