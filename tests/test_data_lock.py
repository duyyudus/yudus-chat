"""One running app per data folder."""

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from yudus_chat import data_lock, desktop, main
from yudus_chat.data_lock import DataLock


def test_lock_is_exclusive_and_tells_the_address(tmp_path: Path) -> None:
    first, second = DataLock(tmp_path), DataLock(tmp_path)
    assert first.acquire()
    first.set_url("http://127.0.0.1:1234")
    assert not second.acquire()
    assert second.running_url(0) == "http://127.0.0.1:1234"
    first.release()
    assert second.acquire()
    assert second.running_url(0) is None  # not the last run's address
    second.release()


def test_lock_goes_away_when_the_process_is_killed(tmp_path: Path) -> None:
    code = (
        "import sys, time; from pathlib import Path; from yudus_chat.data_lock import DataLock\n"
        "lock = DataLock(Path(sys.argv[1])); print(lock.acquire(), flush=True); time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE)
    try:
        assert proc.stdout and proc.stdout.readline().strip() == b"True"
        assert not DataLock(tmp_path).acquire()
    finally:
        proc.kill()
        proc.communicate()
    lock = DataLock(tmp_path)
    assert lock.acquire()
    lock.release()


def test_lock_that_the_drive_does_not_support_is_not_fatal(tmp_path: Path, monkeypatch) -> None:
    def unsupported(fd: int) -> None:
        raise OSError(95, "Operation not supported")

    monkeypatch.setattr(data_lock, "_lock", unsupported)
    lock = DataLock(tmp_path)
    assert lock.acquire()
    lock.release()


def test_second_browser_mode_stops_or_opens_the_first(tmp_path: Path, monkeypatch, capsys) -> None:
    import webbrowser

    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(main.uvicorn, "run", lambda *a, **k: pytest.fail("started a second app"))
    first = DataLock(tmp_path)
    assert first.acquire()
    first.set_url("http://127.0.0.1:8765")
    try:
        with pytest.raises(SystemExit, match=r"Open http://127\.0\.0\.1:8765, close it, or use"):
            main.cli(["--port", "9999", "--data-dir", str(tmp_path)])
        main.cli(["--port", "9999", "--open", "--data-dir", str(tmp_path)])
        assert opened == ["http://127.0.0.1:8765"]
        assert "already running" in capsys.readouterr().err
    finally:
        first.release()


def test_window_uses_the_running_app_on_any_port(tmp_path: Path) -> None:
    def factory() -> object:
        return main.create_app(static_dir=None, data_dir=tmp_path)

    first = desktop.open_backend(factory, "127.0.0.1", 0, tmp_path)
    try:
        second = desktop.open_backend(factory, "127.0.0.1", 0, tmp_path)
        assert second.base_url == first.base_url and second.server is None
        second.stop()  # closing the second window leaves the first running
        assert desktop._is_yudus(first.base_url)
        other = tmp_path / "other"
        other.mkdir()
        third = desktop.open_backend(factory, "127.0.0.1", 0, other)
        assert third.base_url != first.base_url  # another data folder is another app
        third.stop()
    finally:
        first.stop()
    assert DataLock(tmp_path).acquire()


def test_window_takes_over_when_the_app_it_used_is_closed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(desktop, "WATCH_INTERVAL", 0.05)

    def open_one(port: int) -> desktop.Backend:
        return desktop.open_backend(
            lambda: main.create_app(static_dir=None, data_dir=tmp_path), "127.0.0.1", port, tmp_path
        )

    first = open_one(0)
    changes: list[tuple[int, str]] = []
    changed = threading.Event()
    keepers = []
    try:
        for i in range(2):  # two more windows on the first one's server
            keeper = desktop.BackendKeeper(
                open_one(0),
                open_one,
                lambda url, i=i: (changes.append((i, url)), len(changes) == 2 and changed.set()),
                tmp_path,
            )
            assert keeper.backend.server is None
            keeper.start()
            keepers.append(keeper)
        time.sleep(0.3)
        assert changes == []  # nothing to do while it runs

        first.stop()
        assert changed.wait(30)
        # One of them has a server now, the other uses it; both load the page again, once.
        assert sorted(i for i, _ in changes) == [0, 1]
        assert len({k.backend.base_url for k in keepers}) == 1
        assert sorted(k.backend.server is None for k in keepers) == [False, True]
        assert desktop._is_yudus(keepers[0].backend.base_url)
        time.sleep(0.3)
        assert len(changes) == 2
    finally:
        first.stop()
        for k in sorted(keepers, key=lambda k: k.backend.server is not None):
            k.stop()
    assert DataLock(tmp_path).acquire()
