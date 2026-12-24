"""run_command (tools/run_command.py): the shell, running, limits, and the prompt."""

from __future__ import annotations

import asyncio
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from test_tools import client  # noqa: F401 (fixture)
from yudus_chat.generation import tool_guidance
from yudus_chat.tools import default_registry, run_python
from yudus_chat.tools import files as ft
from yudus_chat.tools import run_command as rc
from yudus_chat.tools.registry import CallRunner, ToolContext, ToolResult

SHELL = rc.find_shell("auto")


def py(code: str) -> str:
    """A command that runs Python code, written for the shell in use."""
    exe = sys.executable
    if SHELL.kind == "powershell":
        # PowerShell 5.1 drops double quotes inside arguments to programs: the code uses ''.
        return f"& '{exe}' -c '{code.replace(chr(39), chr(39) * 2)}'"
    return f"{shlex.quote(exe)} -c {shlex.quote(code)}"


async def call(
    folder: Path | None, settings: dict[str, Any] | None = None, **args: Any
) -> ToolResult:
    ctx = ToolContext(http=None, settings=settings or {}, work_dir=folder)  # type: ignore[arg-type]
    out = await CallRunner([rc.TOOL], ctx).run("c", "run_command", args)
    return out.result


def test_the_shell_for_this_computer() -> None:
    if sys.platform == "win32":
        assert SHELL.kind == "powershell" and "PowerShell" in SHELL.name
        assert "`&&`" in SHELL.notes
    else:
        assert SHELL.kind == "bash" and SHELL.name.startswith(("bash", "sh"))
    note = rc.prompt_note({"run_command": {"timeout": 45}})
    assert note["where"] == f"{SHELL.name} on {rc.os_name()}" and note["timeout"] == "45"
    assert rc.shells()["auto"] == SHELL.name


def test_the_tool_is_off_asks_and_needs_a_folder() -> None:
    registry = default_registry()
    tool = registry.get("run_command")
    assert tool is not None and tool.needs_approval and tool.needs_folder
    assert "run_command" not in {t.name for t in registry.enabled({}, None, folder=True)}
    on = {"tools_enabled": {"run_command": True}}
    assert "run_command" in {t.name for t in registry.enabled(on, None, folder=True)}
    assert "run_command" not in {t.name for t in registry.enabled(on, None, folder=False)}


@pytest.fixture
def real(tmp_path: Path) -> Path:
    """tmp_path with links resolved, as the command sees it, and a subfolder."""
    (tmp_path / "sub").mkdir()
    return tmp_path.resolve()


async def test_runs_in_the_folder(tmp_path: Path, real: Path) -> None:
    res = await call(tmp_path, command=py("import os; print(os.getcwd()); print('é✓')"))
    assert res.ok, res.text
    assert res.text.splitlines() == [str(real), "é✓"]
    assert res.meta["exit_code"] == 0 and res.meta["shell"] == SHELL.name
    res = await call(tmp_path, command=py("import os; print(os.getcwd())"), cwd="sub")
    assert res.text == str(real / "sub") and res.meta["workdir"] == "sub"


async def test_exit_codes_and_errors(tmp_path: Path) -> None:
    res = await call(tmp_path, command=py("import sys; print('out'); sys.exit(3)"))
    assert not res.ok and res.summary == "Exit code 3"
    assert res.text == "out\n\nexit code: 3"
    # stderr comes with stdout.
    res = await call(tmp_path, command=py("import sys; sys.stderr.write('bad thing')"))
    assert "bad thing" in res.text and res.ok


async def test_what_is_refused(tmp_path: Path) -> None:
    assert not (await call(tmp_path, command="  ")).ok
    res = await call(None, command="echo hi")
    assert not res.ok and "no folder" in res.text
    res = await call(tmp_path, command="echo hi", workdir="..")
    assert not res.ok and res.summary == "Folder not allowed"
    res = await call(tmp_path, command="echo hi", workdir="nope")
    assert not res.ok
    gone = tmp_path / "gone"
    res = await call(gone, command="echo hi")
    assert not res.ok and "isn't there anymore" in res.text


