"""What browser_save makes of downloads, in any order: a made-up browser reports files from tabs and
pop-ups, which become tabs sooner or later, while a call clicks, waits and saves, the user saves and
removes files in the pane, also in the middle of a write, other chats run things in the folder, and
other files take names. The rest is the app's own code. Every order comes from a seed:
DOWNLOAD_SEEDS="1000-5000" runs others."""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from yudus_chat import workspace
from yudus_chat.browser.session import BrowserError, Browsers, Tab, Viewer
from yudus_chat.routes.browser import _file
from yudus_chat.tools import browser as tool
from yudus_chat.tools import files as ft
from yudus_chat.tools.registry import CallRunner, ToolContext

FIRST, _, LAST = os.environ.get("DOWNLOAD_SEEDS", "0-300").partition("-")
PARTS = 6


class Cdp:
    """A browser that agrees to everything. When it lets a tab be used is an event of its own."""

    def __init__(self, world: World) -> None:
        self.closed = asyncio.Event()
        self.world = world

    async def send(self, method: str, *_: Any, **params: Any) -> dict[str, Any]:
        if method == "Target.attachToTarget":
            name, gate = params["targetId"], asyncio.Event()

            def attached() -> None:
                self.world.log.append(f"{name} is a tab")
                gate.set()

            self.world.events.append([attached])
            await gate.wait()
            return {"sessionId": f"s{name}"}
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "", "url": "http://a/"}}}
        if method == "Target.getTargetInfo":
            return {"targetInfo": {}}
        if method == "Browser.cancelDownload":
            self.world.cancelled.add(params["guid"])
        return {}


