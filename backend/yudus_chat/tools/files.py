"""File tools for a chat's working folder (work_dir.py): list, read, search, write and edit.

They are given to the model only in chats that have a folder. Every path is resolved, links
included, and refused if it ends up outside the folder or in the app's data folder. Reading
runs by itself; writing asks first (Settings can change that). A round's calls run in
parallel, so changes to one file wait for each other.

Listing and searching skip what `.gitignore` files in the folder exclude, plus `.git`,
`node_modules`, venvs and caches, unless the model asks for one of those folders itself.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import difflib
import hashlib
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

import pathspec

from .. import atomic, documents, workspace
from ..chat_files import FOLDER, IMAGE_TYPES, UPLOADS, WORKSPACE
from ..checkpoints import Checkpoint, file_hash
from ..settle import Halt, settled
from . import document_edit, edit_match
from .registry import (
    LEFT_OUT_TEXT,
    PlanChangedError,
    Preview,
    Tool,
    ToolContext,
    ToolResult,
)

GROUP = "Files"

# Folders not looked into unless asked for by path: version control, packages, caches.
SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "bower_components",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".next",
    ".nuxt",
    ".gradle",
    ".idea",
    ".vs",
}
MAX_WALK = 50_000  # files looked at by one listing or search
MAX_LIST = 400  # entries in a listing before folders are folded
READ_LINES = 2000
READ_CHARS = 100_000
LINE_CHARS = 2000
PARAGRAPH_CHARS = 20_000  # in documents, where a line is a whole paragraph or table row
MAX_READ_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_MATCHES = 200
MATCH_CHARS = 300
MAX_SEARCH_BYTES = 2 * 1024 * 1024
DOCUMENT_SECONDS = 10.0  # for reading documents in one search; the last one may go over
MAX_NAMES = 500
PREVIEW_CHARS = 8000  # of a listing or search, kept for the tool card

# One change at a time per file (keys are resolved paths, lowercased where case doesn't count).
_file_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


class HalfWrittenError(ValueError):
    """A write failed and left the file damaged."""

    halfway = True  # registry.py: the call may have changed something, although it failed


class FileToolError(ValueError):
    """Goes back to the model as the tool's result."""


# --- paths -----------------------------------------------------------------------------


def bare(raw: Any) -> str:
    """A path the model gave without the quotes and spaces around it, however they are nested.
    Everything that looks at such a path uses this: what one part of the app checks has to be what
    another writes."""
    text = str(raw or "")
    while text != (less := text.strip().strip("\"'")):
        text = less
    return text


@dataclass(slots=True)
class Folder:
    root: Path
    data_dir: Path | None
    # Files as the model last saw them: the reply's `ToolContext.files_seen`.
    seen: dict[str, str] = field(default_factory=dict, compare=False)
    # Where files attached to the chat are: they can be read there, not changed.
    attached: Path | None = field(default=None, compare=False)

    @classmethod
    def of(cls, ctx: ToolContext) -> Folder:
        if ctx.work_dir is None:
            raise FileToolError("This chat has no folder to work in.")
        folder = cls.at(ctx.work_dir, ctx.data_dir, ctx.files_seen)
        attached = ctx.folder / UPLOADS if ctx.folder is not None else ctx.attached
        if attached is None:
            return folder
        return replace(folder, attached=Path(os.path.realpath(attached)))

    @classmethod
    def at(
        cls, work_dir: Path | str, data_dir: Path | None, seen: dict[str, str] | None = None
    ) -> Folder:
        root = Path(os.path.realpath(work_dir))
        if not root.is_dir():
            raise FileToolError(
                "The chat's folder isn't there anymore. Tell the user: they can "
                "pick it again in the chat's settings."
            )
        data = Path(os.path.realpath(data_dir)) if data_dir else None
        return cls(root, data, {} if seen is None else seen)

    def resolve(self, raw: Any, reading: bool = False) -> Path:
        """A path the model gave (relative to the folder, or absolute) as a real path in it.
        For `reading`, a file attached to the chat will do too."""
        text = bare(raw) or "."
        p = Path(text).expanduser()
        real = atomic.real_path(p if p.is_absolute() else self.root / p)
        if self.attached and self.attached in real.parents:
            if reading:
                return real
            raise FileToolError(
                f"{real.name} is a file attached to the chat: read_file can read it, but it can't "
                "be changed where it is. Copy it into the chat's folder with copy_file, and change "
                "the copy."
            )
        if not self.inside(real):
            raise FileToolError(
                f"{text} is outside the chat's folder. Only files in it can be used; give "
                "paths relative to it."
            )
        if self.off_limits(real):
            raise FileToolError(f"{text} is in the app's own data folder, which is off limits.")
        return real

    def inside(self, real: Path) -> bool:
        return real == self.root or self.root in real.parents

    def off_limits(self, real: Path) -> bool:
        if self.data_dir is None or (real != self.data_dir and self.data_dir not in real.parents):
            return False
        # The chat's own workspace is in there, and open to it.
        own = self.root.name == WORKSPACE and self.root.parent.parent == self.data_dir / FOLDER
        return not (own and self.inside(real))

    def reachable(self, path: Path) -> bool:
        """Whether a path found in the folder really leads to a place in it (links resolved)."""
        real = atomic.real_path(path)
        return self.inside(real) and not self.off_limits(real)

    def rel(self, path: Path) -> str:
        """How the model sees a path: relative to the folder, with forward slashes."""
        if path == self.root:
            return "."
        if not self.inside(path):  # attached to the chat
            beside = self.attached is not None and self.attached.parent == self.root.parent
            return f"../{UPLOADS}/{path.name}" if beside else path.as_posix()
        return path.relative_to(self.root).as_posix()


def side_upload(raw: Any, ctx: ToolContext) -> tuple[str, bytes] | None:
    """The attached file (name, bytes) that a side chat's call means with `uploads/<name>`. Its
    own files are only in memory. The main chat's go by their full paths, but run_python has them
    in uploads/ too, so they are found there unless the folder has such a file itself."""
    if not ctx.side:
        return None
    path = bare(raw).replace("\\", "/").removeprefix("./")
    for name, _, data in ctx.uploads:
        if path != f"{UPLOADS}/{name}":
            continue
        if name in ctx.side_files or ctx.work_dir is None or not (ctx.work_dir / path).exists():
            return name, data
    return None


def _lock_key(path: Path) -> str:
    return os.path.normcase(str(path))


# --- walking ---------------------------------------------------------------------------


def lock(path: Path) -> asyncio.Lock:
    """Held while a file is changed."""
    return _file_locks.setdefault(_lock_key(path), asyncio.Lock())


