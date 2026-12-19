"""DuckDuckGo Lite and Bing for `ddgs`, with a pinned Firefox fingerprint.

ddgs 9.16.1's DuckDuckGo engine asks `html.duckduckgo.com`, which answers scripts with a
bot check (HTTP 202); the Lite endpoint (`lite.duckduckgo.com/lite/`) still answers, but only
when the client looks like Firefox or Safari (Chrome and Edge get the challenge). ddgs also
disables its Bing engine, whose parser works with Firefox. ddgs picks a browser at random for
each client, so the same request can pass or fail from one run to the next; both engines here
pin Firefox. Importing this is slow, as it imports ddgs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import primp
from ddgs.base import BaseSearchEngine
from ddgs.engines import ENGINES
from ddgs.engines.bing import Bing as DdgsBing
from ddgs.http_client import HttpClient
from ddgs.results import TextResult

IMPERSONATE = "firefox"


class _FirefoxClient(HttpClient):
    """ddgs's HTTP client, with a fixed browser fingerprint instead of a random one."""

    def __init__(
        self, proxy: str | None = None, timeout: int | None = 10, *, verify: bool | str = True
    ) -> None:
        self.client = primp.Client(
            proxy=proxy,
            timeout=timeout,
            impersonate=IMPERSONATE,
            impersonate_os="random",
            verify=verify if isinstance(verify, bool) else True,
            ca_cert_file=verify if isinstance(verify, str) else None,
        )


def _make_engine(
    engine: BaseSearchEngine[Any],
    proxy: str | None,
    timeout: int | None,
    verify: bool | str,
) -> None:
    engine.http_client = _FirefoxClient(proxy=proxy, timeout=timeout, verify=verify)
    engine.http_client.client.headers_update(engine.headers_update)
    engine.results = []


class DuckDuckGoLite(BaseSearchEngine[TextResult]):
    """DuckDuckGo's Lite endpoint, whose results link straight to the pages."""

    name = "duckduckgo_lite"
    category = "text"
    provider = "duckduckgo"

    search_url = "https://lite.duckduckgo.com/lite/"
    search_method = "POST"

    items_xpath = "//a[@class='result-link']"
    elements_xpath: ClassVar[Mapping[str, str]] = {
        "title": ".//text()",
        "href": "./@href",
        "body": "following::td[@class='result-snippet'][1]//text()",
    }

    def __init__(
        self, proxy: str | None = None, timeout: int | None = None, *, verify: bool | str = True
    ) -> None:
        _make_engine(self, proxy, timeout, verify)

    def build_payload(
        self,
        query: str,
        region: str,
        safesearch: str,
        timelimit: str | None,
        page: int = 1,
        **kwargs: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"q": query, "kl": region}
        if timelimit:
            payload["df"] = timelimit
        if page > 1:
            payload["s"] = str((page - 1) * 10)
        return payload

    def post_extract_results(self, results: list[TextResult]) -> list[TextResult]:
        return [r for r in results if not r.href.startswith("https://duckduckgo.com/y.js?")]


class Bing(DdgsBing):
    """ddgs's Bing engine, enabled and pinned to Firefox."""

    disabled = False

    def __init__(
        self, proxy: str | None = None, timeout: int | None = None, *, verify: bool | str = True
    ) -> None:
        _make_engine(self, proxy, timeout, verify)


def install() -> None:
    """Make `DDGS().text(backend=...)` use these engines."""
    ENGINES["text"]["duckduckgo_lite"] = DuckDuckGoLite
    ENGINES["text"]["bing"] = Bing
