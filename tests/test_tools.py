"""M3: tool registry, argument repair, web_search tiers, fetch_page + SSRF guard, the agent loop."""

import asyncio
import json
import socket
import threading
from collections.abc import Iterator
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar

import httpcore
import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from test_chats import COMPLETIONS, LLM, FakeLLM, delta, parse_sse, text_of
from yudus_chat import db as dbmod
from yudus_chat import pdf
from yudus_chat.browser import Browsers
from yudus_chat.chat_store import Chats, Message, new_id, now
from yudus_chat.endpoint_store import create as create_endpoint
from yudus_chat.generation import Generation, Generations, new_reply, run_reply
from yudus_chat.llm.client import _Turn, parse_text_tool_calls
from yudus_chat.main import create_app
from yudus_chat.settings_store import DEFAULTS
from yudus_chat.tools import calculate, search_apis
from yudus_chat.tools import fetch_page as fp
from yudus_chat.tools import web_search as ws
from yudus_chat.tools.registry import (
    ArgumentError,
    CallRunner,
    Tool,
    ToolContext,
    ToolResult,
    normalize_arguments,
    parse_arguments,
    truncate,
)

# --- arguments -------------------------------------------------------------------------


BROWSER = ["browser_open", "browser_read", "browser_act"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"query": "x"}', {"query": "x"}),
        ({"query": "x"}, {"query": "x"}),
        ("", {}),
        (None, {}),
        ('{"query": "x",}', {"query": "x"}),  # trailing comma
        ('{"query": "x"', {"query": "x"}),  # unclosed brace
        ('{"query": "unterminated', {"query": "unterminated"}),
        ('{"a": [1, 2', {"a": [1, 2]}),
        ('```json\n{"query": "x"}\n```', {"query": "x"}),
        ('"{\\"query\\": \\"x\\"}"', {"query": "x"}),  # encoded twice
    ],
)
def test_parse_arguments_repairs(raw: Any, expected: dict) -> None:
    assert parse_arguments(raw) == expected


@pytest.mark.parametrize("raw", ["not json at all", "[1, 2]", "42"])
def test_parse_arguments_rejects(raw: str) -> None:
    with pytest.raises(ArgumentError):
        parse_arguments(raw)


def test_normalize_aliases_and_types() -> None:
    assert normalize_arguments(ws.TOOL, {"q": "cats", "num_results": "3", "junk": 1}) == {
        "query": "cats",
        "max_results": 3,
    }
    assert normalize_arguments(ws.TOOL, {"Search_Query": "dogs"}) == {"query": "dogs"}
    # The real name wins over an alias.
    assert normalize_arguments(ws.TOOL, {"query": "a", "q": "b"}) == {"query": "a"}
    assert normalize_arguments(fp.TOOL, {"uri": "https://x.org", "offset": 12000}) == {
        "url": "https://x.org",
        "start": 12000,
    }
    with pytest.raises(ArgumentError, match="query"):
        normalize_arguments(ws.TOOL, {"nothing": 1})
    with pytest.raises(ArgumentError, match="integer"):
        normalize_arguments(ws.TOOL, {"query": "x", "max_results": "many"})


def test_truncate() -> None:
    assert truncate("abc", 10) == "abc"
    out = truncate("x" * 50, 10)
    assert out.startswith("x" * 10) and "cut off at 10" in out


