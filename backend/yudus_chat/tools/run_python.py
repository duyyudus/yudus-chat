"""`run_python`: run a snippet in a separate Python process.

Not a sandbox. The process runs with the user's rights, so the tool is off until the user turns
it on in Settings, and it asks before every run by default. What it does limit:

- its own venv in the data dir (created on first use), so packages added by the user or asked
  for by the model (`packages`) can't break the app, and the app's own aren't importable;
- it works in the chat's folder (work_dir.py), where its files stay for later runs, or for a
  temporary chat in a temporary one; its home and temp folders are always temporary;
- a minimal environment: none of the app's environment variables (API keys…) are passed on;
- a time limit (default 30 min: long runs are normal, and the user can stop one)
  and an output cap (20k characters per stream).

The snippet's last expression is printed like the REPL does (`2 + 2` → `4`).

Images go to the tool card: matplotlib figures (shown, or still open at the end) and image files
the snippet writes in its working directory. A model that sees images gets the first few too, to
check how they came out.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import workspace
from ..chat_files import IMAGE_TYPES, OWN_NAMES, UPLOADS, write_upload
from ..settle import Halt, settled, to_end
from .pictures import REPLACES, REPLACES_ALIASES, add_pictures, how_to_replace
from .registry import Tool, ToolContext, ToolResult
from .run_command import Job

ENV_DIRNAME = "python-env"
OUTPUT_CAP = 20_000
DEFAULT_TIMEOUT = 1800
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 3_000_000
MODEL_IMAGES = 4  # of a run's, for the model to check
MODEL_TYPES = ("image/png", "image/jpeg")  # every server takes these; others may fail the reply
MAX_FILES = 20  # listed per run, for the user to download
DEFAULT_SETTINGS: dict[str, Any] = {"timeout": DEFAULT_TIMEOUT, "packages": ""}

# Runs the snippet: prints the last expression's value to a separate file, and shows tracebacks
# from the snippet's own frames only. There is no window to show matplotlib figures in, so
# `show()` saves them as PNGs, and so does the end of the run for those never shown. Figures the
# snippet saved itself are skipped: their file is picked up anyway.
RUNNER = r"""
import ast, linecache, os, re, sys, traceback
code_path, result_path, figures_dir = sys.argv[1:4]

def patch_matplotlib():
    try:
        import matplotlib.pyplot as plt
        from matplotlib.figure import Figure
    except Exception:
        return None
    savefig, cwd, count = Figure.savefig, os.path.realpath("."), 0

    def save(self, fname, *args, **kwargs):
        out = savefig(self, fname, *args, **kwargs)
        if isinstance(fname, (str, os.PathLike)):
            path = os.path.realpath(fname)
            shown = (".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif", "")
            if path.startswith(cwd + os.sep) and os.path.splitext(path)[1].lower() in shown:
                self._yudus_kept = True
        return out

    def keep(fig):
        nonlocal count
        if getattr(fig, "_yudus_kept", False) or not (fig.axes or fig.texts):
            return
        count += 1
        os.makedirs(figures_dir, exist_ok=True)
        path = os.path.join(figures_dir, f"figure-{count}.png")
        savefig(fig, path, dpi=150, bbox_inches="tight")
        fig._yudus_kept = True

    def show(*args, **kwargs):
        for n in plt.get_fignums():
            keep(plt.figure(n))
        plt.close("all")

    Figure.savefig = save
    Figure.show = lambda self, *args, **kwargs: keep(self)
    plt.show = show
    return show

sys.argv = ["snippet"]
src = open(code_path, encoding="utf-8").read()
linecache.cache["<snippet>"] = (len(src), None, src.splitlines(True), "<snippet>")
ns = {"__name__": "__main__", "__builtins__": __builtins__}
# pandas, seaborn and others plot through matplotlib.
keep_figures = patch_matplotlib() if re.search(r"plot|seaborn|pylab|\.hist\(", src) else None
# -I leaves the working folder off sys.path; put it first, as plain `python` does, so the
# snippet can import the modules in it (a chat's folder is often a project).
sys.path.insert(0, os.getcwd())
try:
    tree = ast.parse(src, "<snippet>")
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = ast.Expression(tree.body.pop().value)
    exec(compile(tree, "<snippet>", "exec"), ns)
    if last is not None:
        value = eval(compile(last, "<snippet>", "eval"), ns)
        if value is not None:
            with open(result_path, "w", encoding="utf-8") as f:
                f.write(repr(value))
    if keep_figures:
        keep_figures()
