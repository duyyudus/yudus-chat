"""Database copies: before a schema upgrade, and daily."""

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yudus_chat import db, db_backups, main
from yudus_chat.chat_store import default_permissions


def add_chat(client: TestClient, title: str) -> str:
    return client.post("/api/chats", json={"title": title}).json()["id"]


def titles(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as c:
        return sorted(r[0] for r in c.execute("SELECT title FROM chats"))


def app(data_dir: Path) -> TestClient:
    return TestClient(main.create_app(static_dir=None, data_dir=data_dir))


def copies(data_dir: Path, pattern: str = "*") -> list[Path]:
    return sorted((data_dir / db_backups.FOLDER).glob(pattern))


@pytest.fixture
def no_daily(monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy at startup runs in the background: off where a test makes its own."""
    monkeypatch.setattr(db_backups.Backups, "start", lambda self: None)


def test_daily_copy_on_start_once_and_only_three(tmp_path: Path) -> None:
    with app(tmp_path):
        pass
    assert copies(tmp_path) == []  # no chats yet
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(db_backups.Backups, "start", lambda self: None)
        with app(tmp_path) as c:
            add_chat(c, "first")
    with app(tmp_path):
        pass
    (copy,) = copies(tmp_path)
    assert copy.name == f"daily-{date.today().isoformat()}.sqlite3"
    assert titles(copy) == ["first"]

    source = tmp_path / db.DB_FILENAME
    assert not db_backups.daily(source)  # today has one
    for i in range(1, 5):
        assert db_backups.daily(source, date.today() + timedelta(days=i))
    assert [p.name for p in copies(tmp_path)] == [
        f"daily-{(date.today() + timedelta(days=i)).isoformat()}.sqlite3" for i in (2, 3, 4)
    ]


def test_an_emptied_database_does_not_push_out_copies(tmp_path: Path, no_daily: None) -> None:
    with app(tmp_path) as c:
        add_chat(c, "keep me")
    source = tmp_path / db.DB_FILENAME
    assert db_backups.daily(source, date(2026, 1, 1))
    source.unlink()
    with app(tmp_path):  # a new, empty database
        pass
    assert not db_backups.daily(source, date(2026, 1, 2))
    (copy,) = copies(tmp_path)
    assert titles(copy) == ["keep me"]


def test_copy_before_an_upgrade_can_be_used_again(tmp_path: Path, monkeypatch) -> None:
    current = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", current[:3])
    with monkeypatch.context() as m:
        m.setattr(main, "ChatFiles", lambda d: None)  # that version had no chat folders
        with app(tmp_path):
            pass
    with closing(sqlite3.connect(tmp_path / db.DB_FILENAME)) as c, c:
        c.execute("INSERT INTO chats (id, title, created_at, updated_at) VALUES ('a','old','','')")
    assert copies(tmp_path) == []  # a new database needs no copy

    monkeypatch.setattr(db, "MIGRATIONS", current)
    with app(tmp_path):
        pass
    (copy,) = copies(tmp_path, "upgrade-*")
    assert copy.name.endswith("-v3.sqlite3")
    with closing(sqlite3.connect(copy)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 3
    with app(tmp_path):
        pass
    assert len(copies(tmp_path, "upgrade-*")) == 1  # nothing to upgrade any more

    # Restoring: the copy takes the database's place.
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / db.DB_FILENAME).write_bytes(copy.read_bytes())
    with app(restored) as c:
        assert [x["title"] for x in c.get("/api/chats").json()] == ["old"]


def test_files_and_browser_are_up_to_the_model_in_older_chats(tmp_path: Path, monkeypatch) -> None:
    current = db.MIGRATIONS
    step = next(i for i, sql in enumerate(current) if "'auto:' ||" in sql)
    monkeypatch.setattr(db, "MIGRATIONS", current[:step])
    with app(tmp_path):
        pass
    had = {"a": None, "b": "[]", "c": '["run_python", "write_file", "auto:edit_file"]', "d": "null"}
    with closing(sqlite3.connect(tmp_path / db.DB_FILENAME)) as c, c:
        c.executemany(
            "INSERT INTO chats (id, title, created_at, updated_at, allow_tools_json)"
            " VALUES (?, 'old', '', '', ?)",
            had.items(),
        )
    monkeypatch.setattr(db, "MIGRATIONS", current)
    with app(tmp_path) as c:
        now = {i: c.get(f"/api/chats/{i}").json()["allow_tools"] for i in had}
    auto = default_permissions()
    assert now["a"] == now["b"] == now["d"] == auto
    left = [t for t in auto if t not in ("auto:write_file", "auto:edit_file")]
    assert now["c"] == ["run_python", "write_file", "auto:edit_file", *left]


def test_deleted_chats_leave_the_copies(tmp_path: Path, no_daily: None) -> None:
    with app(tmp_path) as c:
        gone, kept = add_chat(c, "platypusmarmalade"), add_chat(c, "kept")
        with closing(sqlite3.connect(tmp_path / db.DB_FILENAME)) as raw, raw:
            # Copies from before chats had folders have the attached files in them.
            raw.execute(
                "INSERT INTO attachments (id, chat_id, name, mime, size, data, created_at)"
                " VALUES ('f', ?, 'n.txt', 'text/plain', 14, ?, '')",
                (gone, b"zebracornflake"),
            )
        db_backups.daily(tmp_path / db.DB_FILENAME, date(2026, 1, 1))
        (copy,) = copies(tmp_path)
        assert b"platypusmarmalade" in copy.read_bytes()
        assert b"zebracornflake" in copy.read_bytes()
        c.delete(f"/api/chats/{gone}").raise_for_status()
        assert titles(copy) == ["kept"]
        assert b"platypusmarmalade" not in copy.read_bytes()
        assert b"zebracornflake" not in copy.read_bytes()
        c.request("DELETE", "/api/chats", json={"confirm": "delete all"}).raise_for_status()
        assert titles(copy) == []
    assert kept


def test_a_copy_that_cannot_be_cleaned_is_removed(tmp_path: Path) -> None:
    folder = tmp_path / db_backups.FOLDER
    folder.mkdir()
    (folder / "daily-2026-01-01.sqlite3").write_bytes(b"not a database, with private text" * 50)
    db_backups.forget(tmp_path / db.DB_FILENAME, ["x"])
    assert copies(tmp_path) == []


def test_a_failed_copy_leaves_nothing_behind(tmp_path: Path) -> None:
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"garbage" * 500)
    with pytest.raises(sqlite3.DatabaseError):
        db_backups.snapshot(bad, tmp_path / "out" / "copy.sqlite3")
    assert list((tmp_path / "out").iterdir()) == []
