"""Built-in tools. `default_registry()` has every tool the app ships with."""

from __future__ import annotations

from . import (
    browser,
    calculate,
    diagram,
    document,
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
    widget,
    workbook,
    workbook_edit,
    workbook_format,
)
from .registry import Registry


def default_registry() -> Registry:
    return Registry(
        [
            web_search.TOOL,
            fetch_page.TOOL,
            *browser.TOOLS,
            run_python.TOOL,
            run_command.TOOL,
            diagram.TOOL,
            draw.TOOL,
            widget.TOOL,
            calculate.TOOL,
            *files.TOOLS,
            workbook.TOOL,
            workbook_edit.TOOL,
            workbook_format.TOOL,
            document.TOOL,
            todo.TOOL,
            question.TOOL,
            task.TOOL,
            skill.TOOL,
        ]
    )
