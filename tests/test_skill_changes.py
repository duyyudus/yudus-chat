"""Making, editing, installing and picking skills (skill_edit.py, skill_install.py, routes)."""

from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from test_more_tools import send
from test_skills import make
from test_tools import chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat import main, skill_edit, skill_install, skills
from yudus_chat.generation import build_messages
from yudus_chat.skill_edit import SkillError
from yudus_chat.skill_install import Source, parse_source


@pytest.fixture
def api(tmp_path: Path) -> Iterator[TestClient]:
    (tmp_path / "data").mkdir()
    with TestClient(
        main.create_app(static_dir=None, data_dir=tmp_path / "data"), base_url="http://localhost"
    ) as c:
        yield c


NEW = {"name": "notes", "description": "Write notes.", "instructions": "# How\n\nBriefly."}


# --- editing ---------------------------------------------------------------------------


def test_make_edit_and_delete(api: TestClient, tmp_path: Path) -> None:
    base = tmp_path / "data" / "skills"
    made = api.post("/api/skills/app", json=NEW)
    assert made.status_code == 201
    assert made.json() == {
        **NEW,
        "dir": "notes",
        "problem": None,
        "version": made.json()["version"],
    }
    text = (base / "notes" / "SKILL.md").read_bytes()
    assert text == b"---\nname: notes\ndescription: Write notes.\n---\n\n# How\n\nBriefly.\n"
    assert api.post("/api/skills/app", json=NEW).status_code == 409

    # Renamed: the folder and the switch in Settings follow.
    (base / "notes" / "ref.txt").write_text("kept")
    api.put("/api/settings", json={"skills_off": ["notes", "other"]})
    change = {**made.json(), "name": "jottings", "description": 'Says "so": yes', "problem": None}
    res = api.put("/api/skills/app/notes", json=change).json()
    assert (res["dir"], res["name"], res["description"]) == ("jottings",) * 2 + ('Says "so": yes',)
    assert not (base / "notes").exists() and (base / "jottings" / "ref.txt").exists()
    assert api.get("/api/settings").json()["skills_off"] == ["jottings", "other"]
    [s] = api.get("/api/skills").json()["skills"]
    assert (s["name"], s["dir"], s["on"]) == ("jottings", "jottings", False)

    # The version is the old one: the file changed since.
    assert api.put("/api/skills/app/jottings", json=change).status_code == 409

    assert api.delete("/api/skills/app/jottings").status_code == 204
    assert list(base.iterdir()) == []
    assert api.get("/api/settings").json()["skills_off"] == ["other"]
    assert api.delete("/api/skills/app/jottings").status_code == 404


@pytest.mark.parametrize("name", ["", "Big", "a b", "../up", "a/b", "-a", "a--b", "con", "x" * 65])
def test_names_that_wont_do(api: TestClient, tmp_path: Path, name: str) -> None:
    assert api.post("/api/skills/app", json={**NEW, "name": name}).status_code == 422
    assert not any((tmp_path / "data").glob("skills/*"))


def test_only_folders_of_the_app(api: TestClient, tmp_path: Path) -> None:
    make(tmp_path / "data", "elsewhere", "name: e\ndescription: d")
    (tmp_path / "data" / "skills").mkdir()
    for name in ("..%5Celsewhere", ".hidden", "elsewhere"):
        assert api.get(f"/api/skills/app/{name}").status_code in (404, 405), name
        assert api.delete(f"/api/skills/app/{name}").status_code in (404, 405), name
    for name in ("..", ".", "", "../elsewhere", str(tmp_path / "data" / "elsewhere")):
        with pytest.raises(SkillError, match="no longer there"):
            skill_edit.folder_of(tmp_path / "data", name)
    assert (tmp_path / "data" / "elsewhere" / "SKILL.md").exists()


def test_the_rest_of_the_front_matter_is_kept(tmp_path: Path) -> None:
    front = "# mine\nname: a\ndescription: >\n  two\n  lines\nlicense: MIT"
    folder = make(tmp_path / "skills", "a", front)
    old = skill_edit.read(tmp_path, "a")
    assert old["description"] == "two lines"
    # Only the instructions changed: not a letter of the front matter does.
    skill_edit.update(tmp_path, "a", "a", "two lines", "New.", old["version"])
    text = (folder / "SKILL.md").read_text()
    assert text == f"---\n{front}\n---\n\nNew.\n"
    old = skill_edit.read(tmp_path, "a")
    skill_edit.update(tmp_path, "a", "a", "One.", "New.", old["version"])
    meta, _ = skills.parse((folder / "SKILL.md").read_text())
    assert meta == {"name": "a", "description": "One.", "license": "MIT"}


