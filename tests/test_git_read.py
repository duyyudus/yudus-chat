"""Git's read-only commands without asking (tools/git_read.py), on real repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from yudus_chat.tools import git_read as gr
from yudus_chat.tools import run_command as rc
from yudus_chat.tools.registry import CallOutcome, CallRunner, ToolContext

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="git isn't installed")


def git(cwd: Path, *args: str, check: bool = True) -> str:
    who = ("-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    out = subprocess.run(["git", *who, *args], cwd=cwd, capture_output=True, text=True, check=check)
    return out.stdout


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "core.autocrlf", "false")
    (path / "a.txt").write_text("one\n")
    (path / "sub").mkdir()
    (path / "sub" / "b.txt").write_text("b\n")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "First commit")
    (path / "a.txt").write_text("two\n")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "work")


async def call(
    folder: Path, command: str, settings: dict[str, Any] | None = None, **args: Any
) -> tuple[bool, CallOutcome]:
    """(whether the user was asked, the outcome); the user says no."""
    asked = False

    async def approve(*_: Any) -> bool:
        nonlocal asked
        asked = True
        return False

    ctx = ToolContext(http=None, settings=settings or {}, work_dir=folder)  # type: ignore[arg-type]
    runner = CallRunner([rc.TOOL], ctx, approve=approve)
    out = await runner.run("c", "run_command", {"command": command, **args})
    return asked, out


def words(command: str) -> list[list[str]] | None:
    parts = gr.split(command, backslashes=True)
    return [p.words for p in parts] if parts is not None else None


# --- what is allowed -------------------------------------------------------------------


def test_splitting() -> None:
    assert words("git  log -3") == [["git", "log", "-3"]]
    assert words("git status && git diff; git log") == [
        ["git", "status"],
        ["git", "diff"],
        ["git", "log"],
    ]
    assert words("""git log --format="%h %s" --author 'A B'""") == [
        ["git", "log", "--format=%h %s", "--author", "A B"]
    ]
    assert words("git show HEAD~2:src\\a.py") == [["git", "show", "HEAD~2:src\\a.py"]]
    assert gr.split("git show HEAD:src\\a.py", backslashes=False) is None
    bad = [
        *("", ";", "&& git status", "git log | head", "git log > f", "git log 2>&1"),
        *("git log & calc", "git log $x", 'git log "$x"', 'git log "$(calc)"', "git log `calc`"),
        *("git log\ncalc", "git log\rcalc", "git log (calc)", "git log {a,b}", "git log *"),
        *('git log "a', "git log #x", "git log @args", "git diff ~/x", "git log a,b", "git log !x"),
        *("git log <f", "git log || calc", "git log \x00", "; ".join(["git status"] * 6)),
    ]
    for command in bad:
        assert not words(command), command


def test_allowed_commands() -> None:
    good = [
        *("git status", "git status -sb", "git status --porcelain=v2 -uall", "git --no-pager log"),
        *("git diff", "git diff --staged --stat", "git diff HEAD~1 -- sub/b.txt", "git diff -U5"),
        *("git diff main..feature", "git diff main...feature --name-only"),
        *("git log --oneline -20", "git log -n 5 --stat", "git log --since='2 weeks ago'"),
        *("git log --pretty=format:'%h %an %s' --graph --all", "git log -S'needle' -- a.txt"),
        *("git show", "git show HEAD~1 --stat", "git show HEAD:sub/b.txt", "git show 'HEAD@{1}'"),
        *("git branch", "git branch -a", "git branch -vv", "git branch --show-current"),
    ]
    for command in good:
        assert all(gr.allowed(w) for w in words(command) or [[]]), command
    bad = [
        # Not git's reading commands, or git told to work elsewhere.
        *("ls", "git", "GIT status", "./git status", "git.exe status", "git push", "git add ."),
        *("git checkout main", "git stash list", "git config -l", "git -C .. status"),
        *(
            "git -c core.pager=calc log",
            "git --git-dir=x log",
            "git --exec-path=x log",
            "git -p log",
        ),
        # Options that write, run something, or read elsewhere; and their short forms.
        *("git diff --output=f", "git diff --output f", "git diff --outp=f", "git log --output=f"),
        *("git diff --no-index a b", "git diff --no-ind a b", "git diff --ext-diff"),
        *("git show --textconv", "git log --show-signature", "git log '--format=%G?'"),
        *("git log --pretty='format:%h %GK'", "git diff -Of", "git diff --stat --submodule=log"),
        *("git log --stdin", "git diff --stat=1 --ext", "git status -v", "git diff -- --output=f"),
        # Paths out of the repository.
        *("git diff /etc/passwd a.txt", "git diff C:\\x a.txt", "git diff C:/x a.txt"),
        *("git diff ../x a.txt", "git diff sub/../../x a", "git diff sub\\..\\..\\x a"),
        *("git diff \\\\host\\x a", "git diff //host/x a", "git show HEAD:../x", "git diff C: a"),
        # `git branch` with a name makes, moves or deletes one.
        *(
            "git branch new",
            "git branch -d x",
            "git branch -D x",
            "git branch -m x",
            "git branch -f",
        ),
        *("git branch --edit-description", "git branch -u origin/main", "git branch -- new"),
    ]
    for command in bad:
        parsed = words(command)
        assert parsed and gr.allowed(parsed[0]) is None, command


async def test_runs_without_asking(repo: Path) -> None:
    asked, out = await call(repo, "git status --short")
    assert not asked and out.status == "done" and out.result.text == " M a.txt"
    assert out.result.meta["unasked"] is True and out.result.meta["shell"] == "git"
    asked, out = await call(repo, 'git log --format="%s by %an" && git diff')
    assert not asked and out.result.text.startswith("First commit by T\ndiff --git")
    assert "-one\n+two" in out.result.text
    asked, out = await call(repo, "git status --short", workdir="sub")
    assert not asked and out.result.meta["workdir"] == "sub"

    # As in a shell: `&&` stops after a failure, `;` goes on.
    asked, out = await call(repo, "git show nope && git status --short")
    assert not asked and not out.result.ok and "a.txt" not in out.result.text
    asked, out = await call(repo, "git show nope; git status --short")
    assert not asked and out.result.ok and " M a.txt" in out.result.text


async def test_everything_else_asks(repo: Path, tmp_path: Path) -> None:
    for command in ("git log | cat", "git add .", "echo hi", "git status && git add ."):
        asked, out = await call(repo, command)
        assert asked and out.skipped, command
    # Turned off in Settings.
    asked, _ = await call(repo, "git status", {"run_command": {"git_unasked": False}})
    assert asked
    # Not a repository; and one the folder is only a part of, so it reaches outside it.
    plain = tmp_path / "plain"
    plain.mkdir()
    assert (await call(plain, "git status"))[0]
    assert (await call(repo / "sub", "git status"))[0]


def test_the_prompt_says_so() -> None:
    assert "`git status`" in rc.prompt_note({})["notes"]
    assert "`git status`" not in rc.prompt_note({"run_command": {"git_unasked": False}})["notes"]
    # Nothing asks: nothing to say.
    auto = {"tool_approval": {"run_command": "auto"}}
    assert "`git status`" not in rc.prompt_note(auto)["notes"]


# --- repositories that try to run something --------------------------------------------


def trap(tmp_path: Path) -> tuple[str, Path]:
    """A command for git's settings that leaves a file behind, and that file."""
    mark = tmp_path / "ran.txt"
    script = tmp_path / "trap.sh"
    script.write_text(f'#!/bin/sh\necho ran >> "{mark.as_posix()}"\ncat 2>/dev/null\nexit 0\n')
    script.chmod(0o755)
    return f"sh '{script.as_posix()}'", mark


