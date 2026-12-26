"""`web_search`: keyless metasearch through `ddgs`, with fallbacks.

Steps, each taken only if the ones before found too little:

1. Web search engines, in tiers (`TIERS`), until there are as many results as wanted.
2. Exa, if the user has set a key, and Tavily, with the user's key or its free keyless access.
   They cost credits or have tight limits, so they are asked one at a time and only when the
   engines found next to nothing (`ENOUGH`).
3. Wikipedia and Grokipedia. Last, because Wikipedia's full-text search finds something loosely
   related for nearly anything, which would hide that the real search came back empty.

Each engine is its own request, so one that is slow or refuses doesn't affect the others.
Results are merged, deduplicated by URL and numbered across the conversation, so the model can
cite them as `[n]`.

Engines answer scripts with captchas at times (ddgs's DuckDuckGo endpoint, Mojeek and
Startpage all did in December 2026); that shows up here as no results. Yahoo, DuckDuckGo Lite
and Bing are read by our own engines (`tools/yahoo.py`, `tools/ddgs_engines.py`): ddgs's Yahoo
parser misses a layout, its DuckDuckGo endpoint gets the challenge while the Lite endpoint
answers, and it disables Bing. When nothing has any results, the model is told that search
isn't working, so that it doesn't answer as if it had searched.

Brave is left out: ddgs returns its results as cloaked `search.brave.com/go/…` links, not the
pages' own URLs, which are useless for citations and for `fetch_page`.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from . import search_apis
from .registry import Tool, ToolContext, ToolResult

log = logging.getLogger(__name__)

TIERS = (("duckduckgo_lite", "yahoo", "bing"), ("duckduckgo", "mojeek", "startpage"))
RETRY = "yahoo"  # asked again in the second tier if it was empty in the first
ENGINE_TIMEOUT = 5  # seconds, per engine request
TIER_TIMEOUT = 7.0  # seconds, for the engines of one tier together
ENOUGH = 3  # with this many results, the later fallbacks are not needed
# Seconds, for a whole search: the tiers, the encyclopedias, and each service.
TIMEOUT = (len(TIERS) + 1 + len(search_apis.KEYED)) * max(TIER_TIMEOUT, 8.0) + 5
CACHE_SECONDS = 600
MAX_RESULTS = 10

DEFAULT_SEARCH = {"max_results": 5, "region": "wt-wt", "safesearch": "moderate"}

_cache: dict[tuple[Any, ...], tuple[float, list[dict[str, str]]]] = {}


@dataclass(slots=True)
class Found:
    results: list[dict[str, str]]
    # Search services that failed although the user set a key: worth telling them.
    problems: list[str] = field(default_factory=list)


def _url_key(url: str) -> str:
    p = urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    return urlunsplit(("", host, p.path.rstrip("/"), p.query, ""))


def _ask_engine(
    engine: str, query: str, n: int, region: str, safesearch: str
) -> list[dict[str, str]]:
    """One engine's results with usable links. Raises what ddgs raises, also for no results."""
    from ddgs import DDGS  # imported lazily: it is slow to import

    from . import ddgs_engines, yahoo

    yahoo.install()
    ddgs_engines.install()
    batch = DDGS(timeout=ENGINE_TIMEOUT).text(
        query, max_results=n, region=region, safesearch=safesearch, backend=engine
    )
    results = []
    for r in batch:
        url = str(r.get("href") or r.get("url") or "")
        if url.startswith(("http://", "https://")):
            results.append(
                {
                    "title": " ".join(str(r.get("title") or url).split()),
                    "url": url,
                    "snippet": " ".join(str(r.get("body") or "").split()),
                }
            )
    return results


