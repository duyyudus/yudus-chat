"""M4: the approval flow, run_python and MCP servers."""

import asyncio
import json
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_chats import FakeLLM, delta
from test_tools import call_chunks, chat, client, llm, send, unasked  # noqa: F401 (fixtures)
from yudus_chat import db as dbmod
from yudus_chat import mcp_store
from yudus_chat.agent_loop import Approvals
from yudus_chat.chat_store import AUTO_TOOLS, default_permissions
from yudus_chat.mcp_store import MASK
from yudus_chat.tools import run_python as rp
from yudus_chat.tools.mcp_tools import McpManager, convert_result, tool_name
from yudus_chat.tools.registry import CallRunner, Registry, Tool, ToolContext, ToolResult

ECHO_SERVER = str(Path(__file__).with_name("mcp_echo_server.py"))

# --- approvals -------------------------------------------------------------------------


async def test_approvals_answer_and_always() -> None:
    a = Approvals()
    w1 = asyncio.create_task(a.wait("c1", "t"))
    w2 = asyncio.create_task(a.wait("c2", "t"))
    w3 = asyncio.create_task(a.wait("c3", "other"))
    await asyncio.sleep(0)
    assert sorted(a.pending()) == ["c1", "c2", "c3"]
    assert a.answer("nope", True) is False
    # Always allow answers the other waiting call of the same tool too.
    assert a.answer("c1", True, always=True)
    assert await w1 and await w2
    assert a.is_allowed("t") and not a.is_allowed("other")
    a.answer("c3", False)
    assert await w3 is False
    assert a.pending() == []