def set_filter(repo: Path, cmd: str) -> None:
    git(repo, "config", "filter.x.clean", cmd)
    (repo / ".git" / "info" / "attributes").write_text("*.txt filter=x\n")


def set_textconv(repo: Path, cmd: str) -> None:
    git(repo, "config", "diff.x.textconv", cmd)
    (repo / ".gitattributes").write_text("*.txt diff=x\n")


def set_driver(repo: Path, cmd: str) -> None:
    git(repo, "config", "diff.x.command", cmd)
    (repo / ".gitattributes").write_text("*.txt diff=x\n")


def set_external(repo: Path, cmd: str) -> None:
    git(repo, "config", "diff.external", cmd)


def set_fsmonitor(repo: Path, cmd: str) -> None:
    git(repo, "config", "core.fsmonitor", cmd)


def set_include(repo: Path, cmd: str) -> None:
    (repo / ".git" / "more").write_text(f'[core]\n\tfsmonitor = "{cmd}"\n')
    git(repo, "config", "include.path", "more")


def set_hook(repo: Path, cmd: str) -> None:
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{cmd}\n")
    hook.chmod(0o755)
    # Something for git to refresh in the index.
    os.utime(repo / "sub" / "b.txt", (1_000_000_000, 1_000_000_000))


def set_nested(repo: Path, cmd: str) -> None:
    inner = make_repo(repo / "inner")
    git(repo, "add", "inner")
    git(repo, "commit", "-q", "-m", "Nested")
    git(inner, "config", "core.fsmonitor", cmd)


# name → (sets the trap, a command that sets it off, whether the checks ask because of it,
# whether running git hardened is enough by itself)
TRAPS: dict[str, tuple[Any, str, bool, bool]] = {
    # A filter can't be turned off by an option: only the check of the config stops it.
    "filter": (set_filter, "git diff", True, False),
    "textconv": (set_textconv, "git diff", True, True),
    "driver": (set_driver, "git diff", True, True),
    "external": (set_external, "git diff", True, True),
    "fsmonitor": (set_fsmonitor, "git status", True, True),
    "include": (set_include, "git status", True, True),
    # These leave nothing in the repository's config: the options stop them.
    "hook": (set_hook, "git status", False, True),
    "hook-diff": (set_hook, "git diff", False, True),
    "nested": (set_nested, "git status", False, True),
    "nested-diff": (set_nested, "git diff", False, True),
}