async def test_runner_errors_go_back_to_the_model() -> None:
    async def boom(args: dict, ctx: ToolContext) -> ToolResult:
        raise RuntimeError("kaput")

    async def slow(args: dict, ctx: ToolContext) -> ToolResult:
        await asyncio.sleep(5)
        return ToolResult("late")

    params = {"type": "object", "properties": {}}
    tools = [
        Tool("boom", "Boom", "", params, boom),
        Tool("slow", "Slow", "", params, slow, timeout=0.05),
    ]
    runner = CallRunner(tools, ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    unknown = await runner.run("1", "nope", "{}")
    assert not unknown.result.ok and "no tool named 'nope'" in unknown.result.text
    bad = await runner.run("2", "boom", "{{{")
    assert not bad.result.ok and "not valid JSON" in bad.result.text
    failed = await runner.run("3", "boom", "{}")
    assert not failed.result.ok and failed.result.text == "Error: kaput"
    late = await runner.run("4", "slow", "{}")
    assert not late.result.ok and "timed out" in late.result.text


async def test_runner_reuses_identical_calls() -> None:
    calls = 0

    async def count(args: dict, ctx: ToolContext) -> ToolResult:
        nonlocal calls
        calls += 1
        return ToolResult("y" * 100)

    tool = Tool("t", "T", "", {"type": "object", "properties": {"a": {"type": "string"}}}, count)
    runner = CallRunner([tool], ToolContext(http=None, settings={"tool_result_limit": 50}))  # type: ignore[arg-type]
    first = await runner.run("1", "t", '{"a": "x"}')
    again = await runner.run("2", "t", {"a": "x"})
    other = await runner.run("3", "t", {"a": "z"})
    assert calls == 2
    assert again.cached and not first.cached and not other.cached
    assert again.result.text == first.result.text  # truncated once, not twice
    assert "cut off at 50" in first.result.text


# --- streamed tool calls ---------------------------------------------------------------


def _turn_events(turn: _Turn, *chunks: dict) -> list[tuple[str, dict]]:
    events = []
    for c in chunks:
        events.extend(turn.chunk(c))
    return events + turn.finish()


def test_tool_call_deltas_across_chunks() -> None:
    def tc(**kw: Any) -> dict:
        return delta(tool_calls=[kw])

    events = _turn_events(
        _Turn(),
        tc(index=0, id="call_1", type="function", function={"name": "web_search", "arguments": ""}),
        tc(index=0, function={"arguments": '{"que'}),
        tc(index=0, function={"arguments": 'ry": "cats"}'}),
        tc(index=1, id="call_2", function={"name": "fetch_page", "arguments": '{"url"'}),
        tc(index=1, function={"arguments": ': "https://a.org"}'}),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    )
    calls = next(d for e, d in events if e == "tool_calls")["calls"]
    assert calls == [
        {"id": "call_1", "name": "web_search", "arguments": '{"query": "cats"}'},
        {"id": "call_2", "name": "fetch_page", "arguments": '{"url": "https://a.org"}'},
    ]
    assert events[-1] == ("done", {"finish_reason": "tool_calls"})


def test_whole_tool_calls_without_index_or_id() -> None:
    # Ollama-style: complete calls, arguments as an object, no index or id.
    chunk = delta(
        tool_calls=[
            {"function": {"name": "a", "arguments": {"x": 1}}},
            {"function": {"name": "b", "arguments": {"y": 2}}},
        ]
    )
    events = _turn_events(_Turn(), chunk)
    calls = next(d for e, d in events if e == "tool_calls")["calls"]
    assert [(c["name"], json.loads(c["arguments"])) for c in calls] == [
        ("a", {"x": 1}),
        ("b", {"y": 2}),
    ]
    assert all(len(c["id"]) == 9 and c["id"].isalnum() for c in calls)


def test_text_tool_calls_are_held_back_and_parsed() -> None:
    text = (
        'Let me look.<tool_call>\n{"name": "web_search", "arguments": {"query": "x"}}\n</tool_call>'
    )
    pieces = [text[i : i + 7] for i in range(0, len(text), 7)]
    events = _turn_events(_Turn(text_tools=True), *(delta(content=p) for p in pieces))
    assert text_of(events, "content_delta") == "Let me look."
    calls = next(d for e, d in events if e == "tool_calls")["calls"]
    assert [(c["name"], json.loads(c["arguments"])) for c in calls] == [
        ("web_search", {"query": "x"})
    ]
    # Off (the default), the text is left alone.
    plain = _turn_events(_Turn(), delta(content=text))
    assert text_of(plain, "content_delta") == text
    assert not any(e == "tool_calls" for e, _ in plain)


def test_parse_text_tool_calls_skips_junk() -> None:
    assert parse_text_tool_calls("<tool_call>nope</tool_call>") == []
    calls = parse_text_tool_calls('<tool_call>{"name": "a", "parameters": {"k": 1}}')
    assert calls[0]["name"] == "a" and json.loads(calls[0]["arguments"]) == {"k": 1}


# --- web_search ------------------------------------------------------------------------


class FakeDDGS:
    """Answers per engine: a list of results, an exception, or a list of those to take in turn."""

    calls: ClassVar[list[str]] = []
    regions: ClassVar[dict[str, str]] = {}
    by_engine: ClassVar[dict[str, Any]] = {}

    def __init__(self, timeout: int = 5) -> None:
        pass

    def text(self, query: str, *, backend: str, region: str, **kw: Any) -> list[dict]:
        from ddgs.exceptions import DDGSException

        FakeDDGS.calls.append(backend)
        FakeDDGS.regions[backend] = region
        result = FakeDDGS.by_engine.get(backend)
        if callable(result):
            result = result()
        if isinstance(result, Exception):
            raise result
        if not result:
            raise DDGSException("No results found.")  # what ddgs does
        return result


def unasked(chat: dict[str, Any]) -> list[str]:
    """The tools that never ask in a chat, without those where the model decides."""
    return [t for t in chat["allow_tools"] if not t.startswith("auto:")]


@pytest.fixture
def fake_ddgs(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[FakeDDGS]]:
    import ddgs

    monkeypatch.setattr(ddgs, "DDGS", FakeDDGS)
    FakeDDGS.calls = []
    FakeDDGS.regions = {}
    FakeDDGS.by_engine = {}
    ws._cache.clear()
    yield FakeDDGS
    ws._cache.clear()


def hit(url: str, title: str = "T", body: str = "snippet") -> dict:
    return {"href": url, "title": title, "body": body}


class FakeWeb:
    """Answers the HTTP search APIs by host: JSON, or a status code. Others get a 404."""

    def __init__(self, **by_host: Any) -> None:
        self.by_host = {h.replace("_", "."): v for h, v in by_host.items()}
        self.requests: list[httpx.Request] = []
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        v = self.by_host.get(request.url.host, 404)
        return httpx.Response(v) if isinstance(v, int) else httpx.Response(200, json=v)

    @property
    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]


def search_ctx(
    web: FakeWeb | None = None, keys: dict[str, str] | None = None, **search: Any
) -> ToolContext:
    return ToolContext(
        http=(web or FakeWeb()).client, settings={"search": search, "search_keys": keys or {}}
    )


def wiki(*titles: str) -> dict:
    hits = [{"title": t, "snippet": f"<span>{t}</span> &amp; more"} for t in titles]
    return {"query": {"search": hits}}


EXA = {"results": [{"title": "E", "url": "https://e.org", "highlights": ["one", "two"]}]}
TAVILY = {
    "results": [{"title": f"T{i}", "url": f"https://t{i}.org", "content": "c"} for i in range(3)]
}


async def test_search_falls_back_to_tier_two_and_dedupes(fake_ddgs: type[FakeDDGS]) -> None:
    fake_ddgs.by_engine = {
        "duckduckgo_lite": [
            hit("https://a.org/x"),
            hit("/go/v1/cloaked"),
            hit("https://www.a.org/x/"),
        ],
        "yahoo": [hit("https://b.org")],
        "startpage": [hit("https://a.org/x"), hit("https://c.org")],
    }
    ctx = search_ctx(max_results=3)
    res = await ws.run({"query": "q"}, ctx)
    assert [r["url"] for r in res.meta["results"]] == [
        "https://a.org/x",
        "https://b.org",
        "https://c.org",
    ]
    assert [r["n"] for r in res.meta["results"]] == [1, 2, 3]
    assert sorted(fake_ddgs.calls[:3]) == ["bing", "duckduckgo_lite", "yahoo"]
    assert sorted(fake_ddgs.calls[3:]) == ["duckduckgo", "mojeek", "startpage"]
    assert "[2] T — https://b.org" in res.text

    # Numbers continue across searches in one reply.
    res2 = await ws.run({"query": "other", "max_results": 1}, ctx)
    assert [r["n"] for r in res2.meta["results"]] == [4]


