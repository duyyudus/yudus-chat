"""`run_command`: run one shell command in the chat's folder.

Not a sandbox, like run_python: the command runs with the user's rights, so the tool is off
until the user turns it on in Settings, and it asks before every run by default. It is only
given to chats that work in a folder (work_dir.py).

The shell, found once and kept:
- Windows: PowerShell 7 (`pwsh`) if it's installed, else Windows PowerShell 5.1, which every
  Windows has. Settings can pick Git Bash instead when Git for Windows is installed.
- macOS and Linux: bash, else sh.
The system prompt names the OS and the shell, with the few things about that shell that trip
models up (folder_prompt.SHELL).

What it limits:
- one command per call, in the folder (or a folder inside it), in a new shell each time;
- no input: stdin is empty and PowerShell runs non-interactive, so a prompt fails at once
  instead of waiting for the time limit;
- a time limit (default 2 minutes, the model may ask for up to 10);
- the output: stdout and stderr together, as they came, keeping its start and its end;
- what the command starts is stopped when it ends (on Windows a job object, and the processes
  descended from the shell; elsewhere the process group), so a server or watcher can't outlive
  it, nor on Windows the app, if that dies.

It gets the user's environment (PATH and the rest), so the project's tools work, without the
app's own variables, ones whose names look like secrets, or the app's virtual environment.
What a command changes isn't kept for undo (checkpoints.py).

Git's read-only commands (git_read.py) run without asking, unless Settings turns that off:
only when nothing about the command is in doubt, and then without the shell.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from .. import workspace
from ..settle import Halt, settled
from . import git_read
from .files import FileToolError, Folder
from .registry import Tool, ToolContext, ToolResult

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
OUTPUT_CAP = 30_000  # characters the model gets; past it, the start and the end are kept
HEAD_SHARE = 0.25  # of the cap, for the start
DEFAULT_SETTINGS: dict[str, Any] = {
    "shell": "auto",
    "timeout": DEFAULT_TIMEOUT,
    "git_unasked": True,
}
SHELL_CHOICES = ("auto", "git-bash")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def settings_of(settings: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULT_SETTINGS, **(settings.get("run_command") or {})}


# --- the shell -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Shell:
    kind: str  # "powershell" or "bash"
    name: str  # as the prompt and Settings say it: "PowerShell 7.4.6", "Git Bash", "bash 5.2"
    path: str
    notes: str  # what trips models up in this shell


def os_name() -> str:
    if sys.platform == "win32":
        # 10 for Windows 11 too before Python 3.12; the build number tells them apart.
        release, build = platform.release(), platform.version().rsplit(".", 1)[-1]
        if release == "10" and build.isdigit() and int(build) >= 22000:
            release = "11"
        return f"Windows {release}"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    with contextlib.suppress(OSError):
        pretty = platform.freedesktop_os_release().get("PRETTY_NAME")
        if pretty:
            return f"Linux ({pretty})"
    return platform.system() or sys.platform


def _version(cmd: list[str]) -> str:
    """The first line a shell prints for `cmd`, or "" if it doesn't start."""
    try:
        out = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = out.stdout.decode("utf-8", errors="replace").strip().splitlines()
    return lines[0].strip() if out.returncode == 0 and lines else ""


def _git_bash() -> str | None:
    """Git for Windows' bash (bin\\bash.exe, which sets up its PATH), if it's installed.
    Not System32\\bash.exe: that one is WSL, a Linux with its own programs."""
    roots: list[Path] = []
    if git := shutil.which("git"):
        # <root>\cmd\git.exe or <root>\mingw64\bin\git.exe
        roots += list(Path(git).resolve().parents)[:3]
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if base := os.environ.get(var):
            roots += [Path(base, "Git"), Path(base, "Programs", "Git")]
    for root in roots:
        bash = root / "bin" / "bash.exe"
        if bash.is_file():
            return str(bash)
    return None


