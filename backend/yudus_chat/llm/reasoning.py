"""Split `<think>…</think>` out of streamed content, for servers that don't do it themselves."""

from __future__ import annotations

OPEN = "<think>"
CLOSE = "</think>"


class ThinkSplitter:
    """Feed content chunks; get back ("reasoning" | "content", text) pieces.

    Tags may be split across chunks, so a tail that could be the start of a tag is held
    back until the next chunk (or `flush`) settles it. Other tag pairs work the same way
    (`<tool_call>` for models that write tool calls as text), with their own `inside` kind.
    """

    def __init__(self, open_tag: str = OPEN, close_tag: str = CLOSE, inside: str = "reasoning"):
        self.open_tag = open_tag
        self.close_tag = close_tag
        self.inside = inside
        self.in_think = False
        self._buf = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        self._buf += text
        out: list[tuple[str, str]] = []
        while True:
            tag = self.close_tag if self.in_think else self.open_tag
            i = self._buf.find(tag)
            if i >= 0:
                self._emit(out, self._buf[:i])
                self._buf = self._buf[i + len(tag) :]
                self.in_think = not self.in_think
                continue
            keep = _partial_tag_len(self._buf, tag)
            self._emit(out, self._buf[: len(self._buf) - keep])
            self._buf = self._buf[len(self._buf) - keep :]
            return out

    def flush(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        self._emit(out, self._buf)
        self._buf = ""
        return out

    def _emit(self, out: list[tuple[str, str]], text: str) -> None:
        if not text:
            return
        kind = self.inside if self.in_think else "content"
        if out and out[-1][0] == kind:
            out[-1] = (kind, out[-1][1] + text)
        else:
            out.append((kind, text))


def _partial_tag_len(buf: str, tag: str) -> int:
    """Length of the longest suffix of `buf` that is a proper prefix of `tag`."""
    for k in range(min(len(tag) - 1, len(buf)), 0, -1):
        if buf.endswith(tag[:k]):
            return k
    return 0