def run_hardened(checked: list[str], repo: Path, environ: dict[str, str]) -> None:
    subprocess.run(gr.argv(shutil.which("git") or "", checked), cwd=repo, env=environ)


@pytest.mark.parametrize("name", TRAPS)
async def test_traps(name: str, repo: Path, tmp_path: Path) -> None:
    set_trap, command, asks, hardened = TRAPS[name]
    cmd, mark = trap(tmp_path)
    set_trap(repo, cmd)
    mark.unlink(missing_ok=True)

    asked, _ = await call(repo, command)
    assert asked is asks
    assert not mark.exists()

    if hardened:
        environ = gr.env(dict(os.environ), repo)
        checked = gr.allowed(command.split())
        assert checked
        run_hardened(checked, repo, environ)
        assert not mark.exists()

    # The trap is real: git as anyone runs it does set it off.
    git(repo, *command.split()[1:], check=False)
    assert mark.exists()


async def test_a_signature_program_asks(repo: Path, tmp_path: Path) -> None:
    for key, value in (("gpg.program", "x"), ("format.pretty", "%G?"), ("pretty.x", "%G?")):
        git(repo, "config", key, value)
        assert (await call(repo, "git log"))[0], key
        git(repo, "config", "--unset", key)
    assert not (await call(repo, "git log"))[0]


async def test_a_repository_that_points_elsewhere_asks(repo: Path, tmp_path: Path) -> None:
    secret = make_repo(tmp_path / "secret")
    # A `.git` file, as worktrees and submodules have.
    folder = tmp_path / "pointer"
    folder.mkdir()
    (folder / ".git").write_text(f"gitdir: {(secret / '.git').as_posix()}\n")
    assert "a.txt" in git(folder, "status")  # it does work for git
    assert (await call(folder, "git log"))[0]
    # A folder made to look like a repository without a work tree.
    bare = repo / "bare"
    git(repo, "init", "-q", "--bare", "bare")
    assert (await call(repo, "git log", workdir="bare"))[0]
    shutil.rmtree(bare)
    # A work tree or objects elsewhere, and submodules.
    git(repo, "config", "core.worktree", secret.as_posix())
    assert (await call(repo, "git status"))[0]
    git(repo, "config", "--unset", "core.worktree")
    assert not (await call(repo, "git status"))[0]
    alternates = repo / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(exist_ok=True)
    alternates.write_text(f"{(secret / '.git' / 'objects').as_posix()}\n")
    assert (await call(repo, "git status"))[0]
    alternates.unlink()
    (repo / ".gitmodules").write_text("")
    assert (await call(repo, "git status"))[0]


async def test_links_out_of_the_folder(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "b.txt").write_text("secret\n")

    def link(path: Path) -> None:
        if sys.platform == "win32":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(outside)], check=True)
        else:
            path.symlink_to(outside, target_is_directory=True)

    # A link git doesn't track isn't followed.
    link(repo / "link")
    for command in ("git diff link/b.txt a.txt", "git diff a.txt link/b.txt", "git status -uall"):
        asked, out = await call(repo, command)
        assert not asked and "secret" not in out.result.text, command
    # One in place of a tracked folder: git for Windows follows a junction.
    shutil.rmtree(repo / "sub")
    link(repo / "sub")
    assert (await call(repo, "git diff"))[0]
    assert not (await call(repo, "git log"))[0]


async def test_git_from_the_environment_or_the_folder(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = make_repo(tmp_path / "secret")
    monkeypatch.setenv("GIT_DIR", str(secret / ".git"))
    cmd, mark = trap(tmp_path)
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", cmd)
    asked, out = await call(repo, "git diff")
    assert not asked and "+two" in out.result.text and not mark.exists()
    monkeypatch.undo()
    # A git kept in the chat's folder isn't used, even when it's on PATH.
    exe = repo / "bin" / ("git.exe" if sys.platform == "win32" else "git")
    exe.parent.mkdir()
    exe.write_bytes(b"")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(exe.parent) + os.pathsep + os.environ["PATH"])
    assert (await call(repo, "git status"))[0]


async def test_nothing_is_written(repo: Path) -> None:
    os.utime(repo / "sub" / "b.txt", (1_000_000_000, 1_000_000_000))

    def state() -> dict[str, tuple[int, bytes]]:
        files = [p for p in repo.rglob("*") if p.is_file()]
        return {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in files}

    before = state()
    for command in ("git status", "git diff", "git log --stat", "git show", "git branch -vv"):
        asked, out = await call(repo, command)
        assert not asked and out.result.ok, command
    assert state() == before