PWSH_5_NOTES = (
    "This is Windows PowerShell 5.1, not PowerShell 7 and not bash: `&&` and `||` don't work "
    "(run commands one after another with `;`, or `a; if ($?) { b }`); `ls`, `cat`, `rm`, "
    "`cp`, `mv` and `curl` are PowerShell commands with their own options, not the Unix tools "
    "(`rm -r -fo dir`, not `rm -rf`; no `grep`, `head`, `sed` or `touch`); environment "
    "variables are `$env:NAME`; paths use backslashes; run a program whose path has spaces "
    'with `& "C:\\path\\app.exe"`.'
)
PWSH_7_NOTES = (
    "This is PowerShell, not bash: `&&` and `||` work, but `ls`, `cat`, `rm`, `cp` and `mv` "
    "are PowerShell commands with their own options, not the Unix tools (`rm -r -fo dir`, not "
    "`rm -rf`; no `grep`, `head`, `sed` or `touch`); environment variables are `$env:NAME`; "
    'paths use backslashes; run a program whose path has spaces with `& "C:\\path\\app.exe"`.'
)
GIT_BASH_NOTES = (
    "This is Git Bash on Windows: bash with the usual Unix tools, and Windows programs (python, "
    "node, npm, git) work too. Write paths as /c/Users/... or C:/Users/... . Arguments that "
    "look like Unix paths are turned into Windows paths for Windows programs; put "
    "MSYS_NO_PATHCONV=1 before a command to stop that."
)
MAC_NOTES = "The Unix tools are the BSD ones (`sed -i ''`, not `sed -i`)."


@cache
def find_shell(choice: str = "auto") -> Shell:
    """The shell for `choice` ("auto" or "git-bash"), found once and kept."""
    if sys.platform != "win32":
        bash = shutil.which("bash")
        if bash:
            version = _version([bash, "-c", 'echo "${BASH_VERSION%%(*}"'])
            name = f"bash {version}".strip()
            return Shell("bash", name, bash, MAC_NOTES if sys.platform == "darwin" else "")
        return Shell("bash", "sh", shutil.which("sh") or "/bin/sh", "")
    if choice == "git-bash" and (bash := _git_bash()):
        return Shell("bash", "Git Bash", bash, GIT_BASH_NOTES)
    ask = "$PSVersionTable.PSVersion.ToString()"
    if pwsh := shutil.which("pwsh"):
        version = _version([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ask])
        if version:
            return Shell("powershell", f"PowerShell {version}", pwsh, PWSH_7_NOTES)
    ps = shutil.which("powershell") or str(
        Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    version = _version([ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ask])
    major = version.split(".")[0]
    name = f"Windows PowerShell {'.'.join(version.split('.')[:2])}" if version else "PowerShell"
    return Shell("powershell", name, ps, PWSH_5_NOTES if major in ("", "5") else PWSH_7_NOTES)


def shells() -> dict[str, Any]:
    """For Settings: the OS, and the shells each choice runs."""
    out: dict[str, Any] = {"os": os_name(), "auto": find_shell("auto").name}
    out["git_bash"] = (
        find_shell("git-bash").name if sys.platform == "win32" and _git_bash() else None
    )
    return out


GIT_NOTE = (
    "The user is asked before each command, except plain `git status`, `git diff`, `git log`, "
    "`git show` and `git branch`: written without pipes, redirections or variables, these run at "
    "once. Shorten their output with git's own options (`-n 20`, `--stat`, `-- path`)."
)


def prompt_note(settings: dict[str, Any]) -> dict[str, str]:
    """For the system prompt: where commands run ("Windows PowerShell 5.1 on Windows 11"),
    the shell's notes, and the default time limit."""
    opts = settings_of(settings)
    shell = find_shell(opts["shell"])
    timeout = f"{float(opts.get('timeout') or DEFAULT_TIMEOUT):g}"
    notes = shell.notes
    if opts["git_unasked"] and (settings.get("tool_approval") or {}).get("run_command") != "auto":
        notes = f"{notes} {GIT_NOTE}".strip()
    return {"where": f"{shell.name} on {os_name()}", "notes": notes, "timeout": timeout}


# --- the environment -------------------------------------------------------------------

# Names of variables not passed on: the app's own, and ones that look like secrets (an API key
# in the user's environment is still theirs to give a command, by running it themselves).
_SECRET = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)
_DROP = {
    "VIRTUAL_ENV",
    "VIRTUAL_ENV_PROMPT",
    "PYTHONHOME",
    "CONDA_PREFIX",
    "UV",
    "UV_RUN_RECURSION_DEPTH",
}