async def test_search_stops_after_tier_one_and_caches(fake_ddgs: type[FakeDDGS]) -> None:
    fake_ddgs.by_engine = {"yahoo": [hit(f"https://{i}.org") for i in range(5)]}
    ctx = search_ctx(region="us-en")
    res = await ws.run({"query": "Q"}, ctx)
    await ws.run({"query": "q "}, ctx)
    assert res.ok and len(res.meta["results"]) == 5  # the refusing engines don't matter
    assert sorted(fake_ddgs.calls) == ["bing", "duckduckgo_lite", "yahoo"]


async def test_search_asks_yahoo_again(fake_ddgs: type[FakeDDGS]) -> None:
    answers = iter([[], [hit("https://a.org")]])
    fake_ddgs.by_engine = {"yahoo": lambda: next(answers)}
    res = await ws.run({"query": "q"}, search_ctx())
    assert res.ok and [r["url"] for r in res.meta["results"]] == ["https://a.org"]


async def test_search_asks_services_with_a_key_before_the_encyclopedias(
    fake_ddgs: type[FakeDDGS],
) -> None:
    web = FakeWeb(api_exa_ai=EXA, api_tavily_com=TAVILY, vi_wikipedia_org=wiki("W"))
    keys = {"exa": "key-e", "tavily": "key-t"}
    res = await ws.run({"query": "q"}, search_ctx(web, keys, region="vn-vi"))
    assert web.hosts == ["api.exa.ai", "api.tavily.com"]  # Exa alone found too little
    assert [r["title"] for r in res.meta["results"]] == ["E", "T0", "T1", "T2"]
    assert res.meta["results"][0]["snippet"] == "one … two"
    assert "problems" not in res.meta
    exa, tavily = web.requests
    assert exa.headers["x-api-key"] == "key-e"
    assert tavily.headers["authorization"] == "Bearer key-t"
    assert json.loads(exa.content)["userLocation"] == "VN"
    assert json.loads(tavily.content)["country"] == "vietnam"


async def test_search_spends_no_credits_when_engines_found_enough(
    fake_ddgs: type[FakeDDGS],
) -> None:
    fake_ddgs.by_engine = {"yahoo": [hit(f"https://{i}.org") for i in range(3)]}
    web = FakeWeb(api_exa_ai=EXA)
    res = await ws.run({"query": "q", "max_results": 10}, search_ctx(web, {"exa": "k"}))
    assert len(res.meta["results"]) == 3 and web.hosts == []


async def test_search_uses_tavily_without_a_key(fake_ddgs: type[FakeDDGS]) -> None:
    web = FakeWeb(api_tavily_com=TAVILY)
    res = await ws.run({"query": "q"}, search_ctx(web))
    assert web.hosts == ["api.tavily.com"] and len(res.meta["results"]) == 3
    sent = web.requests[0].headers
    assert sent["x-tavily-access-mode"] == "keyless" and "authorization" not in sent


async def test_search_falls_back_to_encyclopedias(fake_ddgs: type[FakeDDGS]) -> None:
    fake_ddgs.by_engine = {"grokipedia": [hit("https://grokipedia.com/page/Tea")]}
    web = FakeWeb(api_tavily_com=429, en_wikipedia_org=wiki("Green tea", "AC/DC?"))
    res = await ws.run({"query": "q"}, search_ctx(web))
    assert web.hosts == ["api.tavily.com", "en.wikipedia.org"]  # no key, so no Exa
    assert "problems" not in res.meta  # the keyless limit is nothing the user can fix
    assert not ws._cache  # Tavily may answer next time
    assert [r["url"] for r in res.meta["results"]] == [
        "https://en.wikipedia.org/wiki/Green_tea",
        "https://en.wikipedia.org/wiki/AC/DC%3F",
        "https://grokipedia.com/page/Tea",
    ]
    assert res.meta["results"][0]["snippet"] == "Green tea & more"


async def test_search_reports_a_refused_key(fake_ddgs: type[FakeDDGS]) -> None:
    web = FakeWeb(api_exa_ai=401, en_wikipedia_org=wiki("Tea"))
    res = await ws.run({"query": "q"}, search_ctx(web, {"exa": "secret"}))
    assert res.ok and res.meta["problems"] == ["Exa: the API key was refused"]
    assert "secret" not in json.dumps(res.meta) + res.text
    assert not ws._cache  # a corrected key counts at once


