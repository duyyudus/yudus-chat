"""Built-in tools. `default_registry()` has every tool the app ships with."""

from __future__ import annotations

from . import draw, fetch_page, files, run_python, todo, web_search
from .registry import Registry


def default_registry() -> Registry:
    return Registry(
        [web_search.TOOL, fetch_page.TOOL, run_python.TOOL, draw.TOOL, *files.TOOLS, todo.TOOL]
    )