except SystemExit as e:
    sys.stdout.flush()
    raise
except BaseException as e:
    tb = e.__traceback__
    while tb is not None and tb.tb_frame.f_code.co_filename != "<snippet>":
        tb = tb.tb_next
    sys.stdout.flush()
    traceback.print_exception(type(e), e, tb)
    sys.exit(1)
"""

_env_lock = asyncio.Lock()
# Installs under way: they finish (and keep the lock) even when the reply is stopped.
_installs: set[asyncio.Task[tuple[bool, str]]] = set()
# Snippets running now; the venv is not reset under them.
_active = 0
# Windows: don't flash a console window for each process.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def settings_of(settings: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULT_SETTINGS, **(settings.get("run_python") or {})}


# --- the venv --------------------------------------------------------------------------


def env_dir(data_dir: Path) -> Path:
    return data_dir / ENV_DIRNAME


def env_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _base_python() -> str | None:
    """The interpreter to build the venv from: the one the app runs on, outside any venv.

    A packaged build (PyInstaller) has no interpreter of its own, so look for one installed on
    the computer; None if there is none (uv can still make the venv, downloading Python).
    """
    if not getattr(sys, "frozen", False):
        base = getattr(sys, "_base_executable", None) or sys.executable
        return base if Path(base).exists() else sys.executable
    return _system_python()


def _system_python() -> str | None:
    for cmd in (["py", "-3"], ["python3"], ["python"]):
        exe = shutil.which(cmd[0])
        # The WindowsApps "python" is a stub that opens the Microsoft Store.
        if not exe or "WindowsApps" in exe:
            continue
        ok, out = _run([exe, *cmd[1:], "-c", "import sys; print(sys.executable)"], 20)
        lines = out.splitlines()
        if ok and lines and Path(lines[-1].strip()).is_file():
            return lines[-1].strip()
    return None


def _run(cmd: list[str], timeout: float) -> tuple[bool, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return p.returncode == 0, (p.stdout + p.stderr).strip()


def create_env(venv: Path) -> tuple[bool, str]:
    """Make the venv. Uses uv when it is on PATH (fast), else the venv module."""
    base = _base_python()
    uv = shutil.which("uv")
    if uv:
        pick = ["--python", base] if base else []
        ok, log = _run([uv, "venv", *pick, str(venv)], 300)
        if ok:
            return ok, log
    if base is None:
        return False, "run_python needs Python 3 or uv installed on this computer."
    return _run([base, "-m", "venv", str(venv)], 300)


def install_packages(venv: Path, packages: list[str]) -> tuple[bool, str]:
    if not packages:
        return True, "No packages to install."
    py = str(env_python(venv))
    uv = shutil.which("uv")
    if uv:
        return _run([uv, "pip", "install", "--python", py, *packages], 900)
    ok, log = _run([py, "-m", "ensurepip", "--upgrade"], 300)
    if not ok:
        return ok, log
    return _run([py, "-m", "pip", "install", "--disable-pip-version-check", *packages], 900)


def parse_packages(text: str) -> list[str]:
    text = re.sub(r"\s*(,?)\s*([<>=!~]=?=?)\s*", r"\1\2", text)  # "pandas >= 2, < 3": one
    parts = re.split(r"\s+|,(?![<>=!~])", text)
    return [p for p in parts if p and not p.startswith("-")]


async def add_packages(data_dir: Path, packages: list[str]) -> tuple[bool, str]:
    """Install packages the model asked for. Quick when they are already there."""
    await ensure_env(data_dir)

    async def install() -> tuple[bool, str]:
        async with _env_lock:
            return await asyncio.to_thread(install_packages, env_dir(data_dir), packages)

    task = asyncio.create_task(install())
    _installs.add(task)
    task.add_done_callback(_installs.discard)
    return await asyncio.shield(task)


class EnvError(RuntimeError):
    nothing_done = True  # the code didn't run


async def ensure_env(data_dir: Path | None) -> Path:
    """The interpreter snippets run on. Without a data dir (tests), the app's own Python."""
    if data_dir is None:
        return Path(sys.executable)
    venv = env_dir(data_dir)
    async with _env_lock:
        if not env_python(venv).exists():
            ok, log = await to_end(create_env, venv)
            if not ok or not env_python(venv).exists():
                raise EnvError(f"Couldn't create the Python environment: {log[-500:]}")
    return env_python(venv)