async def test_search_does_not_wait_for_a_stuck_engine(
    fake_ddgs: type[FakeDDGS], monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = threading.Event()
    monkeypatch.setattr(ws, "TIER_TIMEOUT", 0.3)
    fake_ddgs.by_engine = {
        "duckduckgo_lite": lambda: stuck.wait(5),
        "yahoo": [hit("https://a.org")],
    }
    res = await ws.run({"query": "q", "max_results": 1}, search_ctx())
    stuck.set()
    assert res.ok and len(res.meta["results"]) == 1


async def test_search_with_nothing_tells_the_model(fake_ddgs: type[FakeDDGS]) -> None:
    fake_ddgs.by_engine = {"duckduckgo": RuntimeError("blocked")}
    res = await ws.run({"query": "q"}, search_ctx())
    assert not res.ok and res.summary == "No results from any engine"
    assert "tell the user that web search isn't working" in res.text
    assert "don't cite sources" in res.text
    assert not ws._cache  # so the next try really searches


YAHOO_REDIRECT = "https://rd.search.yahoo.com/_ylt=x/RV=2/RO=10/RU={}/RK=0/RS=y-"


@pytest.mark.parametrize(
    "item",
    [
        # As Yahoo does at times, each leaves a <div> open, which nests the results after it.
        """<li><div class="dd algo relsrch"><div class="compTitle"><h3><a href="{url}">{title}</a>
        </h3></div><div class="compText"><p>About <b>{title}</b>.</p></div>
        <div class="compList"><a href="{url}">A link below</a></div><div></div></li>""",
        """<div class="grp grp-talgo sngl"><div class="compTitle"><h3 class="title">
        <a href="{url}" aria-label="{title}"><span class="title-url">Site</span>{title}</a></h3>
        </div></div><div class="grp grp-talgo-ext"><div><div class="compText"><p>About
        <b>{title}</b>.</p></div><div class="compList"><a href="{url}">A link below</a></div>
        </div>""",
    ],
    ids=["relsrch", "talgo"],
)
def test_yahoo_reads_both_layouts(item: str) -> None:
    from yudus_chat.tools.yahoo import Yahoo

    def page_item(title: str, url: str) -> str:
        return item.format(title=title, url=YAHOO_REDIRECT.format(url))

    engine = Yahoo()
    ad = page_item("Ad", "https%3a%2f%2fwww.bing.com%2faclick%3fld%3d1")
    page = (
        ad + page_item("One", "https%3a%2f%2fa.org%2ft") + page_item("Two", "https%3a%2f%2fb.org")
    )
    found = engine.post_extract_results(engine.extract_results(f"<html><body>{page}</body></html>"))
    assert [(r.title, r.href, r.body) for r in found] == [
        ("One", "https://a.org/t", "About One."),
        ("Two", "https://b.org", "About Two."),
    ]


def test_yahoo_is_installed_in_ddgs() -> None:
    from ddgs.engines import ENGINES

    from yudus_chat.tools import yahoo

    yahoo.install()
    assert ENGINES["text"]["yahoo"] is yahoo.Yahoo


def test_ddgs_engines_are_installed_in_ddgs() -> None:
    from ddgs.engines import ENGINES

    from yudus_chat.tools import ddgs_engines

    ddgs_engines.install()
    assert ENGINES["text"]["duckduckgo_lite"] is ddgs_engines.DuckDuckGoLite
    assert ENGINES["text"]["bing"] is ddgs_engines.Bing


def test_duckduckgo_lite_reads_results() -> None:
    from yudus_chat.tools.ddgs_engines import DuckDuckGoLite

    page = """<html><body><table>
      <tr><td>1.</td><td><a rel="nofollow" href="https://a.org/t"
        class="result-link">One</a></td></tr>
      <tr><td></td><td class="result-snippet">About <b>One</b>.</td></tr>
      <tr><td>2.</td><td><a rel="nofollow" href="https://duckduckgo.com/y.js?ad=1"
        class="result-link">Ad</a></td></tr>
      <tr><td></td><td class="result-snippet">Ad snippet.</td></tr>
      <tr><td>3.</td><td><a rel="nofollow" href="https://b.org"
        class="result-link">Two</a></td></tr>
      <tr><td></td><td class="result-snippet">About Two.</td></tr>
    </table></body></html>"""
    engine = DuckDuckGoLite()
    found = engine.post_extract_results(engine.extract_results(page))
    assert [(r.title, r.href, r.body) for r in found] == [
        ("One", "https://a.org/t", "About One."),
        ("Two", "https://b.org", "About Two."),
    ]


@pytest.mark.live
async def test_live_search() -> None:
    """Real engines: `uv run pytest -m live`. Fails when web search is broken for users."""
    ws._cache.clear()
    async with httpx.AsyncClient() as http:
        ctx = ToolContext(http=http, settings={})
        res = await ws.run({"query": "history of tea"}, ctx)
    sites = [r["url"] for r in res.meta["results"]]
    # Wikipedia nearly always answers, so it says nothing about the search engines.
    assert len([u for u in sites if "wikipedia.org" not in u]) >= 3, res.text


@pytest.mark.live
async def test_live_wikipedia() -> None:
    async with httpx.AsyncClient() as http:
        assert len(await search_apis.wikipedia(http, "python asyncio tutorial", 5, "wt-wt")) >= 2


# --- fetch_page and the SSRF guard -----------------------------------------------------


@pytest.mark.parametrize(
    ("ip", "public"),
    [
        ("93.184.216.34", True),
        ("2606:4700::1111", True),
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("192.168.1.20", False),
        ("172.16.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),  # carrier-grade NAT
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("::1", False),
        ("fe80::1%eth0", False),
        ("fc00::1", False),
        ("::ffff:127.0.0.1", False),  # IPv4-mapped loopback
        ("::ffff:93.184.216.34", True),
    ],
)
def test_is_public(ip: str, public: bool) -> None:
    assert fp.is_public(ip) is public


class FakeInner(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.connected: list[tuple[str, int]] = []

    async def connect_tcp(self, host: str, port: int, **kw: Any) -> httpcore.AsyncNetworkStream:
        self.connected.append((host, port))
        return object()  # type: ignore[return-value]

    async def sleep(self, seconds: float) -> None:
        pass


def fake_dns(monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[str]]) -> None:
    async def getaddrinfo(self: Any, host: str, port: int, **kw: Any) -> list:
        if host not in answers:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in answers[host]]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)


