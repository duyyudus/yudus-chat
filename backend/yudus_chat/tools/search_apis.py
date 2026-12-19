"""Search services with a proper API: Exa (with the user's key), Tavily (with or without one) and
Wikipedia (no key).

Each function returns `{title, url, snippet}` rows or raises: `SearchApiError` with a message
that can be shown to the user, or what httpx raises.
"""

from __future__ import annotations

import html
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx

from .. import __version__

TIMEOUT = httpx.Timeout(8.0, connect=5.0)
SNIPPET_CHARS = 600
# Wikimedia refuses clients that don't say what they are and where to reach the maker.
USER_AGENT = f"YudusChat/{__version__} (https://github.com/duyyudus/yudus-chat)"

Rows = list[dict[str, str]]


class SearchApiError(Exception):
    pass


def _row(title: Any, url: Any, snippet: Any) -> dict[str, str]:
    text = " ".join(str(snippet or "").split())
    if len(text) > SNIPPET_CHARS:
        text = text[:SNIPPET_CHARS].rstrip() + "…"
    return {"title": " ".join(str(title or url).split()), "url": str(url), "snippet": text}


def _check(res: httpx.Response) -> None:
    if res.is_success:
        return
    reasons = {
        401: "the API key was refused",
        402: "out of credits",
        403: "the API key isn't allowed to search",
        429: "too many requests",
        432: "the plan's usage limit is reached",
        433: "the pay-as-you-go limit is reached",
    }
    raise SearchApiError(reasons.get(res.status_code, f"HTTP {res.status_code}"))


async def exa(
    http: httpx.AsyncClient, key: str, query: str, n: int, region: str, safesearch: str
) -> Rows:
    body: dict[str, Any] = {
        "query": query,
        "numResults": n,
        "contents": {"highlights": {"maxCharacters": SNIPPET_CHARS}},
        "moderation": safesearch != "off",
    }
    country = region.split("-")[0]
    if country != "wt":
        body["userLocation"] = {"uk": "GB"}.get(country, country.upper())
    res = await http.post(
        "https://api.exa.ai/search", json=body, headers={"x-api-key": key}, timeout=TIMEOUT
    )
    _check(res)
    return [
        _row(r.get("title"), r["url"], " … ".join(r.get("highlights") or []))
        for r in res.json().get("results") or []
        if r.get("url")
    ]


TAVILY_COUNTRIES = {
    "us": "united states",
    "uk": "united kingdom",
    "ca": "canada",
    "au": "australia",
    "in": "india",
    "de": "germany",
    "fr": "france",
    "es": "spain",
    "it": "italy",
    "nl": "netherlands",
    "br": "brazil",
    "jp": "japan",
    "kr": "south korea",
    "cn": "china",
    "tw": "taiwan",
    "vn": "vietnam",
    "ru": "russia",
}


async def tavily(
    http: httpx.AsyncClient, key: str, query: str, n: int, region: str, safesearch: str
) -> Rows:
    body: dict[str, Any] = {
        "query": query,
        "max_results": n,
        "search_depth": "basic",  # one credit; "advanced" costs two
        "safe_search": safesearch != "off",
    }
    if country := TAVILY_COUNTRIES.get(region.split("-")[0]):
        body["country"] = country
    # Without a key: Tavily's free access, with a tight limit per IP address.
    # https://docs.tavily.com/documentation/keyless.md
    auth = {"Authorization": f"Bearer {key}"} if key else {"X-Tavily-Access-Mode": "keyless"}
    res = await http.post("https://api.tavily.com/search", json=body, headers=auth, timeout=TIMEOUT)
    _check(res)
    return [
        _row(r.get("title"), r["url"], r.get("content"))
        for r in res.json().get("results") or []
        if r.get("url")
    ]


# Asked in this order. The ids are also the names the keys are stored under.
KEYED: dict[str, tuple[str, Callable[..., Awaitable[Rows]]]] = {
    "exa": ("Exa", exa),
    "tavily": ("Tavily", tavily),
}
# Also asked when the user has set no key.
KEYLESS = {"tavily"}

# Region codes whose language part isn't Wikipedia's name for the language.
_WIKI_LANGS = {"wt": "en", "jp": "ja", "kr": "ko", "tzh": "zh"}


async def wikipedia(http: httpx.AsyncClient, query: str, n: int, region: str) -> Rows:
    """Full-text search. ddgs's own Wikipedia engine only matches article titles."""
    lang = region.split("-")[1]
    site = f"https://{_WIKI_LANGS.get(lang, lang)}.wikipedia.org"
    res = await http.get(
        f"{site}/w/api.php",
        params={
            "action": "query",
            "list": "search",
            "format": "json",
            "srsearch": query,
            "srlimit": n,
        },
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
    )
    _check(res)
    return [
        _row(
            r["title"],
            f"{site}/wiki/{quote(r['title'].replace(' ', '_'))}",
            html.unescape(re.sub(r"<[^>]+>", "", r.get("snippet") or "")),
        )
        for r in (res.json().get("query") or {}).get("search") or []
    ]
