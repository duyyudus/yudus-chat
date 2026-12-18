"""`web_search`: keyless metasearch through `ddgs`.

Engines are tried in tiers: if the first tier returns fewer than the wanted number of
(non-Wikipedia) results, the second tier fills in. Results are merged, deduplicated by URL and
numbered across the conversation, so the model can cite them as `[n]`.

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

TIERS = ("duckduckgo, mojeek, wikipedia", "google, yahoo, startpage")
ENGINE_TIMEOUT = 5  # seconds, per engine request
BUDGET = 15.0  # seconds, for the whole search
CACHE_SECONDS = 600
MAX_RESULTS = 10

DEFAULT_SEARCH = {"max_results": 5, "region": "wt-wt", "safesearch": "moderate"}

_cache: dict[tuple[Any, ...], tuple[float, list[dict[str, str]]]] = {}


def _url_key(url: str) -> str:
    p = urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    return urlunsplit(("", host, p.path.rstrip("/"), p.query, ""))


def _engines(tier: str, region: str) -> str:
    names = [e.strip() for e in tier.split(",")]
    if region == "wt-wt":
        # ddgs builds the Wikipedia host from the region's language: "wt.wikipedia.org".
        names = [e for e in names if e != "wikipedia"]
    return ", ".join(names)


def _search_sync(query: str, n: int, region: str, safesearch: str) -> list[dict[str, str]]:
    from ddgs import DDGS  # imported lazily: it is slow to import
    from ddgs.exceptions import DDGSException

    results: list[dict[str, str]] = []
    seen: set[str] = set()
    errors: list[str] = []
    for tier in TIERS:
        try:
            batch = DDGS(timeout=ENGINE_TIMEOUT).text(
                query,
                max_results=n,
                region=region,
                safesearch=safesearch,
                backend=_engines(tier, region),
            )
        except DDGSException as exc:
            errors.append(str(exc))
            batch = []
        for r in batch:
            url = str(r.get("href") or r.get("url") or "")
            if not url.startswith(("http://", "https://")):
                continue
            key = _url_key(url)
            if key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "title": " ".join(str(r.get("title") or url).split()),
                    "url": url,
                    "snippet": " ".join(str(r.get("body") or "").split()),
                }
            )
        if sum("wikipedia.org" not in r["url"] for r in results) >= n:
            break
    if not results and errors:
        log.info("web search failed: %s", "; ".join(errors))
    return results[:n]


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
    results = await asyncio.wait_for(
        _in_daemon_thread(_search_sync, query, n, region, safesearch), BUDGET
    )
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
    except TimeoutError:
        found, failed = [], "timed out"
    except Exception as exc:
        log.info("web search error: %r", exc)
        found, failed = [], "failed"
    else:
        failed = ""
    if not found:
        why = f"Search {failed}" if failed else "No results"
        return ToolResult(
            f'{why} for "{query}". Try again, or rephrase the query.',
            summary=why,
            meta={"query": query, "results": []},
            ok=not failed,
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
    timeout=BUDGET + 5,
)
