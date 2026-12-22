"""Built-in tools. `default_registry()` has every tool the app ships with."""

from __future__ import annotations

from . import (
    calculate,
    draw,
    fetch_page,
    files,
    question,
    run_command,
    run_python,
    skill,
    task,
    todo,
    web_search,
    workbook,
)
from .registry import Registry


def default_registry() -> Registry:
    return Registry(
        [
            web_search.TOOL,
            fetch_page.TOOL,
            run_python.TOOL,
            run_command.TOOL,
            draw.TOOL,
            calculate.TOOL,
            *files.TOOLS,
            workbook.TOOL,
            todo.TOOL,
            question.TOOL,
            task.TOOL,
            skill.TOOL,
        ]
    )