def command_env(shell: Shell) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _DROP and not k.startswith("YUDUS") and not _SECRET.search(k)
    }
    # The app's virtual environment isn't the project's: `python` should be the user's.
    if sys.prefix != sys.base_prefix:
        bin_dir = os.path.normcase(str(Path(sys.prefix, "Scripts" if os.name == "nt" else "bin")))
        path = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join(p for p in path if os.path.normcase(p) != bin_dir)
    env.update(
        # No pagers, no prompts, no colour codes in the output.
        PAGER="cat",
        GIT_PAGER="cat",
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        NO_COLOR="1",
        TERM="dumb",
        PYTHONIOENCODING="utf-8",
        PYTHONUTF8="1",
    )
    if shell.kind == "bash" and sys.platform == "win32":
        # Git Bash's profile would cd home without this; and its own settings stay its own.
        env["CHERE_INVOKING"] = "1"
        for k in [k for k in env if k.startswith(("MSYS", "MINGW"))]:
            del env[k]
    return env


# The command goes in a script file: run with -Command or -EncodedCommand, PowerShell 5.1
# sends errors as CLIXML when its output is a pipe. A script also takes the command as
# written, with no quoting.
PS_START = (
    "$ProgressPreference = 'SilentlyContinue'; "
    "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
    "$OutputEncoding = [Console]::OutputEncoding; $global:LASTEXITCODE = 0\n"
)
# The exit code: a program's, else 1 if the last command failed.
PS_END = (
    "\n$yudusOk = $?\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\nif (-not $yudusOk) { exit 1 }\n"
)


def shell_argv(shell: Shell, command: str, scratch: Path) -> list[str]:
    if shell.kind == "powershell":
        script = scratch / "command.ps1"
        # With a BOM, or 5.1 reads it in the system's code page.
        script.write_text(PS_START + command + PS_END, encoding="utf-8-sig")
        return [
            *(shell.path, "-NoLogo", "-NoProfile", "-NonInteractive"),
            *("-ExecutionPolicy", "Bypass", "-File", str(script)),
        ]
    return [shell.path, "-c", command]


# --- stopping everything it started ----------------------------------------------------


class Job:
    """Stops everything the command started, including processes whose parent has ended.

    Windows: a job object the shell's processes belong to; and, since a packaged app (the
    Store/winget PowerShell 7) starts its children outside any job, the processes descended
    from the shell too, found by parent id. While the command runs, those are also put into the
    job: Windows ends the job with the app, so they don't go on by themselves if it dies.
    Elsewhere, the process group."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self.handle: int | None = None
        self.started: int | None = None
        if sys.platform == "win32":
            self.handle = _win_job(proc)
            self.started = _created(int(proc._handle))  # type: ignore[attr-defined]
        self.over = threading.Event()
        self.adopter: threading.Thread | None = None
        if self.handle is not None and self.started is not None:
            self.adopter = threading.Thread(target=self._adopt, daemon=True)
            self.adopter.start()

    def _adopt(self) -> None:
        """Until `close`: put what the shell starts outside the job into it. What those start
        from then on is in it by itself."""
        assert self.handle is not None and self.started is not None
        begun = time.monotonic()
        while not self.over.is_set():
            _add_descendants(self.handle, self.proc.pid, self.started)
            self.over.wait(0.05 if time.monotonic() - begun < 5 else 0.25)

    def kill(self) -> None:
        if sys.platform == "win32":
            if self.handle is not None:
                import ctypes

                ctypes.windll.kernel32.TerminateJobObject(self.handle, 1)
            if self.started is not None:
                _kill_descendants(self.proc.pid, self.started)
        else:
            with contextlib.suppress(OSError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            self.proc.kill()

    def close(self, keep: bool = False) -> None:
        """Windows: stop what is left in the job; with `keep`, let it run on."""
        self.over.set()
        if self.adopter is not None:
            self.adopter.join()  # it uses the handle
        if self.handle is not None and keep:
            _set_limits(self.handle, 0)
        if self.handle is not None:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = None


def _created(handle: int) -> int | None:
    """When a Windows process started (FILETIME as an int), or None."""
    import ctypes
    from ctypes import wintypes

    times = [wintypes.FILETIME() for _ in range(4)]
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
        return None
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def _kill_descendants(root: int, root_started: int) -> None:
    """Windows: stop every process descended from `root`, even after `root` has ended."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    # PROCESS_TERMINATE
    _each_descendant(root, root_started, 0x0001, lambda h: k32.TerminateProcess(h, 1))


