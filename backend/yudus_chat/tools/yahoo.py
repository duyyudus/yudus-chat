"""Yahoo for `ddgs`, with a parser of our own.

Yahoo answers the same query with one of two layouts, and ddgs 9.16.1 reads only the `relsrch`
one: the other comes out as "No results found". Both can leave a `<div>` open, which nests the
results that follow inside the one before, and ddgs then joins all their titles and snippets
into one. So each result here is its first heading, with the first snippet before the next
heading. Importing this is slow, as it imports ddgs.
"""

from __future__ import annotations

from ddgs.engines import ENGINES
from ddgs.engines.yahoo import Yahoo as DdgsYahoo
from ddgs.results import TextResult


def _has(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


_BLOCK = f"//div[{_has('relsrch')} or {_has('grp-talgo')}]"
_HEADING = "(.//h3)[1]"
_LINK = "(.//a[@href] | ancestor::a[@href])[1]"
_SNIPPET = f"following::*[self::h3 or self::div[{_has('compText')}]][1][self::div]"
# In some headings the link's text starts with the site's name and address.
_OWN_TEXT = f".//text()[not(ancestor::*[{_has('title-url')}])]"


class Yahoo(DdgsYahoo):
    def extract_results(self, html_text: str) -> list[TextResult]:
        found = []
        for block in self.extract_tree(html_text).xpath(_BLOCK):
            for heading in block.xpath(_HEADING):
                links = heading.xpath(_LINK)
                if not links:
                    continue
                snippet = heading.xpath(_SNIPPET)
                result = TextResult()
                result.title = links[0].get("aria-label") or _text(heading.xpath(_OWN_TEXT))
                result.href = links[0].get("href")  # ddgs unwraps Yahoo's redirect afterwards
                result.body = _text(snippet[0].itertext()) if snippet else ""
                found.append(result)
        return found

    def post_extract_results(self, results: list[TextResult]) -> list[TextResult]:
        # ddgs drops ads too, but looks for them before it has unwrapped Yahoo's redirect.
        real = super().post_extract_results(results)
        return [r for r in real if not r.href.startswith("https://www.bing.com/aclick")]


def _text(parts: object) -> str:
    return " ".join("".join(parts).split())  # type: ignore[arg-type]


def install() -> None:
    """Make `DDGS().text(backend="yahoo")` use this engine."""
    ENGINES["text"]["yahoo"] = Yahoo
