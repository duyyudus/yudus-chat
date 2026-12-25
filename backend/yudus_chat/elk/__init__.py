"""Laying out graphs with ELK (Eclipse Layout Kernel), for the `diagram` tool.

`elk-worker.min.js` is elkjs 0.12.2 as published on npm, unchanged: ELK's Java code as
JavaScript, under the Eclipse Public License 2.0 (LICENSE.md; source:
https://github.com/kieler/elkjs). It runs in QuickJS inside this process, so there is no Node
or Java to install. It can only compute: QuickJS has no files, network or system calls.
"""

from __future__ import annotations

import json
import threading
from functools import cache
from pathlib import Path
from typing import Any

SECONDS = 20  # of computing; 150 boxes take about 2
MEMORY = 512 * 1024 * 1024
# QuickJS stops with an error at JS_STACK; the thread needs more than that, or the app dies.
JS_STACK = 8 * 1024 * 1024
THREAD_STACK = 32 * 1024 * 1024

# What a web worker has and QuickJS doesn't. Timers run when the call is done.
_BEFORE = """
var self = globalThis;
var console = {log() {}, info() {}, warn() {}, error() {}};
var timers = new Map(), timer = 0, answer;
function setTimeout(f) { timers.set(++timer, f); return timer; }
function clearTimeout(id) { timers.delete(id); }
var module = {exports: {}}, exports = module.exports;
"""
_AFTER = """
var worker = new module.exports.Worker('');
worker.onmessage = (e) => { answer = e.data; };
function ask(message) {
  answer = undefined;
  worker.postMessage(message);
  for (const [id, f] of timers) {  // also those added meanwhile
    timers.delete(id);
    f();
  }
  if (!answer) throw new Error('no answer');
  if (answer.error) throw new Error(answer.error.message || String(answer.error));
  return answer.data;
}
function layout(graph) {
  return JSON.stringify(ask({id: 1, cmd: 'layout', graph: JSON.parse(graph),
                             layoutOptions: {}, options: {}}));
}
ask({id: 0, cmd: 'register', algorithms: ['layered']});
"""


class LayoutError(Exception):
    """ELK couldn't lay out the graph."""


@cache
def _source() -> str:
    return (Path(__file__).parent / "elk-worker.min.js").read_text(encoding="utf-8")


def _run(graphs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import quickjs

    context = quickjs.Context()
    context.set_max_stack_size(JS_STACK)
    context.set_memory_limit(MEMORY)
    context.set_time_limit(SECONDS)
    try:
        for code in (_BEFORE, _source(), _AFTER):
            context.eval(code)
        run = context.get("layout")
        return [json.loads(run(json.dumps(graph))) for graph in graphs]
    except quickjs.JSException as exc:
        said = (str(exc).strip().splitlines() or ["unknown error"])[0][:300]
        if said.endswith("interrupted"):
            said = f"it took more than {SECONDS} seconds. Use fewer boxes and lines"
        raise LayoutError(said) from exc


_starting = threading.Lock()


def layout(graphs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The graphs (ELK's JSON format) with positions. Blocks: call it in a thread."""
    done: list[Any] = []

    def work() -> None:
        try:
            done.append(_run(graphs))
        except BaseException as exc:
            done.append(exc)

    # A thread of its own, for its stack. The size is a setting of the whole process, so it is
    # put back at once.
    with _starting:
        before = threading.stack_size(THREAD_STACK)
        try:
            thread = threading.Thread(target=work, name="elk", daemon=True)
            thread.start()
        finally:
            threading.stack_size(before)
    thread.join()
    if isinstance(done[0], BaseException):
        raise done[0]
    return done[0]
