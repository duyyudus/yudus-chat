"""Helper agents (tools/task.py, helper.py)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from test_git_read import make_repo
from test_more_tools import answer, asked, send_in_background
from test_reliability import until
from test_tools import call_chunks, chat, client, llm, results, unasked  # noqa: F401 (fixtures)
from yudus_chat import checkpoints, helper, side
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import default_registry, fetch_page, web_search
from yudus_chat.tools.registry import CallRunner, ToolContext, ToolResult

WITH_COMMANDS: dict[str, Any] = {"tools_enabled": {"run_command": True}}


def test_a_helper_can_only_look(tmp_path: Path) -> None:
    tools = default_registry().enabled(WITH_COMMANDS, None, folder=True)
    mine = helper.helper_tools(tools, WITH_COMMANDS)
    assert {t.name for t in mine} == {"run_command", *helper.READ_TOOLS, *helper.WEB_TOOLS}
    assert not any(t.needs_approval for t in mine)
    # The chat's own run_command still asks.
    assert next(t for t in tools if t.name == "run_command").needs_approval
    # Reading git without asking is off: no commands at all.
    asks = {**WITH_COMMANDS, "run_command": {"git_unasked": False}}
    assert "run_command" not in {t.name for t in helper.helper_tools(tools, asks)}
    # A helper can't ask, so it doesn't get what asks.
    settings = {**WITH_COMMANDS, "tool_approval": {"web_search": "ask"}}
    asking = default_registry().enabled(settings, None, folder=True)
    assert "web_search" not in {t.name for t in helper.helper_tools(asking, settings)}
    # Without a folder there is still the web.
    alone = default_registry().enabled({}, None, folder=False)
    assert {t.name for t in helper.helper_tools(alone, {})} == {"calculate", *helper.WEB_TOOLS}
    # Nothing to look in: no helpers.
    lists = [t for t in tools if t.name in ("list_files", "run_command", "write_file")]
    assert helper.helper_tools(lists, WITH_COMMANDS) == []


async def test_a_helpers_commands(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "work")
    tools = default_registry().enabled(WITH_COMMANDS, None, folder=True)
    mine = helper.helper_tools(tools, WITH_COMMANDS)
    ctx = ToolContext(http=None, settings=WITH_COMMANDS, work_dir=repo)  # type: ignore[arg-type]
    runner = CallRunner(mine, ctx)
    log = (await runner.run("1", "run_command", {"command": "git log --oneline"})).result
    assert log.ok and "First commit" in log.text
    for command in ("echo hi > made.txt", "git commit -m x", "git log | cat"):
        r = (await runner.run("2", "run_command", {"command": command})).result
        assert not r.ok and "only run plain git" in r.text
    assert not (repo / "made.txt").exists()


def test_in_the_prompt(tmp_path: Path) -> None:
    tools = default_registry().enabled({}, None, folder=True)
    assert "give it to a helper" in tool_guidance(tools, work_dir=tmp_path)
    without = [t for t in tools if t.name != "task"]
    assert "to a helper" not in tool_guidance(without, work_dir=tmp_path)


def test_through_a_reply(client, llm, chat, tmp_path: Path) -> None:  # noqa: F811
    (tmp_path / "notes.txt").write_text("The port is 8123.\n")
    (tmp_path / "AGENTS.md").write_text("Say ports in full.\n")
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    job = {"description": "Find the port", "prompt": "Which port do the notes give?"}
    llm.reply(*call_chunks(("c1", "task", job)))
    llm.reply(*call_chunks(("h1", "read_file", {"path": "notes.txt"})))
    llm.say("8123 (notes.txt:1)")
    llm.say("It's port 8123.")
    t, box = send_in_background(client, chat["id"], "which port?")
    t.join(10)
    first, helper1, helper2, last = llm.requests
    assert "task" in {t["function"]["name"] for t in first["tools"]}
    # A conversation of its own, with the folder's instructions and only tools that read.
    system, user = helper1["messages"]
    assert "You are a helper agent" in system["content"]
    assert "Say ports in full." in system["content"]
    assert user == {"role": "user", "content": job["prompt"]}
    assert {t["function"]["name"] for t in helper1["tools"]} == {
        *helper.READ_TOOLS,
        *helper.WEB_TOOLS,
    }
    assert "8123" in helper2["messages"][-1]["content"]
    # The chat gets the report, not what was read on the way.
    assert last["messages"][-1]["content"] == "8123 (notes.txt:1)"
    assert "The port is" not in str(last["messages"])
    progress = [d for e, d in box["events"] if e == "tool_progress"]
    assert progress[0] == {
        "call_id": "c1",
        "meta": {"steps": [{"name": "read_file", "target": "notes.txt"}]},
    }
    # The helper's text and calls don't show up as the reply's own.
    assert "".join(d["text"] for e, d in box["events"] if e == "content_delta") == (
        "It's port 8123."
    )
    assert [d["call_id"] for e, d in box["events"] if e == "tool_call"] == ["c1"]
    [call] = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]["tool_calls"][0]["calls"]
    assert (call["status"], call["summary"]) == ("done", "1 step")
    assert call["meta"]["report"] == "8123 (notes.txt:1)"
    assert call["meta"]["steps"][0]["ok"] is True


def test_a_failed_helper_doesnt_end_the_reply(client, llm, chat, tmp_path) -> None:  # noqa: F811
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look"})))
    llm.replies.append(500)
    llm.say("I'll look myself.")
    t, box = send_in_background(client, chat["id"], "look")
    t.join(10)
    result = next(d for e, d in box["events"] if e == "tool_result")
    assert not result["ok"] and result["summary"] == "Failed"
    assert "the helper failed" in llm.requests[-1]["messages"][-1]["content"]
    assert "I'll look myself." in str(box["events"])


def test_a_long_report_isnt_cut(client, llm, chat, tmp_path) -> None:  # noqa: F811
    # The limit in Settings is for web pages; a report that took minutes keeps its end.
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    client.put("/api/settings", json={"tool_result_limit": 1000})
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look"})))
    llm.say("x" * 5000 + " the end")
    llm.say("Right.")
    t, _ = send_in_background(client, chat["id"], "look")
    t.join(10)
    assert llm.requests[-1]["messages"][-1]["content"].endswith("x the end")


async def test_only_so_many_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    now = most = 0

    async def loop(emit: Any, *, state: Any, **_: Any) -> str:
        nonlocal now, most
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.01)
        now -= 1
        state.content.append("done")
        return "stop"

    monkeypatch.setattr(helper, "run_loop", loop)
    async with httpx.AsyncClient() as http:
        run = helper.make_runner(
            http=http,
            ep=None,  # type: ignore[arg-type]
            body={},
            tools=[],
            ctx=ToolContext(http=http, settings={}),
            work_dir=tmp_path,
            max_rounds=5,
            at_once=4,
        )
        reports = await asyncio.gather(*(run("x", None) for _ in range(7)))
    assert most == 4 and all(r.text == "done" for r in reports)


def test_what_the_model_is_told_helpers_can_do() -> None:
    tools = default_registry().enabled({}, None, folder=True)
    says = {}
    for name, off in (("both", ()), ("files", helper.WEB_TOOLS), ("web", helper.READ_TOOLS)):
        left = [t for t in tools if t.name not in off]
        told = helper.with_helpers(left, helper.helper_tools(left, {}))
        says[name] = next(t.description for t in told if t.name == "task")
    assert "in the folder or on the web" in says["both"]
    assert "web" not in says["files"] and "folder" not in says["web"]
    assert "start a helper with task for each part" in tool_guidance(tools)


def test_sources_are_numbered_across_helpers(client, llm, chat, results) -> None:  # noqa: F811
    """Two helpers search; each source has a number of its own, in the reply and after it."""
    client.put("/api/settings", json={"helpers_at_once": 1})  # so the answers come in order
    jobs = [(f"c{i}", "task", {"prompt": f"Look up {i}"}) for i in (1, 2)]
    llm.reply(*call_chunks(*jobs))
    llm.reply(*call_chunks(("h1", "web_search", {"query": "one"})))
    llm.say("It is so [1].")
    llm.reply(*call_chunks(("h2", "web_search", {"query": "two"})))
    llm.say("And so [2, 1], `x[1]`, not [7].")
    llm.say("Both [1][2].")
    t, _ = send_in_background(client, chat["id"], "compare")
    t.join(10)
    first, second = [m["content"] for m in llm.requests[-1]["messages"][-2:]]
    assert first.startswith("It is so [1].") and "[1] one A — https://a.org" in first
    assert "one B" not in first  # not cited
    assert second.startswith("And so [2, 3], `x[1]`, not [7].")
    assert "[2] two B" in second and "[3] two A" in second
    calls = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]["tool_calls"][0]["calls"]
    assert [[r["n"] for r in c["meta"]["results"]] for c in calls] == [[1], [2, 3]]
    # The next search goes on from there.
    llm.reply(*call_chunks(("c3", "web_search", {"query": "three"})))
    llm.say("Right [4].")
    t, _ = send_in_background(client, chat["id"], "more")
    t.join(10)
    assert "[4] three A" in llm.requests[-1]["messages"][-1]["content"]


def test_helpers_in_a_temporary_chat(client, llm, chat, results) -> None:  # noqa: F811
    temporary = client.post(
        "/api/chats",
        json={"endpoint_id": chat["endpoint_id"], "model_id": "m", "temporary": True},
    ).json()
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look it up"})))
    llm.reply(*call_chunks(("h1", "web_search", {"query": "it"})))
    llm.say("Found [1].")
    llm.say("Yes [1].")
    t, _ = send_in_background(client, temporary["id"], "look it up")
    t.join(10)
    asked = llm.requests[1]
    assert "folder" not in asked["messages"][0]["content"]
    assert {t["function"]["name"] for t in asked["tools"]} == {"calculate", *helper.WEB_TOOLS}
    assert "[1] it A" in llm.requests[-1]["messages"][-1]["content"]


async def test_searches_share_their_places(monkeypatch: pytest.MonkeyPatch) -> None:
    now = most = 0

    async def search(*_: Any) -> web_search.Found:
        nonlocal now, most
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.01)
        now -= 1
        return web_search.Found([{"title": "A", "url": "https://a.org", "snippet": ""}])

    monkeypatch.setattr(web_search, "search", search)
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    helpers = [replace(ctx, next_cite=1) for _ in range(4)]
    await asyncio.gather(
        *(web_search.run({"query": f"{i}"}, c) for i, c in enumerate([ctx, *helpers] * 2))
    )
    assert most == 3


def test_a_page_named_by_its_url_is_a_source_too() -> None:
    wiki = "https://a.org/wiki/B_(c)"
    pages: dict[int | str, dict[str, str]] = {
        1: {"title": "A", "url": "https://a.org"},
        2: {"title": "A again", "url": "https://a.org"},
        wiki: {"title": "B", "url": wiki},
    }
    report = f"So [1] and [2] (see {wiki}), but not https://made-up.org."
    text, sources = helper.number_sources(report, pages, 5)
    assert text == f"So [5] and [5] (see {wiki}), but not https://made-up.org."
    assert [(s["n"], s["url"]) for s in sources] == [(5, "https://a.org"), (6, wiki)]


PAGES: dict[int | str, dict[str, str]] = {
    1: {"title": "A", "url": "https://a.org"},
    2: {"title": "B", "url": "https://b.org"},
}


@pytest.mark.parametrize(
    ("report", "text", "used"),
    [
        # Not all known: it isn't a citation, and takes no number.
        ("From [1, 99].", "From [1, 99].", []),
        # A link and a definition go by their URL, not by the helper's number.
        ("See [1](https://b.org).", "See [5](https://b.org).", ["https://b.org"]),
        ("[1]: https://b.org", "[5]: https://b.org", ["https://b.org"]),
        ("[1](https://other.org)", "[1](https://other.org)", []),
        ("[1](#top) and [1]: so", "[1](#top) and [1]: so", []),
        ("~~~\nx[1]\n~~~\n[2]", "~~~\nx[1]\n~~~\n[5]", ["https://b.org"]),
        ("```\nx[1]\n```\n[2; 1]", "```\nx[1]\n```\n[5, 6]", ["https://b.org", "https://a.org"]),
    ],
)
def test_what_counts_as_a_citation(report: str, text: str, used: list[str]) -> None:
    got = helper.number_sources(report, PAGES, 5)
    assert got.text == text
    assert [s["url"] for s in got.sources] == used


def test_a_page_keeps_the_title_its_search_gave() -> None:
    pages = {**PAGES, "https://a.org": {"title": "https://a.org", "url": "https://a.org"}}
    for report in ("[1]", "https://a.org"):
        assert helper.number_sources(report, pages, 1).sources[0]["title"] == "A"


def test_half_the_web_is_none() -> None:
    tools = default_registry().enabled({}, None, folder=False)
    for name in helper.WEB_TOOLS:
        left = [t for t in tools if t.name != name]
        assert helper.helper_tools(left, {}) == []
        assert "helper" not in tool_guidance(helper.with_helpers(left, []))


def test_a_pages_two_addresses(client, llm, chat, monkeypatch) -> None:  # noqa: F811
    """A page that moved, asked for by a long address under another argument's name."""
    asked, moved = "https://a.org/" + "x" * 300, "https://a.org/new"

    async def load(url: str) -> dict[str, Any]:
        assert url == asked
        return {"url": moved, "title": "Moved", "text": "Some text."}

    monkeypatch.setattr(fetch_page, "load", load)
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look"})))
    llm.reply(*call_chunks(("h1", "fetch_page", {"href": asked})))
    llm.say(f"From {asked}.")
    llm.say("Right [1].")
    t, _ = send_in_background(client, chat["id"], "look")
    t.join(10)
    [call] = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]["tool_calls"][0]["calls"]
    assert call["meta"]["results"] == [{"n": 1, "title": "Moved", "url": asked}]
    assert call["meta"]["steps"][0]["target"].startswith("https://a.org/xxx")