async def test_the_time_limit_and_what_it_left_running(tmp_path: Path) -> None:
    t0 = time.perf_counter()
    res = await call(tmp_path, command=py("import time; time.sleep(30)"), timeout=1)
    assert time.perf_counter() - t0 < 15
    assert not res.ok and res.meta["timed_out"] and "stopped after 1 seconds" in res.text
    # A process it started in the background is stopped when it ends.
    pid_file = tmp_path / "child.pid"
    child = py(
        "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
    )
    if SHELL.kind == "powershell":
        exe = sys.executable
        start = (
            f"Start-Process -NoNewWindow '{exe}' -ArgumentList '-c',"
            "'\"import os,sys,time; open(sys.argv[1],''w'').write(str(os.getpid())); "
            f"time.sleep(60)\"','{pid_file}'; Start-Sleep 1; echo started"
        )
    else:
        start = f"({child} {shlex.quote(str(pid_file))} &); sleep 1; echo started"
    res = await call(tmp_path, command=start)
    assert res.text.startswith("started") and "was stopped" in res.text
    pid = int(pid_file.read_text())
    await asyncio.sleep(0.5)
    assert not _alive(pid)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import subprocess

        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie (ended, not yet reaped) counts as gone.
    stat = Path(f"/proc/{pid}/stat")
    return not (stat.exists() and stat.read_text().split()[2] == "Z")


def test_timeout_arguments() -> None:
    assert rc._timeout_of({}, 120) == 120
    assert rc._timeout_of({"timeout": "30"}, 120) == 30
    assert rc._timeout_of({"timeout": 1000}, 120) == 600
    assert rc._timeout_of({"timeout": 90_000}, 120) == 90  # milliseconds
    assert rc._timeout_of({"timeout": "soon"}, 120) == 120
    assert rc._timeout_of({"timeout": 900}, 900) == 900  # the setting can be the larger


async def test_long_output_keeps_its_start_and_end(tmp_path: Path) -> None:
    code = "print('FIRST'); print('x' * 100000); print('LAST')"
    o = await rc.run_command(SHELL, py(code), tmp_path, 30, cap=1000)
    assert o.output.startswith("FIRST") and o.output.endswith("LAST")
    assert o.cut > 99_000 and "characters left out" in o.output
    assert len(o.output) < 1100


def test_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YUDUS_CHAT_TOKEN", "t")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("GITHUB_TOKEN", "k")
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere")
    monkeypatch.setenv("MY_PROJECT_SETTING", "kept")
    env = rc.command_env(SHELL)
    assert env["MY_PROJECT_SETTING"] == "kept"
    for name in ("YUDUS_CHAT_TOKEN", "OPENAI_API_KEY", "GITHUB_TOKEN", "VIRTUAL_ENV"):
        assert name not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["PAGER"] == "cat"
    if sys.prefix != sys.base_prefix:
        app_bin = Path(sys.prefix, "Scripts" if sys.platform == "win32" else "bin")
        assert str(app_bin) not in env["PATH"].split(rc.os.pathsep)


def test_the_prompt(tmp_path: Path) -> None:
    shell = {"where": "bash 5.2 on Linux", "notes": "Watch out.", "timeout": "120"}
    from yudus_chat.tools import run_python as rp

    text = tool_guidance([*ft.TOOLS, rp.TOOL, rc.TOOL], work_dir=tmp_path, shell=shell)
    headings = [line for line in text.splitlines() if line.startswith("# ")]
    assert headings[3:6] == ["# Writing code", "# Checking your work", "# Running commands"]
    assert "run_command runs one command in bash 5.2 on Linux" in text
    assert "\n- Watch out." in text and "stopped after 120 seconds" in text
    assert "Don't use run_python or run_command to read, search or change files" in text
    assert "run_python and run_command start in the folder" in text
    assert "Don't use run_python or run_command to throw work away" in text

    alone = tool_guidance([rc.TOOL], work_dir=tmp_path, shell=shell)
    assert "run_command starts in the folder" in alone and "run_python" not in alone
    # Without the note (no shell found yet), nothing is said about it.
    assert "# Running commands" not in tool_guidance([rc.TOOL, *ft.TOOLS], work_dir=tmp_path)