def _ignore_spec(folder: Path) -> pathspec.GitIgnoreSpec | None:
    try:
        text = (folder / ".gitignore").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    return pathspec.GitIgnoreSpec.from_lines(lines) if any(ln.strip() for ln in lines) else None


class Walk:
    """Files and folders under `start`, skipping what's ignored. Stops after MAX_WALK files."""

    def __init__(self, folder: Folder, start: Path) -> None:
        self.folder = folder
        self.start = start
        self.truncated = False
        self._seen = 0
        # .gitignore files above `start` (up to the chat's folder) count too.
        self._specs: list[tuple[Path, pathspec.GitIgnoreSpec]] = []
        node = start
        above: list[Path] = []
        while node != folder.root and folder.root in node.parents:
            node = node.parent
            above.append(node)
        for d in reversed(above):
            spec = _ignore_spec(d)
            if spec:
                self._specs.append((d, spec))

    @staticmethod
    def _is_link(e: os.DirEntry[str]) -> bool:
        # Python doesn't count a Windows junction as a symlink.
        return e.is_symlink() or bool(getattr(e, "is_junction", lambda: False)())

    def _ignored(self, path: Path, is_dir: bool, specs: list[tuple[Path, Any]]) -> bool:
        # The deepest .gitignore that says something decides.
        for base, spec in reversed(specs):
            rel = path.relative_to(base).as_posix() + ("/" if is_dir else "")
            include = spec.check_file(rel).include
            if include is not None:
                return include
        return False

    def __iter__(self) -> Iterator[tuple[Path, bool]]:
        """(path, is_dir) pairs, depth first: a folder, then what's in it, sorted by name."""
        self._seen = 0
        yield from self._dir(self.start, self._specs)

    def _dir(self, d: Path, specs: list[tuple[Path, Any]]) -> Iterator[tuple[Path, bool]]:
        spec = _ignore_spec(d)
        if spec:
            specs = [*specs, (d, spec)]
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
        except OSError:
            return
        for e in entries:
            if self.truncated:
                return
            path = Path(e.path)
            try:
                is_dir = e.is_dir()
            except OSError:
                continue
            if is_dir and e.name in SKIP_DIRS:
                continue
            # A link can lead out of the folder: only a linked file that stays inside is shown,
            # and a linked folder isn't gone into (what it leads to is listed where it is).
            if self._is_link(e) and (is_dir or not self.folder.reachable(path)):
                continue
            if self._ignored(path, is_dir, specs):
                continue
            if not is_dir:
                self._seen += 1
                if self._seen > MAX_WALK:
                    self.truncated = True
                    return
            yield path, is_dir
            if is_dir:
                yield from self._dir(path, specs)


# --- list_files ------------------------------------------------------------------------


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _preview(text: str) -> str:
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + "\n…"


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f} GB"


def list_text(
    folder: Folder, start: Path, depth: int | None, max_entries: int | None = None
) -> tuple[str, dict[str, Any]]:
    max_entries = max_entries or MAX_LIST
    if not start.is_dir():
        raise FileToolError(f"{folder.rel(start)} is a file: read it with read_file.")
    walk = Walk(folder, start)
    entries: list[tuple[tuple[str, ...], bool, int]] = []  # parts relative to start, dir, size
    for path, is_dir in walk:
        parts = path.relative_to(start).parts
        size = 0
        if not is_dir:
            with contextlib.suppress(OSError):
                size = path.stat().st_size
        entries.append((parts, is_dir, size))
    files = sum(1 for _, d, _ in entries if not d)
    dirs = len(entries) - files

    # The deepest level that fits, so a big folder shows its shape instead of a cut-off list.
    deepest = max((len(p) for p, _, _ in entries), default=0)
    limit = deepest if depth is None else max(1, min(depth, deepest or 1))
    while limit > 1 and sum(1 for p, _, _ in entries if len(p) <= limit) > max_entries:
        limit -= 1
    inside: dict[tuple[str, ...], int] = {}
    for parts, is_dir, _ in entries:
        if not is_dir and len(parts) > limit:
            key = parts[:limit]
            inside[key] = inside.get(key, 0) + 1

    # The top line is a path the model can use: "./" for the folder itself, not its name.
    lines = [f"{folder.rel(start)}/" if start != folder.root else "./"]
    shown = folded = 0
    for parts, is_dir, size in entries:
        if len(parts) > limit:
            continue
        if shown >= max_entries:
            break
        indent = "  " * len(parts)
        if is_dir:
            n = inside.get(parts)
            note = f" ({n} file{'s' if n != 1 else ''} not shown)" if n else ""
            folded += 1 if n else 0
            lines.append(f"{indent}{parts[-1]}/{note}")
        else:
            lines.append(f"{indent}{parts[-1]} ({_size(size)})")
        shown += 1
    left = sum(1 for p, _, _ in entries if len(p) <= limit) - shown
    head = f"{files} file{'s' if files != 1 else ''} in {dirs} folder{'s' if dirs != 1 else ''}"
    notes = []
    if left > 0:
        notes.append(f"{left} more entries not shown: list a subfolder with path.")
    if folded:
        notes.append("Folders marked 'not shown' have more inside: list them with path.")
    if walk.truncated:
        notes.append(f"Stopped after {MAX_WALK} files.")
    notes.append(
        "Files that .gitignore excludes, and .git, node_modules, venvs and caches, aren't listed."
    )
    text = f"{head}:\n" + "\n".join(lines) + "\n\n" + " ".join(notes)
    return text, {"path": folder.rel(start), "files": files, "folders": dirs}