async def test_guard_connects_to_the_checked_address(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dns(
        monkeypatch,
        {
            "good.test": ["93.184.216.34"],
            "lan.test": ["192.168.1.5"],
            "mixed.test": ["93.184.216.34", "127.0.0.1"],
            "127.0.0.1": ["127.0.0.1"],
        },
    )
    inner = FakeInner()
    guard = fp.GuardedBackend(inner)
    await guard.connect_tcp("good.test", 443)
    # The connection goes to the IP that was checked, not the name (no second lookup).
    assert inner.connected == [("93.184.216.34", 443)]
    for host in ("lan.test", "mixed.test", "127.0.0.1"):
        with pytest.raises(httpcore.ConnectError, match="Blocked address"):
            await guard.connect_tcp(host, 80)
    with pytest.raises(httpcore.ConnectError, match="resolve"):
        await guard.connect_tcp("missing.test", 80)
    assert len(inner.connected) == 1


async def test_guard_checks_every_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    """A public page redirecting to a private address is refused at the second connection."""
    fake_dns(monkeypatch, {"pub.test": ["93.184.216.34"], "internal.test": ["10.0.0.7"]})
    seen: list[str] = []

    class Stream(httpcore.AsyncNetworkStream):
        def __init__(self, host: str) -> None:
            self.host = host
            self.sent = False

        async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:  # noqa: ASYNC109
            if self.sent:
                return b""
            self.sent = True
            return (
                b"HTTP/1.1 302 Found\r\nLocation: http://internal.test/admin\r\n"
                b"Content-Length: 0\r\n\r\n"
            )

        async def write(self, buffer: bytes, timeout: float | None = None) -> None:  # noqa: ASYNC109
            pass

        async def aclose(self) -> None:
            pass

    class Inner(FakeInner):
        async def connect_tcp(self, host: str, port: int, **kw: Any) -> httpcore.AsyncNetworkStream:
            seen.append(host)
            return Stream(host)

    client = fp.guarded_client()
    client._transport._pool._network_backend = fp.GuardedBackend(Inner())  # type: ignore[attr-defined]
    monkeypatch.setattr(fp, "_client", client)
    fp._cache.clear()
    res = await fp.run({"url": "http://pub.test/"}, ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    await client.aclose()
    assert seen == ["93.184.216.34"]
    assert not res.ok and "Blocked address: internal.test" in res.text


async def test_fetch_page_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "\n".join(f"line {i:05d} " + "x" * 40 for i in range(800))  # ~40k chars

    async def load(url: str) -> dict:
        return {"url": url, "title": "Doc", "text": text, "kind": "html"}

    monkeypatch.setattr(fp, "load", load)
    ctx = ToolContext(http=None, settings={"tool_result_limit": 12_000})  # type: ignore[arg-type]
    first = await fp.run({"url": "example.org/doc"}, ctx)
    assert first.meta["url"] == "https://example.org/doc"
    assert first.meta["page"] == 1 and first.meta["pages"] == 4
    nxt = first.meta["next_start"]
    assert text[nxt - 1] == "\n"  # cut at a line break
    assert f"call fetch_page again with start={nxt}" in first.text
    assert "untrusted data" in first.text
    second = await fp.run({"url": "https://example.org/doc", "start": nxt}, ctx)
    assert second.meta["start"] == nxt and second.summary.startswith("page 2 of 4")
    past = await fp.run({"url": "https://example.org/doc", "start": 10**6}, ctx)
    assert not past.ok
    bad = await fp.run({"url": "javascript:alert(1)"}, ctx)
    assert not bad.ok and "not an http(s) URL" in bad.text


async def test_refused_page_tells_the_model_to_move_on(monkeypatch: pytest.MonkeyPatch) -> None:
    async def load(url: str) -> dict:
        raise RuntimeError(fp.refusal(403, "www.ign.com"))

    monkeypatch.setattr(fp, "load", load)
    res = await fp.run({"url": "https://www.ign.com/a"}, ToolContext(http=None, settings={}))  # type: ignore[arg-type]
    assert not res.ok
    assert res.summary == "HTTP 403 · the site refused automated access"
    assert "Don't retry this URL; use another source." in res.text
    assert fp.refusal(404, "x.org").startswith("HTTP 404 from x.org: the page doesn't exist")


async def test_refused_page_goes_to_the_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    status = 403

    async def load(url: str) -> dict:
        raise RuntimeError(fp.refusal(status, "www.ign.com"))

    monkeypatch.setattr(fp, "load", load)
    ctx = ToolContext(http=None, settings={}, browser=Browsers(tmp_path).of("c"))  # type: ignore[arg-type]
    for status in (401, 403):
        res = await fp.run({"url": "https://www.ign.com/a"}, ctx)
        assert not res.ok and "open it with browser_open" in res.text
        assert res.summary == f"HTTP {status} · the site refused automated access"
    # Missing, or too many requests: a browser is no help, or no better.
    for status in (404, 429):  # noqa: B007 (load uses it)
        res = await fp.run({"url": "https://www.ign.com/a"}, ctx)
        assert "browser_open" not in res.text and fp.MOVE_ON in res.text


async def test_fetch_page_tries_impersonation_after_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def impersonated(url: str) -> tuple[bytes, int, str, str, str]:
        seen.append(url)
        html = b"<html><body><p>Recovered page content</p></body></html>"
        return html, len(html), url, "text/html", "utf-8"

    monkeypatch.setattr(fp, "_read_impersonated", impersonated)
    fp._cache.clear()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, headers={"content-type": "text/html"}, content=b"no")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(fp, "client", lambda: http)
        page = await fp.load("https://a.org/page")
    assert seen == ["https://a.org/page"]
    assert "Recovered page content" in page["text"]
    fp._cache.clear()


async def test_fetch_page_does_not_impersonate_other_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def impersonated(url: str) -> tuple[bytes, int, str, str, str]:
        raise AssertionError("should not be called")

    monkeypatch.setattr(fp, "_read_impersonated", impersonated)
    fp._cache.clear()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"missing")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(fp, "client", lambda: http)
        with pytest.raises(RuntimeError, match=r"HTTP 404 from a\.org"):
            await fp.load("https://a.org/missing")