def test_settings(client: TestClient) -> None:  # noqa: F811
    assert client.get("/api/settings").json()["run_command"] == {
        "shell": "auto",
        "timeout": 120,
        "git_unasked": True,
    }
    wanted = {"shell": "git-bash", "timeout": 30, "git_unasked": False}
    res = client.put("/api/settings", json={"run_command": wanted})
    assert res.status_code == 200
    assert res.json()["run_command"] == wanted
    assert client.put("/api/settings", json={"run_command": {"shell": "zsh"}}).status_code == 422
    bad = {"run_command": {"timeout": 601}}
    assert client.put("/api/settings", json=bad).status_code == 422
    shells = client.get("/api/tools/run_command/shells").json()
    assert shells["auto"] == SHELL.name and shells["os"] == rc.os_name()
    if sys.platform != "win32":
        assert shells["git_bash"] is None


async def test_the_card_that_asks_knows_the_shell(tmp_path: Path, real: Path) -> None:
    asked: list[dict[str, Any]] = []

    async def approve(call_id: str, tool: Any, args: Any, preview: dict[str, Any]) -> bool:
        asked.append(preview)
        return False

    ctx = ToolContext(http=None, settings={}, work_dir=tmp_path)  # type: ignore[arg-type]
    runner = CallRunner([rc.TOOL], ctx, approve=approve)
    out = await runner.run("c", "run_command", {"command": "echo hi", "workdir": "sub"})
    assert asked == [{"shell": SHELL.name, "workdir": "sub"}]
    assert out.result.summary == "Skipped"
    # One that can't run fails without asking.
    out = await runner.run("d", "run_command", {"command": "echo hi", "workdir": "../.."})
    assert len(asked) == 1 and not out.result.ok and out.result.text.startswith("Error: ")


async def test_stop_while_the_program_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop comes after the shell was started but before anything could note that to kill it."""
    started, go_on = threading.Event(), threading.Event()
    procs: list[Any] = []
    real = subprocess.Popen

    def slow(*a: Any, **k: Any) -> Any:
        procs.append(real(*a, **k))
        started.set()
        go_on.wait(5)
        return procs[-1]

    monkeypatch.setattr(rc.subprocess, "Popen", slow)
    code = "import time; time.sleep(3); open('late.txt', 'w').close()"
    task = asyncio.create_task(rc.run_command(SHELL, py(code), tmp_path, 30))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    go_on.set()
    began = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - began < 2.5  # killed, not waited for
    assert procs[0].poll() is not None
    await asyncio.sleep(3)
    assert not (tmp_path / "late.txt").exists()


DIES = """
import asyncio, os, sys, threading, time
from pathlib import Path
from yudus_chat.tools import run_command as rc, run_python as rp

folder, tool = Path(sys.argv[1]), sys.argv[2]
code = "import time\\nfor i in range(60): open('ticks.txt', 'a').write('x'); time.sleep(0.2)"
(folder / "tick.py").write_text(code)

def die():
    while not (folder / "ticks.txt").exists():
        time.sleep(0.05)
    time.sleep(1)
    os._exit(1)

threading.Thread(target=die, daemon=True).start()
if tool == "run_command":
    shell = rc.find_shell("auto")
    call = "& " if shell.kind == "powershell" else ""
    asyncio.run(rc.run_command(shell, f"{call}'{sys.executable}' tick.py", folder, 60))
else:
    start = "import subprocess, sys; subprocess.run([sys.executable, 'tick.py'])"
    asyncio.run(rp.run_code(Path(sys.executable), start, 60, work_dir=folder))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows ends them with the app")
@pytest.mark.parametrize("tool", ["run_command", "run_python"])
def test_what_runs_ends_when_the_app_dies(tmp_path: Path, tool: str) -> None:
    app = subprocess.run([sys.executable, "-c", DIES, str(tmp_path), tool], timeout=60)
    assert app.returncode == 1
    time.sleep(0.5)
    ticks = (tmp_path / "ticks.txt").read_text()
    time.sleep(1.5)
    assert (tmp_path / "ticks.txt").read_text() == ticks


async def test_python_may_leave_a_program_open(tmp_path: Path) -> None:
    """As when it opens a file for the user: only the app's end or Stop takes that along."""
    code = (
        "import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(20)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print(p.pid)"
    )
    out = await run_python.run_code(Path(sys.executable), code, 30, work_dir=tmp_path)
    pid = int(out.stdout)
    try:
        await asyncio.sleep(0.5)
        assert _alive(pid)
    finally:
        os.kill(pid, signal.SIGTERM)
