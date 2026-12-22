"""Which commands run_command may run without asking: git's read-only ones, given plainly.

The rule is to ask unless everything about the command is known to be harmless; nothing here
looks for harmful things. A command runs unasked only if:

- it is `git status`, `diff`, `log`, `show` or `branch` (listing), or several of them joined by
  `&&` or `;`, and made only of plain words and simply quoted text (`split`);
- every option is on the list for that command (`allowed`). Git has harmless-looking ones that
  aren't: `--output` writes a file, `--no-index` reads files outside the repository,
  `--ext-diff` and `%G?` start programs;
- the repository is inside the chat's folder, and each setting in its own config is one known
  not to start a program or point elsewhere (`check_repo`). A repository that was downloaded
  can have settings that make even `git status` run something.

It then runs without a shell: git itself is started with the words as they are, so what was
checked is what runs. Its environment and `-c` options turn off the ways git starts other
programs or writes to the repository (`env`, `HARDEN`).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_COMMAND = 2000
MAX_PARTS = 5


@dataclass(frozen=True, slots=True)
class Part:
    words: list[str]  # ["git", "log", "-3"]
    needs_ok: bool  # after `&&`: only if the one before succeeded


# --- the command line ------------------------------------------------------------------

# One piece of a word. Outside quotes only characters that mean themselves in PowerShell and
# bash alike; inside quotes no `$`, backtick, backslash (checked apart) or other quote.
_PIECE = re.compile(
    r"""(?P<plain>[A-Za-z0-9_./\\:=@^~+%-]+)|"(?P<double>[^"'`$!\r\n]*)"|'(?P<single>[^"'\r\n]*)'"""
)
_GAP = re.compile(r"[ \t]+")
_JOIN = re.compile(r"[ \t]*(&&|;)[ \t]*")


def split(command: str, backslashes: bool) -> list[Part] | None:
    """The command's words, or None if it has anything but plain words, simple quotes and
    `&&` or `;`. `backslashes`: they are ordinary characters (PowerShell), not escapes (bash)."""
    command = command.strip()
    if not command or len(command) > MAX_COMMAND or not command.isprintable():
        return None
    if "\\" in command and not backslashes:
        return None
    parts: list[Part] = []
    words: list[str] = []
    needs_ok = False
    pos = 0
    while pos < len(command):
        if m := _JOIN.match(command, pos):
            if not words:
                return None
            parts.append(Part(words, needs_ok))
            words, needs_ok = [], m.group(1) == "&&"
        elif m := _GAP.match(command, pos):
            pass
        else:
            word = ""
            start = pos
            while m := _PIECE.match(command, pos):
                word += next(g for g in m.groups() if g is not None)
                pos = m.end()
            # `@name` and `~` at the start of a word mean something to a shell.
            if pos == start or command[start] in "@~":
                return None
            words.append(word)
            continue
        pos = m.end()
    if words:
        parts.append(Part(words, needs_ok))
    return parts if len(parts) <= MAX_PARTS else None


# --- options ---------------------------------------------------------------------------


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Long options are matched in full: git also takes unique beginnings (`--outp`), which aren't
# listed and so ask. `=value` is allowed for the ones in the second list only.
_DIFF = _names(
    "--stat --shortstat --numstat --name-only --name-status --summary --patch --no-patch "
    "--patch-with-stat --compact-summary --raw --minimal --patience --histogram --check "
    "--ignore-all-space --ignore-space-change --ignore-space-at-eol --ignore-blank-lines "
    "--find-renames --find-copies --no-renames --word-diff --function-context --no-color "
    "--full-index --abbrev --dirstat --pickaxe-regex --pickaxe-all --text --no-prefix "
    "-p -u -s -w -b -a -W -R"
)
_DIFF_VALUES = _names(
    "--stat --unified --word-diff --diff-filter --diff-algorithm --find-renames --find-copies "
    "--abbrev --dirstat"
)
_DIFF_SHORT = r"-U\d+|-[MC]\d*%?|-[SG].*"
_LOG = _DIFF | _names(
    "--oneline --graph --decorate --no-decorate --all --branches --tags --remotes --reverse "
    "--merges --no-merges --first-parent --follow --abbrev-commit --no-abbrev-commit --parents "
    "--date-order --topo-order --author-date-order --left-right --cherry-pick --cherry-mark "
    "--simplify-by-decoration --full-history --regexp-ignore-case --extended-regexp "
    "--fixed-strings --all-match --invert-grep --relative-date --source --boundary "
    "--no-walk --cc -c -m -i -E -F -n "
    "--max-count --skip --since --after --until --before --author --committer --grep --date"
)
_LOG_VALUES = _DIFF_VALUES | _names(
    "--max-count --skip --since --after --until --before --author --committer --grep --date "
    "--format --pretty --decorate --branches --tags --remotes"
)
_LOG_SHORT = _DIFF_SHORT + r"|-\d+|-n\d+"

# command → (options, options that take =value, short options as a pattern)
_ALLOWED: dict[str, tuple[frozenset[str], frozenset[str], str]] = {
    "status": (
        _names(
            "--short --branch --porcelain --long --untracked-files --ignored --show-stash "
            "--no-renames --ahead-behind --no-ahead-behind -s -b -sb -bs -u"
        ),
        _names("--porcelain --untracked-files --ignored"),
        r"-u(no|normal|all)",
    ),
    "diff": (
        _DIFF | _names("--cached --staged --merge-base --exit-code --quiet"),
        _DIFF_VALUES,
        _DIFF_SHORT,
    ),
    "log": (_LOG, _LOG_VALUES, _LOG_SHORT),
    "show": (_LOG, _LOG_VALUES, _LOG_SHORT),
    "branch": (
        _names(
            "--list --all --remotes --verbose --show-current --merged --no-merged --no-color "
            "-l -a -r -v -vv -av -avv -rv -rvv -va -vva"
        ),
        frozenset(),
        r"(?!)",
    ),
}
COMMANDS = tuple(_ALLOWED)


def _inside(word: str) -> bool:
    """Whether a word that isn't an option stays in the repository, if it is a path. Given a
    path outside, `git diff` reads it, as with --no-index."""
    if word.startswith(("/", "\\", "~")) or re.match(r"[A-Za-z]:([\\/]|$)", word):
        return False
    return ".." not in re.split(r"[\\/:]", word)


def allowed(words: list[str]) -> list[str] | None:
    """[command, *arguments] if git may run it unasked, else None."""
    if not words or words[0] != "git":
        return None
    rest = words[1:]
    if rest[:1] == ["--no-pager"]:
        rest = rest[1:]
    if not rest or rest[0] not in _ALLOWED:
        return None
    command, args = rest[0], rest[1:]
    flags, valued, short = _ALLOWED[command]
    for arg in args:
        if not arg:
            return None
        if not arg.startswith("-"):
            # `git branch name` makes a branch.
            if command == "branch" or not _inside(arg):
                return None
        elif arg == "--":
            if command == "branch":
                return None
        elif "=" in arg and arg.startswith("--"):
            name, value = arg.split("=", 1)
            # %G… in a format has git start gpg.
            if name not in valued or "%G" in value:
                return None
        elif arg not in flags and not re.fullmatch(short, arg):
            return None
    return [command, *args]


# --- running git -----------------------------------------------------------------------

# Everything git could start or write by itself, off, whatever the repository says.
HARDEN = (
    *("--no-pager", "--no-optional-locks"),
    *("-c", "core.fsmonitor=false"),
    *("-c", f"core.hooksPath={os.devnull}"),
    *("-c", "diff.autoRefreshIndex=false"),
    *("-c", "diff.submodule=short"),
    *("-c", "log.showSignature=false"),
    *("-c", "safe.bareRepository=explicit"),
    *("-c", "color.ui=false"),
)
# Per command: no diff programs, and no look inside nested repositories, which would run git
# there with that repository's settings.
_EXTRA = {
    "status": ("--ignore-submodules=dirty",),
    "diff": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"),
    "log": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"),
    "show": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"),
    "branch": (),
}


def env(base: dict[str, str], root: Path) -> dict[str, str]:
    """`base` for git: none of its GIT_ variables (another repository, a diff program…), no
    network, no looking for a repository above `root`."""
    out = {k: v for k, v in base.items() if not k.upper().startswith("GIT_")}
    out.update(
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="none",
        GIT_CEILING_DIRECTORIES=str(root.parent),
        # Windows: programs aren't looked for in the current folder, which is the chat's.
        NoDefaultCurrentDirectoryInExePath="1",
    )
    return out


def find_git(path: str | None, root: Path) -> str | None:
    """The git on PATH, unless it's inside the chat's folder."""
    found = shutil.which("git", path=path)
    if not found or not os.path.isabs(found):
        return None
    real = Path(os.path.realpath(found))
    return None if root in real.parents or root in Path(found).parents else found


def argv(git: str, checked: list[str]) -> list[str]:
    command, *args = checked
    return [git, *HARDEN, command, *_EXTRA[command], *args]


# Settings a repository's own config may have. Anything else asks: filters, diff programs,
# fsmonitor, includes, core.worktree, partial clones (they fetch)…
_CONFIG = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|symlinks|ignorecase"
    r"|precomposeunicode|protecthfs|protectntfs|autocrlf|eol|safecrlf|longpaths|quotepath"
    r"|abbrev|compression|untrackedcache|commitgraph)"
    r"|extensions\.(objectformat|refstorage)"
    r"|remote\..*\.(url|pushurl|fetch|push|tagopt|prune|gh-resolved)"
    r"|branch\..*|user\.(name|email|signingkey)|commit\.gpgsign|tag\.gpgsign"
    r"|init\.defaultbranch|pull\.(rebase|ff)|push\.(default|autosetupremote|followtags)"
    r"|fetch\.prune|merge\.(ff|conflictstyle)|rebase\.(autostash|autosquash)|rerere\.enabled"
    r"|gc\.auto|lfs\.repositoryformatversion|lfs\..*\.access",
    re.I | re.S,
)