async def list_files(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder = Folder.of(ctx)
    start = folder.resolve(args.get("path"))
    if not start.exists():
        raise FileToolError(f"There's no {folder.rel(start)} in the folder.")
    depth = args.get("depth")
    text, meta = await asyncio.to_thread(list_text, folder, start, depth if depth else None)
    meta["preview"] = _preview(text)
    return ToolResult(text, summary=_count(meta["files"], "file"), meta=meta)


# --- read_file -------------------------------------------------------------------------


def _is_binary(head: bytes) -> bool:
    return b"\x00" in head


def read_text(
    folder: Folder, path: Path, offset: int, limit: int, pages: str | None = None
) -> tuple[str, dict[str, Any], list[str]]:
    rel = folder.rel(path)
    if path.is_dir():
        raise FileToolError(f"{rel} is a folder: list it with list_files.")
    if not path.is_file():
        raise FileToolError(f"There's no file {rel}. Check the name with list_files.")
    size = path.stat().st_size
    image_type = IMAGE_TYPES.get(path.suffix.lower())
    if image_type and image_type != "image/svg+xml":
        if size > MAX_IMAGE_BYTES:
            raise FileToolError(f"{rel} is an image of {_size(size)}, too big to look at.")
        url = f"data:{image_type};base64," + base64.b64encode(path.read_bytes()).decode()
        text = (
            f"{rel} is an image ({_size(size)}). It is attached for you to look at, if you can "
            "see images."
        )
        return text, {"path": rel, "image": True}, [url]
    kind = documents.kind_of(path)
    if pages and kind != "pdf":
        raise FileToolError("pages is only for PDFs. Use offset and limit to read on.")
    if kind or path.suffix.lower() in documents.OLD_KINDS:
        try:
            if pages:
                return _pdf_pages(rel, path, pages)
            try:
                text = documents.extract_file(path)
            except documents.DocumentError as exc:
                if documents.is_scan(path, exc):  # its pages are pictures
                    return _pdf_pages(rel, path, None)
                raise
        except documents.DocumentError as exc:
            raise FileToolError(f"{rel}: {exc}.") from None
        text, meta = _numbered(rel, text, offset, limit, PARAGRAPH_CHARS)
        return text, {**meta, "document": kind}, []
    if size > MAX_READ_BYTES:
        raise FileToolError(
            f"{rel} is {_size(size)}, too big to read whole. Use search_files to find the part "
            "you need, or run_python."
        )
    data = path.read_bytes()
    if _is_binary(data[:8192]):
        raise FileToolError(f"{rel} is a binary file ({_size(size)}), not text.")
    text, meta = _numbered(
        rel, data.decode("utf-8-sig", errors="replace"), offset, limit, LINE_CHARS
    )
    return text, meta, []


def _pdf_pages(rel: str, path: Path, pages: str | None) -> tuple[str, dict[str, Any], list[str]]:
    """Pages of a PDF as pictures; the first ones if it isn't said which."""
    if path.stat().st_size > documents.MAX_DOCUMENT_BYTES:
        raise documents.DocumentError("This PDF is too big")
    numbers, total, pictures = documents.pdf_pages(path.read_bytes(), pages)
    urls = ["data:image/png;base64," + base64.b64encode(p).decode() for p in pictures]
    shown = f"page{'s' if len(numbers) > 1 else ''} {', '.join(map(str, numbers))} of {total}"
    text = f"{rel}: {shown}, attached as pictures for you to look at, if you can see images."
    if pages is None:
        text = (
            f"{rel} has no text, only pictures (probably a scan).\n{text} Use pages to see others."
        )
    return text, {"path": rel, "pages": numbers, "total": total}, urls


def _numbered(
    rel: str, text: str, offset: int, limit: int, line_chars: int
) -> tuple[str, dict[str, Any]]:
    """Part of a text with its line numbers, and which part it is."""
    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return f"{rel} is empty.", {"path": rel, "lines": [0, 0], "total": 0}
    first = max(1, offset)
    if first > total:
        raise FileToolError(f"{rel} has {total} lines, so offset {first} is past its end.")
    out: list[str] = []
    chars = 0
    last = first - 1
    for n in range(first, min(total, first - 1 + limit) + 1):
        line = lines[n - 1]
        if len(line) > line_chars:
            line = line[:line_chars] + f"… [line cut at {line_chars} characters]"
        row = f"{n:>6}\t{line}"
        if out and chars + len(row) > READ_CHARS:
            break
        out.append(row)
        chars += len(row) + 1
        last = n
    if last < total:
        footer = f"(Lines {first} to {last} of {total}. Read on with offset={last + 1}.)"
    elif first == 1:
        footer = f"(End of file: {total} lines.)"
    else:
        footer = f"(Lines {first} to {last}: the end of the file.)"
    meta = {"path": rel, "lines": [first, last], "total": total}
    return "\n".join(out) + "\n" + footer, meta


def _read_upload(name: str, data: bytes, *how: Any) -> tuple[str, dict[str, Any], list[str]]:
    """`read_text` of a file that is only in memory."""
    with tempfile.TemporaryDirectory(prefix="yudus-side-", ignore_cleanup_errors=True) as tmp:
        folder = Folder.at(tmp, None)
        path = folder.root / UPLOADS / name
        path.parent.mkdir()
        path.write_bytes(data)
        return read_text(folder, path, *how)


async def read_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    offset = int(args.get("offset") or 1)
    limit = max(1, min(int(args.get("limit") or READ_LINES), READ_LINES))
    pages = str(args.get("pages") or "").strip() or None
    if upload := await asyncio.to_thread(side_upload, args.get("path"), ctx):
        text, meta, images = await asyncio.to_thread(_read_upload, *upload, offset, limit, pages)
        return ToolResult(text, summary=_what_was_read(meta), meta=meta, model_images=images)
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"), reading=True)
    # Before reading: if it changes in between, the model is asked to read it again.
    seen = await asyncio.to_thread(file_hash, path) if path.is_file() else None
    text, meta, images = await asyncio.to_thread(read_text, folder, path, offset, limit, pages)
    from ..folder_context import nested  # it uses this module

    before = set(ctx.instructions_shown)
    extra = await asyncio.to_thread(nested, folder, path, ctx.instructions_shown)
    _saw(folder, path, seen, meta)
    if extra:
        text += extra
        meta["instructions"] = sorted(ctx.instructions_shown - before)
    return ToolResult(text, summary=_what_was_read(meta), meta=meta, model_images=images)


def _what_was_read(meta: dict[str, Any]) -> str:
    if meta.get("image"):
        return "Image"
    if "pages" in meta:
        numbers = meta["pages"]
        return f"Page{'s' if len(numbers) > 1 else ''} {', '.join(map(str, numbers))}"
    if meta["total"] == 0:
        return "Empty"
    a, b = meta["lines"]
    return f"Lines {a}-{b} of {meta['total']}"


# --- search_files ----------------------------------------------------------------------


def _glob(pattern: str) -> pathspec.GitIgnoreSpec:
    try:
        return pathspec.GitIgnoreSpec.from_lines([pattern])
    except Exception as exc:
        raise FileToolError(f"The glob {pattern!r} can't be used: {exc}") from None


def _query(query: str, case_sensitive: bool) -> re.Pattern[str]:
    """Matches the query as a regular expression or as the text it is: models write both
    (`stop|cancel`, `foo(`) without saying which."""
    flags = 0 if case_sensitive else re.IGNORECASE
    text = re.escape(query)
    try:
        re.compile(query, flags)
        return re.compile(f"{text}|(?:{query})", flags)
    except re.error:
        pass
    try:
        return re.compile(query, flags)  # valid only on its own: starts with (?i) and the like
    except re.error:
        return re.compile(text, flags)


def search_text(
    folder: Folder,
    start: Path,
    query: str | None,
    glob: str | None,
    case_sensitive: bool,
) -> tuple[str, dict[str, Any]]:
    names = _glob(glob) if glob else None
    pattern = _query(query, case_sensitive) if query else None
    if start.is_file():
        candidates: Iterator[tuple[Path, bool]] = iter([(start, False)])
        walk = None
    else:
        walk = Walk(folder, start)
        candidates = iter(walk)

    found_files: list[str] = []
    matches: list[str] = []
    files_with = 0
    more = False
    skipped_big = 0
    unread = 0
    deadline = time.monotonic() + DOCUMENT_SECONDS
    for path, is_dir in candidates:
        if is_dir:
            continue
        rel = folder.rel(path)
        if names and not names.match_file(
            path.relative_to(start).as_posix() if start != path else path.name
        ):
            continue
        if pattern is None:
            if len(found_files) >= MAX_NAMES:
                more = True
                break
            found_files.append(rel)
            continue
        try:
            if documents.kind_of(path):
                if time.monotonic() > deadline:
                    unread += 1
                    continue
                content = documents.extract_file(path)
            elif path.stat().st_size > MAX_SEARCH_BYTES:
                skipped_big += 1
                continue
            else:
                data = path.read_bytes()
                if _is_binary(data[:8192]):
                    continue
                content = data.decode("utf-8-sig", errors="replace")
        except OSError:
            continue
        except documents.DocumentError:
            unread += 1
            continue
        hit = False
        for n, line in enumerate(content.splitlines(), 1):
            if pattern.search(line):
                if len(matches) >= MAX_MATCHES:
                    more = True
                    break
                text = line.strip()
                if len(text) > MATCH_CHARS:
                    text = text[:MATCH_CHARS] + "…"
                matches.append(f"{rel}:{n}: {text}")
                hit = True
        files_with += hit
        if more:
            break

    notes = []
    if walk is not None and walk.truncated:
        notes.append(f"Stopped after looking at {MAX_WALK} files.")
    if skipped_big:
        notes.append(f"{skipped_big} files over {_size(MAX_SEARCH_BYTES)} weren't searched.")
    if unread:
        notes.append(
            f"{_count(unread, 'document')} couldn't be searched: scans, damaged or protected "
            "files, or no time left. Narrow the search with glob or path, or use read_file."
        )
    if pattern is None:
        head = f"{len(found_files)} file{'s' if len(found_files) != 1 else ''} match {glob!r}"
        if more:
            notes.insert(0, f"Only the first {MAX_NAMES} are listed.")
        body = "\n".join(found_files)
        meta = {"files": len(found_files)}
    else:
        head = (
            f"{len(matches)} match{'es' if len(matches) != 1 else ''} in {files_with} "
            f"file{'s' if files_with != 1 else ''}"
        )
        if more:
            notes.insert(
                0, f"Stopped at {MAX_MATCHES} matches: narrow the search with glob or path."
            )
        body = "\n".join(matches)
        meta = {"matches": len(matches), "files": files_with}
    text = head + (":\n" + body if body else ".") + ("\n\n" + " ".join(notes) if notes else "")
    return text, meta


async def search_files(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder = Folder.of(ctx)
    start = folder.resolve(args.get("path"))
    if not start.exists():
        raise FileToolError(f"There's no {folder.rel(start)} in the folder.")
    query = str(args.get("query") or "") or None
    glob = str(args.get("glob") or "").strip() or None
    if not query and not glob:
        raise FileToolError("Give a query (text to find in files), a glob (file names), or both.")
    text, meta = await asyncio.to_thread(
        search_text,
        folder,
        start,
        query,
        glob,
        bool(args.get("case_sensitive")),
    )
    if "matches" in meta:
        summary = _count(meta["matches"], "match", "matches")
    else:
        summary = _count(meta["files"], "file")
    meta["preview"] = _preview(text)
    return ToolResult(text, summary=summary, meta=meta)


# --- write_file / edit_file ------------------------------------------------------------


def _check_writable(folder: Folder, path: Path) -> None:
    rel = folder.rel(path)
    if path == folder.root or path.is_dir():
        raise FileToolError(f"{rel} is a folder, not a file.")
    if ".git" in path.relative_to(folder.root).parts:
        raise FileToolError("Files inside .git aren't changed by these tools.")
    seen = folder.seen.get(_lock_key(path))
    if seen is not None and path.exists() and seen != file_hash(path):
        raise FileToolError(
            f"{rel} has changed since you last read or wrote it: the user, a command or an undo "
            "changed it. Nothing was written. Read it again with read_file, and make your change "
            "to what it says now, keeping what is new in it."
        )


def _saw(folder: Folder, path: Path, seen: str | None, meta: dict[str, Any]) -> None:
    """Remember a file as the model knows it now, also for later replies (the call's meta)."""
    if seen is not None:
        folder.seen[_lock_key(path)] = seen
        meta["seen"] = [_lock_key(path), seen]


# Files that usually hold passwords or keys: changing one always asks.
_PRIVATE = re.compile(
    r"\.env(\..+)?|.+\.env|\.envrc|\.(npmrc|pypirc|netrc|pgpass|git-credentials|htpasswd)|_netrc"
    r"|id_(rsa|dsa|ecdsa|ed25519)(_sk)?|.+\.(pem|key|p12|pfx|ppk|jks|keystore|kdbx)"
    r"|(credentials?|secrets?)(\.(json|ya?ml|toml|ini|txt|env))?",
    re.I,
)
# Made to be shared: they show which settings there are.
_SAMPLE = re.compile(r".+[.-](example|sample|template|dist|defaults?)", re.I)
_PRIVATE_FOLDERS = {".ssh", ".aws", ".gnupg"}


def is_private(path: Path) -> bool:
    # Windows ignores dots and spaces at a name's end, and what follows a colon is a part of
    # the same file.
    name = path.name.split(":")[0].rstrip(". ")
    # The app's own copies (checkpoints.keep_aside, _save_old).
    name = re.sub(r" \((before undo|recovered)( \d+)?\)", "", name)
    if any(p.lower() in _PRIVATE_FOLDERS for p in path.parts[:-1]):
        return True
    return bool(_PRIVATE.fullmatch(name)) and not _SAMPLE.fullmatch(name)


def is_private_change(args: dict[str, Any], ctx: ToolContext) -> bool:
    """Whether a call changes such a file, also through a link with another name."""
    folder = Folder.of(ctx)
    real = folder.resolve(args.get("path"))
    named = Path(bare(args.get("path")))
    return is_private(real.relative_to(folder.root)) or is_private(Path(named.name))


# A diff longer than this is cut, with a note of what's left out.
MAX_DIFF_LINES = 400
MAX_DIFF_CHARS = 40_000


def file_diff(before: str | None, after: str) -> dict[str, Any]:
    """A unified diff (3 lines of context, no file header) and its counts, for the card.
    `before` is None for a new file. Line ends don't count: the file's own are kept."""
    return _shown_diff(_diff_lines(before, after))


def _diff_lines(before: str | None, after: str) -> list[str]:
    old = [] if before is None else before.replace("\r\n", "\n").splitlines()
    new = after.replace("\r\n", "\n").splitlines()
    return list(difflib.unified_diff(old, new, lineterm="", n=3))[2:]  # drop ---/+++


def _shown_diff(lines: list[str]) -> dict[str, Any]:
    added = sum(1 for x in lines if x.startswith("+"))
    removed = sum(1 for x in lines if x.startswith("-"))
    shown, size = [], 0
    for x in lines:
        if len(shown) >= MAX_DIFF_LINES or size + len(x) > MAX_DIFF_CHARS:
            shown.append(f"… {len(lines) - len(shown)} more lines of the diff not shown")
            break
        shown.append(x)
        size += len(x) + 1
    return {"diff": "\n".join(shown), "added": added, "removed": removed}


@dataclass(slots=True)
class Planned:
    """A change worked out but not written: what the tool would write, and what it says."""

    path: Path
    data: bytes
    text: str  # the result for the model
    meta: dict[str, Any]
    # The hash of the file it was worked out from; None if there was none (`make_plan`).
    before: str | None = None
    # For a change of a part of a text: each (start, end, new text), and the lines of its diff.
    # Without them, it's a change of the whole file.
    spots: list[Spot] | None = None
    lines: list[str] | None = None

    def approves(self) -> Approved:
        return Approved(_lock_key(self.path), self.before, self.spots, self.lines)


Spot = tuple[int, int, str]


@dataclass(frozen=True, slots=True)
class Approved:
    """What the user approves: a change of one version of a file, at one place."""

    path: str
    before: str | None
    spots: list[Spot] | None = None
    lines: list[str] | None = None


@dataclass(frozen=True, slots=True)
class Edited:
    """An edit this reply has made (`ToolContext.edited`)."""

    path: str
    before: str | None  # the file's hash
    after: str
    spots: list[Spot]


def _still(approved: Approved, planned: Planned, edited: list[Edited]) -> bool:
    """Whether a planned change is the one the user approved, at the same place.

    Any other version of the file has to be shown again: what an edit means depends on what is
    around it. Except when only this reply's own edits came in between, as when several edits of
    a file are asked about at once; where the place is after those is known exactly.
    """
    now = planned.approves()
    if approved == now:
        return True
    if approved.spots is None or approved.path != now.path or approved.lines != now.lines:
        return False
    spots, version = approved.spots, approved.before
    for e in edited:
        if e.path != approved.path or e.before != version:
            continue
        moved = []
        for start, end, new in spots:
            if any(s < end and start < t for s, t, _ in e.spots):
                return False  # it changed the very place
            by = sum(len(n) - (t - s) for s, t, n in e.spots if t <= start)
            moved.append((start + by, end + by, new))
        spots, version = moved, e.after
    return version == now.before and spots == now.spots


def state(path: Path) -> str | None:
    """The hash of a file, or None if there's none (a folder is refused when planning)."""
    return file_hash(path) if path.is_file() else None


def make_plan(plan: Callable[..., Planned], folder: Folder, path: Path, *args: Any) -> Planned:
    """`plan(folder, path, *args)`, with the state of the file it was made for. A change of the
    file while planning is found by `store`."""
    before = state(path)
    planned = plan(folder, path, *args)
    planned.before = before
    return planned


async def preview_change(
    plan: Callable[..., Planned], folder: Folder, path: Path, *args: Any
) -> Preview:
    """What a change would do, for the card that asks."""
    async with lock(path):  # another call may be replacing the file just now
        planned = await asyncio.to_thread(make_plan, plan, folder, path, *args)
    return Preview(planned.meta, approves=planned.approves())


async def change(
    ctx: ToolContext, plan: Callable[..., Planned], folder: Folder, path: Path, *args: Any
) -> Planned:
    """Plan a change on the file as it is now and make it. Raises PlanChangedError if that isn't
    what the user approved. Once it writes, it ends before the reply does, also when stopped."""

    def work(halt: Halt) -> Planned:
        planned = make_plan(plan, folder, path, *args)
        if ctx.approved is not None and not _still(ctx.approved, planned, ctx.edited):
            raise PlanChangedError(folder.rel(path))
        halt.check()
        store(planned, ctx.checkpoint, folder)
        if planned.spots is not None:
            after = hashlib.sha256(planned.data).hexdigest()
            ctx.edited.append(Edited(_lock_key(planned.path), planned.before, after, planned.spots))
        return planned

    async with workspace.claim(folder.root, alone=False), lock(path):
        return await settled(work)


def _current_text(path: Path) -> str | None:
    """A file's text, or None if it isn't there or isn't UTF-8 text."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if _is_binary(data[:8192]):
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _as_before(path: Path, before: str | None, content: str) -> str:
    """`content` with the line ends and byte order mark of the text file it replaces. Models write
    plain line ends, and read_file doesn't show them the file's. A file with both kinds of line
    ends has no one kind to keep, nor has one without any."""
    if before is None:
        return content
    ends = before.count("\n")
    if ends and before.count("\r\n") == ends:
        content = content.replace("\r\n", "\n").replace("\n", "\r\n")
    with path.open("rb") as f:
        bom = f.read(3) == b"\xef\xbb\xbf"
    return "\ufeff" + content.removeprefix("\ufeff") if bom else content


def plan_write(folder: Folder, path: Path, content: str) -> Planned:
    _check_writable(folder, path)
    rel = folder.rel(path)
    created = not path.exists()
    before = None if created else _current_text(path)
    data = _as_before(path, before, content).encode("utf-8")
    lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    verb = "Created" if created else "Replaced"
    meta = {"path": rel, "created": created, "lines": lines, "bytes": len(data)}
    if not created and before is None:
        meta["replaces_binary"] = True
    meta.update(file_diff(before, content))
    text = f"{verb} {rel} ({lines} line{'s' if lines != 1 else ''})."
    return Planned(path, data, text, meta)


def write(
    folder: Folder, path: Path, content: str, keep: Checkpoint | None = None
) -> tuple[str, dict[str, Any]]:
    planned = make_plan(plan_write, folder, path, content)
    store(planned, keep, folder)
    return planned.text, planned.meta


def store(planned: Planned, keep: Checkpoint | None, folder: Folder) -> None:
    """Write a planned change, keeping the file as it was for undo. Raises PlanChangedError, with
    nothing written, if the file isn't the one the change was planned for."""
    path = planned.path

    def same() -> None:
        if state(path) != planned.before:
            raise PlanChangedError(folder.rel(path))

    same()
    put_in_place(path, planned.data, keep, new=planned.before is None, check=same)
    _saw(folder, path, hashlib.sha256(planned.data).hexdigest(), planned.meta)


def put_in_place(
    path: Path,
    source: bytes | Path,
    keep: Checkpoint | None,
    *,
    new: bool,
    check: Callable[[], None] = lambda: None,
    expect: str | None = None,
) -> None:
    """Write `path` in one step, kept for undo. `new`: it must not be there yet. `check` is called
    just before that step, and can still prevent it by raising. `expect`: the hash a file to copy
    must have. If it raises, the file wasn't changed, except for HalfWrittenError."""
    kept = keep is not None and keep.before(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        written = atomic.write(path, source, new=new, check=check, expect=expect)
    except (FileExistsError, atomic.SourceChangedError):
        if kept and keep is not None:
            keep.drop(path)
        raise PlanChangedError(path.name) from None
    except atomic.PartialWriteError as exc:
        said = f"Writing {path.name} failed half way, and it couldn't be put back: it is damaged. "
        if keep is not None:
            keep.after(path, exc.found)  # what was kept stays: it is what undo needs now
            said += "The user can put it back with Undo on this reply. Tell them."
        elif (saved := _save_old(path, exc.old)) is not None:
            said += f"Its old content is in {saved.name}, next to it. Tell the user."
        raise HalfWrittenError(said) from exc
    except BaseException:
        if kept and keep is not None:
            keep.drop(path)  # nothing was changed, so there's nothing to undo
        raise
    if keep is not None:
        keep.after(path, written)


def _save_old(path: Path, old: bytes | None) -> Path | None:
    """Save the old content of a damaged file beside it, where nothing else keeps it."""
    for n in range(1, 100) if old is not None else ():
        mark = " (recovered)" if n == 1 else f" (recovered {n})"
        saved = path.with_name(path.stem + mark + path.suffix)
        try:
            atomic.write(saved, old or b"", new=True)
            return saved
        except FileExistsError:
            continue
        except OSError:
            break
    return None


def _check_whole(*texts: str) -> None:
    """The model may copy the note it sees in its older calls; that must not get into a file."""
    if any(LEFT_OUT_TEXT in t for t in texts):
        raise FileToolError(
            "Nothing was changed: the text has the note that stands for text left out of the "
            "conversation. Read the file and give the real text."
        )


WORD = (".docx", ".docm")  # edit_file changes their text


def _check_kind(path: Path) -> None:
    suffix = path.suffix.lower()
    if suffix in documents.KINDS or suffix in documents.OLD_KINDS:
        how = {
            ".xlsx": "To make a workbook, use write_workbook; to change one, edit_workbook "
            "and format_workbook. "
            "Otherwise use",
            ".xlsm": "To change it, use edit_workbook. Otherwise use",
            ".docx": "To make a document, use write_document; to change one, edit_file. Otherwise "
            "use",
        }.get(suffix, "Use")
        raise FileToolError(
            f"This tool only makes text files, and a {suffix} file isn't text. {how} run_python or "
            "a command with a library for that format, or tell the user it isn't possible."
        )


def check_target(folder: Folder, path: Path) -> None:
    """Raises FileToolError if a text file can't be written there."""
    _check_kind(path)
    _check_writable(folder, path)


def _write_args(args: dict[str, Any], ctx: ToolContext) -> tuple[Folder, Path, str]:
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"))
    content = args.get("content")
    if not isinstance(content, str):
        raise FileToolError("Give the file's whole text as content.")
    _check_kind(path)
    _check_whole(content)
    return folder, path, content


async def write_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, path, content = _write_args(args, ctx)
    planned = await change(ctx, plan_write, folder, path, content)
    summary = "Created" if planned.meta["created"] else "Replaced"
    return ToolResult(planned.text, summary=summary, meta=planned.meta)


async def preview_write(args: dict[str, Any], ctx: ToolContext) -> Preview:
    folder, path, content = _write_args(args, ctx)
    return await preview_change(plan_write, folder, path, content)


def _copy_args(args: dict[str, Any], ctx: ToolContext) -> tuple[Folder, Path, Path]:
    """(folder, the file, where its copy goes). Never over another file."""
    folder = Folder.of(ctx)
    source = folder.resolve(args.get("source"), reading=True)
    if not source.is_file():
        raise FileToolError(f"There's no file {folder.rel(source)}. Only single files are copied.")
    wanted = bare(args.get("path"))
    path = folder.resolve(wanted)
    if wanted.endswith(("/", "\\")) or path.is_dir():
        path = folder.resolve(path / source.name)
    if path.exists():
        raise FileToolError(
            f"{folder.rel(path)} is there already, and copy_file doesn't replace files. Give "
            "another path."
        )
    _check_writable(folder, path)
    return folder, source, path


def _copy_meta(folder: Folder, source: Path, path: Path) -> dict[str, Any]:
    named = folder.rel(source) if folder.inside(source) else f"{source.name} (attached)"
    return {"path": folder.rel(path), "source": named}


def _asks_copy(args: dict[str, Any], ctx: ToolContext) -> bool:
    """A private file always asks, whether it's the one copied or the one made."""
    folder, source, path = _copy_args(args, ctx)
    return is_private(path.relative_to(folder.root)) or is_private(source)


async def copy_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, source, path = _copy_args(args, ctx)

    def copy(halt: Halt) -> None:
        now = _copies(source, path)
        if ctx.approved not in (None, now):
            raise PlanChangedError(folder.rel(source))
        halt.check()
        # What gets there is what was looked at, even if the source changes while it's copied.
        put_in_place(path, source, ctx.checkpoint, new=True, check=halt.check, expect=now[1])

    async with workspace.claim(folder.root, alone=False), lock(path):
        await settled(copy)
    meta = _copy_meta(folder, source, path)
    text = f"Copied {meta['source']} to {meta['path']}. Read it before you change it."
    # It is copied: nothing after that may make it look as if it wasn't.
    with contextlib.suppress(OSError):
        return ToolResult(text, summary=_size(path.stat().st_size), meta=meta)
    return ToolResult(text, summary="Copied", meta=meta)


def _copies(source: Path, path: Path) -> tuple[str, str | None, str]:
    """Which file is copied, its content (a hash) and where to: what the user approves."""
    return _lock_key(source), file_hash(source), _lock_key(path)


async def preview_copy(args: dict[str, Any], ctx: ToolContext) -> Preview:
    folder, source, path = _copy_args(args, ctx)
    approves = await asyncio.to_thread(_copies, source, path)
    return Preview(_copy_meta(folder, source, path), approves=approves)


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def plan_edit(folder: Folder, path: Path, old: str, new: str, replace_all: bool) -> Planned:
    _check_writable(folder, path)
    rel = folder.rel(path)
    if not path.is_file():
        raise FileToolError(f"There's no file {rel}. To make a new file, use write_file.")
    if not old:
        raise FileToolError(
            "old_text is empty: give the text to replace. To make a file, use write_file."
        )
    if old == new:
        raise FileToolError("old_text and new_text are the same, so there's nothing to change.")
    data = path.read_bytes()
    word = path.suffix.lower() in WORD
    bom = data.startswith(b"\xef\xbb\xbf")
    if word:
        try:
            documents.check(path.name, data)
            text = documents.extract(path.name, data)
        except documents.DocumentError as exc:
            raise FileToolError(f"{rel}: {exc}.") from None
    elif _is_binary(data[:8192]):
        raise FileToolError(f"{rel} is a binary file, not text.")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise FileToolError(f"{rel} isn't UTF-8 text, so it can't be edited here.") from None
    found = edit_match.find(text, old, new)
    count = len(found.matches)
    if count == 0:
        at = edit_match.unindented_lines(text, edit_match.strip_line_numbers(old) or old)
        if at:
            shown = "\n".join(
                f"{n:>6}\t{line}"
                for n, line in zip(at, text.splitlines()[at[0] - 1 :], strict=False)
            )
            raise FileToolError(
                f"old_text is at lines {at[0]} to {at[-1]} of {rel}, but with different "
                "indentation on different lines, so it can't be told how to indent new_text. "
                "Copy old_text with the file's indentation, and indent new_text the same way:"
                f"\n\n{shown}"
            )
        hint = edit_match.miss_hint(text, old, new)
        raise FileToolError(
            f"old_text wasn't found in {rel}. It must match the file, indentation included "
            "(spaces at line ends, typographic quotes and line numbers from read_file don't "
            "matter)." + (f"\n\n{hint}" if hint else " Read the part again with read_file.")
        )
    if count > 1 and not replace_all:
        lines = [str(_line_of(text, m.start)) for m in found.matches[:10]]
        raise FileToolError(
            f"old_text is in {rel} {count} times (lines {', '.join(lines)}). Give more of the "
            "text around the place to change so it's found once, or set replace_all to change "
            "every one."
        )
    changed = edit_match.apply(text, found, replace_all)
    if changed == text:
        raise FileToolError(
            f"The edit leaves {rel} as it is. Line ends follow the file; to change them, "
            "make old_text and new_text differ only in \\r."
        )
    note = ""
    chosen = found.matches if replace_all else found.matches[:1]
    edits = [(m.start, m.end, found.replace(m)) for m in chosen]
    if word:
        try:
            data, note = document_edit.apply(path.name, data, text, edits)
            changed = documents.extract(path.name, data)
        except (document_edit.EditError, documents.DocumentError) as exc:
            raise FileToolError(f"Nothing was changed in {rel}. {exc}") from None
        except (LookupError, ValueError, TypeError, AttributeError, SyntaxError) as exc:
            raise FileToolError(
                f"Nothing was changed: {rel} is built in a way this tool can't change."
            ) from exc
    else:
        data = (b"\xef\xbb\xbf" if bom else b"") + changed.encode("utf-8")
    first = _line_of(text, found.matches[0].start)
    n = count if replace_all else 1
    meta = {"path": rel, "replacements": n, "line": first, "match": found.how}
    lines = _diff_lines(text, changed)
    meta.update(_shown_diff(lines))
    where = f"line {first}" if n == 1 else f"{n} places, first at line {first}"
    result = f"Edited {rel}: replaced the text at {where}{_loose(found.how)}.{note}"
    lines = [x for x in lines if x[:1] in "+-"]
    return Planned(path, data, result, meta, spots=edits, lines=lines)


def edit(
    folder: Folder,
    path: Path,
    old: str,
    new: str,
    replace_all: bool,
    keep: Checkpoint | None = None,
) -> tuple[str, dict[str, Any]]:
    planned = make_plan(plan_edit, folder, path, old, new, replace_all)
    store(planned, keep, folder)
    return planned.text, planned.meta


_LOOSE = {
    "typography": "plain quotes, dashes and spaces for typographic ones",
    "trailing spaces": "spaces at line ends ignored",
    "indentation": "different indentation; new_text was indented to match the file",
}


def _loose(how: str) -> str:
    """How old_text was matched, for the result, or "" if exactly."""
    tier, _, numbers = how.partition(", ")
    parts = (["read_file's line numbers taken off"] if numbers else []) + (
        [_LOOSE[tier]] if tier in _LOOSE else []
    )
    return f" (old_text matched with {', and '.join(parts)})" if parts else ""


def _edit_args(args: dict[str, Any], ctx: ToolContext) -> tuple[Folder, Path, str, str, bool]:
    folder = Folder.of(ctx)
    path = folder.resolve(args.get("path"))
    old, new = args.get("old_text"), args.get("new_text")
    if not isinstance(old, str) or not isinstance(new, str):
        raise FileToolError("Give old_text (the exact text to replace) and new_text.")
    if path.suffix.lower() not in WORD:
        _check_kind(path)
    _check_whole(old, new)
    return folder, path, old, new, bool(args.get("replace_all"))


async def edit_file(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    folder, path, old, new, replace_all = _edit_args(args, ctx)
    planned = await change(ctx, plan_edit, folder, path, old, new, replace_all)
    n = planned.meta["replacements"]
    summary = f"{n} change{'s' if n != 1 else ''}"
    return ToolResult(planned.text, summary=summary, meta=planned.meta)


async def preview_edit(args: dict[str, Any], ctx: ToolContext) -> Preview:
    return await preview_change(plan_edit, *_edit_args(args, ctx))


# --- specs -----------------------------------------------------------------------------

_PATH = {
    "type": "string",
    "description": "Relative to the chat's folder, with / between parts, e.g. src/app.py",
}
_PATH_ALIASES = {
    "file": "path",
    "file_path": "path",
    "filepath": "path",
    "filename": "path",
    "name": "path",
    "dir": "path",
    "directory": "path",
    "folder": "path",
}


def _tool(**kw: Any) -> Tool:
    return Tool(group=GROUP, needs_folder=True, cache=False, own_limits=True, **kw)


LIST_FILES = _tool(
    name="list_files",
    title="List files",
    description=(
        "List the files and folders in the chat's folder, or in a folder inside it, as an "
        "indented tree with file sizes. Big folders are shown a few levels deep; list a "
        "subfolder to see more. Files that .gitignore excludes are left out."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {**_PATH, "description": "The folder to list; leave out for the whole folder"},
            "depth": {"type": "integer", "description": "How many levels deep to go (optional)"},
        },
    },
    run=list_files,
    aliases={**_PATH_ALIASES, "levels": "depth", "max_depth": "depth"},
)

READ_FILE = _tool(
    name="read_file",
    title="Read file",
    description=(
        "Read a file in the chat's folder: text, PDF, Word (.docx), Excel (.xlsx) or PowerPoint "
        "(.pptx). Of documents you get the text, with tables as rows, all sheets, comments and "
        f"speaker notes. Lines come numbered (number, tab, text); the "
        f"numbers aren't part of the file. Up to {READ_LINES} lines at a time: use offset to "
        "read on. Images are shown to you if you can see them, and so are a PDF's pages if you "
        "give pages: for scans, charts, forms and layout."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": _PATH,
            "offset": {"type": "integer", "description": "First line to read, from 1"},
            "limit": {"type": "integer", "description": f"Lines to read, at most {READ_LINES}"},
            "pages": {
                "type": "string",
                "description": "PDF pages to see as pictures instead of text, e.g. 3 or 2-4, "
                f"at most {documents.MAX_PAGES}",
            },
        },
        "required": ["path"],
    },
    run=read_file,
    aliases={
        **_PATH_ALIASES,
        "start": "offset",
        "start_line": "offset",
        "line": "offset",
        "lines": "limit",
        "count": "limit",
        "max_lines": "limit",
        "page": "pages",
    },
)

SEARCH_FILES = _tool(
    name="search_files",
    title="Search files",
    description=(
        "Find text in the files of the chat's folder (query), find files by name (glob), or "
        "both. Returns path:line: text for each matching line. The query is a regular "
        "expression, and also finds the text as it is written. Case is ignored unless "
        "case_sensitive is true. Globs work like .gitignore: *.py matches in every folder, "
        "src/**/*.ts only under src. The text of PDF, Word, Excel and PowerPoint files is searched "
        "too; its line numbers are read_file's."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Text or regular expression to find, e.g. stop|cancel",
            },
            "glob": {"type": "string", "description": "Which files, by name, e.g. *.py"},
            "path": {**_PATH, "description": "Search only in this folder or file"},
            "case_sensitive": {"type": "boolean"},
        },
    },
    run=search_files,
    aliases={
        **_PATH_ALIASES,
        "pattern": "query",
        "text": "query",
        "search": "query",
        "q": "query",
        "include": "glob",
        "files": "glob",
        "file_pattern": "glob",
    },
)