def fake_primp_client(monkeypatch: pytest.MonkeyPatch, response: Any) -> None:
    import primp

    class Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *exc: object) -> None:
            pass

        async def request(self, method: str, url: str, **kw: Any) -> Any:
            return response

    monkeypatch.setattr(primp, "AsyncClient", Client)


class FakePrimpResponse:
    def __init__(self, status: int, url: str, **headers: str) -> None:
        self.status_code = status
        self.url = url
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}
        self.encoding = "utf-8"

    async def aclose(self) -> None:
        pass

    async def aiter_bytes(self) -> Any:
        yield b""


async def test_impersonated_fetch_refuses_a_private_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_dns(monkeypatch, {"pub.test": ["93.184.216.34"], "internal.test": ["10.0.0.7"]})
    fake_primp_client(
        monkeypatch,
        FakePrimpResponse(302, "http://pub.test/", location="http://internal.test/admin"),
    )
    with pytest.raises(RuntimeError, match=r"Blocked address: internal\.test"):
        await fp._read_impersonated("http://pub.test/")


async def test_impersonated_fetch_respects_a_second_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_dns(monkeypatch, {"blocked.test": ["93.184.216.34"]})
    fake_primp_client(monkeypatch, FakePrimpResponse(403, "https://blocked.test/"))
    with pytest.raises(RuntimeError, match=r"HTTP 403 from blocked\.test: the site refused"):
        await fp._read_impersonated("https://blocked.test/")


async def test_guarded_proxy_refuses_private_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dns(monkeypatch, {"internal.test": ["10.0.0.7"]})
    async with fp.GuardedProxy() as proxy:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"CONNECT internal.test:443 HTTP/1.1\r\nHost: internal.test:443\r\n\r\n")
        await writer.drain()
        status = await reader.readline()
        writer.close()
    assert b"403" in status and b"Blocked address" in status


def test_extract_html_falls_back_to_plain_text() -> None:
    html = (
        b"<html><head><title>Hi &amp; bye</title><script>x()</script></head>"
        b"<body><div>One</div><div>Two</div></body></html>"
    )
    title, text = fp.extract_html(html, "https://a.org")
    assert title == "Hi & bye"
    assert "One" in text and "Two" in text and "x()" not in text