def test_a_web_only_helper_in_a_folder(client, llm, chat, results, tmp_path) -> None:  # noqa: F811
    """The file tools ask first, so helpers don't have them, and nothing says they do."""
    (tmp_path / "AGENTS.md").write_text("Say ports in full.\n")
    client.patch(f"/api/chats/{chat['id']}", json={"work_dir": str(tmp_path)})
    asks = dict.fromkeys(("read_file", "search_files"), "ask")
    client.put("/api/settings", json={"tool_approval": asks})
    llm.reply(*call_chunks(("c1", "task", {"prompt": "Look"})))
    llm.say("Found nothing.")
    llm.say("Nothing.")
    t, _ = send_in_background(client, chat["id"], "look")
    t.join(10)
    main, mine = (r["messages"][0]["content"] for r in llm.requests[:2])
    assert "Say ports in full." in main and "give it to a helper" not in main
    assert "Say ports in full." not in mine and "folder" not in mine
    assert {t["function"]["name"] for t in llm.requests[1]["tools"]} == {
        "calculate",
        *helper.WEB_TOOLS,
    }


async def test_a_search_that_takes_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    async def search(*_: Any) -> web_search.Found:
        await asyncio.sleep(10)
        raise AssertionError

    monkeypatch.setattr(web_search, "search", search)
    monkeypatch.setattr(web_search, "TIMEOUT", 0.01)
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    r = await web_search.run({"query": "x"}, ctx)
    assert not r.ok and r.summary.startswith("Timed out") and "took too long" in r.text