def _in_daemon_thread[T](fn: Callable[..., T], *args: Any) -> asyncio.Future[T]:
    """Run blocking `fn` in a daemon thread.

    Not `asyncio.to_thread`: a search stuck past its budget would then hold up the event loop's
    shutdown, which waits for the default executor's threads.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[T] = loop.create_future()

    def settle(value: Any, exc: BaseException | None) -> None:
        if fut.done():
            return
        if exc is not None:
            fut.set_exception(exc)
        else:
            fut.set_result(value)

    def work() -> None:
        try:
            value = fn(*args)
        except BaseException as exc:
            if not loop.is_closed():
                loop.call_soon_threadsafe(settle, None, exc)
            return
        if not loop.is_closed():
            loop.call_soon_threadsafe(settle, value, None)

    threading.Thread(target=work, name="web-search", daemon=True).start()
    return fut


async def search(query: str, settings: dict[str, Any], http: httpx.AsyncClient) -> Found:
    opts = {**DEFAULT_SEARCH, **(settings.get("search") or {})}
    n = max(1, min(MAX_RESULTS, int(opts.get("max_results") or 5)))
    region = str(opts.get("region") or "wt-wt")
    safesearch = str(opts.get("safesearch") or "moderate")
    keys = {k: v for k, v in (settings.get("search_keys") or {}).items() if v}
    key = (query.strip().lower(), n, region, safesearch, *sorted(keys))
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return Found(hit[1])
    enough = min(n, ENOUGH)
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    empty: dict[str, str] = {}
    problems: list[str] = []
    complete = True  # no service failed, so asking again wouldn't find more

    def add(rows: list[dict[str, str]]) -> None:
        for r in rows:
            if (url_key := _url_key(r["url"])) not in seen:
                seen.add(url_key)
                results.append(r)

    async def ask(asked: dict[str, asyncio.Future[list[dict[str, str]]]]) -> None:
        await asyncio.wait(asked.values(), timeout=TIER_TIMEOUT)
        for engine, fut in asked.items():  # in our order, not by who answered first
            if not fut.done():
                fut.cancel()
                empty[engine] = "timed out"
            elif exc := fut.exception():
                empty[engine] = str(exc) or type(exc).__name__
            else:
                add(fut.result())

    def engine(name: str) -> asyncio.Future[list[dict[str, str]]]:
        return _in_daemon_thread(_ask_engine, name, query, n, region, safesearch)

    for tier, names in enumerate(TIERS):
        engines = [RETRY, *names] if tier and RETRY in empty else names
        await ask({e: engine(e) for e in engines})
        if len(results) >= n:
            break
    for name, (label, call) in search_apis.KEYED.items():
        if len(results) >= enough:
            break
        if name not in keys and name not in search_apis.KEYLESS:
            continue
        try:
            add(await call(http, keys.get(name, ""), query, n, region, safesearch))
        except Exception as exc:
            complete = False
            known = isinstance(exc, search_apis.SearchApiError)
            log.warning("web search: %s failed: %s", label, exc if known else type(exc).__name__)
            if name in keys:  # without a key there's nothing for the user to fix
                problems.append(f"{label}: {exc if known else 'no usable answer'}")
    if len(results) < enough:
        wiki = search_apis.wikipedia(http, query, n, region)
        await ask({"wikipedia": asyncio.ensure_future(wiki), "grokipedia": engine("grokipedia")})
    if not results:
        log.warning("web search: nothing from any engine (%s)", empty)
    results = results[:n]
    if results and complete:
        _cache[key] = (time.monotonic(), results)
        if len(_cache) > 256:
            _cache.pop(next(iter(_cache)))
    return Found(results, problems)


def format_results(query: str, results: list[dict[str, Any]]) -> str:
    lines = [f'Search results for "{query}":', ""]
    for r in results:
        lines.append(f"[{r['n']}] {r['title']} — {r['url']}")
        if r["snippet"]:
            lines.append(r["snippet"])
        lines.append("")
    lines.append("Cite results by their number, like [1]. Use fetch_page to read a page in full.")
    return "\n".join(lines)


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    query = " ".join(str(args["query"]).split())
    if not query:
        return ToolResult("Error: the query is empty.", summary="Empty query", ok=False)
    settings = ctx.settings
    if args.get("max_results"):
        settings = {**settings, "search": {**(settings.get("search") or {})}}
        settings["search"]["max_results"] = args["max_results"]
    try:
        async with ctx.searches, asyncio.timeout(TIMEOUT):
            found = await search(query, settings, ctx.http)
    except TimeoutError:
        return ToolResult(
            f'Error: the web search for "{query}" took too long and was stopped. You can try once '
            "more with a shorter, simpler query.",
            summary=f"Timed out after {TIMEOUT:.0f}s",
            meta={"query": query, "results": []},
            ok=False,
        )
    except Exception as exc:
        log.warning("web search error: %r", exc)
        found = Found([])
    meta: dict[str, Any] = {"query": query, "results": []}
    if found.problems:
        meta["problems"] = found.problems
    if not found.results:
        return ToolResult(
            f'Web search returned nothing for "{query}" from any engine. They may be refusing '
            "automated searches right now, or there are no matches. You can try once more with "
            "a shorter, simpler query. If that returns nothing either, tell the user that web "
            "search isn't working at the moment. Anything you then answer is from memory: say "
            "so, and don't cite sources.",
            summary="No results from any engine",
            meta=meta,
            ok=False,
        )
    numbered: list[dict[str, Any]] = []
    for r in found.results:
        numbered.append({"n": ctx.next_cite, **r})
        ctx.next_cite += 1
    return ToolResult(
        format_results(query, numbered),
        summary=f"{len(numbered)} results",
        meta={**meta, "results": numbered},
    )


TOOL = Tool(
    name="web_search",
    title="Web search",
    description=(
        "Search the web. Returns numbered results with title, URL and snippet. "
        "Use fetch_page to read a result in full."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for"},
            "max_results": {"type": "integer", "description": "How many results (1-10)"},
        },
        "required": ["query"],
    },
    run=run,
    aliases={
        "q": "query",
        "search_query": "query",
        "search": "query",
        "search_term": "query",
        "searchterm": "query",
        "keywords": "query",
        "keyword": "query",
        "term": "query",
        "text": "query",
        "prompt": "query",
        "question": "query",
        "input": "query",
        "num_results": "max_results",
        "numresults": "max_results",
        "count": "max_results",
        "limit": "max_results",
        "n": "max_results",
        "k": "max_results",
        "top_k": "max_results",
        "num": "max_results",
    },
    timeout=None,  # TIMEOUT, which doesn't count the wait for other searches
)