def test_a_broken_skill_can_be_mended(api: TestClient, tmp_path: Path) -> None:
    make(tmp_path / "data" / "skills", "bad", "name: [oops", "Body.")
    (tmp_path / "data" / "skills" / "empty").mkdir()
    got = api.get("/api/skills/app/bad").json()
    assert "valid YAML" in got["problem"] and got["instructions"] == "Body."
    got["description"] = "Now fine."
    assert api.put("/api/skills/app/bad", json=got).json()["problem"] is None
    got = api.get("/api/skills/app/empty").json()
    got["description"] = "Was empty."
    assert api.put("/api/skills/app/empty", json=got).status_code == 200
    res = api.get("/api/skills").json()
    assert [s["name"] for s in res["skills"]] == ["bad", "empty"] and not res["problems"]


def test_deleting_a_link_leaves_what_it_leads_to(tmp_path: Path) -> None:
    real = make(tmp_path / "mine", "a", "name: a\ndescription: d")
    link = tmp_path / "skills" / "a"
    link.parent.mkdir()
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True)
    else:
        link.symlink_to(real)
    skill_edit.remove(skill_edit.folder_of(tmp_path, "a"))
    assert not os.path.lexists(link) and (real / "SKILL.md").exists()
    assert list(link.parent.iterdir()) == []


def test_read_only_files_are_deleted(tmp_path: Path) -> None:
    folder = make(tmp_path / "skills", "a", "name: a\ndescription: d")
    (folder / "SKILL.md").chmod(stat.S_IREAD)
    skill_edit.remove(folder)
    assert list((tmp_path / "skills").iterdir()) == []


def test_a_failed_replacement_keeps_the_old_one(tmp_path: Path) -> None:
    folder = make(tmp_path / "skills", "a", "name: a\ndescription: d")

    def fail(new: Path) -> None:
        (new / "half").write_text("x")
        raise OSError(28, "No space left")

    with pytest.raises(SkillError, match="No space left"):
        skill_edit.put_folder(folder, fail)
    assert [p.name for p in folder.parent.iterdir()] == ["a"] and (folder / "SKILL.md").exists()


# --- installing ------------------------------------------------------------------------


def zipped(files: dict[str, str | bytes], links: tuple[str, ...] = ()) -> io.BytesIO:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            info = zipfile.ZipInfo("x")
            info.filename = name  # as it is: ZipInfo() itself would tidy it
            info.external_attr = (0o120777 if name in links else 0o100644) << 16
            if name.endswith(".sh"):
                info.external_attr = 0o100755 << 16
            z.writestr(info, data)
    out.seek(0)
    return out


def md(name: str, body: str = "Do it.") -> str:
    return f"---\nname: {name}\ndescription: About {name}.\n---\n{body}\n"


def test_addresses() -> None:
    def url(address: str) -> tuple[str, str, str]:
        s = parse_source(address)
        return s.url, s.name, s.path

    head = "https://github.com/o/r/archive/HEAD.zip"
    for a in ("o/r", "https://github.com/o/r", "github.com/o/r/", "https://github.com/o/r.git"):
        assert url(a) == (head, "r", ""), a
    assert url("git@github.com:o/r.git") == (head, "r", "")
    assert url("https://www.github.com/o/r?tab=readme") == (head, "r", "")
    v2 = "https://github.com/o/r/archive/v2.zip"
    assert url("https://github.com/o/r/tree/v2/skills/pdf") == (v2, "r", "skills/pdf")
    assert url("https://github.com/o/r/blob/v2/skills/pdf/SKILL.md") == (v2, "r", "skills/pdf")
    assert url("https://gitlab.com/a/b/c/-/tree/main/x") == (
        "https://gitlab.com/a/b/c/-/archive/main/c.zip",
        "c",
        "x",
    )
    assert url("https://codeberg.org/o/r/src/branch/main/x/SKILL.md") == (
        "https://codeberg.org/o/r/archive/main.zip",
        "r",
        "x",
    )
    assert parse_source("https://example.com/a/my.zip") == Source(
        "https://example.com/a/my.zip", "my"
    )
    for bad in ("", "hello", "http://github.com/o/r", "file:///c:/x.zip", "ext::sh -c x"):
        with pytest.raises(SkillError):
            parse_source(bad)
    for bad in ("https://me:pw@github.com/o/r", "https://github.com/o/../r", "https://[oops"):
        with pytest.raises(SkillError):
            parse_source(bad)