def test_what_a_step_says() -> None:
    assert helper._target({"formulas": ["=1+1", "=2*3"]}) == "=1+1; =2*3"
    assert helper._target("not JSON") == ""


# --- save_to: the report as a file ------------------------------------------------------


SAVE = {"prompt": "Look it up", "save_to": "notes/it.md"}


def last_call(client, chat) -> dict[str, Any]:  # noqa: F811
    messages = client.get(f"/api/chats/{chat['id']}").json()["messages"]
    return messages[-1]["tool_calls"][-1]["calls"][-1]


def test_a_report_is_saved(client, llm, chat, results, tmp_path) -> None:  # noqa: F811
    url = f"/api/chats/{chat['id']}"
    # "Always allow" for write_file holds for this too: nothing asks.
    client.patch(url, json={"work_dir": str(tmp_path), "allow_tools": ["write_file"]})
    llm.reply(*call_chunks(("c1", "task", SAVE)))
    llm.reply(*call_chunks(("h1", "web_search", {"query": "it"})))
    llm.say("It is so [1].")
    llm.say("Saved.")
    t, box = send_in_background(client, chat["id"], "look it up")
    t.join(10)
    assert "needs_approval" not in str(box["events"])
    made = (tmp_path / "notes/it.md").read_text("utf-8")
    assert made == "It is so [1].\n\n## Sources\n\n- [1] it A — https://a.org\n"
    # The helper knows, and still can't write itself.
    assert (
        "saved word for word as the file notes/it.md" in llm.requests[1]["messages"][1]["content"]
    )
    assert "write_file" not in {t["function"]["name"] for t in llm.requests[1]["tools"]}
    told = llm.requests[-1]["messages"][-1]["content"]
    assert told.startswith("It is so [1].") and "is saved as notes/it.md" in told
    call = last_call(client, chat)
    assert (call["status"], call["meta"]["path"], call["meta"]["report"]) == (
        "done",
        "notes/it.md",
        "It is so [1].",
    )