def remove_env(venv: Path) -> None:
    """Delete the venv, or raise OSError and leave it as it was.

    It is renamed first, so a file that can't be deleted (a process a snippet left behind may
    still use it) ends up in the old folder, not in the new venv. The next reset retries it.
    """
    for old in venv.parent.glob(f"{venv.name}.old-*"):  # what an earlier reset couldn't delete
        shutil.rmtree(old, ignore_errors=True)
    if venv.exists():
        old = venv.with_name(f"{venv.name}.old-{time.time_ns()}")
        venv.rename(old)
        shutil.rmtree(old, ignore_errors=True)


async def setup_env(data_dir: Path, packages: str, reset: bool = False) -> dict[str, Any]:
    """Create the venv if needed and install `packages` (Settings, Tools).

    With `reset`, the venv is deleted first, so only `packages` are left in it.
    """
    venv = env_dir(data_dir)
    async with _env_lock:
        logs = []
        if reset:
            if _active:
                return {
                    "ok": False,
                    "log": "Python code is running in a chat. Stop it or let it finish, "
                    "then reset.",
                }
            try:
                await asyncio.to_thread(remove_env, venv)
            except OSError as exc:
                return {"ok": False, "log": f"Couldn't delete the environment: {exc}"}
        if not env_python(venv).exists():
            ok, log = await asyncio.to_thread(create_env, venv)
            logs.append(log)
            if not ok:
                return {"ok": False, "log": "\n".join(logs)[-4000:]}
        ok, log = await asyncio.to_thread(install_packages, venv, parse_packages(packages))
        logs.append(log)
    return {"ok": ok, "log": "\n".join(x for x in logs if x)[-4000:]}


async def env_status(data_dir: Path | None) -> dict[str, Any]:
    if data_dir is None:
        return {"exists": False, "folder_exists": False, "path": None, "version": None}
    venv = env_dir(data_dir)
    py = env_python(venv)
    version = None
    if py.exists():
        ok, out = await asyncio.to_thread(_run, [str(py), "--version"], 20)
        version = out.removeprefix("Python ").strip() if ok else None
    return {
        "exists": py.exists(),
        # Can be there without a working Python, and then needs a reset.
        "folder_exists": venv.exists(),
        "path": str(venv),
        "version": version,
    }


# --- running a snippet -----------------------------------------------------------------


def minimal_env(home: str, python: Path) -> dict[str, str]:
    """Only what Python needs to start; nothing from the app's own environment."""
    env = {"PYTHONIOENCODING": "utf-8", "TMPDIR": home, "TEMP": home, "TMP": home}
    env["MPLBACKEND"] = "Agg"  # no windows
    venv = python.parent.parent
    if (venv / "pyvenv.cfg").exists():
        # matplotlib's font cache takes seconds to build, so it outlives the run.
        env["MPLCONFIGDIR"] = str(venv / "matplotlib")
    bin_dir = str(python.parent)
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        env.update(
            SYSTEMROOT=root,
            WINDIR=root,
            PATH=os.pathsep.join([bin_dir, rf"{root}\System32", root]),
            USERPROFILE=home,
            HOMEDRIVE=home[:2],
            HOMEPATH=home[2:],
            # numpy and others look at these.
            NUMBER_OF_PROCESSORS=os.environ.get("NUMBER_OF_PROCESSORS", "1"),
            PROCESSOR_ARCHITECTURE=os.environ.get("PROCESSOR_ARCHITECTURE", "AMD64"),
        )
    else:
        env.update(
            PATH=os.pathsep.join([bin_dir, "/usr/local/bin", "/usr/bin", "/bin"]),
            HOME=home,
            LANG="C.UTF-8",
        )
    return env


@dataclass(slots=True)
class RunOutput:
    stdout: str
    stderr: str
    stdout_cut: bool
    stderr_cut: bool
    exit_code: int | None
    timed_out: bool
    result: str | None
    images: list[dict[str, Any]]  # {name, mime_type, data (base64)}, then `number`
    images_left_out: int  # too many or too large
    # Other files made or changed: (path in the working directory, size). Only for chats
    # without a folder of the user's, who can't get at them otherwise.
    files: list[tuple[str, int]] = field(default_factory=list)


# Folders not looked in for images: caches and installed packages, which can be huge in a
# folder the user picked (folders starting with "." or "_" are skipped too).
_SKIP_DIRS = {"node_modules", "venv", "env", "site-packages", "bower_components"}
# Past this many files, a folder isn't looked through further: images there aren't shown.
MAX_SCANNED_FILES = 20_000