class Recorder:
    """A tool that asks first and records its runs."""

    def __init__(self) -> None:
        self.runs: list[dict] = []

    async def __call__(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.runs.append(args)
        return ToolResult(f"ran {args.get('x')}", summary="ran")

    def tool(self) -> Tool:
        params = {"type": "object", "properties": {"x": {"type": "string"}}}
        return Tool("risky", "Risky", "Does things", params, self, needs_approval=True)


@pytest.fixture
def risky(client: TestClient) -> Recorder:  # noqa: F811
    rec = Recorder()
    client.app.state.tools.add(rec.tool())  # type: ignore[attr-defined]
    return rec


def send_in_background(client: TestClient, chat_id: str, content: str) -> tuple[Any, dict]:  # noqa: F811
    box: dict = {}
    t = threading.Thread(target=lambda: box.update(events=send(client, chat_id, content)))
    t.start()
    return t, box


def asked(client: TestClient, chat_id: str, call_id: str) -> dict[str, str]:  # noqa: F811
    """What an answer to the open question about a call names."""
    gen = client.app.state.generations.get(chat_id)  # type: ignore[attr-defined]
    question = gen.approvals.id_of(call_id) if gen else None
    return {
        "call_id": call_id,
        "message_id": gen.message_id if gen else "",
        "approval_id": question or "",
        # As the latest `tool_status` about it says.
        "always_id": (gen.approvals.always_id_of(call_id) if gen else None) or "",
    }


def answer(
    client: TestClient,  # noqa: F811
    chat_id: str,
    call_id: str,
    approve: bool = True,
    always: bool = False,
) -> dict:
    """Answer the call as soon as it is waiting."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        names = asked(client, chat_id, call_id)
        r = client.post(
            f"/api/chats/{chat_id}/tool-approval",
            json={**names, "approve": approve, "always": always},
        )
        if r.status_code == 200:
            return r.json()
        # Or it began to wait right after `asked` looked.
        assert r.status_code == 404 or not names["approval_id"], r.text
        time.sleep(0.02)
    raise AssertionError(f"{call_id} never waited for approval")


def test_run_and_skip(client: TestClient, llm: FakeLLM, chat: dict, risky: Recorder) -> None:  # noqa: F811
    llm.reply(*call_chunks(("c1", "risky", {"x": "a"}), ("c2", "risky", {"x": "b"})))
    llm.say("Done.")
    t, box = send_in_background(client, chat["id"], "go")
    assert answer(client, chat["id"], "c1")["tool"] == "risky"
    answer(client, chat["id"], "c2", approve=False)
    t.join(5)
    events = box["events"]
    statuses = [(d["call_id"], d["status"]) for e, d in events if e == "tool_status"]
    assert ("c1", "needs_approval") in statuses and ("c2", "needs_approval") in statuses
    waiting = {
        d["call_id"]: d["arguments"]
        for e, d in events
        if e == "tool_status" and d["status"] == "needs_approval"
    }
    assert waiting == {"c1": {"x": "a"}, "c2": {"x": "b"}}
    res = {d["call_id"]: d for e, d in events if e == "tool_result"}
    assert res["c1"]["status"] == "done" and res["c2"]["status"] == "skipped"
    assert risky.runs == [{"x": "a"}]
    tool_msgs = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["content"] == "ran a"
    assert "chose not to run" in tool_msgs[1]["content"]
    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][1]
    assert [c["status"] for c in reply["tool_calls"][0]["calls"]] == ["done", "skipped"]
    # Nothing waits now.
    r = client.post(
        f"/api/chats/{chat['id']}/tool-approval",
        json={**asked(client, chat["id"], "c1"), "approve": True},
    )
    assert r.status_code == 404


def test_always_allow_in_this_chat(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
    risky: Recorder,
) -> None:
    llm.reply(*call_chunks(("c1", "risky", {"x": "a"}), ("c2", "risky", {"x": "b"})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "go")
    answer(client, chat["id"], "c1", always=True)
    t.join(5)
    assert not t.is_alive()
    assert sorted(r["x"] for r in risky.runs) == ["a", "b"]
    assert unasked(client.get(f"/api/chats/{chat['id']}").json()) == ["risky"]

    # The next reply runs it without asking.
    llm.reply(*call_chunks(("c3", "risky", {"x": "c"})))
    llm.say("Again.")
    events = send(client, chat["id"], "again")
    assert not any(e == "tool_status" and d["status"] == "needs_approval" for e, d in events)
    assert risky.runs[-1] == {"x": "c"}

    # Clearing the list makes it ask again.
    r = client.patch(f"/api/chats/{chat['id']}", json={"allow_tools": None})
    assert unasked(r.json()) == []


def test_tools_are_allowed_one_by_one(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
    risky: Recorder,
) -> None:
    model = {k: chat[k] for k in ("endpoint_id", "model_id")}
    allow = {"allow_tools": ["risky", "other", "risky"]}
    made = client.post("/api/chats", json={**model, **allow}).json()
    assert made["allow_tools"] == ["risky", "other"]
    url = f"/api/chats/{made['id']}"
    edit = {"by": "me", "n": 5}
    r = client.patch(url, json={"ask_tools": ["risky"], "edit": edit})
    assert unasked(r.json()) == ["other"]

    # One that comes late doesn't count; having a tool ask always does.
    late = {"by": "me", "n": 4}
    assert client.patch(url, json={"permit_tools": ["risky"], "edit": late}).status_code == 409
    r = client.patch(url, json={"ask_tools": ["other"], "edit": late})
    assert unasked(r.json()) == []
    assert client.patch(url, json={"permit_tools": ["risky"], "edit": late}).status_code == 409
    newer = {"by": "me", "n": 6}
    r = client.patch(url, json={"permit_tools": ["risky"], "edit": newer})
    assert unasked(r.json()) == ["risky"]
    r = client.patch(url, json={"permit_tools": [], "edit": {"by": "me", "n": 7}})
    assert unasked(r.json()) == ["risky"]

    llm.reply(*call_chunks(("c1", "risky", {"x": "a"})))
    llm.say("Done.")
    events = send(client, made["id"], "go")
    assert not any(e == "tool_status" and d["status"] == "needs_approval" for e, d in events)
    assert risky.runs == [{"x": "a"}]


def test_a_tool_allowed_while_a_reply_is_written(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
    risky: Recorder,
) -> None:
    """The call that waits is still up to the user; those after it run."""
    llm.reply(*call_chunks(("c1", "risky", {"x": "a"})))
    llm.reply(*call_chunks(("c2", "risky", {"x": "b"})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "go")
    deadline = time.monotonic() + 5
    while not asked(client, chat["id"], "c1")["approval_id"] and time.monotonic() < deadline:
        time.sleep(0.02)
    client.patch(f"/api/chats/{chat['id']}", json={"permit_tools": ["risky"]})
    assert risky.runs == []
    answer(client, chat["id"], "c1")
    t.join(5)
    assert not t.is_alive()
    assert [r["x"] for r in risky.runs] == ["a", "b"]


def test_the_model_decides_what_to_ask(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
    risky: Recorder,
) -> None:
    url = f"/api/chats/{chat['id']}"
    client.patch(url, json={"allow_tools": ["risky"]})
    r = client.patch(url, json={"permit_tools": ["auto:risky"]})
    assert r.json()["allow_tools"] == ["auto:risky"]
    llm.reply(*call_chunks(("c1", "risky", {"x": "a", "ask_user": False})))
    llm.reply(*call_chunks(("c2", "risky", {"x": "b", "ask_user": True})))
    llm.reply(*call_chunks(("c3", "risky", {"x": "c"})))  # it didn't say
    llm.say("Done.")
    t, box = send_in_background(client, chat["id"], "go")
    answer(client, chat["id"], "c2")
    assert risky.runs[0] == {"x": "a"}
    answer(client, chat["id"], "c3", approve=False)
    t.join(5)
    assert not t.is_alive()
    assert risky.runs == [{"x": "a"}, {"x": "b"}]  # the tool never sees what was decided
    waited = [
        d["call_id"]
        for e, d in box["events"]
        if e == "tool_status" and d["status"] == "needs_approval"
    ]
    assert waited == ["c2", "c3"]
    assert all("ask_user" not in d["arguments"] for e, d in box["events"] if e == "tool_call")
    # The model sees its calls as it made them.
    past = [c for m in llm.requests[-1]["messages"] for c in m.get("tool_calls") or []]
    assert [json.loads(c["function"]["arguments"]) for c in past] == [
        {"x": "a", "ask_user": False},
        {"x": "b", "ask_user": True},
        {"x": "c"},
    ]
    [spec] = [t for t in llm.requests[-1]["tools"] if t["function"]["name"] == "risky"]
    assert "ask_user" in spec["function"]["parameters"]["required"]

    # "Always allow" takes its place, and asking again takes either away.
    llm.reply(*call_chunks(("c4", "risky", {"x": "d", "ask_user": True})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "again")
    answer(client, chat["id"], "c4", always=True)
    t.join(5)
    assert unasked(client.get(url).json()) == ["risky"]
    client.patch(url, json={"permit_tools": ["auto:risky"]})
    assert client.patch(url, json={"ask_tools": ["risky"]}).json()["allow_tools"] == []

    # Without Auto the model isn't asked to decide, and what it says doesn't count.
    llm.reply(*call_chunks(("c5", "risky", {"x": "e", "ask_user": False})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "and again")
    answer(client, chat["id"], "c5", approve=False)
    t.join(5)
    assert len(risky.runs) == 3
    [spec] = [t for t in llm.requests[-1]["tools"] if t["function"]["name"] == "risky"]
    assert "ask_user" not in spec["function"]["parameters"]["properties"]


def test_auto_counts_from_the_next_reply(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
    risky: Recorder,
) -> None:
    """In this one the model was never told what `ask_user` means."""
    llm.reply(*call_chunks(("c1", "risky", {"x": "a"})))
    llm.reply(*call_chunks(("c2", "risky", {"x": "b", "ask_user": False})))
    llm.say("Done.")
    t, _ = send_in_background(client, chat["id"], "go")
    deadline = time.monotonic() + 5
    while not asked(client, chat["id"], "c1")["approval_id"] and time.monotonic() < deadline:
        time.sleep(0.02)
    client.patch(f"/api/chats/{chat['id']}", json={"permit_tools": ["auto:risky"]})
    answer(client, chat["id"], "c1")
    answer(client, chat["id"], "c2", approve=False)
    t.join(5)
    assert not t.is_alive()
    assert risky.runs == [{"x": "a"}]


def test_the_model_decides_only_where_it_counts(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
) -> None:
    """Not for a tool that Settings has run without asking."""
    client.patch(f"/api/chats/{chat['id']}", json={"permit_tools": ["auto:run_python"]})
    for policy in ("ask", "auto"):
        on = {"tools_enabled": {"run_python": True}, "tool_approval": {"run_python": policy}}
        client.put("/api/settings", json=on)
        llm.say("Hi.")
        send(client, chat["id"], "go")
        tools = {t["function"]["name"]: t["function"] for t in llm.requests[-1]["tools"]}
        props = tools["run_python"]["parameters"]["properties"]
        assert ("ask_user" in props) == (policy == "ask")


def test_what_was_decided_is_not_shown_for_a_wrong_call(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
) -> None:
    tool = Recorder().tool()
    tool.parameters = {**tool.parameters, "required": ["x"]}
    client.app.state.tools.add(tool)  # type: ignore[attr-defined]
    client.patch(f"/api/chats/{chat['id']}", json={"permit_tools": ["auto:risky"]})
    llm.reply(*call_chunks(("c1", "risky", {"ask_user": False})))  # without x
    llm.say("Done.")
    send(client, chat["id"], "go")
    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]
    [call] = reply["tool_calls"][0]["calls"]
    assert (call["status"], call["arguments"]) == ("error", {})


def test_one_entry_per_tool(client: TestClient, chat: dict) -> None:  # noqa: F811
    both = ["risky", "auto:risky", "other"]
    made = client.post("/api/chats", json={"allow_tools": both}).json()
    assert made["allow_tools"] == ["auto:risky", "other"]
    url = f"/api/chats/{chat['id']}"
    client.patch(url, json={"allow_tools": []})
    for change in ({"allow_tools": both}, {"permit_tools": both}):
        assert client.patch(url, json=change).json()["allow_tools"] == ["auto:risky", "other"]


def test_only_a_change_that_just_asks_may_come_late(
    client: TestClient,  # noqa: F811
    chat: dict,  # noqa: F811
) -> None:
    url = f"/api/chats/{chat['id']}"

    def patch(n: int, **change: object) -> int:
        return client.patch(url, json={**change, "edit": {"by": "me", "n": n}}).status_code

    assert patch(5, permit_tools=["risky"]) == 200
    assert patch(1, ask_tools=["risky"], permit_tools=["other"]) == 409
    assert patch(1, ask_tools=["risky"], title="Old") == 409
    assert patch(1, ask_tools=["x"], allow_tools=["other"]) == 409
    assert "risky" in client.get(url).json()["allow_tools"]
    assert patch(2, allow_tools=None) == 200
    assert client.get(url).json()["allow_tools"] == []
    assert patch(4, permit_tools=["risky"]) == 409  # the newest stays the newest


def test_files_and_browser_are_up_to_the_model_by_default(
    client: TestClient,  # noqa: F811
    chat: dict,  # noqa: F811
) -> None:
    auto = default_permissions()
    assert chat["allow_tools"] == auto
    tools = client.get("/api/tools").json()
    assert {f"auto:{t['name']}" for t in tools if t["auto"]} == set(auto)
    # All of those in the folder and the browser that would ask, and no others.
    asks = {t["name"]: t["group"] for t in tools if t["needs_approval"]}
    assert {n for n, group in asks.items() if group in ("Files", "Browser")} == set(AUTO_TOOLS)
    # A chat can have them ask, also from the start.
    url = f"/api/chats/{chat['id']}"
    r = client.patch(url, json={"ask_tools": ["write_file"]})
    assert r.json()["allow_tools"] == [t for t in auto if t != "auto:write_file"]
    made = client.post("/api/chats", json={"allow_tools": []}).json()
    assert made["allow_tools"] == []


def test_stop_while_waiting(
    client: TestClient,  # noqa: F811
    llm: FakeLLM,  # noqa: F811
    chat: dict,  # noqa: F811
    risky: Recorder,
) -> None:
    llm.reply(delta(content="Let me try."), *call_chunks(("c1", "risky", {"x": "a"})))
    t, box = send_in_background(client, chat["id"], "go")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        gen = client.app.state.generations.get(chat["id"])  # type: ignore[attr-defined]
        if gen and gen.approvals.pending():
            break
        time.sleep(0.02)
    assert client.post(f"/api/chats/{chat['id']}/stop").json() == {
        "stopped": True,
        "stopping": False,
    }
    t.join(5)
    assert box["events"][-1][0] == "done"
    assert risky.runs == []
    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][1]
    assert reply["stats"]["status"] == "stopped"
    assert reply["tool_calls"][0]["calls"][0]["status"] == "cancelled"


def test_approval_settings(client: TestClient) -> None:  # noqa: F811
    py = next(t for t in client.get("/api/tools").json() if t["name"] == "run_python")
    assert py["needs_approval"] and not py["available"]
    client.put(
        "/api/settings",
        json={"tools_enabled": {"run_python": True}, "tool_approval": {"run_python": "auto"}},
    )
    py = next(t for t in client.get("/api/tools").json() if t["name"] == "run_python")
    assert py["available"] and not py["needs_approval"]
    assert client.put("/api/settings", json={"tool_approval": {"x": "maybe"}}).status_code == 422
    assert client.put("/api/settings", json={"run_python": {"timeout": 0}}).status_code == 422


# --- run_python ------------------------------------------------------------------------


async def run_snippet(code: str, **settings: Any) -> ToolResult:
    ctx = ToolContext(http=None, settings={"run_python": settings})  # type: ignore[arg-type]
    return await rp.run({"code": code}, ctx)


async def test_python_output_and_last_expression() -> None:
    r = await run_snippet("print('hi')\nx = 6\nx * 7")
    assert r.ok and r.meta["stdout"] == "hi" and r.meta["result"] == "42"
    assert r.text == "stdout:\nhi\n\nresult:\n42"
    r = await run_snippet("x = 1")
    assert r.ok and "no output" in r.text


async def test_python_errors_show_the_snippet_only() -> None:
    r = await run_snippet("def f():\n    return 1 / 0\nf()")
    assert not r.ok and r.summary == "Exit code 1"
    assert 'File "<snippet>", line 2, in f' in r.meta["stderr"]
    assert "ZeroDivisionError" in r.meta["stderr"]
    assert "RUNNER" not in r.meta["stderr"] and "<string>" not in r.meta["stderr"]
    r = await run_snippet("x = (")
    assert not r.ok and "SyntaxError" in r.text


async def test_python_timeout_and_output_cap() -> None:
    started = time.monotonic()
    r = await run_snippet("print('step 1')\nwhile True: pass", timeout=1)
    assert not r.ok and r.meta["timed_out"] and "time limit" in r.text
    assert r.meta["stdout"] == "step 1"
    assert time.monotonic() - started < 10
    r = await run_snippet("print('x' * 50_000)")
    assert len(r.meta["stdout"]) == rp.OUTPUT_CAP and "[stdout cut off]" in r.text


async def test_python_env_is_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YUDUS_SECRET_KEY", "sk-123")
    r = await run_snippet("import os\nsorted(os.environ)")
    assert "YUDUS_SECRET_KEY" not in r.meta["result"]
    r = await run_snippet("import os\nos.getcwd()")
    assert "yudus-py-" in r.meta["result"]


async def test_python_images_go_to_the_card(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rp, "MAX_IMAGES", 2)
    code = """
import os, pathlib
os.makedirs(".cache"); os.makedirs("out")
names = ["b.png", "out/a.SVG", "c.jpg", ".cache/icon.png", "notes.txt"]
for i, name in enumerate(names):
    pathlib.Path(name).write_bytes(b"hi")
    os.utime(name, (i + 1, i + 1))
open("empty.png", "w").close()
"""
    r = await run_snippet(code)
    assert r.meta["images"] == [
        {"name": "b.png", "mime_type": "image/png", "data": "aGk=", "number": 1},
        {"name": "a.SVG", "mime_type": "image/svg+xml", "data": "aGk=", "number": 2},
    ]
    assert "these images below the code: b.png (picture 1), a.SVG (picture 2)" in r.text
    assert "1 images were not shown" in r.text and "aGk" not in r.text
    # The model gets them too, to check, but only kinds that every server takes.
    assert r.model_images == ["data:image/png;base64,aGk="] and "check them" in r.text
    none = await run_snippet("1")
    assert "images" not in none.meta and not none.model_images and "check them" not in none.text


async def test_python_shows_the_model_a_few_images(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rp, "MODEL_IMAGES", 2)
    r = await run_snippet("for n in 'abc':\n    open(n + '.jpg', 'wb').write(b'hi')")
    assert len(r.meta["images"]) == 3
    assert r.model_images == ["data:image/jpeg;base64,aGk="] * 2


async def test_python_pictures_made_again() -> None:
    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    code = "open('a.png', 'wb').write(b'hi')\n"
    first = await rp.run({"code": code}, ctx)
    # One that failed takes the place of nothing, but what it made can be made again too.
    failed = await rp.run({"code": code + "1 / 0", "replaces": [1]}, ctx)
    again = await rp.run({"code": code, "replaces": [1, 2]}, ctx)
    nothing = await rp.run({"code": "1", "replaces": [3]}, ctx)
    assert [r.meta["images"][0]["number"] for r in (first, failed, again)] == [1, 2, 3]
    assert [r.meta.get("replaces") for r in (first, failed, again, nothing)] == [
        None,
        None,
        [1, 2],
        None,
    ]


async def test_python_missing_package_says_how_to_install() -> None:
    r = await run_snippet("import nosuchpkg.sub")
    assert not r.ok and "nosuchpkg is not installed" in r.text and "`packages`" in r.text


async def test_python_matplotlib_figures(tmp_path: Path) -> None:
    """Needs matplotlib: uv run --with matplotlib pytest -k matplotlib"""
    pytest.importorskip("matplotlib")

    async def names(code: str) -> list[str]:
        r = await run_snippet("import matplotlib.pyplot as plt\n" + code)
        assert r.ok and not r.meta["stderr"], r.text
        return [i["name"] for i in r.meta.get("images", [])]

    two = "plt.plot([1, 2])\nplt.show()\nplt.plot([2, 1])\nplt.show()"
    assert await names(two) == ["figure-1.png", "figure-2.png"]
    assert await names("plt.plot([1, 2])") == ["figure-1.png"]  # never shown
    assert await names("fig, ax = plt.subplots()\nfig.show()") == ["figure-1.png"]
    # Saved and shown: once. Saved elsewhere, or as something a page can't show: still shown.
    assert await names("plt.plot([1])\nplt.savefig('a.png')\nplt.show()") == ["a.png"]
    assert await names("plt.plot([1])\nplt.savefig('a.pdf')\nplt.show()") == ["figure-1.png"]
    away = str(tmp_path / "a.png")
    assert await names(f"plt.plot([1])\nplt.savefig({away!r})") == ["figure-1.png"]
    assert await names("plt.switch_backend('agg')\nplt.figure()\nplt.show()") == []


async def test_python_stop_kills_the_process() -> None:
    task = asyncio.create_task(run_snippet("import time\ntime.sleep(30)"))
    await asyncio.sleep(0.5)
    task.cancel()
    started = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 5


def test_parse_packages() -> None:
    assert rp.parse_packages("numpy, pandas>=2  sympy --index-url x") == [
        "numpy",
        "pandas>=2",
        "sympy",
        "x",
    ]
    assert rp.parse_packages("pandas >= 2, < 3, six\nrequests[socks]") == [
        "pandas>=2,<3",
        "six",
        "requests[socks]",
    ]


async def test_python_installs_packages_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []

    def install(venv: Path, packages: list[str]) -> tuple[bool, str]:
        asked.append(packages)
        if "nope" in packages:
            return False, "No matching package"
        site = next(venv.rglob("site-packages"))
        (site / "fakepkg.py").write_text("x = 7")
        return True, "ok"

    monkeypatch.setattr(rp, "install_packages", install)
    ctx = ToolContext(http=None, settings={}, data_dir=tmp_path)  # type: ignore[arg-type]
    runner = CallRunner([rp.TOOL], ctx)
    code = "import fakepkg; fakepkg.x"
    out = await runner.run("1", "run_python", {"code": code, "packages": ["fakepkg", "six"]})
    assert out.result.meta["result"] == "7"
    await runner.run("2", "run_python", {"code": "1", "requirements": "a, b"})
    out = await runner.run("3", "run_python", {"code": "print('ran')", "packages": ["nope"]})
    assert not out.result.ok and "No matching package" in out.result.text
    assert "stdout" not in out.result.meta
    assert asked == [["fakepkg", "six"], ["a", "b"], ["nope"]]


def test_run_python_through_a_reply(client: TestClient, llm: FakeLLM, chat: dict) -> None:  # noqa: F811
    client.put("/api/settings", json={"tools_enabled": {"run_python": True}})
    llm.reply(*call_chunks(("c1", "run_python", {"python": "sum(range(10))"})))
    llm.say("It is 45.")
    t, box = send_in_background(client, chat["id"], "add 0..9")
    answer(client, chat["id"], "c1")
    t.join(10)
    first, second = llm.requests
    assert "run_python" in [x["function"]["name"] for x in first["tools"]]
    assert "run_python" in first["messages"][0]["content"]
    result = next(d for e, d in box["events"] if e == "tool_result")
    assert result["ok"] and result["meta"]["result"] == "45"
    tool_msg = second["messages"][-1]
    assert tool_msg == {"role": "tool", "tool_call_id": "c1", "content": "result:\n45"}


async def test_python_env_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[list[str]] = []

    def install(venv: Path, packages: list[str]) -> tuple[bool, str]:
        installed.append(packages)
        return True, "ok"

    monkeypatch.setattr(rp, "install_packages", install)
    status = await rp.env_status(tmp_path)
    assert not status["exists"] and not status["folder_exists"]
    assert status["path"] == str(tmp_path / rp.ENV_DIRNAME)

    assert (await rp.setup_env(tmp_path, ""))["ok"]
    extra = tmp_path / rp.ENV_DIRNAME / "added.txt"
    extra.write_text("x")
    assert (await rp.setup_env(tmp_path, "numpy"))["ok"] and extra.exists()
    assert (await rp.setup_env(tmp_path, "numpy", reset=True))["ok"]
    assert installed == [[], ["numpy"], ["numpy"]]
    status = await rp.env_status(tmp_path)
    assert status["exists"] and status["version"] and not extra.exists()
    assert not list(tmp_path.glob("*.old-*"))  # noqa: ASYNC240


async def test_python_env_reset_refused_leaves_it_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv = tmp_path / rp.ENV_DIRNAME
    venv.mkdir()
    (venv / "keep.txt").write_text("x")

    def refuse(self: Path, target: Path) -> Path:
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "rename", refuse)
    r = await rp.setup_env(tmp_path, "", reset=True)
    assert not r["ok"] and "in use" in r["log"]
    assert (venv / "keep.txt").exists()


async def test_python_env_is_not_reset_under_a_run(tmp_path: Path) -> None:
    ctx = ToolContext(http=None, settings={}, data_dir=tmp_path)  # type: ignore[arg-type]
    assert (await rp.setup_env(tmp_path, ""))["ok"]
    task = asyncio.create_task(rp.run({"code": "import time; time.sleep(1.5); 7"}, ctx))
    await asyncio.sleep(0.5)
    r = await rp.setup_env(tmp_path, "", reset=True)
    assert not r["ok"] and "running" in r["log"]
    assert (await task).meta["result"] == "7"
    assert (await rp.setup_env(tmp_path, "", reset=True))["ok"]


# --- MCP -------------------------------------------------------------------------------


def echo_server(**over: Any) -> mcp_store.McpServer:
    fields: dict[str, Any] = {
        "id": "s1",
        "name": "echo",
        "transport": "stdio",
        "created_at": "",
        "command": sys.executable,
        "args": [ECHO_SERVER],
        "env": {"ECHO_TOKEN": "tok-1"},
    }
    return mcp_store.McpServer(**{**fields, **over})


def test_tool_names_and_config_import() -> None:
    assert tool_name("my server", "do.it") == "my_server__do_it"
    assert len(tool_name("s" * 40, "t" * 40)) == 64
    stdio = mcp_store.from_config(
        "files", {"command": "npx", "args": ["-y", "srv", 1], "env": {"A": "b"}}
    )
    assert stdio == {
        "name": "files",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "srv", "1"],
        "env": {"A": "b"},
        "enabled": True,
    }
    http = mcp_store.from_config("remote one", {"url": "https://x.dev/mcp", "headers": {"K": "v"}})
    assert http["transport"] == "http" and http["name"] == "remote-one"
    with pytest.raises(ValueError, match="command"):
        mcp_store.from_config("x", {"args": []})


def test_convert_result() -> None:
    from mcp_types import (
        BlobResourceContents,
        CallToolResult,
        EmbeddedResource,
        ImageContent,
        TextContent,
    )

    ok = convert_result(
        CallToolResult(
            content=[
                TextContent(type="text", text="line one\nline two"),
                ImageContent(type="image", data="aGk=", mime_type="image/png"),
            ]
        )
    )
    assert ok.ok and ok.summary == "line one"
    assert ok.text == "line one\nline two\n\n[image: image/png]"
    assert ok.meta["images"] == [{"mime_type": "image/png", "data": "aGk="}]
    big = ImageContent(type="image", data="A" * 4_000_004, mime_type="image/png")
    blob = BlobResourceContents(uri="file:///a.png", mime_type="image/png", blob="aGk=")
    mixed = convert_result(
        CallToolResult(content=[big, EmbeddedResource(type="resource", resource=blob)])
    )
    assert mixed.meta["images"] == [{"mime_type": "image/png", "data": "aGk="}]
    assert "not shown to the user" in mixed.text
    no = [TextContent(type="text", text="no")]
    bad = convert_result(CallToolResult(content=no, is_error=True))
    assert not bad.ok and bad.text == "Error: no"
    structured = convert_result(CallToolResult(content=[], structured_content={"a": 1}))
    assert '"a": 1' in structured.text


async def test_mcp_stdio_server_tools_and_policies() -> None:
    registry = Registry()
    manager = McpManager(registry)
    server = echo_server(tool_policy={"fail": "auto", "token": "off"})
    try:
        await manager.restart(server, wait=30)
        status = manager.status(server)
        assert status["status"] == "connected", status
        assert sorted(t["name"] for t in status["tools"]) == ["add", "fail", "shout", "token"]
        names = sorted(t.name for t in registry.all())
        assert names == ["echo__add", "echo__fail", "echo__shout"]  # token is off
        add = registry.get("echo__add")
        assert add is not None and add.needs_approval and add.server == "echo"
        assert add.parameters["properties"].keys() == {"a", "b"}
        fail = registry.get("echo__fail")
        assert fail is not None and not fail.needs_approval

        ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
        r = await add.run({"a": 2, "b": 3}, ctx)
        assert r.ok and r.text == "5"
        r = await fail.run({}, ctx)
        assert not r.ok and r.text.startswith("Error:")

        # A policy change re-registers without reconnecting; the env reaches the server.
        server.tool_policy = {"token": "auto"}
        manager.update_server(server)
        token = registry.get("echo__token")
        assert token is not None and (await token.run({}, ctx)).text == "tok-1"
    finally:
        await manager.close()
    assert registry.all() == []
    assert manager.status(server)["status"] == "stopped"


async def test_mcp_bad_command_reports_the_error() -> None:
    manager = McpManager(Registry())
    server = echo_server(command=sys.executable, args=["-c", "import sys; sys.exit('boom')"])
    try:
        await manager.restart(server, wait=30)
        status = manager.status(server)
        assert status["status"] == "error" and status["error"]
    finally:
        await manager.close()


@pytest.fixture
def mcp_client() -> Iterator[TestClient]:
    from yudus_chat.main import create_app

    with TestClient(create_app(static_dir=None)) as c:
        yield c


def test_mcp_servers_api(mcp_client: TestClient) -> None:
    c = mcp_client
    r = c.post(
        "/api/mcp-servers/import",
        json={
            "config": {
                "mcpServers": {
                    "echo": {
                        "command": sys.executable,
                        "args": [ECHO_SERVER],
                        "env": {"ECHO_TOKEN": "secret"},
                    },
                    "broken": {"args": []},
                }
            }
        },
    )
    body = r.json()
    assert [s["name"] for s in body["added"]] == ["echo"] and len(body["errors"]) == 1
    (echo,) = c.get("/api/mcp-servers").json()
    assert echo["env"] == {"ECHO_TOKEN": MASK}  # never sent back
    assert echo["status"] == "stopped"  # MCP servers are off app-wide by default
    assert c.post(f"/api/mcp-servers/{echo['id']}/restart").status_code == 409

    c.put("/api/settings", json={"mcp_enabled": True})
    s = c.post(f"/api/mcp-servers/{echo['id']}/restart").json()
    assert s["status"] == "connected", s
    assert {t["id"] for t in s["tools"]} >= {"echo__add", "echo__shout"}
    tools = {t["name"]: t for t in c.get("/api/tools").json()}
    assert tools["echo__add"]["server"] == "echo" and tools["echo__add"]["needs_approval"]

    s = c.patch(
        f"/api/mcp-servers/{echo['id']}", json={"tool_policy": {"add": "auto", "shout": "off"}}
    ).json()
    assert s["status"] == "connected"
    tools = {t["name"]: t for t in c.get("/api/tools").json()}
    assert not tools["echo__add"]["needs_approval"] and "echo__shout" not in tools

    # A new name keeps the connection, and the tools have it at once.
    s = c.patch(f"/api/mcp-servers/{echo['id']}", json={"name": "renamed"}).json()
    assert s["status"] == "connected" and "renamed__add" in {t["id"] for t in s["tools"]}
    names = {t["name"] for t in c.get("/api/tools").json() if t["server"]}
    assert names == {"renamed__add", "renamed__fail", "renamed__token"}
    c.patch(f"/api/mcp-servers/{echo['id']}", json={"name": "echo"})

    # The masked value keeps the saved secret.
    c.patch(f"/api/mcp-servers/{echo['id']}", json={"env": {"ECHO_TOKEN": MASK}})
    server = c.portal.call(_get_server, c, echo["id"])  # type: ignore[union-attr]
    assert server.env == {"ECHO_TOKEN": "secret"}

    assert c.post("/api/mcp-servers", json={"name": "echo", "transport": "http"}).status_code in (
        409,
        422,
    )
    assert (
        c.post(
            "/api/mcp-servers", json={"name": "web", "transport": "http", "url": "ftp://x"}
        ).status_code
        == 422
    )

    c.delete(f"/api/mcp-servers/{echo['id']}")
    assert c.get("/api/mcp-servers").json() == []
    assert not any(t["server"] for t in c.get("/api/tools").json())


async def _get_server(c: TestClient, server_id: str) -> mcp_store.McpServer:
    s = await mcp_store.get(c.app.state.db, server_id)  # type: ignore[attr-defined]
    assert s is not None
    return s


async def test_migration_adds_m4_tables() -> None:
    db = await dbmod.connect(None)
    async with db.execute("PRAGMA user_version") as cur:
        row = await cur.fetchone()
    assert row is not None and row[0] == len(dbmod.MIGRATIONS) >= 3
    s = await mcp_store.create(db, name="a", transport="http", url="https://x")
    assert (await mcp_store.get(db, s.id)) == s
    await db.close()
