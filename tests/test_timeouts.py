"""Waiting for the model: a limit until the first token, then a shorter one between chunks."""

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient

from yudus_chat.agent_loop import stream_timeouts
from yudus_chat.endpoint_store import Endpoint
from yudus_chat.llm.client import UpstreamError, duration, stream_chat
from yudus_chat.main import create_app

EP = Endpoint(
    id="e", name="fake", base_url="http://llm.test/v1", api_key=None, enabled=True,
    kind="generic", sort=0, created_at="",
)  # fmt: skip


def chunk(text: str = "", **delta: object) -> bytes:
    d = {"content": text, **delta} if text else delta
    return f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n".encode()


def server(*steps: bytes | float) -> httpx.AsyncClient:
    """A model server that sends `steps` in order: bytes are sent, numbers are pauses."""

    async def body() -> AsyncIterator[bytes]:
        for step in steps:
            if isinstance(step, float):
                await asyncio.sleep(step)
            else:
                yield step

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def collect(client: httpx.AsyncClient, **kw: float) -> list[tuple[str, dict]]:
    events = []
    async with client:
        async for ev in stream_chat(client, EP, {"model": "m", "messages": []}, **kw):
            events.append(ev)
    return events


def texts(events: list[tuple[str, dict]]) -> str:
    return "".join(d["text"] for e, d in events if e == "content_delta")


async def test_slow_first_token_is_fine_within_the_limit() -> None:
    # A long wait before the first token (model loading), then quick chunks.
    client = server(0.3, chunk("Hel"), 0.05, chunk("lo"), b"data: [DONE]\n\n")
    events = await collect(client, first_token_timeout=1.0, idle_timeout=0.1)
    assert texts(events) == "Hello"
    assert events[-1] == ("done", {"finish_reason": "stop"})


async def test_no_first_token_in_time() -> None:
    # Chunks without a token (role only) don't count as progress.
    client = server(chunk(role="assistant"), 0.1, chunk(role="assistant"), 1.0, chunk("late"))
    with pytest.raises(UpstreamError, match=r"sent nothing for 0\.3 seconds.*loading the model"):
        await collect(client, first_token_timeout=0.3, idle_timeout=5.0)


async def test_prompt_progress_counts_as_a_sign_of_life() -> None:
    def progress(n: int) -> bytes:
        p = {"total": 3, "cache": 0, "processed": n}
        return f"data: {json.dumps({'choices': [], 'prompt_progress': p})}\n\n".encode()

    client = server(progress(1), 0.3, progress(2), 0.3, progress(3), 0.3, chunk("Hi"),
                    b"data: [DONE]\n\n")  # fmt: skip
    events = await collect(client, first_token_timeout=0.5, idle_timeout=0.5)
    assert texts(events) == "Hi"
    with pytest.raises(UpstreamError, match="sent nothing"):
        await collect(server(progress(1), 1.0, chunk("x")), first_token_timeout=0.3)


async def test_server_stalls_mid_reply() -> None:
    client = server(chunk("Hi"), 0.05, chunk(" there"), 1.0, chunk("!"))
    events: list[tuple[str, dict]] = []
    with pytest.raises(UpstreamError, match=r"stopped sending for 0\.2 seconds in the middle"):
        async with client:
            async for ev in stream_chat(
                client, EP, {"model": "m", "messages": []},
                first_token_timeout=5.0, idle_timeout=0.2,
            ):  # fmt: skip
                events.append(ev)
    assert texts(events) == "Hi there"  # what came before the stall still reached the reply


async def test_reasoning_counts_as_the_first_token() -> None:
    client = server(chunk(reasoning_content="hmm"), 0.15, chunk(reasoning_content="…"),
                    0.15, chunk("ok"), b"data: [DONE]\n\n")  # fmt: skip
    # Each gap is under the idle limit; together they're over the first-token limit.
    events = await collect(client, first_token_timeout=0.2, idle_timeout=0.3)
    assert texts(events) == "ok"


async def test_headers_never_come() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(UpstreamError, match="sent nothing for 10 minutes"):
        await collect(client, first_token_timeout=600.0)


def test_duration_wording() -> None:
    assert duration(600) == "10 minutes"
    assert duration(90) == "90 seconds"
    assert duration(0.5) == "0.5 seconds"


def test_stream_timeouts_from_settings() -> None:
    assert stream_timeouts(None) == {}
    assert stream_timeouts({"first_token": 900, "between_tokens": 60}) == {
        "first_token_timeout": 900.0,
        "idle_timeout": 60.0,
    }
    assert stream_timeouts({"first_token": 0, "between_tokens": True}) == {}


def test_timeout_settings_validate() -> None:
    with TestClient(create_app(static_dir=None)) as c:
        assert c.get("/api/settings").json()["timeouts"] == {
            "first_token": 600,
            "between_tokens": 180,
        }
        res = c.put("/api/settings", json={"timeouts": {"first_token": 1200, "between_tokens": 60}})
        assert res.json()["timeouts"] == {"first_token": 1200, "between_tokens": 60}
        assert c.put("/api/settings", json={"timeouts": {"first_token": 5}}).status_code == 422