def _add_descendants(job: int, root: int, root_started: int) -> None:
    """Windows: put the processes descended from `root` that aren't in `job` into it. One that
    can't be (it has a job of its own that doesn't fit) is left as it is."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]

    def add(handle: int) -> None:
        inside = wintypes.BOOL()
        if k32.IsProcessInJob(handle, job, ctypes.byref(inside)) and not inside.value:
            k32.AssignProcessToJobObject(job, handle)

    # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    _each_descendant(root, root_started, 0x0100 | 0x0001, add)


def _each_descendant(
    root: int, root_started: int, access: int, act: Callable[[int], object]
) -> None:
    """Windows: call `act` with a handle of every process descended from `root`, parents first (a
    process keeps its parent's id after that has ended). A process that started before its
    recorded parent is another one that got a reused id, and is left alone."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return
    children: dict[int, list[int]] = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)

    todo = [(root, root_started)]
    seen = {root}
    while todo:
        parent, parent_started = todo.pop()
        for pid in children.get(parent, []):
            if pid in seen:
                continue
            seen.add(pid)
            # PROCESS_QUERY_LIMITED_INFORMATION, to see when it started
            handle = k32.OpenProcess(access | 0x1000, False, pid)
            if not handle:
                continue
            try:
                started = _created(handle)
                if started is None or started < parent_started:
                    continue
                todo.append((pid, started))
                act(handle)
            finally:
                k32.CloseHandle(handle)


def _set_limits(job: int, flags: int) -> bool:
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    info = Extended()
    info.BasicLimitInformation.LimitFlags = flags
    return bool(k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)))