def image_files(
    folder: Path, chat_folder: bool = True, all_kinds: bool = False
) -> dict[Path, tuple[int, int]]:
    """The image files in a folder (or `all_kinds`), with their modification time and size.

    In a chat's own folder (`chat_folder`), what the app keeps there is left out."""
    found: dict[Path, tuple[int, int]] = {}
    seen = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith((".", "_")) and d not in _SKIP_DIRS]
        if chat_folder and Path(root) == folder:
            dirs[:] = [d for d in dirs if d not in OWN_NAMES]
            files = [f for f in files if f not in OWN_NAMES]
        seen += len(files)
        if seen > MAX_SCANNED_FILES:
            break
        for name in files:
            path = Path(root, name)
            wanted = all_kinds or path.suffix.lower() in IMAGE_TYPES
            if wanted and path.is_file() and not path.is_symlink():
                stat = path.stat()
                found[path] = (stat.st_mtime_ns, stat.st_size)
    return found


def read_images(found: dict[Path, tuple[int, int]]) -> tuple[list[dict[str, str]], int]:
    """Those files for the tool card, oldest first, and how many were left out."""
    images: list[dict[str, str]] = []
    left_out = 0
    for path, (_, size) in sorted(found.items(), key=lambda x: (x[1][0], x[0])):
        if not size:
            continue
        if len(images) >= MAX_IMAGES or size > MAX_IMAGE_BYTES:
            left_out += 1
            continue
        images.append(
            {
                "name": path.name,
                "mime_type": IMAGE_TYPES[path.suffix.lower()],
                "data": base64.b64encode(path.read_bytes()).decode(),
            }
        )
    return images, left_out


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        # The whole tree: snippets may start processes of their own.
        with contextlib.suppress(OSError):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                creationflags=_NO_WINDOW,
            )
    with contextlib.suppress(OSError):
        proc.kill()