class World:
    def __init__(self, seed: int, tmp: Path) -> None:
        self.rng = random.Random(seed)
        self.pace = self.rng.choice([0.25, 0.5])
        self.work = tmp / "work"
        self.elsewhere = tmp / "elsewhere"  # where the user's chat works
        self.work.mkdir()
        self.elsewhere.mkdir()
        self.claim = workspace.claim
        self.runs: set[asyncio.Task[None]] = set()  # of other chats
        self.browsers = Browsers(tmp / "data", guard=False)
        self.browsers.held.mkdir(parents=True)
        self.browsers.cdp = Cdp(self)  # type: ignore[assignment]
        self.chat = self.browsers.of("c")
        self.chat.has_folder = True
        self.chat.tabs = [Tab("A", "sA", frame="A"), Tab("B", "sB", frame="B")]
        self.chat.tab = self.chat.tabs[0]
        self.viewer = Viewer(self.chat, self.hears)
        self.told: list[dict[str, Any]] = []
        self.events: list[list[Callable[[], Any]]] = []  # each list in its order
        self.names: dict[str, str] = {}  # every file offered: id → name
        self.own: list[str] = []  # those that the click brings
        self.saves: list[str] = []  # saved by the user
        self.removed: set[str] = set()  # by the user
        self.strays: set[str] = set()  # from tabs that nobody knows
        self.cancelled: set[str] = set()
        self.openers: dict[str, str] = {}
        self.pane: asyncio.Task[None] | None = None  # the user's save that is running
        self.held = asyncio.Event()  # it got to a point in its write, or ended
        self.lost: set[str] = set()
        self.began = False  # the model's write, which may try several names
        self.others: set[str] = set()  # what waited when a call ran
        self.wrong: list[str] = []  # seen where an error would be the call's own
        self.clicks = self.collisions = 0
        self.waited = 0  # how often the call looked again
        self.mine: set[Path] = set()
        self.log: list[str] = []

    async def hears(self, message: Any) -> None:
        pass

    @property
    def taken(self) -> set[str]:
        return {*self.saves, *self.removed}

    def when(self, what: str) -> int:
        """When something was last logged; -1: never."""
        return max((i for i, line in enumerate(self.log) if line.startswith(what)), default=-1)

    def event(self, method: str, **params: Any) -> None:
        self.browsers._event(method, params, None)

    def file(self, frame: str, name: str, own: bool = False, breaks: bool = False) -> list[Any]:
        """A download from its start to its end."""
        number = f"d{len(self.names)}"
        self.names[number] = name
        if own:
            self.own.append(number)

        def begin() -> None:
            self.log.append(f"{number} begins in {frame}")
            self.event(
                "Browser.downloadWillBegin", guid=number, frameId=frame, suggestedFilename=name
            )

        def end() -> None:
            self.log.append(f"{number} {'breaks' if breaks else 'ends'}")
            if breaks:
                self.lost.add(number)
            else:
                (self.browsers.held / number).write_text(number)
            state = "canceled" if breaks else "completed"
            self.event("Browser.downloadProgress", guid=number, receivedBytes=2, state=state)

        return [begin, end]

    def popup(self, name: str, opener: str) -> Callable[[], None]:
        self.openers[name] = opener

        def opens() -> None:
            self.log.append(f"{name} opened by {opener}")
            info = {"targetId": name, "type": "page", "openerId": opener}
            self.event("Target.targetCreated", targetInfo=info)

        return opens

    async def user(self) -> None:
        """The user saves or removes a file in the pane."""
        ready = [d for d in self.chat.downloads if d.ready]
        if not ready or self.pane is not None:  # the pane sends one thing after the other
            if any(line != [self.user] for line in self.events):  # a file may still come
                self.events.append([self.user])
            return
        d = self.rng.choice([d for d in ready if d.taken] or ready)
        kind = self.rng.choice(["save_file", "drop_file"])
        self.log.append(f"user: {kind} {d.id}")
        busy = d.taken

        async def does() -> None:
            what = {"type": kind, "id": d.id, "folder": ""}
            try:
                await _file(self.viewer, what, str(self.elsewhere), None)
                if busy:
                    self.wrong.append("taken from under the model")
                if kind == "save_file":
                    if not d.dropped:
                        self.saves.append(d.id)
                else:
                    self.removed.add(d.id)
                self.log.append(f"user: done with {d.id}")
            except BrowserError as exc:
                self.log.append(f"user: {exc}")
            finally:
                self.pane = None
                self.held.set()

        self.held.clear()
        self.pane = asyncio.create_task(does())
        await self.held.wait()

    def hold(self) -> None:
        """In the thread of the user's save: it goes on when an event says so."""
        go = threading.Event()

        async def goes_on() -> None:
            self.held.clear()
            go.set()
            await self.held.wait()

        def here() -> None:
            self.events.append([goes_on])
            self.held.set()

        self.loop.call_soon_threadsafe(here)
        assert go.wait(20)

    async def waits(self, _: float) -> None:
        self.waited += 1
        await self.pause()

    async def pause(self, _: float = 0) -> None:
        """Time passes: maybe something happens."""
        if self.pane is not None and asyncio.current_task() is self.pane:
            self.held.set()  # the user's save waits for the model's: this isn't its turn
            await asyncio.sleep(0)
            return
        while self.events and self.rng.random() < self.pace:
            line = self.rng.choice(self.events)
            done = line.pop(0)()
            if not line:
                self.events.remove(line)
            if asyncio.iscoroutine(done):
                await done
        await asyncio.sleep(0)

    def run(self) -> list[Any]:
        """Another chat runs something in the folders: it takes all that is new for its own."""
        end = asyncio.Event()

        def files() -> set[Path]:
            return {p for d in (self.work, self.elsewhere) for p in d.iterdir()}

        async def runs() -> None:
            async with self.claim(self.work.parent, alone=True):
                self.log.append("a run begins")
                before = files()
                await end.wait()
                if files() != before:
                    self.wrong.append("a run got files that aren't its own")
                self.log.append("a run ends")

        def begin() -> None:
            task = asyncio.create_task(runs())
            self.runs.add(task)
            task.add_done_callback(self.runs.discard)

        return [begin, *[lambda: None] * self.rng.choice([1, 4, 8]), end.set]

    async def rest(self) -> None:
        while self.events or self.browsers._tasks or self.pane or self.runs:
            await self.pause()

    async def click(self, _browser: Any, step: dict[str, Any], *_: Any) -> str:
        step["sent"] = True
        self.clicks += 1
        self.log.append("click")
        if self.clicks > 1:
            return "Click"
        self.events += self.answers
        return "Click"

    def plan(self) -> str:
        """What will happen. Says what the call is for."""
        rng = self.rng
        self.loop = asyncio.get_running_loop()
        name = lambda: rng.choice(["made.csv", "data.csv", "x.pdf"])  # noqa: E731
        self.popup("old", "A")()  # opened by the page before the call
        for _ in range(rng.randrange(3)):  # these have nothing to do with the click
            where = rng.choice(["B", "old", "Bpop", "older", "stray"])
            opener = {"Bpop": "B", "older": "old", "stray": "nobody"}.get(where)
            before = [self.popup(where, opener)] if opener else []
            if where == "stray":
                self.strays.add(f"d{len(self.names)}")
            self.events.append([*before, *self.file(where, name(), breaks=rng.random() < 0.15)])
        self.answers: list[list[Any]] = []
        for n in range(rng.choice([0, 1, 1, 1, 2, 2])):
            breaks = rng.random() < 0.1
            if rng.random() < 0.4:
                opens = [self.popup(f"new{n}", "A")]
                if rng.random() < 0.3:
                    opens.append(self.popup(f"newer{n}", f"new{n}"))
                frame = f"new{n}" if len(opens) == 1 else f"newer{n}"
                self.answers.append([*opens, *self.file(frame, name(), True, breaks)])
            else:
                self.answers.append(self.file("A", name(), True, breaks))
        if rng.random() < 0.5:
            self.events.append([self.user] * rng.choice([1, 1, 2, 3]))
        for _ in range(rng.choice([0, 0, 1, 2])):
            self.events.append(self.run())
        self.full = rng.random() < 0.15  # the disk, once
        self.collisions = rng.choice([0, 0, 0, 1, 3, 19, 20, 60])
        return rng.choice(["click", "click", "offer", "wait"])