def _win_job(proc: subprocess.Popen[bytes]) -> int | None:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    ctypes.windll.kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    ctypes.windll.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    ok = _set_limits(job, 0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    # Processes the shell starts from here on are in the job too.
    if not ok or not k32.AssignProcessToJobObject(job, int(proc._handle)):  # type: ignore[attr-defined]
        k32.CloseHandle(job)
        return None
    return int(job)


# --- running ---------------------------------------------------------------------------


@dataclass(slots=True)
class CommandOutput:
    output: str
    cut: int  # characters left out of the middle
    exit_code: int | None
    timed_out: bool
    left_running: bool  # something it started still held the output open at the end


class _Capture:
    """Keeps the start and the end of a stream, past `cap` characters' worth of bytes."""

    def __init__(self, cap: int) -> None:
        self.head_room = int(cap * HEAD_SHARE) * 4
        self.tail_room = (cap - int(cap * HEAD_SHARE)) * 4
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = 0

    def add(self, chunk: bytes) -> None:
        room = self.head_room - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > self.tail_room * 2:
                cut = len(self.tail) - self.tail_room
                self.dropped += cut
                del self.tail[:cut]


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _run(
    argv: Callable[[Path], list[str]],
    env: dict[str, str],
    cwd: Path,
    timeout: float,
    cap: int,
    jobs: list[Job],
    halt: Halt,
) -> CommandOutput:
    """Run `argv` (made with a scratch folder that is deleted afterwards)."""
    scratch = Path(tempfile.mkdtemp(prefix="yudus-cmd-"))
    try:
        halt.check()
        proc = subprocess.Popen(
            argv(scratch),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            env=env,
            creationflags=_NO_WINDOW,
            start_new_session=sys.platform != "win32",
        )
        job = Job(proc)
        jobs.append(job)
        if halt.is_set():  # stopped while it was starting
            job.kill()
        capture = _Capture(cap)

        def drain() -> None:
            assert proc.stdout is not None
            while chunk := proc.stdout.read(8192):
                capture.add(chunk)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        timed_out = False
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        # Whatever it started and left behind stops too (a server, a watcher).
        reader.join(0.5 if not timed_out else 0)
        left_running = reader.is_alive() and not timed_out
        job.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(5)
        reader.join(5)
        job.close()
        halt.check()

        head, tail = _text(bytes(capture.head)), _text(bytes(capture.tail))
        cut = 0
        whole = head + tail
        if capture.dropped or len(whole) > cap:
            keep_head = int(cap * HEAD_SHARE)
            head = head[:keep_head]
            tail = tail[-(cap - len(head)) :]
            # Bytes dropped while it ran count as characters: close enough for a note.
            cut = max(capture.dropped + len(whole) - len(head) - len(tail), 1)
            output = head.rstrip() + f"\n\n[… {cut:,} characters left out …]\n\n" + tail.lstrip()
        else:
            output = whole
        return CommandOutput(
            output.rstrip(),
            cut,
            None if timed_out else proc.returncode,
            timed_out,
            left_running,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


async def run_command(
    shell: Shell, command: str, cwd: Path, limit: float, cap: int = OUTPUT_CAP
) -> CommandOutput:
    """Run `command` in `cwd`, stopping it after `limit` seconds."""
    return await _start(
        lambda scratch: shell_argv(shell, command, scratch), command_env(shell), cwd, limit, cap
    )


async def _start(
    argv: Callable[[Path], list[str]], env: dict[str, str], cwd: Path, limit: float, cap: int
) -> CommandOutput:
    jobs: list[Job] = []

    def kill() -> None:
        for j in jobs:
            j.kill()

    # Stopped by the user: this ends once the processes are gone.
    return await settled(lambda halt: _run(argv, env, cwd, limit, cap, jobs, halt), kill)


def format_output(o: CommandOutput, timeout: float) -> str:
    parts = [o.output or "(no output)"]
    if o.timed_out:
        parts.append(
            f"The command was stopped after {timeout:g} seconds (time limit). If it needs "
            f"longer, run it again with a larger `timeout` (at most {MAX_TIMEOUT})."
        )
    elif o.exit_code:
        parts.append(f"exit code: {o.exit_code}")
    if o.left_running:
        parts.append(
            "Something the command started was still running when it ended, and was stopped: "
            "this tool can't keep servers or watchers running."
        )
    return "\n\n".join(parts)


def _timeout_of(args: dict[str, Any], default: float) -> float:
    raw = args.get("timeout")
    try:
        wanted = float(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        wanted = default
    # Some models give milliseconds, as other tools take them.
    if wanted > MAX_TIMEOUT * 10:
        wanted /= 1000
    return max(1.0, min(wanted, float(max(MAX_TIMEOUT, default))))


class _Refused(Exception):
    """The command can't run where it asks to; the message goes to the model."""

    def __init__(self, message: str, summary: str) -> None:
        super().__init__(message)
        self.summary = summary


def _where(args: dict[str, Any], ctx: ToolContext) -> tuple[Folder, Path]:
    """The chat's folder, and the folder the command runs in. Raises _Refused."""
    if not str(args.get("command") or "").strip():
        raise _Refused("'command' is empty.", "No command")
    if ctx.work_dir is None:
        raise _Refused("this chat has no folder to run commands in.", "No folder")
    if not ctx.work_dir.is_dir():
        raise _Refused(
            f"the chat's folder {ctx.work_dir} isn't there anymore, so the command didn't run. "
            "Tell the user: they can pick it again in the chat's settings.",
            "The working folder is gone",
        )
    try:
        folder = Folder.of(ctx)
    except FileToolError as e:
        raise _Refused(str(e), "No folder") from None
    if args.get("workdir") in (None, "", "."):
        return folder, folder.root
    try:
        cwd = folder.resolve(args["workdir"])
    except FileToolError as e:
        raise _Refused(str(e), "Folder not allowed") from None
    if not cwd.is_dir():
        raise _Refused(f"{folder.rel(cwd)} is not a folder.", "No such folder")
    return folder, cwd


async def preview(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """For the card that asks: the shell and the folder it will run in. A command that can't
    run fails here, before the user is asked."""
    try:
        folder, cwd = await asyncio.to_thread(_where, args, ctx)
    except _Refused as e:
        raise ValueError(str(e)[0].upper() + str(e)[1:]) from None
    shell = await asyncio.to_thread(find_shell, settings_of(ctx.settings)["shell"])
    return {"shell": shell.name, "workdir": folder.rel(cwd)}


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    command = str(args.get("command") or "").strip()
    try:
        folder, cwd = await asyncio.to_thread(_where, args, ctx)
    except _Refused as e:
        return ToolResult(f"Error: {e}", summary=e.summary, ok=False)
    opts = settings_of(ctx.settings)
    timeout = _timeout_of(args, float(opts.get("timeout") or DEFAULT_TIMEOUT))
    shell = await asyncio.to_thread(find_shell, opts["shell"])
    async with workspace.claim(folder.root, alone=True):
        t0 = time.perf_counter()
        o = await run_command(shell, command, cwd, timeout)
    ms = round((time.perf_counter() - t0) * 1000)
    return _result(o, timeout, ms, shell.name, folder.rel(cwd))


async def unasked(
    args: dict[str, Any], ctx: ToolContext
) -> Callable[[], Awaitable[ToolResult]] | None:
    """How to run a read-only git command without asking, or None to ask."""
    opts = settings_of(ctx.settings)
    if not opts["git_unasked"]:
        return None
    folder, cwd = await asyncio.to_thread(_where, args, ctx)
    shell = await asyncio.to_thread(find_shell, opts["shell"])
    command = str(args.get("command") or "")
    plan = await asyncio.to_thread(
        git_read.plan, command, cwd, folder.root, command_env(shell), shell.kind == "powershell"
    )
    if plan is None:
        return None
    timeout = _timeout_of(args, float(opts.get("timeout") or DEFAULT_TIMEOUT))

    async def run_plan() -> ToolResult:
        # It only looks, so it needs nothing but that no command runs meanwhile.
        async with workspace.claim(folder.root, alone=False):
            t0 = time.perf_counter()
            o = await _run_plan(plan, cwd, timeout)
        ms = round((time.perf_counter() - t0) * 1000)
        return _result(o, timeout, ms, "git", folder.rel(cwd), unasked=True)

    return run_plan


async def _run_plan(plan: git_read.Plan, cwd: Path, limit: float) -> CommandOutput:
    """Run the plan's commands in order, as a shell would, and put their output together."""
    deadline = time.monotonic() + limit
    outputs: list[CommandOutput] = []
    for argv, needs_ok in plan.steps:
        if needs_ok and outputs and outputs[-1].exit_code != 0:
            continue
        left = max(deadline - time.monotonic(), 0.1)
        cap = OUTPUT_CAP // len(plan.steps)
        o = await _start(lambda _, argv=argv: argv, plan.env, cwd, left, cap)  # type: ignore[misc]
        outputs.append(o)
        if o.timed_out:
            break
    last = outputs[-1]
    return CommandOutput(
        "\n".join(o.output for o in outputs if o.output),
        sum(o.cut for o in outputs),
        last.exit_code,
        last.timed_out,
        any(o.left_running for o in outputs),
    )


def _result(
    o: CommandOutput, timeout: float, ms: int, shell: str, workdir: str, unasked: bool = False
) -> ToolResult:
    ok = not o.timed_out and not o.exit_code
    summary = (
        f"Timed out after {timeout:g}s"
        if o.timed_out
        else f"Exit code {o.exit_code}"
        if o.exit_code
        else "Done"
    )
    meta = {
        "output": o.output,
        "exit_code": o.exit_code,
        "timed_out": o.timed_out,
        "run_ms": ms,
        "shell": shell,
        "workdir": workdir,
    }
    if unasked:
        meta["unasked"] = True
    text = format_output(o, timeout)
    return ToolResult(text, summary=summary, meta=meta, ok=ok, uncertain=o.timed_out)


TOOL = Tool(
    name="run_command",
    title="Run a command",
    description=(
        "Run one shell command in the chat's folder and return its output (stdout and stderr "
        "together) and exit code. Use it for the project's tests, builds, linters, package "
        "managers and git. The system prompt says which OS and shell it is: write commands for "
        "that shell. Each call starts a new shell (cd and variables don't carry over: use "
        "`workdir`), and nothing can be typed into it. Processes it starts are stopped when it "
        "ends, so don't start servers or watchers. Read, search and change files with the file "
        "tools, not with commands."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The command to run"},
            "workdir": {
                "type": "string",
                "description": "A folder inside the chat's folder to run it in, relative to it. "
                "Default: the chat's folder.",
            },
            "timeout": {
                "type": "number",
                "description": f"Seconds before it's stopped. Default {DEFAULT_TIMEOUT}, at most "
                f"{MAX_TIMEOUT}.",
            },
        },
        "required": ["command"],
    },
    run=run,
    changes=True,
    preview=preview,
    unasked=unasked,
    aliases={
        "cmd": "command",
        "commands": "command",
        "shell": "command",
        "script": "command",
        "command_line": "command",
        "commandline": "command",
        "bash": "command",
        "powershell": "command",
        "code": "command",
        "input": "command",
        "cwd": "workdir",
        "dir": "workdir",
        "directory": "workdir",
        "working_directory": "workdir",
        "path": "workdir",
        "timeout_seconds": "timeout",
        "time_limit": "timeout",
    },
    # The run has a time limit of its own.
    timeout=None,
    needs_approval=True,
    default_available=False,
    needs_folder=True,
    cache=False,
    own_limits=True,
)
