"""What browser_save makes of downloads, in any order: a made-up browser reports files from tabs and
pop-ups while a call clicks and saves, the user uses the pane, and other files take names. The rest
is the app's own code. Every order comes from a seed: DOWNLOAD_SEEDS="1000-5000" runs others."""

from __future__ import annotations

import asyncio
import os
import random
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from yudus_chat.browser.session import Browsers, Tab, Viewer
from yudus_chat.routes.browser import _file
from yudus_chat.tools import browser as tool
from yudus_chat.tools import files as ft
from yudus_chat.tools.registry import CallRunner, ToolContext

FIRST, _, LAST = os.environ.get("DOWNLOAD_SEEDS", "0-300").partition("-")
PARTS = 6


class Cdp:
    """A browser that agrees to everything."""

    def __init__(self) -> None:
        self.closed = asyncio.Event()

    async def send(self, *_: Any, **__: Any) -> dict[str, Any]:
        return {}


class World:
    def __init__(self, seed: int, tmp: Path) -> None:
        self.rng = random.Random(seed)
        self.work = tmp / "work"
        self.work.mkdir()
        self.browsers = Browsers(tmp / "data", guard=False)
        self.browsers.held.mkdir(parents=True)
        self.browsers.cdp = Cdp()  # type: ignore[assignment]
        self.chat = self.browsers.of("c")
        self.chat.has_folder = True
        self.chat.tabs = [Tab("A", "sA", frame="A"), Tab("B", "sB", frame="B")]
        self.chat.tab = self.chat.tabs[0]
        self.viewer = Viewer(self.chat, self.hears)
        self.told: list[dict[str, Any]] = []
        self.events: list[list[Callable[[], Any]]] = []  # each list in its order
        self.names: dict[str, str] = {}  # every file offered: id → name
        self.own: list[str] = []  # those that the click brings
        self.taken: set[str] = set()  # saved or removed by the user
        self.lost: set[str] = set()
        self.clicks = self.collisions = 0
        self.mine: set[Path] = set()
        self.log: list[str] = []

    async def hears(self, message: Any) -> None:
        pass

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
        def opens() -> None:
            self.log.append(f"{name} opened by {opener}")
            # Known as the browser says it; that it becomes a tab too is another matter.
            self.browsers._popups[name] = self.chat
            self.browsers.openers[name] = opener

        return opens

    async def user(self) -> None:
        """The user saves or removes a file in the pane."""
        ready = [d for d in self.chat.downloads if d.ready]
        if not ready:
            return
        d = self.rng.choice(ready)
        kind = self.rng.choice(["save_file", "drop_file"])
        self.log.append(f"user: {kind} {d.id}")
        self.taken.add(d.id)
        folder = self.work.parent / "elsewhere"
        folder.mkdir(exist_ok=True)
        await _file(self.viewer, {"type": kind, "id": d.id, "folder": ""}, str(folder), None)

    async def pause(self, _: float = 0) -> None:
        """Time passes: maybe something happens."""
        while self.events and self.rng.random() < 0.5:
            line = self.rng.choice(self.events)
            done = line.pop(0)()
            if not line:
                self.events.remove(line)
            if asyncio.iscoroutine(done):
                await done
        await asyncio.sleep(0)

    async def rest(self) -> None:
        while self.events:
            await self.pause()
        while self.browsers._tasks:
            await asyncio.gather(*self.browsers._tasks)
            await asyncio.sleep(0)  # tasks that have ended are only taken off then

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
        name = lambda: rng.choice(["made.csv", "data.csv", "x.pdf"])  # noqa: E731
        self.popup("old", "A")()  # opened by the page before the call
        for _ in range(rng.randrange(3)):  # these have nothing to do with the click
            where = rng.choice(["B", "old", "Bpop"])
            before = [self.popup("Bpop", "B")] if where == "Bpop" else []
            self.events.append([*before, *self.file(where, name(), breaks=rng.random() < 0.15)])
        self.answers: list[list[Any]] = []
        for n in range(rng.choice([0, 1, 1, 1, 1, 2])):
            breaks = rng.random() < 0.1
            if rng.random() < 0.4:
                opens = [self.popup(f"new{n}", "A")]
                if rng.random() < 0.3:
                    opens.append(self.popup(f"newer{n}", f"new{n}"))
                frame = f"new{n}" if len(opens) == 1 else f"newer{n}"
                self.answers.append([*opens, *self.file(frame, name(), True, breaks)])
            else:
                self.answers.append(self.file("A", name(), True, breaks))
        if rng.random() < 0.3:
            self.events.append([self.user])
        self.collisions = rng.choice([0, 0, 0, 1, 3, 19, 20, 60])
        return rng.choice(["click", "click", "offer"])


async def one_order(w: World, patch: pytest.MonkeyPatch) -> None:
    rng = w.rng
    what = w.plan()

    async def start() -> Any:
        return w.browsers.cdp

    async def target(*_: Any) -> dict[str, Any]:
        same = dict.fromkeys(tool._SAME, "")
        return {**same, "link": "", "kind": "button", "name": "Export", "disabled": False}

    async def nothing(*_: Any, before: list[str] | None = None) -> str:
        return " ".join(before or [])

    real, loop_thread = ft.put_in_place, threading.get_ident()

    def write(path: Path, *args: Any, **kw: Any) -> None:
        if path.parent == w.work and w.collisions:
            w.collisions -= 1
            assert not path.exists() and threading.get_ident() != loop_thread
            path.write_text("mine")
            w.mine.add(path)
        real(path, *args, **kw)

    patch.setattr(w.browsers, "start", start)
    patch.setattr(tool, "_target", target)
    patch.setattr(tool, "_named", lambda _: "button “Export”")
    patch.setattr(tool, "_do", w.click)
    patch.setattr(tool, "_pause", w.pause)
    patch.setattr(tool, "_whole", nothing)
    patch.setattr(w.chat, "settle", nothing)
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

    saved: set[str] = set()
    if what == "click":
        await w.pause()
        said = await save({"ref": 1, **rng.choice([{}, {"path": "report.csv"}])})
        assert w.clicks == 1, "clicked more than once"
        check(said, w.own, {})
        good = [i for i in w.own if i not in w.lost | w.taken]
        if len(w.own) == 1 and good and not w.mine:
            assert said.ok, "the file came and wasn't saved"
        if not w.own:
            assert "no file came" in said.text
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
    begun = {i for i in w.names if any(line.startswith(f"{i} begins") for line in w.log)}
    left = begun - saved - w.taken - w.lost
    assert {d.id for d in w.chat.downloads} == left, "an offer was lost, or stayed"
    w.collisions = 0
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