async def one_order(w: World, patch: pytest.MonkeyPatch) -> None:
    rng = w.rng
    what = w.plan()

    async def start() -> Any:
        w.log.append("runs")
        w.others = {d.id for d in w.chat.downloads}
        return w.browsers.cdp

    async def target(*_: Any) -> dict[str, Any]:
        same = dict.fromkeys(tool._SAME, "")
        return {**same, "link": "", "kind": "button", "name": "Export", "disabled": False}

    async def nothing(*_: Any, before: list[str] | None = None) -> str:
        return " ".join(before or [])

    real, loop_thread = ft.put_in_place, threading.get_ident()

    def write(path: Path, *args: Any, **kw: Any) -> None:
        if path.parent != w.work:  # the user's
            w.hold()
            if w.full:
                w.full = False
                raise OSError("The disk is full")
            real(path, *args, **kw)
            w.hold()
            return
        mine = {d.id for d in w.chat.downloads} & set(w.own)
        if what == "click" and w.clicks and first and not w.began and len(mine) > 1:
            w.wrong.append("it guessed")
        waits = what == "wait" and first and not w.began and not w.others
        if waits and sum(came_from_page(d.id) for d in w.chat.downloads) > 1:
            w.wrong.append("it guessed")
        w.began = True
        meanwhile()
        if w.collisions:
            w.collisions -= 1
            assert not path.exists() and threading.get_ident() != loop_thread
            path.write_text("mine")
            w.mine.add(path)
        real(path, *args, **kw)
        meanwhile()

    def meanwhile() -> None:
        """Things happen in the middle of the model's write too."""
        what = w.user() if rng.random() < 0.15 else w.pause()
        asyncio.run_coroutine_threadsafe(what, w.loop).result(20)

    patch.setattr(w.browsers, "start", start)
    patch.setattr(tool, "CALM", rng.choice([1, 3, 20]))
    patch.setattr(w.chat, "pick", nothing)  # the user stays in tab A
    patch.setattr(tool, "_target", target)
    patch.setattr(tool, "_named", lambda _: "button “Export”")
    patch.setattr(tool, "_do", w.click)
    patch.setattr(tool, "_pause", w.waits)
    patch.setattr(tool, "_whole", nothing)
    patch.setattr(w.chat, "settle", nothing)

    @contextlib.asynccontextmanager
    async def claim(*args: Any, **kw: Any) -> Any:
        """Things go on happening while the model waits for the folder."""
        for _ in range(rng.choice([1, 6])):
            await w.pause()
        held = w.claim(*args, **kw)
        entered = asyncio.ensure_future(held.__aenter__())
        while not entered.done():
            await w.pause()
        await entered
        try:
            yield
        finally:
            await held.__aexit__(None, None, None)

    patch.setattr(workspace, "claim", claim)
    patch.setattr(ft, "put_in_place", write)
    ctx = ToolContext(http=None, settings={}, browser=w.chat)  # type: ignore[arg-type]
    ctx.work_dir = w.work

    async def approve(*_: Any) -> bool:
        await w.pause()
        return True

    async def save(args: dict[str, Any]) -> Any:
        w.log.append(f"save {args}")
        runner = CallRunner(tool.TOOLS, ctx, approve)
        if rng.random() < 0.3:  # it may run without asking
            runner = CallRunner([unasked(t) for t in tool.TOOLS], ctx, approve)
        said = (await runner.run("a", "browser_save", args)).result
        w.log.append(f"→ {said.ok}: {said.text}")
        return said

    def files() -> dict[Path, str]:
        return {p: p.read_text() for p in w.work.iterdir()}

    def check(said: Any, meant: list[str], before: dict[Path, str]) -> None:
        new = {p: t for p, t in files().items() if p not in before and p not in w.mine}
        assert all(p.read_text() == "mine" for p in w.mine), "a file of the user was changed"
        assert len(new) == (1 if said.ok else 0), "what it says isn't what it did"
        if said.ok:
            [(path, content)] = new.items()
            assert content in meant, "another file was saved"
            assert said.meta["path"] == path.name and w.names[content] in said.text
            saved.add(content)
        assert "kept changing" not in said.text

    def came_from_page(i: str) -> bool:
        """Whether a file is from tab A, or a tab opened through it after the call ran."""
        [line] = [line for line in w.log if line.startswith(f"{i} begins")]
        at, runs = line.split()[-1], w.when("runs")
        while at != "A":
            if at not in w.openers or w.when(f"{at} opened") < runs:
                return False
            at = w.openers[at]
        return w.when(f"{i} begins") > runs

    saved: set[str] = set()
    first = True  # the call that clicks
    if what == "click":
        await w.pause()
        said = await save({"ref": 1, **rng.choice([{}, {"path": "report.csv"}])})
        assert w.clicks == 1, "clicked more than once"
        check(said, w.own, {})
        good = [i for i in w.own if i not in w.lost | w.taken]
        if len(w.own) == 1 and good and not w.mine and not said.ok:
            # It doesn't wait for ever, but for 10 seconds at least.
            assert w.when(f"{good[0]} begins") < 0, "the file came and wasn't saved"
            assert w.waited >= 100, "it gave up too soon"
        if not w.own:
            assert "no file came" in said.text
        if said.ok:  # files that came too late to choose from
            first = False
            told = said.text + "\n".join(tool._head(w.chat))
            await w.rest()
            told += "\n".join(tool._head(w.chat))
            left = [d for d in w.chat.downloads if d.id in w.own]
            assert told.count("maybe from the same click") >= len(left), "not told of another"
            assert all(repr(d.name) in told for d in left)
    elif what == "wait":
        w.events += [line for line in w.answers if rng.random() < 0.7]
        await w.pause()
        said = await save(rng.choice([{}, {"path": "report.csv"}]))
        check(said, list(w.names), {})
        if said.ok:
            [i] = saved
            alone = w.others == {i}  # the only one that waited, which the user agreed to
            assert alone or came_from_page(i), "saved what another tab offered"
        elif w.when("runs") >= 0 and not w.others and not w.mine:
            begun = [i for i in w.names if w.when(f"{i} begins") >= 0 and came_from_page(i)]
            good = [i for i in begun if i not in w.lost | w.taken]
            assert len(begun) != 1 or not good, "the file came and wasn't saved"
        assert not w.clicks
    else:
        w.events += [line for line in w.answers if rng.random() < 0.7]
        await w.pause()
        if waiting := list(w.chat.downloads):
            d = rng.choice(waiting)
            alike = [i for i, name in w.names.items() if name == d.name]
            said = await save({"offer": d.name})
            check(said, alike, {})
        assert not w.clicks
    # Whatever nobody took is still there, and can be saved by its name.
    await w.rest()
    assert not w.wrong
    begun = {i for i in w.names if any(line.startswith(f"{i} begins") for line in w.log)}
    left = begun - saved - w.taken - w.lost - w.strays
    assert w.strays & begun == w.cancelled, "a file of an unknown tab was kept"
    assert not saved & w.taken and len(w.saves) == len(set(w.saves)), "saved twice"
    kept = [p.read_text() for p in w.elsewhere.iterdir()]
    assert sorted(kept) == sorted(w.saves), "what the pane says isn't what it did"
    assert {d.id for d in w.chat.downloads} == left, "an offer was lost, or stayed"
    w.collisions = 0
    first = False
    for i in sorted(left):
        before = files()
        same = [j for j in left - saved if w.names[j] == w.names[i]]
        said = await save({"offer": w.names[i]})
        assert said.ok == (len(same) == 1), "which file is meant was guessed, or not seen"
        check(said, [i], before)
    assert w.clicks <= 1


def unasked(t: Any) -> Any:
    """The tool, as the user lets it run without asking."""
    return replace(t, needs_approval=False)


@pytest.mark.parametrize("part", range(PARTS))
async def test_a_call_saves_its_own_file_in_any_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, part: int
) -> None:
    for seed in range(int(FIRST) + part, int(LAST), PARTS):
        tmp = tmp_path / str(seed)
        tmp.mkdir()
        w = World(seed, tmp)
        with monkeypatch.context() as patch:
            try:
                await asyncio.wait_for(one_order(w, patch), 20)
            except (AssertionError, TimeoutError) as exc:
                raise AssertionError("\n".join([f"seed {seed}: {exc!r}", *w.log])) from exc
