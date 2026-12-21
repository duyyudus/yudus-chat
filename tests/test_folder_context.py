"""What a chat in a folder knows about it from the start (folder_context.py)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_more_tools import send_in_background
from test_tools import LLM, call_chunks, llm  # noqa: F401 (fixtures)
from yudus_chat import folder_context as fc
from yudus_chat import main
from yudus_chat.tools import files as ft

RULES = "Run the tests with `make test`.\n" + "".join(f"- Rule {i}.\n" for i in range(8))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_bytes(b"print('hi')\n")
    (root / ".gitignore").write_text("build/\n")
    (root / "build").mkdir()
    (root / "build" / "out.bin").write_bytes(b"\0" * 10)
    (root / "agents.md").write_bytes(RULES.replace("\n", "\r\n").encode())
    (root / "CLAUDE.md").write_text("Not read: AGENTS.md is there.\n")
    (root / "README.rst").write_text("Not this one.\n")
    (root / "README.md").write_text("# Shop\n\nA small shop.\n")
    return root


def test_tree_instructions_and_readme(project: Path) -> None:
    text, found = fc.build(project)
    assert text.startswith("# The folder when this chat started")
    assert "  src/\n    app.py (12 B)" in text
    assert "out.bin" not in text  # ignored, as in list_files
    # Instructions found whatever their case, under their own name. CLAUDE.md only stands in
    # for a missing AGENTS.md.
    assert f'<file path="agents.md">\n{RULES.strip()}\n</file>' in text
    assert found == {"agents.md": RULES.strip()}
    assert "Not read" not in text
    # The first README in order, and only one.
    assert '<file path="README.md">\n# Shop\n\nA small shop.\n</file>' in text
    assert "Not this one" not in text
    assert text.index("instructions for agents") < text.index("# The folder's README")


def test_claude_md_stands_in(project: Path) -> None:
    (project / "agents.md").unlink()
    text, found = fc.build(project)
    assert found == {"CLAUDE.md": "Not read: AGENTS.md is there."}
    assert '<file path="CLAUDE.md">' in text


def test_long_and_binary_files(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fc, "MAX_README", 30)
    (project / "README.md").write_bytes(b"line one\n" * 10)
    (project / "agents.md").write_bytes(b"\x89PNG\r\n\x1a\n\0\0")
    text, found = fc.build(project)
    assert "line one\nline one\nline one\n\n[… the rest of the file is cut" in text
    assert found == {}  # not text: left out, and CLAUDE.md doesn't stand in for it
    assert '<file path="agents.md">' not in text


def test_a_bare_folder_and_a_missing_one(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    text, _ = fc.build(tmp_path / "empty")
    assert "0 files in 0 folders" in text and "instructions" not in text
    assert fc.build(tmp_path / "gone") == ("", {})


def test_kept_for_the_chat(tmp_path: Path, project: Path) -> None:
    chat = tmp_path / "chat"
    first = fc.prepare(chat, project).text
    (project / "new.py").write_text("x = 1\n")
    assert fc.prepare(chat, project).text == first  # the prompt stays as it was
    other = tmp_path / "other"
    other.mkdir()
    assert "0 files" in fc.prepare(chat, other).text  # another folder: worked out again
    # A folder that can't be read isn't kept, so it is tried again.
    gone = tmp_path / "gone"
    assert fc.prepare(chat, gone).text == ""
    gone.mkdir()
    assert "0 files" in fc.prepare(chat, gone).text


def test_changed_instructions_go_with_the_next_message(tmp_path: Path, project: Path) -> None:
    chat = tmp_path / "chat"
    assert fc.prepare(chat, project, user_messages=["u1"]).notes == {}
    (project / "agents.md").write_text(RULES.replace("make test", "make check"))
    notes = fc.prepare(chat, project, user_messages=["u1", "u2"]).notes
    assert list(notes) == ["u2"]
    assert "-Run the tests with `make test`.\n+Run the tests with `make check`." in notes["u2"]
    assert notes["u2"].startswith("[From the app, not the user")
    # It stays with u2; later messages get nothing new; asking again for u2 gives the same.
    assert fc.prepare(chat, project, user_messages=["u1", "u2", "u3"]).notes == notes
    assert fc.prepare(chat, project, user_messages=["u1", "u2"]).notes == notes
    # Another branch from u1 hasn't been told: it gets a notice of its own.
    assert fc.prepare(chat, project, user_messages=["u1", "v2"]).notes["v2"] == notes["u2"]
    # Back as it was: u2's branch is told again; the file deleted: it no longer applies.
    (project / "agents.md").write_text(RULES)
    later = fc.prepare(chat, project, user_messages=["u1", "u2", "u3", "u4"]).notes
    assert "+Run the tests with `make test`." in later["u4"]
    (project / "agents.md").unlink()
    gone = fc.prepare(chat, project, user_messages=["u1", "u2", "u3", "u4", "u5"]).notes
    assert "agents.md is gone" in gone["u5"]
    assert "New instructions, from CLAUDE.md" in gone["u5"]  # it stands in now


def test_instructions_in_subfolders(project: Path) -> None:
    folder = ft.Folder(project.resolve(), None)
    (project / "src" / "AGENTS.md").write_text("Use tabs here.\n")
    (project / "src" / "deep").mkdir()
    (project / "src" / "deep" / "CLAUDE.md").write_text("Deep rule.\n")
    (project / "src" / "deep" / "x.py").write_text("x\n")
    shown: set[str] = set()
    extra = fc.nested(folder, folder.root / "src" / "deep" / "x.py", shown)
    assert extra.index("src/AGENTS.md") < extra.index("src/deep/CLAUDE.md")
    assert shown == {"src/AGENTS.md", "src/deep/CLAUDE.md"}
    assert fc.nested(folder, folder.root / "src" / "app.py", shown) == ""  # once per chat
    # The top's own are in the prompt already; reading an instructions file shows it.
    assert fc.nested(folder, folder.root / "README.md", set()) == ""
    assert fc.nested(folder, folder.root / "src" / "AGENTS.md", set()) == ""


# --- through the app -------------------------------------------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Iterator[TestClient]:
    data = tmp_path / "data"
    data.mkdir()
    with TestClient(main.create_app(static_dir=None, data_dir=data)) as c:
        yield c


def test_through_replies(app: TestClient, llm, project: Path) -> None:  # noqa: F811
    ep = app.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    chat = app.post(
        "/api/chats", json={"endpoint_id": ep["id"], "model_id": "m", "work_dir": str(project)}
    ).json()
    (project / "src" / "AGENTS.md").write_text("Use tabs here.\n")
    llm.reply(*call_chunks(("c1", "read_file", {"path": "src/app.py"})))
    llm.say("Read it.")
    send_in_background(app, chat["id"], "look at app.py")[0].join(10)
    system = llm.requests[-1]["messages"][0]["content"]
    assert "# The folder when this chat started" in system
    assert "Run the tests with `make test`." in system
    [result] = [m for m in llm.requests[-1]["messages"] if m["role"] == "tool"]
    assert '<file path="src/AGENTS.md">\nUse tabs here.\n</file>' in result["content"]

    # The next reply: same prompt though the folder changed, the subfolder's instructions
    # aren't given twice, and the change to the top's instructions comes with the message.
    (project / "added.py").write_text("y = 2\n")
    (project / "agents.md").write_text(RULES.replace("make test", "make check"))
    llm.reply(*call_chunks(("c2", "read_file", {"path": "src/app.py"})))
    llm.say("Ok.")
    send_in_background(app, chat["id"], "again")[0].join(10)
    sent = llm.requests[-1]["messages"]
    assert sent[0]["content"] == system
    results = [m["content"] for m in sent if m["role"] == "tool"]
    assert "Use tabs here" in results[0] and "Use tabs here" not in results[1]
    users = [m["content"] for m in sent if m["role"] == "user"]
    assert users[0] == "look at app.py"
    assert users[1].startswith("again\n\n[From the app, not the user")
    assert "+Run the tests with `make check`." in users[1]

    # Without a folder there's no such section.
    plain = app.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}).json()
    llm.say("Hi.")
    send_in_background(app, plain["id"], "hello")[0].join(10)
    assert "The folder when" not in llm.requests[-1]["messages"][0]["content"]