def test_what_is_found_in_a_zip() -> None:
    files = {
        "r-abc/README.md": "x",
        "r-abc/skills/one/SKILL.md": md("one"),
        "r-abc/skills/one/run.sh": "echo hi",
        "r-abc/skills/one/examples/x/SKILL.md": md("example"),
        "r-abc/skills/one/__pycache__/x.pyc": "x",
        "r-abc/skills/one/link": "/etc/passwd",
        "r-abc/.claude/skills/two/SKILL.md": md("two", "Hi\u202e there"),
        "r-abc/skills/vague/SKILL.md": "---\nname: vague\n---\n",
        "r-abc/skills/again/SKILL.md": md("two"),
    }
    repo = Source("", "r", repository=True)
    found = {
        f.path: f for f in skill_install.unpack(zipped(files, ("r-abc/skills/one/link",)), repo)
    }
    assert sorted(found) == [".claude/skills/two", "skills/again", "skills/one", "skills/vague"]
    one = found["skills/one"]
    assert sorted(one.files) == ["SKILL.md", "examples/x/SKILL.md", "run.sh"]
    assert one.files["run.sh"] == (b"echo hi", True) and one.problem is None
    assert one.notes == ["Left out link: it's a link."]
    assert "don't show" in found[".claude/skills/two"].notes[0]
    assert "no `description`" in (found["skills/vague"].problem or "")
    assert found["skills/again"].problem == "Another skill here has the same name."

    only = skill_install.unpack(zipped(files), Source("", "r", "skills/one", True))
    assert [f.name for f in only] == ["one"]
    with pytest.raises(SkillError, match="No skill found"):
        skill_install.unpack(zipped(files), Source("", "r", "skills/on", True))
    with pytest.raises(SkillError, match="isn't a zip"):
        skill_install.unpack(io.BytesIO(b"<html>"), repo)
    # A skill at the root without a name is called after the repository.
    [root] = skill_install.unpack(
        zipped({"r-1/SKILL.md": "---\ndescription: d\n---\n"}), Source("", "My Repo", "", True)
    )
    assert (root.path, root.name) == ("", "my-repo")


@pytest.mark.parametrize(
    "bad",
    [
        "../../evil.txt",
        "a\\..\\..\\evil",
        "C:/evil",
        "con.txt",
        "a:b",
        "dot.",
        "skill.md",
        "x\u200b",
    ],
)
def test_paths_that_wont_do(tmp_path: Path, bad: str) -> None:
    file = zipped({"s/SKILL.md": md("s"), f"s/{bad}": "x"})
    staged = skill_install.stage(file, Source("", "z"))
    assert staged.found[0].problem and not staged.found[0].files
    with pytest.raises(SkillError, match="can't be added"):
        skill_install.add(tmp_path, staged, ["s"])
    assert list(tmp_path.rglob("*")) in ([], [tmp_path / "skills"])


def test_big_ones_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(skill_install, "MAX_SKILL", 1000)
    file = zipped({"a/SKILL.md": md("a"), "a/big": b"0" * 2000, "b/SKILL.md": md("b")})
    a, b = skill_install.unpack(file, Source("", "z"))
    assert a.problem == "It's too big." and b.problem is None


async def test_downloads(monkeypatch: pytest.MonkeyPatch) -> None:
    data = zipped({"r-1/SKILL.md": md("r")}).getvalue()

    def answer(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/ok":
            return httpx.Response(200, content=data)
        if req.url.path == "/plain":
            return httpx.Response(302, headers={"Location": "http://example.com/ok"})
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), follow_redirects=True
    ) as http:
        with await skill_install.download(Source("https://example.com/ok", "r"), http) as f:
            assert f.read() == data
        for path, why in (("gone", "misspelt or private"), ("plain", "isn't https")):
            with pytest.raises(SkillError, match=why):
                await skill_install.download(Source(f"https://example.com/{path}", "r"), http)
        monkeypatch.setattr(skill_install, "MAX_ZIP", 10)
        with pytest.raises(SkillError, match="over"):
            await skill_install.download(Source("https://example.com/ok", "r"), http)
    # Without a client of its own, only public addresses.
    with pytest.raises(SkillError, match="Blocked address"):
        await skill_install.download(Source("https://127.0.0.1/x.zip", "x"))


