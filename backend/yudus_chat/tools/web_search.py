"""`web_search`: keyless metasearch through `ddgs`.

Engines are tried in tiers: if the first tier returns fewer results than wanted, the second
fills in, and an engine that came back empty without an answer elsewhere is asked once more
(Yahoo does that now and then). Each engine is its own request, so one that is slow or refuses
doesn't affect the others. Results are merged, deduplicated by URL and numbered across the
conversation, so the model can cite them as `[n]`.

Engines answer scripts with captchas at times (DuckDuckGo, Mojeek and Startpage all did in
December 2026); that shows up here as no results. When no engine has any, the model is told
that search isn't working, so that it doesn't answer as if it had searched.

Brave is left out: ddgs returns its results as cloaked `search.brave.com/go/…` links, not the
pages' own URLs, which are useless for citations and for `fetch_page`.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .registry import Tool, ToolContext, ToolResult

log = logging.getLogger(__name__)

TIERS = (("duckduckgo", "yahoo", "mojeek"), ("startpage", "wikipedia"))
RETRY = "yahoo"  # asked again in the second tier if it was empty in the first
ENGINE_TIMEOUT = 5  # seconds, per engine request
TIER_TIMEOUT = 7.0  # seconds, for the engines of one tier together
CACHE_SECONDS = 600
MAX_RESULTS = 10

DEFAULT_SEARCH = {"max_results": 5, "region": "wt-wt", "safesearch": "moderate"}

_cache: dict[tuple[Any, ...], tuple[float, list[dict[str, str]]]] = {}


def _url_key(url: str) -> str:
    p = urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    return urlunsplit(("", host, p.path.rstrip("/"), p.query, ""))


def _ask_engine(
    engine: str, query: str, n: int, region: str, safesearch: str
) -> list[dict[str, str]]:
    """One engine's results with usable links. Raises what ddgs raises, also for no results."""
    from ddgs import DDGS  # imported lazily: it is slow to import

    if engine == "wikipedia" and region == "wt-wt":
        region = "us-en"  # ddgs builds the host from the language: "wt.wikipedia.org"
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


async def search(query: str, settings: dict[str, Any]) -> list[dict[str, str]]:
    opts = {**DEFAULT_SEARCH, **(settings.get("search") or {})}
    n = max(1, min(MAX_RESULTS, int(opts.get("max_results") or 5)))
    region = str(opts.get("region") or "wt-wt")
    safesearch = str(opts.get("safesearch") or "moderate")
    key = (query.strip().lower(), n, region, safesearch)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    empty: dict[str, str] = {}
    for tier, names in enumerate(TIERS):
        engines = [RETRY, *names] if tier and RETRY in empty else list(names)
        asked = {
            e: _in_daemon_thread(_ask_engine, e, query, n, region, safesearch) for e in engines
        }
        await asyncio.wait(asked.values(), timeout=TIER_TIMEOUT)
        for engine, fut in asked.items():  # in our order, not by who answered first
            if not fut.done():
                fut.cancel()
                empty[engine] = "timed out"
                continue
            if exc := fut.exception():
                empty[engine] = str(exc) or type(exc).__name__
                continue
            for r in fut.result():
                if (url_key := _url_key(r["url"])) not in seen:
                    seen.add(url_key)
                    results.append(r)
        if len(results) >= n:
            break
    if not results:
        log.warning("web search: nothing from any engine (%s)", empty)
    results = results[:n]
    if results:
        _cache[key] = (time.monotonic(), results)
        if len(_cache) > 256:
            _cache.pop(next(iter(_cache)))
    return results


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
        found = await search(query, settings)
    except Exception as exc:
        log.warning("web search error: %r", exc)
        found = []
    if not found:
        return ToolResult(
            f'Web search returned nothing for "{query}" from any engine. They may be refusing '
            "automated searches right now, or there are no matches. You can try once more with "
            "a shorter, simpler query. If that returns nothing either, tell the user that web "
            "search isn't working at the moment. Anything you then answer is from memory: say "
            "so, and don't cite sources.",
            summary="No results from any engine",
            meta={"query": query, "results": []},
            ok=False,
        )
    numbered = []
    for r in found:
        numbered.append({"n": ctx.next_cite, **r})
        ctx.next_cite += 1
    return ToolResult(
        format_results(query, numbered),
        summary=f"{len(numbered)} results",
        meta={"query": query, "results": numbered},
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
    timeout=len(TIERS) * TIER_TIMEOUT + 5,
)