WRITE_FILE = _tool(
    name="write_file",
    title="Write file",
    description=(
        "Create a file in the chat's folder, or replace a file's whole text. Folders on the "
        "way are made. To change part of an existing file, use edit_file instead."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": _PATH,
            "content": {"type": "string", "description": "The file's whole text"},
        },
        "required": ["path", "content"],
    },
    run=write_file,
    changes=True,
    all_or_nothing=True,
    timeout=None,  # it may have to wait for the folder, and a change is never cut off
    preview=preview_write,
    aliases={
        **_PATH_ALIASES,
        "text": "content",
        "contents": "content",
        "data": "content",
        "body": "content",
    },
    needs_approval=True,
    always_ask=is_private_change,
)

EDIT_FILE = _tool(
    name="edit_file",
    title="Edit file",
    description=(
        "Change part of a file in the chat's folder: replace old_text with new_text. old_text "
        "must match the file, indentation included, and be found once, so give enough lines "
        "around the change; or set replace_all to change every match (e.g. to rename "
        "something). Read the file first, and copy old_text from it without read_file's line "
        "numbers. Write line breaks as \\n: the file's own line ends are kept. If there's no "
        "exact match, typographic quotes, dashes and spaces, spaces at line ends, and "
        "indentation that is off by the same amount on every line are forgiven. It works on Word "
        "files (.docx) too, and keeps their formatting: give the text as read_file shows it, with "
        "# before headings, - before list items and | cells | of table rows |. A new paragraph "
        "or row is made like the ones around it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": _PATH,
            "old_text": {"type": "string", "description": "The exact text to replace"},
            "new_text": {"type": "string", "description": "The text to put in its place"},
            "replace_all": {"type": "boolean", "description": "Replace every match"},
        },
        "required": ["path", "old_text", "new_text"],
    },
    run=edit_file,
    changes=True,
    all_or_nothing=True,
    timeout=None,  # it may have to wait for the folder, and a change is never cut off
    preview=preview_edit,
    aliases={
        **_PATH_ALIASES,
        "old": "old_text",
        "old_string": "old_text",
        "search": "old_text",
        "find": "old_text",
        "new": "new_text",
        "new_string": "new_text",
        "replace": "new_text",
        "replacement": "new_text",
        "oldstring": "old_text",
        "newstring": "new_text",
        "replaceall": "replace_all",
        "all": "replace_all",
    },
    needs_approval=True,
    always_ask=is_private_change,
)

COPY_FILE = _tool(
    name="copy_file",
    title="Copy file",
    description=(
        "Copy a file as it is: one in the chat's folder, or one attached to the chat (give the "
        "path that came with it). Use it to change an attached file, or to keep the original of "
        "one you change: the copy keeps everything, unlike a file you write again. It never "
        "replaces a file."
    ),
    parameters={
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "The file to copy"},
            "path": {
                "type": "string",
                "description": "Where the copy goes in the chat's folder: a file, or a folder "
                "ending in / to keep the name",
            },
        },
        "required": ["source", "path"],
    },
    run=copy_file,
    changes=True,
    all_or_nothing=True,
    timeout=None,  # it may have to wait for the folder, and a change is never cut off
    preview=preview_copy,
    aliases={
        **dict.fromkeys(("from", "src", "source_path", "from_path"), "source"),
        **dict.fromkeys(
            ("to", "dest", "destination", "dst", "to_path", "destination_path", "new_path"), "path"
        ),
    },
    needs_approval=True,
    always_ask=_asks_copy,
)

TOOLS = [LIST_FILES, READ_FILE, SEARCH_FILES, WRITE_FILE, EDIT_FILE, COPY_FILE]