def _ask_git(git: str, args: list[str], cwd: Path, environ: dict[str, str]) -> str | None:
    try:
        out = subprocess.run(
            [git, *HARDEN, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=cwd,
            env=environ,
            timeout=10,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.decode("utf-8", errors="surrogateescape") if out.returncode == 0 else None


def check_repo(git: str, cwd: Path, root: Path, environ: dict[str, str]) -> bool:
    """Whether the repository at `cwd` is inside `root` (the chat's folder, links resolved) and
    its own config has only known, harmless settings."""
    found = _ask_git(
        git,
        [
            *("rev-parse", "--path-format=absolute"),
            *("--show-toplevel", "--absolute-git-dir", "--git-common-dir"),
        ],
        cwd,
        environ,
    )
    lines = (found or "").splitlines()
    if len(lines) != 3:
        return False
    top, git_dir, common = (Path(os.path.realpath(p)) for p in lines)
    if not all(p == root or root in p.parents for p in (top, git_dir)) or common != git_dir:
        return False
    # Nested repositories have settings of their own; alternates are objects from elsewhere.
    if (top / ".gitmodules").exists() or (git_dir / "objects/info/alternates").exists():
        return False
    config = _ask_git(git, ["config", "--local", "--list", "--name-only", "-z"], cwd, environ)
    if config is None:
        return False
    return all(_CONFIG.fullmatch(name) for name in config.split("\0") if name)


def stays_inside(git: str, cwd: Path, root: Path, environ: dict[str, str]) -> bool:
    """Whether every folder with tracked files is really inside `root`. Git doesn't follow
    links, but on Windows it does follow a junction put in place of a tracked folder, and
    `git diff` would show the files it leads to."""
    top = _ask_git(git, ["rev-parse", "--show-toplevel"], cwd, environ)
    if not top:
        return False
    base = Path(top.rstrip("\r\n"))
    listed = _ask_git(git, ["-C", str(base), "ls-files", "-z"], cwd, environ)
    if listed is None:
        return False
    for folder in {name.rpartition("/")[0] for name in listed.split("\0") if "/" in name}:
        real = Path(os.path.realpath(base / folder))
        if real != root and root not in real.parents:
            return False
    return True


@dataclass(frozen=True, slots=True)
class Plan:
    """Git commands to run one after another, without asking."""

    steps: list[tuple[list[str], bool]]  # (argv, only if the one before succeeded)
    env: dict[str, str]


def plan(
    command: str, cwd: Path, root: Path, base_env: dict[str, str], backslashes: bool
) -> Plan | None:
    """How to run `command` without asking, or None to ask."""
    parts = split(command, backslashes)
    if not parts:
        return None
    checked = [(allowed(p.words), p.needs_ok) for p in parts]
    if any(c is None for c, _ in checked):
        return None
    root = Path(os.path.realpath(root))
    environ = env(base_env, root)
    git = find_git(environ.get("PATH"), root)
    if git is None or not check_repo(git, cwd, root, environ):
        return None
    if any(c and c[0] == "diff" for c, _ in checked) and not stays_inside(git, cwd, root, environ):
        return None
    return Plan([(argv(git, c), ok) for c, ok in checked if c is not None], environ)