@pytest.mark.parametrize("says", [{}, {"ask_user": False}])
def test_saving_asks_before_the_helper_starts(client, llm, chat, tmp_path, says) -> None:  # noqa: F811
    """Also if the model says it needn't: that is for `write_file`, which is on Auto here."""
    url = f"/api/chats/{chat['id']}"
    client.patch(url, json={"work_dir": str(tmp_path)})
    assert "auto:write_file" in client.get(url).json()["allow_tools"]
    llm.reply(*call_chunks(("c1", "task", {**SAVE, **says})))
    llm.say("It is so.")
    llm.say("Saved.")
    t, _ = send_in_background(client, chat["id"], "look it up")
    until(lambda: asked(client, chat["id"], "c1")["approval_id"])
    assert len(llm.requests) == 1  # the helper hasn't begun
    answer(client, chat["id"], "c1", always=True)
    t.join(10)
    assert (tmp_path / "notes/it.md").read_text("utf-8") == "It is so.\n"
    assert unasked(client.get(url).json()) == ["write_file"]


def runner_for(tmp_path: Path, approve: Any = None, **kw: Any) -> tuple[CallRunner, list[str]]:
    """A runner whose helpers report at once. `work`: what happens while they do."""
    ran: list[str] = []
    work, ok = kw.pop("work", None), kw.pop("ok", True)

    async def run_task(prompt: str, report: Any, file: str | None) -> ToolResult:
        ran.append(prompt)
        if work:
            work()
        return ToolResult("New.", summary="0 steps", meta={"steps": [], "report": "New."}, ok=ok)

    tools = kw.pop("tools", None) or default_registry().enabled({}, None, folder=True)
    tools = helper.with_helpers(tools, helper.helper_tools(tools, {}))
    ctx = ToolContext(http=None, settings={}, work_dir=tmp_path, run_task=run_task)  # type: ignore[arg-type]
    return CallRunner(tools, ctx, approve), ran