def make_pdf(*pages: str, title: str = "", password: str = "") -> bytes:
    """A small PDF with one line of text per page ("" for a page without text)."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for text in pages:
        page = writer.add_blank_page(300, 300)
        if text:
            fonts = DictionaryObject({NameObject("/F1"): font})
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
            content = DecodedStreamObject()
            content.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
            page[NameObject("/Contents")] = writer._add_object(content)
    if title:
        writer.add_metadata({"/Title": title})
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_extract_pdf() -> None:
    title, text = pdf.extract_pdf(make_pdf("First page", "", "Third page", title="A  paper"))
    assert title == "A paper"
    assert text == "[PDF page 1 of 3]\nFirst page\n\n[PDF page 3 of 3]\nThird page"


def test_extract_pdf_says_why_it_cannot_read() -> None:
    with pytest.raises(RuntimeError, match="password"):
        pdf.extract_pdf(make_pdf("Secret", password="pw"))
    with pytest.raises(RuntimeError, match="no text, only images"):
        pdf.extract_pdf(make_pdf("", ""))
    with pytest.raises(RuntimeError, match="damaged"):
        pdf.extract_pdf(b"%PDF-1.7\nnothing here")


def test_extract_pdf_stops_when_it_takes_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = make_pdf("One", "Two", "Three")
    clock = iter(range(100))
    monkeypatch.setattr(pdf.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(pdf, "PDF_SECONDS", 2.5)  # each look at the clock takes a second
    _, text = pdf.extract_pdf(raw)
    assert "Two" in text and "Three" not in text
    assert "Only the first 2 of 3 PDF pages were read" in text


@pytest.mark.parametrize("ctype", ["application/pdf", "application/octet-stream", ""])
async def test_fetch_page_reads_pdfs(monkeypatch: pytest.MonkeyPatch, ctype: str) -> None:
    raw = make_pdf("Hello from a PDF", title="Paper")
    served = {"body": raw}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": ctype}, content=served["body"])

    ctx = ToolContext(http=None, settings={})  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(fp, "client", lambda: http)
        monkeypatch.setattr(fp, "_cache", {})
        # Bigger than a web page may be, but within the limit for PDFs.
        monkeypatch.setattr(fp, "MAX_BYTES", 100)
        res = await fp.run({"url": "https://a.org/p.pdf"}, ctx)
        assert res.ok and "Hello from a PDF" in res.text and res.meta["title"] == "Paper"

        monkeypatch.setattr(fp, "MAX_PDF_BYTES", 200)
        res = await fp.run({"url": "https://a.org/big.pdf"}, ctx)
        assert not res.ok and "too big" in res.text


# --- the agent loop through the API ----------------------------------------------------


def call_chunks(*calls: tuple[str, str, dict]) -> list[dict]:
    chunks = [
        delta(
            tool_calls=[
                {
                    "index": i,
                    "id": cid,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ]
        )
        for i, (cid, name, args) in enumerate(calls)
    ]
    return [*chunks, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}]


@pytest.fixture
def llm() -> Iterator[FakeLLM]:
    fake = FakeLLM()
    with respx.mock:
        respx.post(COMPLETIONS).mock(side_effect=fake)
        # Model detection (/v1/models, /props…) finds nothing: capabilities as defaults.
        respx.route(host="llm.test").respond(404)
        yield fake


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(static_dir=None)) as c:
        yield c


@pytest.fixture
def chat(client: TestClient) -> dict:
    ep = client.post("/api/endpoints", json={"name": "Local", "base_url": LLM}).json()
    return client.post("/api/chats", json={"endpoint_id": ep["id"], "model_id": "m"}).json()


@pytest.fixture
def results(monkeypatch: pytest.MonkeyPatch) -> None:
    async def search(query: str, settings: dict, http: httpx.AsyncClient) -> ws.Found:
        return ws.Found(
            [
                {"title": f"{query} A", "url": "https://a.org", "snippet": "about a"},
                {"title": f"{query} B", "url": "https://b.org", "snippet": "about b"},
            ]
        )

    monkeypatch.setattr(ws, "search", search)


def send(client: TestClient, chat_id: str, content: str) -> list[tuple[str, dict]]:
    r = client.post(f"/api/chats/{chat_id}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return parse_sse(r.text)


def test_tools_listed_and_toggled(client: TestClient) -> None:
    tools = client.get("/api/tools").json()
    files = ["list_files", "read_file", "search_files", "write_file", "edit_file", "copy_file"]
    files += ["write_workbook", "edit_workbook", "format_workbook", "write_document"]
    names = [
        *("web_search", "fetch_page", "browser_open", "browser_read", "browser_act"),
        *("browser_save", "run_python", "run_command", "diagram", "draw", "widget", "calculate"),
        *(*files, "todo_write", "question", "task", "skill"),
    ]
    assert [t["name"] for t in tools] == names
    web = tools[:2]
    assert all(t["available"] and t["default_on"] and not t["needs_approval"] for t in web)
    command = tools[7]
    assert not command["available"] and command["needs_approval"] and command["needs_folder"]
    assert all(t["group"] == "Files" and t["needs_folder"] for t in tools[12:22])
    assert tools[22]["needs_folder"] and tools[22]["group"] is None
    client.put("/api/settings", json={"tools_enabled": {"fetch_page": False}})
    available = [t["available"] for t in client.get("/api/tools").json()]
    assert available == [True, False, *[True] * 4, False, False, *[True] * 18]
    assert all(t["needs_folder"] and not t["needs_approval"] for t in tools[22:24])
    assert tools[24]["name"] == "task" and not tools[24]["needs_folder"]
    assert tools[25]["name"] == "skill" and not tools[25]["needs_folder"]
    r = client.put("/api/settings", json={"search": {"max_results": 99}})
    assert r.status_code == 422


def test_search_keys_never_come_back(client: TestClient) -> None:
    url = "/api/settings/search-keys"
    assert client.get(url).json() == {"exa": False, "tavily": False}
    assert client.put(url, json={"exa": " sk-exa "}).json() == {"exa": True, "tavily": False}
    assert client.put(url, json={"tavily": "sk-tav"}).json() == {"exa": True, "tavily": True}
    for path in ("/api/settings", "/api/export", url):
        assert "sk-" not in client.get(path).text
    assert "sk-" not in client.put("/api/settings", json={"auto_title": False}).text
    assert client.put(url, json={"exa": ""}).json() == {"exa": False, "tavily": True}


def test_reply_gets_the_search_keys(
    client: TestClient, llm: FakeLLM, chat: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    got: list[dict] = []

    async def search(query: str, settings: dict, http: httpx.AsyncClient) -> ws.Found:
        got.append(settings["search_keys"])
        return ws.Found([])

    monkeypatch.setattr(ws, "search", search)
    client.put("/api/settings/search-keys", json={"exa": "sk-exa"})
    llm.reply(*call_chunks(("c1", "web_search", {"query": "cats"})))
    llm.reply(delta(content="Nothing."))
    send(client, chat["id"], "cats?")
    assert got == [{"exa": "sk-exa"}]


def test_reply_with_a_tool_round(
    client: TestClient, llm: FakeLLM, chat: dict, results: None
) -> None:
    llm.reply(
        delta(reasoning_content="Need to search."),
        delta(content="Searching."),
        *call_chunks(("c1", "web_search", {"q": "cats"})),
        {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 10}},
    )
    llm.reply(
        delta(content="Cats are great [1]."),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 6}},
    )
    events = send(client, chat["id"], "tell me about cats")
    names = [e for e, _ in events]
    assert names.index("tool_call") < names.index("tool_status") < names.index("tool_result")
    call = next(d for e, d in events if e == "tool_call")
    assert (
        call["round"] == 0 and call["name"] == "web_search" and call["arguments"] == {"q": "cats"}
    )
    result = next(d for e, d in events if e == "tool_result")
    assert result["ok"] and result["summary"] == "2 results"
    assert [r["n"] for r in result["meta"]["results"]] == [1, 2]
    usage = [d for e, d in events if e == "usage"][-1]
    assert usage["prompt_tokens"] == 120 and usage["completion_tokens"] == 16
    assert events[-2][0] == "done" or events[-1][0] == "done"

    first, second = llm.requests[0], llm.requests[1]
    names = [t["function"]["name"] for t in first["tools"]]
    assert names == [
        "web_search",
        "fetch_page",
        *BROWSER,
        "diagram",
        "draw",
        "widget",
        "calculate",
        "task",
    ]
    assert "cite them inline" in first["messages"][0]["content"]
    assert "tool_choice" not in first
    tail = second["messages"][-2:]
    assert tail[0]["role"] == "assistant" and tail[0]["content"] == "Searching."
    assert tail[0]["reasoning_content"] == "Need to search."
    assert tail[0]["tool_calls"][0]["function"] == {
        "name": "web_search",
        "arguments": '{"query": "cats"}',
    }
    assert tail[1]["role"] == "tool" and tail[1]["tool_call_id"] == "c1"
    assert "[1] cats A — https://a.org" in tail[1]["content"]

    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][1]
    assert reply["content"] == "Cats are great [1]."
    assert reply["reasoning"] is None
    (rnd,) = reply["tool_calls"]
    assert rnd["content"] == "Searching." and rnd["reasoning"] == "Need to search."
    assert rnd["calls"][0]["status"] == "done" and rnd["calls"][0]["meta"]["query"] == "cats"

    # The next turn sends the earlier round back, without its reasoning.
    llm.say("Sure.")
    send(client, chat["id"], "more")
    history = llm.requests[-1]["messages"]
    roles = [m["role"] for m in history]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert "reasoning_content" not in history[2]
    assert history[4]["content"] == "Cats are great [1]."


def test_max_rounds_forces_an_answer(
    client: TestClient, llm: FakeLLM, chat: dict, results: None
) -> None:
    client.put("/api/settings", json={"max_tool_rounds": 1})
    llm.reply(*call_chunks(("c1", "web_search", {"query": "a"})))
    # Asked to answer, the model still tries a tool: the calls are ignored.
    llm.reply(delta(content="Final."), *call_chunks(("c2", "web_search", {"query": "b"})))
    events = send(client, chat["id"], "go")
    assert len(llm.requests) == 2
    assert llm.requests[1]["tool_choice"] == "none"
    assert [d["call_id"] for e, d in events if e == "tool_call"] == ["c1"]
    done = next(d for e, d in events if e == "done")
    took = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]["stats"]["duration_ms"]
    assert done == {"finish_reason": "stop", "think_ms": None, "duration_ms": took}


def test_parallel_duplicate_and_bad_calls(
    client: TestClient, llm: FakeLLM, chat: dict, results: None
) -> None:
    llm.reply(
        *call_chunks(
            ("c1", "web_search", {"query": "x"}),
            ("c2", "web_search", {"query": "x"}),
            ("c3", "nope", {}),
        )
    )
    llm.say("Done.")
    events = send(client, chat["id"], "go")
    res = {d["call_id"]: d for e, d in events if e == "tool_result"}
    assert res["c1"]["ok"] and res["c2"]["ok"]
    assert res["c1"]["cached"] != res["c2"]["cached"]  # one ran, the other reused it
    assert not res["c3"]["ok"]
    tools_msgs = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tools_msgs] == ["c1", "c2", "c3"]
    assert "no tool named 'nope'" in tools_msgs[2]["content"]


def test_null_arguments_are_left_out_unless_null_is_a_value() -> None:
    props = {
        "a": {"type": "string"},
        "b": {"type": ["string", "null"]},
        "c": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "d": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
        "e": {},
    }
    tool = replace(calculate.TOOL, parameters={"type": "object", "properties": props}, aliases={})
    given = dict.fromkeys(props)
    assert normalize_arguments(tool, given) == {"b": None, "c": None, "e": None}
    tool.parameters["required"] = ["a"]
    with pytest.raises(ArgumentError, match="Missing required argument: a"):
        normalize_arguments(tool, given)


def test_chat_tool_switches(client: TestClient, llm: FakeLLM, chat: dict) -> None:
    client.patch(f"/api/chats/{chat['id']}", json={"tools": {"web_search": False}})
    send(client, chat["id"], "hi")
    names = [t["function"]["name"] for t in llm.requests[-1]["tools"]]
    assert names == ["fetch_page", *BROWSER, "diagram", "draw", "widget", "calculate"]
    client.patch(
        f"/api/chats/{chat['id']}",
        json={
            "tools": dict.fromkeys(
                [
                    "web_search",
                    "fetch_page",
                    *BROWSER,
                    "diagram",
                    "draw",
                    "widget",
                    "calculate",
                    "task",
                ],
                False,
            )
        },
    )
    send(client, chat["id"], "hi")
    assert "tools" not in llm.requests[-1]
    assert llm.requests[-1]["messages"][0]["role"] == "user"  # no tool guidance either
    client.patch(f"/api/chats/{chat['id']}", json={"tools": None})
    send(client, chat["id"], "hi")
    assert len(llm.requests[-1]["tools"]) == 10
    # Off app-wide wins over the chat.
    client.put("/api/settings", json={"tools_enabled": {"web_search": False}})
    send(client, chat["id"], "hi")
    names = [t["function"]["name"] for t in llm.requests[-1]["tools"]]
    assert names == ["fetch_page", *BROWSER, "diagram", "draw", "widget", "calculate"]


async def test_stop_during_a_tool_saves_the_round() -> None:
    db = await dbmod.connect(None)
    chats = Chats(db)
    gens = Generations()
    ep = await create_endpoint(db, name="L", base_url=LLM)
    chat = await chats.create(endpoint_id=ep.id, model_id="m")
    user = Message(new_id(), chat.id, None, "user", "go", now())
    await chats.saved.add_message(user)
    reply = new_reply(chat.id, user.id, "m")
    await chats.saved.add_message(reply)
    started = asyncio.Event()

    async def hang(args: dict, ctx: ToolContext) -> ToolResult:
        started.set()
        await asyncio.sleep(60)
        return ToolResult("never")

    tool = Tool("hang", "Hang", "", {"type": "object", "properties": {}}, hang)
    body = b"".join(
        f"data: {json.dumps(c)}\n\n".encode()
        for c in [delta(content="Let me check."), *call_chunks(("c1", "hang", {}))]
    )
    async with httpx.AsyncClient() as http:
        with respx.mock:
            respx.post(COMPLETIONS).respond(
                headers={"content-type": "text/event-stream"}, content=body
            )
            gen = Generation(chat.id, reply.id)

            async def run(g: Generation) -> None:
                await run_reply(
                    g,
                    store=chats.saved,
                    chat=chat,
                    reply=reply,
                    history=[user],
                    ep=ep,
                    model="m",
                    http=http,
                    settings=dict(DEFAULTS),
                    title_from=None,
                    tools=[tool],
                )

            gens.start(gen, run)
            await asyncio.wait_for(started.wait(), 2)
            assert await gens.stop(chat.id) is True

    saved = await chats.saved.message(chat.id, reply.id)
    assert saved is not None and saved.stats is not None
    assert saved.stats["status"] == "stopped"
    assert saved.content == ""
    assert saved.tool_calls is not None
    (rnd,) = saved.tool_calls
    assert rnd["content"] == "Let me check."
    assert rnd["calls"][0]["status"] == "cancelled"
    await db.close()