def test_look_read_and_add(api: TestClient, tmp_path: Path) -> None:
    base = tmp_path / "data" / "skills"
    make(base, "mine", "name: one\ndescription: The old one.")
    (base / "mine" / "old.txt").write_text("x")
    (base / "two").mkdir()  # in the way, without being a skill
    body = zipped(
        {
            "one/SKILL.md": md("one", "New\u202e."),
            "one/ref/a.txt": "ref",
            "one/pic.bin": b"\0\1",
            "two/SKILL.md": md("two"),
        }
    ).getvalue()
    res = api.post("/api/skills/install/zip", params={"name": "x.zip"}, content=body)
    looked = res.json()
    assert [(s["name"], s["replaces"]) for s in looked["skills"]] == [("one", True), ("two", False)]
    assert (base / "mine" / "old.txt").exists()  # nothing was added

    url = f"/api/skills/install/{looked['id']}"

    def file(name: str) -> Any:
        return api.get(f"{url}/file", params={"skill": "one", "file": name})

    assert "New⟨U+202E⟩." in file("SKILL.md").json()["text"]
    assert file("pic.bin").json() == {"text": None, "note": "Not shown: it isn't text."}
    assert file("nope").status_code == 404

    assert api.post(url, json={"paths": ["nope"]}).status_code == 404
    assert api.post(url, json={"paths": ["one", "two"]}).json() == {"added": ["one", "two"]}
    assert sorted(p.name for p in base.iterdir()) == ["mine", "two", "two-2"]
    assert not (base / "mine" / "old.txt").exists()
    assert (base / "mine" / "ref" / "a.txt").read_text() == "ref"
    # Used up: looking again is needed.
    assert api.post(url, json={"paths": ["one"]}).status_code == 409


# --- picking ---------------------------------------------------------------------------


def test_which_skill_a_message_picks() -> None:
    found = [skills.Skill(n, "d", Path("."), "app") for n in ("pdf", "pdf-forms", "My Skill")]

    def name(text: str) -> str | None:
        s = skills.picked(text, found)
        return s.name if s else None

    assert name("/pdf") == "pdf" and name("  /pdf\nmerge these") == "pdf"
    assert name("/pdf-forms fill it") == "pdf-forms" and name("/my skill go") == "My Skill"
    for text in ("/pdfs", "/pdf/a.txt", "pdf", "use /pdf", "/", "/ pdf", "/etc/hosts"):
        assert name(text) is None, text


def test_a_picked_skill_goes_with_the_message(
    client: TestClient,  # noqa: F811
    chat: dict[str, Any],  # noqa: F811
    llm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(client.app.state, "data_dir", tmp_path)  # type: ignore[attr-defined]
    folder = make(tmp_path / "skills", "notes", "name: notes\ndescription: d", "Say FIRST.")
    send(client, chat["id"], "/notes for 2.3")
    url = f"/api/chats/{chat['id']}"
    user = client.get(url).json()["messages"][0]
    text, skill = user["content"]
    assert text == {"type": "text", "text": "/notes for 2.3"}
    assert skill["type"] == "skill" and skill["name"] == "notes" and "Say FIRST." in skill["text"]
    [m] = [m for m in llm.requests[0]["messages"] if m["role"] == "user"]
    assert m["content"].endswith("\n\n/notes for 2.3") and "Say FIRST." in m["content"]

    # Changing the skill later leaves the conversation as it was.
    (folder / "SKILL.md").write_text("---\nname: notes\ndescription: d\n---\nSay SECOND.")
    send(client, chat["id"], "and now?")
    assert "Say FIRST." in str(llm.requests[-1]["messages"]) and "SECOND" not in str(
        llm.requests[-1]
    )

    # Off in this chat, or the skill tool off: only text.
    for patch in ({"skills": {"notes": False}}, {"skills": None, "tools": {"skill": False}}):
        client.patch(url, json=patch)
        send(client, chat["id"], "/notes again")
        last = [m for m in client.get(url).json()["messages"] if m["role"] == "user"][-1]
        assert last["content"] == "/notes again"


def test_picking_a_skill_of_the_folder(
    client: TestClient,  # noqa: F811
    chat: dict[str, Any],  # noqa: F811
    llm: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    make(tmp_path / ".claude" / "skills", "greet", "name: greet\ndescription: d", "Say HELLO.")
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    send(client, chat["id"], "/greet")
    [m] = [m for m in llm.requests[0]["messages"] if m["role"] == "user"]
    assert "Say HELLO." in m["content"] and m["content"].endswith("/greet")


def test_a_skill_next_to_files() -> None:
    from yudus_chat.chat_store import Message

    parts = [
        {"type": "text", "text": "/a go"},
        {"type": "skill", "name": "a", "text": "SKILL"},
        {"type": "attachment", "id": "x", "name": "f.txt"},
    ]
    m = Message(id="1", chat_id="c", parent_id=None, role="user", content=parts, created_at="")
    [out] = build_messages(None, [m])
    assert out["content"] == "SKILL\n\n[Attachment f.txt is no longer available]\n\n/a go"
    assert m.text() == "/a go"