def _run_snippet(
    python: Path,
    code: str,
    timeout: float,
    cap: int,
    started: list[subprocess.Popen[bytes]],
    folder: Path | None,
    uploads: list[tuple[str, str, bytes]],
    work_dir: Path | None = None,
    list_made: bool = False,
    halt: Halt | None = None,
) -> RunOutput:
    halt = halt or Halt()
    home = tempfile.mkdtemp(prefix="yudus-py-")
    job: Job | None = None
    try:
        code_path = Path(home, "snippet.py")
        result_path = Path(home, ".result")
        figures = Path(home, "figures")
        own = work_dir is None
        workdir = work_dir or folder or Path(home, "work")
        if own:
            workdir.mkdir(parents=True, exist_ok=True)
            for name, mime, data in uploads:
                write_upload(workdir / UPLOADS, name, mime, data)
        list_made = list_made or own
        before = image_files(workdir, own, list_made)
        code_path.write_text(code, encoding="utf-8")
        halt.check()
        # -u: what it printed before being stopped isn't lost in a buffer.
        proc = subprocess.Popen(
            [
                *(str(python), "-I", "-u", "-X", "utf8", "-c", RUNNER),
                *(str(code_path), str(result_path), str(figures)),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=workdir,
            env=minimal_env(home, python),
            creationflags=_NO_WINDOW,
            start_new_session=sys.platform != "win32",
        )
        started.append(proc)
        job = Job(proc)  # Windows ends it with the app, if that dies
        if halt.is_set():  # stopped while it was starting
            _kill(proc)
        out: dict[str, tuple[bytes, bool]] = {}

        def drain(name: str, stream: Any) -> None:
            data = bytearray()
            cut = False
            # Keep reading past the cap so the process never blocks on a full pipe.
            while chunk := stream.read(8192):
                room = cap * 4 - len(data)  # bytes; decoded and cut to `cap` chars below
                if room > 0:
                    data += chunk[:room]
                if len(chunk) > room:
                    cut = True
            out[name] = (bytes(data), cut)

        threads = [
            threading.Thread(target=drain, args=("stdout", proc.stdout), daemon=True),
            threading.Thread(target=drain, args=("stderr", proc.stderr), daemon=True),
        ]
        for t in threads:
            t.start()
        timed_out = False
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(5)
        for t in threads:
            t.join(5)
        halt.check()

        def text(name: str) -> tuple[str, bool]:
            raw, cut = out.get(name, (b"", False))
            s = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").rstrip()
            if len(s) > cap:
                s, cut = s[:cap], True
            return s, cut

        stdout, stdout_cut = text("stdout")
        stderr, stderr_cut = text("stderr")
        result = None
        if result_path.exists():
            result = result_path.read_text(encoding="utf-8", errors="replace")
            if len(result) > cap:
                result = result[:cap] + "…"
        images: list[dict[str, str]] = []
        left_out = 0
        made: list[tuple[str, int]] = []
        if not timed_out:  # else a file may be half written
            with contextlib.suppress(OSError):
                now = image_files(workdir, own, list_made)
                new = {p: s for p, s in now.items() if before.get(p) != s}
                pictures = {p: s for p, s in new.items() if p.suffix.lower() in IMAGE_TYPES}
                images, left_out = read_images({**pictures, **image_files(figures)})
                if list_made:
                    made = [
                        (p.relative_to(workdir).as_posix(), size)
                        for p, (_, size) in sorted(new.items(), key=lambda x: (x[1][0], x[0]))
                        if p not in pictures
                    ]
        return RunOutput(
            stdout,
            stderr,
            stdout_cut,
            stderr_cut,
            proc.returncode,
            timed_out,
            result,
            images,
            left_out,
            made,
        )
    finally:
        if job is not None:
            job.close(keep=True)  # the code may have opened a program for the user
        shutil.rmtree(home, ignore_errors=True)


async def run_code(
    python: Path,
    code: str,
    limit: float = DEFAULT_TIMEOUT,
    cap: int = OUTPUT_CAP,
    folder: Path | None = None,
    uploads: list[tuple[str, str, bytes]] | None = None,
    work_dir: Path | None = None,
    list_made: bool = False,
) -> RunOutput:
    """Run `code`, stopping it after `limit` seconds.

    It works in `work_dir`, else in `folder`, or else in a temporary folder with `uploads` in
    it. `list_made`: say which files it made in `work_dir` too.
    """
    started: list[subprocess.Popen[bytes]] = []

    def kill() -> None:
        for p in started:
            _kill(p)

    # Stopped by the user: this ends once the process is gone.
    return await settled(
        lambda halt: _run_snippet(
            python, code, limit, cap, started, folder, uploads or [], work_dir, list_made, halt
        ),
        kill,
    )


def format_output(o: RunOutput, timeout: float, kept: bool = True) -> str:
    """`kept`: files the run made stay, and the user can download them."""
    parts: list[str] = []
    if o.stdout:
        parts.append("stdout:\n" + o.stdout + ("\n[stdout cut off]" if o.stdout_cut else ""))
    if o.stderr:
        parts.append("stderr:\n" + o.stderr + ("\n[stderr cut off]" if o.stderr_cut else ""))
    if o.result is not None:
        parts.append("result:\n" + o.result)
    if o.images:
        names = ", ".join(f"{i['name']} (picture {i['number']})" for i in o.images)
        parts.append(f"The chat shows the user these images below the code: {names}")
        if for_model(o.images):
            parts.append(
                "If pictures of them follow, check them for overlapping, cut off or missing parts, "
                f"and run the code again if something needs fixing: {how_to_replace(o.images)}."
            )
    if o.images_left_out:
        parts.append(
            f"{o.images_left_out} images were not shown (at most {MAX_IMAGES} images of "
            f"{MAX_IMAGE_BYTES // 1_000_000} MB each)."
        )
    if o.files:
        names = ", ".join(p for p, _ in o.files[:MAX_FILES])
        if len(o.files) > MAX_FILES:
            names += f" (and {len(o.files) - MAX_FILES} more, which aren't listed)"
        parts.append(
            "The user gets buttons to open and download these files, so don't link to them: "
            + names
            if kept
            else f"The run wrote these files: {names}. Nothing is kept in a temporary chat, so "
            "they are gone now and the user can't get them. Show the content in your answer, or "
            "say that a saved chat or a chat in a folder can give files."
        )
    if m := re.search(r"^ModuleNotFoundError: No module named '([^'.]+)", o.stderr, re.M):
        parts.append(
            f"{m[1]} is not installed. To install it, call run_python again with its PyPI name "
            "in `packages`."
        )
    if o.timed_out:
        parts.append(f"The run was stopped after {timeout:g} seconds (time limit).")
    elif o.exit_code:
        parts.append(f"exit code: {o.exit_code}")
    if not parts:
        parts.append("(no output; print() what you want to see)")
    return "\n\n".join(parts)


def for_model(images: list[dict[str, Any]]) -> list[str]:
    """The images the model gets, as data URLs."""
    urls = [
        f"data:{i['mime_type']};base64,{i['data']}" for i in images if i["mime_type"] in MODEL_TYPES
    ]
    return urls[:MODEL_IMAGES]


async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    global _active
    code = str(args.get("code") or "")
    if not code.strip():
        return ToolResult("Error: 'code' is empty.", summary="No code", ok=False)
    opts = settings_of(ctx.settings)
    timeout = float(opts.get("timeout") or DEFAULT_TIMEOUT)
    wanted = args.get("packages") or []
    if isinstance(wanted, list):
        wanted = "\n".join(str(p) for p in wanted)
    packages = parse_packages(str(wanted))
    # A side chat only reads in the main chat's folder, which code can't be held to.
    work_dir = None if ctx.side else ctx.work_dir
    if work_dir is not None and not work_dir.is_dir():
        return ToolResult(
            f"Error: the chat's folder {work_dir} isn't there anymore, so the code didn't run. "
            "Tell the user: they can pick it again in the chat's settings.",
            summary="The working folder is gone",
            ok=False,
        )
    where = work_dir or ctx.folder
    # One run at a time in a folder: it may change any file, and each card shows its own images.
    async with workspace.claim(where, alone=True):
        if packages:
            if ctx.data_dir is None:
                return ToolResult("Error: no environment to install into.", ok=False)
            ok, log = await add_packages(ctx.data_dir, packages)
            if not ok:
                return ToolResult(
                    f"Error: couldn't install {', '.join(packages)}, so the code didn't run.\n"
                    + log[-2000:],
                    summary="Couldn't install packages",
                    meta={"stderr": log[-4000:]},
                    ok=False,
                )
        python = await ensure_env(ctx.data_dir)
        t0 = time.perf_counter()
        # No await between ensure_env and this, so a reset can't slip in.
        _active += 1
        try:
            o = await run_code(
                python,
                code,
                limit=timeout,
                folder=ctx.folder,
                uploads=ctx.uploads,
                work_dir=work_dir,
                list_made=ctx.own_folder and not ctx.side,
            )
        finally:
            _active -= 1
    ms = round((time.perf_counter() - t0) * 1000)
    ok = not o.timed_out and not o.exit_code
    summary = (
        f"Timed out after {timeout:g}s"
        if o.timed_out
        else f"Exit code {o.exit_code}"
        if o.exit_code
        else "Done"
    )
    meta = {
        "stdout": o.stdout,
        "stderr": o.stderr,
        "result": o.result,
        "exit_code": o.exit_code,
        "timed_out": o.timed_out,
        "run_ms": ms,
    }
    if o.images:
        old = add_pictures(args, ctx, o.images, ok)
        meta["images"] = o.images
        if old:
            meta["replaces"] = old
    kept = ctx.folder is not None
    if o.files and kept:
        meta["files"] = [{"path": p, "bytes": n} for p, n in o.files[:MAX_FILES]]
    return ToolResult(
        format_output(o, timeout, kept),
        summary=summary,
        meta=meta,
        ok=ok,
        model_images=for_model(o.images),
        uncertain=o.timed_out,
    )


TOOL = Tool(
    name="run_python",
    title="Run Python",
    description=(
        "Run a Python snippet and return stdout, stderr and the value of the last expression. "
        "Use for maths, data wrangling, charts and checking code. Each run is a fresh process. "
        "matplotlib figures and image files saved in the working directory are shown to the user. "
        "Only the standard library is sure to be there: list anything else in `packages`."
    ),
    parameters={
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "The Python code to run"},
            "packages": {
                "type": "array",
                "items": {"type": "string"},
                "description": 'PyPI packages the code needs, e.g. ["pandas", "matplotlib"]. '
                "Installed before it runs if missing, and kept for later runs.",
            },
            "replaces": REPLACES,
        },
        "required": ["code"],
    },
    run=run,
    changes=True,
    aliases={
        "python": "code",
        "script": "code",
        "source": "code",
        "snippet": "code",
        "program": "code",
        "input": "code",
        "cmd": "code",
        "command": "code",
        "package": "packages",
        "requirements": "packages",
        "dependencies": "packages",
        "pip": "packages",
        "install": "packages",
        **REPLACES_ALIASES,
    },
    # The run, installing packages and creating the venv have limits of their own.
    timeout=None,
    needs_approval=True,
    default_available=False,
)
