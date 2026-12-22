"""Leaving out the oldest tool results before the context is full, and remembering it."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_cut_short import app, ask, folder_chat  # noqa: F401 (fixture)
from test_tools import call_chunks, llm  # noqa: F401 (fixture)
from yudus_chat.context_fit import (
    TRIMMED_RESULT,
    ContextFit,
    from_stats,
    message_chars,
    tools_chars,
)
from yudus_chat.llm.client import ContextFullError

BIG = 7_000  # characters: 2,000 tokens at the ratio used before the server has said


def talk(*results: tuple[str, int], answered: bool = True) -> list[dict]:
    """A conversation with one round per result: (tool name, characters)."""
    out: list[dict] = [{"role": "user", "content": "q"}]
    for i, (name, size) in enumerate(results):
        call = {"id": "same id", "type": "function", "function": {"name": name, "arguments": "{}"}}
        out.append({"role": "assistant", "content": "", "tool_calls": [call]})
        out.append({"role": "tool", "tool_call_id": "same id", "content": str(i) * size})
    return [*out, {"role": "assistant", "content": "a"}] if answered else out


def left(fit: ContextFit, messages: list[dict]) -> str:
    """The results as sent: "-" for one that is left out, else its number."""
    sent = [m["content"] for m in fit.apply(messages)[0] if m["role"] == "tool"]
    return "".join("-" if c == TRIMMED_RESULT else c[0] for c in sent)


def test_the_oldest_results_go_first_and_only_as_many_as_needed() -> None:
    messages = talk(*[("read_file", BIG)] * 8)  # 16,000 tokens
    fit = ContextFit(21_000)
    fit.make_room(messages)
    assert left(fit, messages) == "01234567"  # 76% full: nothing to do
    fit = ContextFit(19_000)
    fit.make_room(messages)
    assert left(fit, messages) == "---34567"  # 84%: down to 60% at once
    assert fit.apply(messages)[1] == 3
    assert messages[2]["content"] == "0" * BIG  # the input is left alone

    # No more until it is 80% full again.
    messages += talk(("read_file", BIG))
    fit.make_room(messages)
    assert left(fit, messages) == "---345670"


def test_what_stays() -> None:
    kept = [("skill", BIG), ("read_file", 200), ("read_file", BIG)]
    messages = talk(*kept, ("read_file", BIG), answered=False)
    fit = ContextFit(1_000)  # far too small
    fit.make_room(messages)
    # The skill, the short result and the one being answered.
    assert left(fit, messages) == "01-3"


def test_small_gains_are_not_worth_a_changed_prompt() -> None:
    messages = [{"role": "user", "content": "x" * 90_000}, *talk(("read_file", 1_000))]
    fit = ContextFit(30_000)
    fit.make_room(messages)
    assert fit.left_out == 0
    # But when the server refuses the request, everything counts.
    assert fit.refused(messages, ContextFullError("full"))
    assert left(fit, messages) == "-"
    assert not fit.refused(messages, ContextFullError("full"))


def test_a_refusal_teaches_the_real_sizes() -> None:
    messages = talk(*[("read_file", BIG)] * 10)
    fit = ContextFit()  # the context's size isn't known
    fit.make_room(messages)
    assert fit.left_out == 0
    fit.sending({"messages": messages})
    # Two characters per token (numbers, say): 35,000 tokens for a context of 20,000.
    assert fit.refused(messages, ContextFullError("full", prompt_tokens=35_000, n_ctx=20_000))
    assert left(fit, messages) == "-------789"  # 60% of 20,000 is three results and a bit
    assert fit.context_len == 20_000 and fit.chars_per_token == pytest.approx(2, abs=0.01)


def test_a_cut_prompt_does_not_count_as_huge_tokens() -> None:
    fit = ContextFit(4_096)
    fit.sending({"messages": talk(("read_file", 100_000))})
    fit.answered({"prompt_tokens": 4_096})  # Ollama cut it and says nothing
    assert fit.chars_per_token == 3.5
    fit.answered({"prompt_tokens": 40_000})
    assert fit.chars_per_token == pytest.approx(2.5, abs=0.01)


def test_images_count_as_images() -> None:
    url = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 900_000}}
    messages = [*talk(("read_file", BIG)), {"role": "user", "content": [url]}]
    fit = ContextFit(10_000)
    fit.make_room(messages)
    assert fit.left_out == 0


def test_stats_of_a_branch() -> None:
    assert from_stats([]) == (0, None)
    stats = [{"left_out": 2, "chars_per_token": 3}, {"status": "done"}, {"chars_per_token": 2.5}]
    assert from_stats(stats) == (2, 2.5)
    assert from_stats([{"left_out": "x", "chars_per_token": 900}]) == (0, None)


def results(request: dict) -> list[str]:
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


def set_context(app: TestClient, tokens: int) -> None:  # noqa: F811
    ep = app.get("/api/endpoints").json()[0]["id"]
    r = app.put(f"/api/models/{ep}/m", json={"context_len": tokens})
    assert r.status_code == 200, r.text


def test_a_chat_makes_room_before_it_is_full_and_remembers(
    app: TestClient,  # noqa: F811
    llm,  # noqa: F811
    tmp_path: Path,
) -> None:
    cid = folder_chat(app, tmp_path)
    work = tmp_path / "work"
    for i in range(4):
        (work / f"{i}.txt").write_text(f"file{i} is here\n" * 1_000)
        llm.reply(*call_chunks((f"c{i}", "read_file", {"path": f"{i}.txt"})))
    llm.say("Read them.")
    ask(app, cid, "read all four")
    everything = llm.requests[-1]
    assert not any(r == TRIMMED_RESULT for r in results(everything))

    # The same conversation in a context it nearly fills.
    chars = tools_chars(everything["tools"]) + sum(map(message_chars, everything["messages"]))
    set_context(app, int(chars / 3.5 / 0.85))
    llm.say("Yes.")
    events = ask(app, cid, "go on")
    [count] = [d["count"] for e, d in events if e == "context_trimmed"]
    sent = results(llm.requests[-1])
    assert sent == [TRIMMED_RESULT] * count + results(everything)[count:]
    assert count == 2

    # The next reply sends the very same prompt further on, and says nothing about it again.
    before = llm.requests[-1]["messages"]
    llm.say("Sure.")
    events = ask(app, cid, "and now?")
    assert not [e for e, _ in events if e == "context_trimmed"]
    assert llm.requests[-1]["messages"][: len(before)] == before

    # Another branch, from before that: its own, with everything still there.
    set_context(app, 1_000_000)
    first = app.get(f"/api/chats/{cid}").json()["messages"][1]["id"]
    llm.say("Other.")
    r = app.post(f"/api/chats/{cid}/messages", json={"content": "x", "parent_id": first})
    assert r.status_code == 200
    assert results(llm.requests[-1]) == results(everything)


def test_a_subfolders_instructions_come_again_when_they_were_left_out(
    app: TestClient,  # noqa: F811
    llm,  # noqa: F811
    tmp_path: Path,
) -> None:
    cid = folder_chat(app, tmp_path)
    sub = tmp_path / "work" / "src"
    sub.mkdir()
    (sub / "AGENTS.md").write_text("Use tabs here.\n")
    (sub / "a.py").write_text("a = 1  # long\n" * 500)
    read = ("read_file", {"path": "src/a.py"})
    llm.reply(*call_chunks(("c1", *read)))
    llm.reply(*call_chunks(("c2", "list_files", {"path": "src"})))
    llm.reply({"error": {"type": "exceed_context_size_error", "message": "too long"}})
    llm.reply(*call_chunks(("c3", "read_file", {"path": "src/a.py", "limit": 5})))
    llm.say("Done.")
    ask(app, cid, "look at a.py")
    first, _, again = results(llm.requests[-1])
    assert first == TRIMMED_RESULT
    assert "Use tabs here." in again
