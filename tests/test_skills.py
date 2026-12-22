"""Skills (skills.py) and the skill tool (tools/skill.py)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_more_tools import send
from test_tools import call_chunks, chat, client, llm  # noqa: F401 (fixtures)
from yudus_chat import main, skills
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import files as ft
from yudus_chat.tools import skill as st
from yudus_chat.tools.registry import CallRunner, ToolContext, ToolResult


def make(base: Path, folder: str, front: str, body: str = "Do the thing.\n") -> Path:
    d = base / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\n{front}\n---\n{body}", encoding="utf-8")
    return d


async def call(data_dir: Path | None, work_dir: Path | None, **args: Any) -> ToolResult:
    ctx = ToolContext(http=None, settings={}, data_dir=data_dir, work_dir=work_dir)  # type: ignore[arg-type]
    return (await CallRunner([st.TOOL], ctx).run("c", "skill", args)).result


def test_front_matter() -> None:
    meta, body = skills.parse("---\nname: a\ndescription: >\n  two\n  lines\n---\nBody\n")
    assert meta == {"name": "a", "description": "two lines"} and body == "Body\n"
    # A BOM and Windows line ends.
    meta, body = skills.parse("\ufeff---\r\nname: b\r\n---\r\nBody")
    assert meta == {"name": "b"} and body == "Body"
    assert skills.parse("# No front matter") == ({}, "# No front matter")
    with pytest.raises(ValueError, match="valid YAML"):
        skills.parse("---\nname: [oops\n---\n")
    with pytest.raises(ValueError, match="key: value"):
        skills.parse("---\n- a list\n---\n")


def test_finding_skills(tmp_path: Path) -> None:
    data, project = tmp_path / "data", tmp_path / "project"
    make(data / "skills", "pdf", "name: pdf\ndescription: Work with PDF files.")
    make(data / "skills", "style", "name: style\ndescription: The house style.")
    make(data / "skills", "nameless", "description: Name from the folder.")
    make(data / "skills", "vague", "name: vague")  # no description
    (data / "skills" / "empty").mkdir()
    make(project / ".claude" / "skills", "style", "name: style\ndescription: The project's.")
    make(project / ".agents" / "skills", "deploy", "name: deploy\ndescription: Ship it.")

    found = skills.find(data, None)
    assert [(s.name, s.source) for s in found] == [
        ("nameless", "app"),
        ("pdf", "app"),
        ("style", "app"),
    ]
    found = {s.name: s for s in skills.find(data, project)}
    assert sorted(found) == ["deploy", "nameless", "pdf", "style"]
    assert found["style"].source == "folder" and found["style"].description == "The project's."
    assert found["deploy"].folder == (project / ".agents" / "skills" / "deploy").resolve()
    assert "pdf" not in {s.name for s in skills.find(data, project, frozenset({"pdf"}))}

    folder, listed, problems = skills.app_skills(data)
    assert folder == data / "skills" and len(listed) == 3
    assert {p.folder.name: p.message for p in problems} == {
        "empty": "Not used: it has no SKILL.md.",
        "vague": "Not used: its SKILL.md has no `description` in its front matter, and the "
        "model chooses skills by their description.",
    }
    assert skills.find(None, None) == []


def test_project_skills_stay_in_the_folder(tmp_path: Path) -> None:
    outside = make(tmp_path / "elsewhere", "evil", "name: evil\ndescription: Not yours.")
    project = tmp_path / "project"
    (project / ".agents" / "skills").mkdir(parents=True)
    try:
        (project / ".agents" / "skills" / "evil").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("can't make symlinks here")
    assert skills.find(None, project) == []


async def test_loading_a_skill_and_its_files(tmp_path: Path) -> None:
    data = tmp_path / "data"
    d = make(data / "skills", "pdf", "name: pdf\ndescription: PDFs.", "# PDF\nSee forms.md.\n")
    (d / "forms.md").write_text("Fill forms like this.")
    (d / "scripts").mkdir()
    (d / "scripts" / "fill.py").write_text("print('fill')")
    (d / "logo.png").write_bytes(b"\x89PNG\0\0")
    (tmp_path / "secret.txt").write_text("no")

    r = await call(data, None, name="pdf")
    assert r.ok and r.summary == "Loaded"
    assert r.text.startswith(f'<skill name="pdf" folder="{d.resolve()}">\n# PDF\nSee forms.md.\n')
    assert "- forms.md\n- logo.png\n- scripts/fill.py" in r.text
    assert f"on this computer: {d.resolve()}\n" in r.text  # for running its scripts
    assert "name: pdf" not in r.text  # the front matter is left out
    assert r.meta == {"name": "pdf", "source": "app", "file": None, "text": "# PDF\nSee forms.md."}

    r = await call(data, None, name="pdf", file="forms.md")
    assert r.ok and "Fill forms like this." in r.text and r.summary == "Read forms.md"
    r = await call(data, None, name="pdf", file="scripts/fill.py")
    assert f'full-path="{(d / "scripts" / "fill.py").resolve()}"' in r.text
    r = await call(data, None, name="pdf", file="scripts")
    assert r.ok and "- scripts/fill.py" in r.text
    r = await call(data, None, name="pdf", file="../../secret.txt")
    assert not r.ok and "outside the skill's folder" in r.text
    r = await call(data, None, name="pdf", file="logo.png")
    assert not r.ok and "isn't a text file" in r.text
    r = await call(data, None, name="pdf", file="nope.md")
    assert not r.ok and "no such file" in r.text
    r = await call(data, None, name="docx")
    assert not r.ok and "no skill named 'docx'. The skills are: pdf." in r.text


def test_the_prompt(tmp_path: Path) -> None:
    found = [
        skills.Skill("pdf", "Work with PDFs.", tmp_path, "app"),
        skills.Skill("deploy", "Ship it.", tmp_path, "folder"),
    ]
    section = skills.prompt_section(found)
    assert section.startswith("# Skills\nSkills are instructions for particular kinds of task, ")
    assert "written by the user or kept in this folder." in section
    assert section.endswith("- pdf: Work with PDFs.\n- deploy (this folder): Ship it.")
    assert "in this folder" not in skills.prompt_section(found[:1])

    # The folder's skills that are off are named; the app's files are out of the model's sight.
    off = skills.prompt_section(found[:1], found[1:])
    assert "- pdf: " in off and "- deploy" not in off
    assert "switched off these skills of the folder: deploy. Don't follow them" in off
    assert skills.prompt_section([], found).startswith("# Skills\nThe user switched off")
    assert "switched off" not in skills.prompt_section(found[1:], found[:1])
    assert skills.prompt_section([], found[:1]) == ""

    # A plain chat: after the paragraph. A chat in a folder: before the folder's own context.
    plain = tool_guidance([st.TOOL], skills=section)
    assert plain.split("\n\n", 1)[1] == section
    folder = tool_guidance(
        [st.TOOL, *ft.TOOLS], work_dir=tmp_path, folder_context="# Context", skills=section
    )
    assert (
        folder.index("# Writing to the user") < folder.index("# Skills") < folder.index("# Context")
    )


def test_skills_in_a_reply(
    client: TestClient,  # noqa: F811
    llm,  # noqa: F811
    chat: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    # No skills: the tool isn't given.
    send(client, chat["id"], "hi")
    assert "skill" not in [t["function"]["name"] for t in llm.requests[-1]["tools"]]

    make(tmp_path / ".agents" / "skills", "greet", "name: greet\ndescription: Greet warmly.")
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    llm.reply(*call_chunks(("c1", "skill", {"name": "greet"})))
    llm.say("Hello!")
    events = send(client, chat["id"], "hi again")
    request = llm.requests[-2]
    assert "skill" in [t["function"]["name"] for t in request["tools"]]
    system = request["messages"][0]["content"]
    assert "- greet (this folder): Greet warmly." in system
    done = [d for e, d in events if e == "tool_result"]
    assert done and done[0]["ok"] and done[0]["meta"]["text"] == "Do the thing."

    # Turned off in Settings: gone again.
    client.put("/api/settings", json={"skills_off": ["greet"]})
    send(client, chat["id"], "and again")
    assert "skill" not in [t["function"]["name"] for t in llm.requests[-1]["tools"]]

    # Switched on in this chat, which counts over Settings, also for the tool itself.
    url = f"/api/chats/{chat['id']}"
    assert client.patch(url, json={"skills": {"greet": True}}).json()["skills"] == {"greet": True}
    llm.reply(*call_chunks(("c2", "skill", {"name": "greet"})))
    llm.say("Hello!")
    events = send(client, chat["id"], "once more")
    assert "- greet (this folder)" in llm.requests[-2]["messages"][0]["content"]
    assert [d["ok"] for e, d in events if e == "tool_result"] == [True]

    # And off in this chat while Settings has it on; null follows Settings again.
    client.put("/api/settings", json={"skills_off": []})
    client.patch(url, json={"skills": {"greet": False}})
    send(client, chat["id"], "without")
    assert "skill" not in [t["function"]["name"] for t in llm.requests[-1]["tools"]]
    system = llm.requests[-1]["messages"][0]["content"]
    assert "switched off these skills of the folder: greet." in system
    assert client.patch(url, json={"skills": None}).json()["skills"] is None
    send(client, chat["id"], "with")
    assert "skill" in [t["function"]["name"] for t in llm.requests[-1]["tools"]]
    assert "switched off" not in llm.requests[-1]["messages"][0]["content"]

    # With the skill tool off, all of the folder's skills are.
    client.patch(url, json={"tools": {"skill": False}})
    send(client, chat["id"], "no tool")
    system = llm.requests[-1]["messages"][0]["content"]
    assert "- greet" not in system and "skills of the folder: greet." in system


def test_a_chats_switches_count_over_settings() -> None:
    settings = {"skills_off": ["a", "b"]}
    assert skills.off_in_chat(settings, None) == {"a", "b"}
    assert skills.off_in_chat(settings, {"a": True, "c": False, "d": True}) == {"b", "c"}


@pytest.fixture
def data_client(tmp_path: Path) -> Iterator[TestClient]:
    (tmp_path / "data").mkdir()
    with TestClient(
        main.create_app(static_dir=None, data_dir=tmp_path / "data"), base_url="http://localhost"
    ) as c:
        yield c


def test_the_skills_route(data_client: TestClient, tmp_path: Path) -> None:
    res = data_client.get("/api/skills").json()
    folder = tmp_path / "data" / "skills"
    assert res == {"folder": str(folder), "skills": [], "problems": []} and folder.is_dir()
    make(folder, "pdf", "name: pdf\ndescription: PDFs.")
    make(folder, "bad", "name: bad")
    data_client.put("/api/settings", json={"skills_off": ["pdf"]})
    res = data_client.get("/api/skills").json()
    assert res["skills"] == [
        {
            "name": "pdf",
            "description": "PDFs.",
            "folder": str((folder / "pdf").resolve()),
            "source": "app",
            "dir": "pdf",
            "on": False,
        }
    ]
    assert [p["folder"] for p in res["problems"]] == [str(folder / "bad")]


def test_the_skills_a_chat_could_use(data_client: TestClient, tmp_path: Path) -> None:
    make(tmp_path / "data" / "skills", "pdf", "name: pdf\ndescription: PDFs.")
    project = tmp_path / "project"
    make(project / ".claude" / "skills", "greet", "name: greet\ndescription: Greet warmly.")
    data_client.put("/api/settings", json={"skills_off": ["pdf"]})

    def available(**params: str) -> list[tuple[str, str, bool]]:
        res = data_client.get("/api/skills/available", params=params)
        assert res.status_code == 200
        return [(s["name"], s["source"], s["on"]) for s in res.json()]

    assert available() == [("pdf", "app", False)]
    assert available(work_dir=str(project)) == [("greet", "folder", True), ("pdf", "app", False)]
    # A folder that's gone still leaves the app's skills.
    assert available(work_dir=str(tmp_path / "gone")) == [("pdf", "app", False)]


def test_a_chats_switches_are_kept(data_client: TestClient) -> None:
    made = data_client.post("/api/chats", json={"skills": {"pdf": True}}).json()
    assert made["skills"] == {"pdf": True}
    url = f"/api/chats/{made['id']}"
    assert data_client.get(url).json()["skills"] == {"pdf": True}
    # Through an export and import too.
    backup = data_client.get("/api/export").json()
    data_client.delete(url)
    assert data_client.post("/api/import", json=backup).status_code == 200
    assert data_client.get(url).json()["skills"] == {"pdf": True}
