"""The latest request to the model for a chat's replies, as it was sent ("Inspect prompt").

Putting it together again later could give something else: settings, the date and what is left out
change. So each request is kept in the chat's folder (`last-prompt.json`) until the next one.
Only the latest: each has the whole conversation in it. A temporary chat's isn't kept.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from . import atomic
from .context_fit import CHARS_PER_TOKEN, message_chars, tools_chars

SAVED = "last-prompt.json"
_DATA_URL = re.compile(r"data:([^;,]*)[^,]*,")

log = logging.getLogger(__name__)


def _shown(message: dict[str, Any]) -> dict[str, Any]:
    """The message with a note in place of each picture's data."""
    content = message.get("content")
    if not isinstance(content, list):
        return message
    parts = []
    for p in content:
        image = p.get("image_url")
        if isinstance(image, dict) and (m := _DATA_URL.match(str(image.get("url") or ""))):
            kb = max(round((len(image["url"]) - m.end()) * 3 / 4 / 1024), 1)
            note = f"[{m[1] or 'picture'}, {kb} KB, not shown here]"
            p = {**p, "image_url": {**image, "url": note}}
        parts.append(p)
    return {**message, "content": parts}


def save(folder: Path, message_id: str, sent_at: str, request: dict[str, Any]) -> None:
    """`message_id`: the reply it is for. Failing to save it is no reason to fail the reply."""
    request = {**request, "messages": [_shown(m) for m in request["messages"]]}
    data = {"message_id": message_id, "sent_at": sent_at, "request": request}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        atomic.write(folder / SAVED, json.dumps(data, ensure_ascii=False).encode())
    except (OSError, ValueError) as exc:
        log.warning("Couldn't keep the request for Inspect prompt: %s", exc)


def load(folder: Path) -> dict[str, Any] | None:
    """None if there is none, or it isn't one (a damaged file)."""
    try:
        data = json.loads((folder / SAVED).read_bytes())
    except (OSError, ValueError):
        return None
    request = data.get("request") if isinstance(data, dict) else None
    messages = request.get("messages") if isinstance(request, dict) else None
    whole = isinstance(messages, list) and all(isinstance(m, dict) for m in messages)
    return data if whole else None


def tokens(request: dict[str, Any], chars_per_token: float | None) -> dict[str, Any]:
    """About how many tokens each message and tool takes, in order. The server only counts the
    whole request, so that is shared out by characters, as for the context meter."""
    ratio = chars_per_token or CHARS_PER_TOKEN
    messages = [message_chars(m) for m in request["messages"]]
    specs = request.get("tools") or []
    return {
        "total": round((sum(messages) + tools_chars(specs)) / ratio),
        "messages": [round(n / ratio) for n in messages],
        "tools": [round(tools_chars([t]) / ratio) for t in specs],
    }