async def test_what_cant_be_saved_fails_before_the_work(tmp_path: Path) -> None:
    runner, ran = runner_for(tmp_path)
    for to in ("../out.md", "report.docx", "."):
        r = (await runner.run("1", "task", {"prompt": "x", "save_to": to})).result
        assert not r.ok, to
    assert ran == []


async def test_a_saved_report_can_be_undone(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    runner, _ = runner_for(work)
    runner.ctx.checkpoint = checkpoints.Checkpoint(tmp_path / "chat", "r1", work)
    r = (await runner.run("1", "task", {"prompt": "x", "save_to": "a.md"})).result
    assert r.ok and (work / "a.md").exists()
    plan = checkpoints.plan_undo(tmp_path / "chat", "r1")
    assert plan is not None
    assert [(f.to_json()["path"], f.to_json()["action"]) for f in plan.files] == [
        ("a.md", "delete")
    ]


async def test_a_file_that_came_meanwhile_is_kept(tmp_path: Path) -> None:
    file = tmp_path / "a.md"
    runner, _ = runner_for(tmp_path, work=lambda: file.write_text("Mine."))
    r = (await runner.run("1", "task", {"prompt": "x", "save_to": "a.md"})).result
    assert file.read_text() == "Mine."
    # The report isn't lost.
    assert r.ok and r.text.startswith("New.") and "could NOT be saved" in r.text
    assert "path" not in r.meta


async def test_a_side_chat_saves_nothing(tmp_path: Path) -> None:
    tools = side.limited(default_registry().enabled({}, None, folder=True), {})
    runner, ran = runner_for(tmp_path, tools=tools)
    runner.ctx.side = True
    for to in ("a.md", ".env"):
        r = (await runner.run("1", "task", {"prompt": "x", "save_to": to})).result
        assert not r.ok and "side chat" in r.text and not (tmp_path / to).exists()
    assert ran == []


async def test_a_failed_helper_saves_nothing(tmp_path: Path) -> None:
    runner, _ = runner_for(tmp_path, ok=False)
    r = (await runner.run("1", "task", {"prompt": "x", "save_to": "a.md"})).result
    assert not r.ok and "Nothing was saved" in r.text and not (tmp_path / "a.md").exists()


async def test_who_is_asked_what(tmp_path: Path) -> None:
    questions: list[tuple[str, dict[str, Any]]] = []

    async def approve(_: str, tool: Any, args: Any, preview: dict[str, Any]) -> bool:
        questions.append((tool.name, dict(preview)))
        if len(questions) == 1:
            (tmp_path / "a.md").write_text("Came while the user was asked.")
        return True

    runner, ran = runner_for(tmp_path, approve)
    await runner.run("1", "task", {"prompt": "just look"})
    assert questions == [] and ran == ["just look"]
    r = (await runner.run("2", "task", {"prompt": "x", "save_to": "a.md"})).result
    # Asked again, since it would now replace a file; the helper ran once.
    assert [a[0] for a in questions] == ["write_file"] * 2
    assert [a[1]["replaces"] for a in questions] == [False, True]
    assert r.ok and ran == ["just look", "x"] and (tmp_path / "a.md").read_text() == "New.\n"
    await runner.run("3", "task", {"prompt": "x", "save_to": ".env"})
    assert questions[-1][1]["always_asks"] is True


def test_when_reports_can_be_saved() -> None:
    def params(tools: list[Any]) -> Any:
        told = helper.with_helpers(tools, helper.helper_tools(tools, {}))
        [t] = [t for t in told if t.name == "task"]
        assert ("save_to" in t.description) == ("save_to" in t.parameters["properties"])
        return t.parameters["properties"]

    tools = default_registry().enabled({}, None, folder=True)
    assert "save_to" in params(tools)
    assert "save_to" not in params([t for t in tools if t.name != "write_file"])
    # A side chat's tools are described as the main chat's, so its request begins the same.
    assert params(side.limited(tools, {})) == params(tools)
    assert "save_to" not in params(default_registry().enabled({}, None, folder=False))
