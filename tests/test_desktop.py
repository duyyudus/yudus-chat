"""M6: desktop shell pieces that don't need a real window."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from yudus_chat import desktop, main
from yudus_chat.tools import run_python

SCREEN = SimpleNamespace(x=0, y=0, width=1920, height=1080)


def test_window_state_defaults_when_missing(tmp_path: Path) -> None:
    state = desktop.load_window_state(tmp_path, [SCREEN])
    assert state == {"width": 1280, "height": 840, "x": None, "y": None, "maximized": False}


def test_window_state_round_trip(tmp_path: Path) -> None:
    saved = {"width": 1000, "height": 700, "x": 50, "y": 60, "maximized": True}
    desktop.save_window_state(tmp_path, saved)
    assert desktop.load_window_state(tmp_path, [SCREEN]) == saved


def test_window_state_drops_offscreen_position_and_tiny_sizes(tmp_path: Path) -> None:
    (tmp_path / "window.json").write_text(
        json.dumps({"width": 100, "height": 50, "x": 5000, "y": 40}), "utf-8"
    )
    state = desktop.load_window_state(tmp_path, [SCREEN])
    assert (state["width"], state["height"]) == desktop.MIN_SIZE
    assert state["x"] is None and state["y"] is None


def test_window_state_ignores_garbage(tmp_path: Path) -> None:
    (tmp_path / "window.json").write_text('["no"]', "utf-8")
    assert desktop.load_window_state(tmp_path)["width"] == 1280
    (tmp_path / "window.json").write_text('{"width": "wide", "maximized": 1}', "utf-8")
    state = desktop.load_window_state(tmp_path)
    assert state["width"] == 1280 and state["maximized"] is False


def test_tracker_keeps_normal_bounds_while_maximized() -> None:
    win = SimpleNamespace(width=900, height=600, x=10, y=20)
    t = desktop.WindowTracker({"width": 800, "height": 500, "x": 0, "y": 0})
    t._bounds(win, size=(900, 600), pos=(10, 20))
    t._on_maximized()
    win.width, win.height, win.x, win.y = 1920, 1040, -8, -8
    t._bounds(win, size=(1920, 1040), pos=(-8, -8))
    assert t.snapshot() == {"width": 900, "height": 600, "x": 10, "y": 20, "maximized": True}
    # Minimize then restore: still maximized. Restore again: back to normal.
    t._on_minimized()
    t._on_restored()
    assert t.snapshot()["maximized"] is True
    t._on_restored()
    assert t.snapshot()["maximized"] is False


class FakeWindow:
    def __init__(self, answer: str | None) -> None:
        self.answer = answer
        self.asked: dict = {}

    def create_file_dialog(self, kind, save_filename="", file_types=()):
        self.asked = {"kind": kind, "name": save_filename, "types": file_types}
        return self.answer


def test_save_text_writes_where_the_user_chose(tmp_path: Path) -> None:
    target = tmp_path / "out.md"
    api = desktop.DesktopApi("http://127.0.0.1:1")
    api._window = FakeWindow(str(target))
    assert api.save_text("../evil/Chat.md", "# Hi\n") == str(target)
    assert target.read_text("utf-8") == "# Hi\n"
    assert api._window.asked["name"] == "Chat.md"  # only the file name is suggested
    assert api._window.asked["types"][0] == "MD files (*.md)"


def test_save_cancelled_writes_nothing(tmp_path: Path) -> None:
    api = desktop.DesktopApi("http://127.0.0.1:1")
    api._window = FakeWindow(None)
    assert api.save_text("a.md", "x") is None
    assert list(tmp_path.iterdir()) == []


def test_pick_file(tmp_path: Path, monkeypatch) -> None:
    asked: list[tuple[object, str]] = []
    answers = iter([("C:/a.txt",), None])

    def dialog(kind: object, directory: str) -> object:
        asked.append((kind, directory))
        return next(answers)

    opens = SimpleNamespace(FileDialog=SimpleNamespace(OPEN="open"))
    monkeypatch.setitem(sys.modules, "webview", opens)
    api = desktop.DesktopApi("http://x")
    api._window = SimpleNamespace(create_file_dialog=dialog)
    assert api.pick_file(str(tmp_path)) == "C:/a.txt"
    assert api.pick_file(str(tmp_path / "gone")) is None
    assert asked == [("open", str(tmp_path)), ("open", "")]


@pytest.mark.skipif(sys.platform != "win32", reason="the taskbar is flashed on Windows only")
def test_attention_flashes_unless_in_front(monkeypatch) -> None:
    import ctypes

    native = SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: 7))
    flashed, front = [], [7]
    user32 = ctypes.windll.user32
    monkeypatch.setattr(user32, "GetForegroundWindow", lambda: front[0])
    monkeypatch.setattr(user32, "FlashWindowEx", flashed.append)
    api = desktop.DesktopApi("http://127.0.0.1:1")
    api.attention()  # no window yet
    api._window = FakeWindow(None)
    api._window.native = native
    api.attention()
    assert flashed == []
    front[0] = 8
    api.attention()
    assert len(flashed) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="the zoom is read on Windows only")
def test_zoom_is_read_and_reset_on_the_window_thread(monkeypatch) -> None:
    class Func:
        def __class_getitem__(cls, _):
            return lambda fn: fn

    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Func=Func, Object=object))
    invoked = []
    view = SimpleNamespace(ZoomFactor=1.25)

    def invoke(fn):
        invoked.append(fn)
        return fn()

    api = desktop.DesktopApi("http://127.0.0.1:1")
    assert api.zoom() is None  # no window yet
    api._window = FakeWindow(None)
    api._window.native = SimpleNamespace(webview=view, Invoke=invoke)
    assert api.zoom() == 1.25
    assert api.reset_zoom() == 1.0
    assert view.ZoomFactor == 1.0
    assert len(invoked) == 2

    # pywebview turns off the browser's own Ctrl and +, - and 0, so the page asks for steps.
    assert [api.step_zoom(True) for _ in range(2)] == [1.1, 1.25]
    assert [api.step_zoom(False) for _ in range(3)] == [1.1, 1.0, 0.9]
    view.ZoomFactor = 1.2000000476837158  # between two steps, as after Ctrl and the wheel
    assert api.step_zoom(True) == 1.25
    view.ZoomFactor = 5.0
    assert api.step_zoom(True) == 5.0
    view.ZoomFactor = 0.25
    assert api.step_zoom(False) == 0.25


def test_save_url_only_takes_api_paths() -> None:
    api = desktop.DesktopApi("http://127.0.0.1:1")
    api._window = FakeWindow("unused")
    for bad in ("https://example.com/x", "/assets/a.js", "/api/../secret", "//evil/api/"):
        with pytest.raises(ValueError):
            api.save_url("x.json", bad)


def test_save_url_downloads_from_the_backend(tmp_path: Path) -> None:
    app = main.create_app(static_dir=None)
    server, thread, base = desktop.start_server(app, "127.0.0.1", 0)
    try:
        assert desktop._is_yudus(base)
        target = tmp_path / "backup.json"
        api = desktop.DesktopApi(base)
        api._window = FakeWindow(str(target))
        assert api.save_url("backup.json", "/api/export") == str(target)
        data = json.loads(target.read_text("utf-8"))
        assert "chats" in data
        assert not (tmp_path / "backup.json.part").exists()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not desktop._is_yudus(base)


def test_start_server_falls_back_to_a_free_port() -> None:
    first = desktop._bind("127.0.0.1", 0)
    assert first is not None
    busy = first.getsockname()[1]
    first.listen()
    try:
        server, thread, base = desktop.start_server(
            main.create_app(static_dir=None), "127.0.0.1", busy
        )
        try:
            assert not base.endswith(f":{busy}")
            assert desktop._is_yudus(base)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    finally:
        first.close()


def test_cli_app_flag_opens_the_window(tmp_path: Path, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(desktop, "run", lambda *a, **k: calls.append((a, k)))
    main.cli(["--app", "--port", "9999", "--data-dir", str(tmp_path)])
    (_factory, host, port, data_dir), kw = calls[0]
    assert (host, port, data_dir, kw) == (
        "127.0.0.1",
        9999,
        tmp_path,
        {"debug": False, "token": None},
    )


def test_cli_windowed_default_and_browser_override(tmp_path: Path, monkeypatch) -> None:
    calls, served = [], []
    monkeypatch.setattr(desktop, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **k: served.append(k))
    main.cli(["--data-dir", str(tmp_path)], default_app=True)
    main.cli(["--browser", "--data-dir", str(tmp_path)], default_app=True)
    assert len(calls) == 1
    assert served == [{"host": "127.0.0.1", "port": 8765, "log_level": "warning"}]


def test_no_console_streams_go_to_a_log(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    main._ensure_streams(tmp_path)
    print("hello log")
    sys.stdout.flush()
    stream = sys.stdout
    monkeypatch.undo()
    stream.close()
    assert "hello log" in (tmp_path / "yudus-chat.log").read_text("utf-8")


def test_frozen_run_python_uses_an_installed_python(monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    found = run_python._base_python()
    # This machine has Python (it runs the tests); the frozen exe itself is never used.
    assert found is None or Path(found).is_file()
    monkeypatch.setattr(run_python.shutil, "which", lambda name: None)
    assert run_python._base_python() is None
    ok, log = run_python.create_env(Path("unused"))
    assert not ok and "needs Python 3 or uv" in log


def test_tracker_captures_bounds_at_close() -> None:
    t = desktop.WindowTracker(desktop.load_window_state(Path("missing-dir")))
    t.capture(SimpleNamespace(width=1280, height=840, x=320, y=110))
    assert t.snapshot() == {"width": 1280, "height": 840, "x": 320, "y": 110, "maximized": False}
