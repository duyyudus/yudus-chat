"""The preview pane's files: those of a chat's folder, and any other on the computer that the user
opens, served so the app can show them.

`GET /api/chats/{id}/preview?path=` says what a file is (its address, kind, size and time), and
the pane asks again every second or so to see whether it changed. The file itself comes from
`GET /preview/{chat id}/{key}/{path}`, outside `/api` so pages in the folder can link to each
other (`style.css`, `img/logo.png`) as they would on disk.

HTML the model wrote must never run as the app: its scripts could call `/api` with the user's
cookie. So each file is sent with `Content-Security-Policy: sandbox allow-scripts …`, which gives
the page an opaque origin (`null`) even when opened in a tab of its own, and the pane's iframe is
sandboxed the same way. A request from such a page carries `Origin: null`, which `guard.py`
refuses everywhere but here. The key in the address is an HMAC of the chat id with a secret of
this run (the access token when there is one), so only the app, and pages it served, know it;
`guard.py` lets `/preview/` through without the token cookie, which a sandboxed frame doesn't
send.

A page knows the key of its folder, so that key opens nothing outside it. A file elsewhere has a
key of its own (`file_key`), which only `/api` gives out and which opens that file alone. HTML
from elsewhere is shown as text: it isn't run, and couldn't load what it links to.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import mimetypes
import os
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from .. import atomic, document_view, documents
from ..tools.files import Folder, Walk
from ..work_dir import folder_of

router = APIRouter()

PREFIX = "/preview/"
# What a page may do: run scripts, submit forms (a POST to /api carries `Origin: null` and is
# refused), show alerts. Not: same origin, top navigation, popups, downloads.
SANDBOX = "allow-scripts allow-forms allow-modals"
# A file outside the chat's folder may do nothing, also as SVG or XML in a tab of its own.
OUTSIDE_POLICY = "sandbox"

# Windows' registry can map .js to text/plain, which browsers refuse for module scripts.
TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
}
TEXT_TYPES = ("text/", "application/json", "application/javascript", "application/xml")

# Keys pressed in a shown page go to that page. This passes Ctrl+P on to the pane, which opens the
# file picker (PreviewPane.tsx); the page could send the same itself, and nothing more comes of it.
KEYS = (
    "addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&!e.shiftKey&&!e.altKey&&"
    "e.key.toLowerCase()==='p'&&parent!==self&&!e.defaultPrevented){e.preventDefault();"
    "parent.postMessage('yudus:open-file','*')}})"
)
# A sandboxed frame can start loading before it has a size. A map or chart that fits itself to the
# page then comes out wrong, so the page loads again once it has one. Runs before its own scripts.
SIZED = (
    "if(parent!==self&&!innerWidth){const t=setInterval(()=>{"
    "if(innerWidth){clearInterval(t);location.reload()}},30)}"
)
PAGE_START = re.compile(rb"\s*(<!doctype[^>]*>)?\s*(<html(\s[^>]*)?>)?\s*(<head(\s[^>]*)?>)?", re.I)
MAX_HTML = 5_000_000  # a bigger page is sent as it is, without these

# Documents are shown as a page made from them (document_view.py), where only KEYS may run: the
# nonce is new each time, so no script a document brings can have it. Its own address is where a
# PDF's page pictures come from.
VIEW_POLICY = (
    "sandbox allow-scripts; default-src 'none'; script-src 'nonce-{nonce}'; "
    "img-src data: {origin}; style-src 'unsafe-inline'"
)

HTML = {".html", ".htm"}
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp"}
MARKDOWN = {".md", ".markdown"}
MAX_TEXT = 2_000_000  # bytes the pane shows as text or Markdown
UTF16 = (b"\xff\xfe", b"\xfe\xff")  # how a UTF-16 text begins; it has NUL bytes too
MAX_PICKER = 20_000  # files the picker is given


def key(secret: str, chat_id: str, work_dir: str) -> str:
    """Opens the files of a chat's folder, for as long as the chat works in it: after that, the same
    path would be another file."""
    what = f"{chat_id}\n{work_dir}"
    return hmac.new(secret.encode(), what.encode(), hashlib.sha256).hexdigest()[:32]


def file_key(secret: str, chat_id: str, path: str) -> str:
    """Opens one file outside the chat's folder, and no other."""
    what = f"file\n{chat_id}\n{path}"
    raw = what.encode("utf-8", "surrogatepass")
    return hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()[:32]


def _secret(request: Request) -> str:
    return request.app.state.preview_secret


def content_type(path: Path) -> str:
    ext = path.suffix.lower()
    found = TYPES.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if found.startswith(TEXT_TYPES) and "charset" not in found:
        found += "; charset=utf-8"
    return found


def _head(path: Path) -> bytes:
    """How a file begins, or OSError if it can't be read. A program that saves it can have it
    locked for a moment, so that is tried a few times."""
    for left in range(4, -1, -1):
        try:
            with path.open("rb") as f:
                return f.read(8192)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.05)
    raise AssertionError


def _is_binary(head: bytes) -> bool:
    return b"\0" in head and not head.startswith(UTF16)


def kind(path: Path, size: int, head: bytes, outside: bool = False) -> str:
    """How the pane shows a file: html, image, document, markdown, text, or other (not shown).
    `head` is how it begins (`_head`). `outside` the chat's folder, HTML is text."""
    ext = path.suffix.lower()
    if ext in documents.KINDS:
        return "document" if size <= documents.MAX_DOCUMENT_BYTES else "other"
    if ext in HTML:
        return "html" if not outside else "text" if size <= MAX_TEXT else "other"
    if ext in IMAGES:
        return "image"
    if size > MAX_TEXT:
        return "other"
    if ext in MARKDOWN:
        return "markdown"
    ctype = TYPES.get(ext) or mimetypes.guess_type(path.name)[0] or ""
    if ctype.startswith(TEXT_TYPES) or not _is_binary(head):
        return "text"
    return "other"


# What an HTML page is checked against for changes: files beside it and below, this deep / many.
NEAR_DEPTH = 2
NEAR_FILES = 500
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}


def _mark(st: os.stat_result) -> str:
    """Another one when a file is. Its time and size can stay the same when another file takes its
    place, but it is a file of its own on the disk then."""
    return f"{st.st_mtime_ns}-{st.st_size}-{st.st_dev}-{st.st_ino}"


def near(folder: Path, limit: int = NEAR_FILES) -> str:
    """Stands for the files in a folder and its subfolders: their names and what `_mark` says of
    them. So a page reloads when its CSS or scripts change, go or come back. Only the first `limit`
    files count, those beside the page before those below."""
    digest, left = hashlib.sha256(), limit
    level = [str(folder)]
    for _ in range(NEAR_DEPTH + 1):
        below: list[str] = []
        for place in level:
            try:
                entries = sorted(os.scandir(place), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in SKIP_DIRS:
                            below.append(entry.path)
                    elif entry.is_file(follow_symlinks=False) and not atomic.is_temporary(
                        entry.name
                    ):
                        # Not entry.stat(): on Windows that doesn't say which file it is.
                        mark = _mark(os.stat(entry.path, follow_symlinks=False))
                        digest.update(f"{entry.path}\0{mark}\0".encode("utf-8", "surrogatepass"))
                        left -= 1
                except OSError:
                    continue
                if left <= 0:
                    return digest.hexdigest()
        level = below
    return digest.hexdigest()


def _info(path: Path, outside: bool = False) -> tuple[str, int, str]:
    """Kind, size, and a text that is another one when the file is, or one near a page. OSError if
    the file can't be read, whatever its kind."""
    head = _head(path)
    st = path.stat()
    k = kind(path, st.st_size, head, outside)
    return k, st.st_size, _mark(st) + (f"-{near(path.parent)}" if k == "html" else "")


@dataclass(slots=True)
class Found:
    folder: Folder
    path: Path
    outside: bool = False


def _folder(work_dir: str, data_dir: Path | None) -> Folder:
    root = Path(os.path.realpath(work_dir))
    if not root.is_dir():
        raise HTTPException(404, f"The chat's folder {work_dir} isn't there anymore")
    return Folder(root, Path(os.path.realpath(data_dir)) if data_dir else None)


def _named(raw: str) -> str:
    """The path a user or a reply gave, without the quotes around it (Explorer's "Copy as path").
    Only pairs of them: a name can end with an apostrophe."""
    text = raw.strip()
    while len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    try:
        return str(Path(text).expanduser()) if text.startswith("~") else text
    except RuntimeError:  # no such user
        return text


def _resolve(work_dir: str, data_dir: Path | None, name: str, anywhere: bool = False) -> Found:
    """The file `name` is, exactly as given, in the folder (a folder's index.html), or
    HTTPException. With `anywhere`, also one elsewhere on the computer, except in the app's own data
    folder; not for the folder's key, whose pages must not get at other files."""
    folder = _folder(work_dir, data_dir)
    try:
        path = atomic.real_path(folder.root / (name or "."))
        inside = folder.inside(path)
        if not inside and not anywhere:
            raise HTTPException(404, f"{name} is outside the chat's folder")
        if folder.off_limits(path):
            raise HTTPException(404, f"{name} is in the app's own data folder, which is off limits")
        if path.is_dir():
            index = path / "index.html"
            if not inside or not index.is_file():
                raise HTTPException(404, f"{folder.rel(path)} is a folder")
            path = index
        if not path.is_file():
            where = f"{name} isn't in the chat's folder" if inside else f"There's no file {name}"
            raise HTTPException(404, where)
    except (OSError, ValueError):
        raise HTTPException(404, f"{name} can't be opened") from None
    return Found(folder, path, outside=not inside)


@contextmanager
def _reading(name: str) -> Iterator[None]:
    """Says why a file can't be read: another program has it locked, say, or it just went."""
    try:
        yield
    except PermissionError:
        raise HTTPException(
            403, f"{name} can't be read: access is denied, or another program is using it"
        ) from None
    except OSError:
        raise HTTPException(404, f"{name} can't be read") from None


async def _work_dir(request: Request, chat_id: str, wanted: str | None = None) -> str:
    """The folder the chat works in. `wanted`: the one asked about (as `stats.folder` of a reply
    says it); it is an error if that is another one."""
    found = await request.app.state.chats.find(chat_id)
    if found is None:
        raise HTTPException(404, "Chat not found")
    _, chat = found
    try:
        folder = await asyncio.to_thread(folder_of, chat, request.app.state.chats.files)
    except OSError as exc:
        raise HTTPException(404, f"The chat's folder can't be used: {exc}") from None
    if folder is None:
        raise HTTPException(404, "This chat has no folder")
    if wanted is not None and wanted != (chat.work_dir or ""):
        where = wanted or "the chat's own folder"
        raise HTTPException(409, f"This file is in {where}. The chat works in another folder now.")
    return str(folder)


async def _locate(request: Request, work_dir: str, name: str, anywhere: bool = False) -> Found:
    data_dir = request.app.state.data_dir
    return await asyncio.to_thread(_resolve, work_dir, data_dir, name, anywhere)


def list_files(work_dir: str, data_dir: Path | None, limit: int) -> dict[str, Any]:
    """The folder's files, relative, as the file tools list them (no .gitignored files,
    node_modules, venvs or caches), for the pane's file picker."""
    folder = _folder(work_dir, data_dir)
    walk = Walk(folder, folder.root)
    files: list[str] = []
    for path, is_dir in walk:
        if is_dir:
            continue
        if len(files) >= limit:
            return {"files": files, "truncated": True}
        files.append(folder.rel(path))
    return {"files": files, "truncated": walk.truncated}


@router.get("/api/chats/{chat_id}/files")
async def folder_files(request: Request, chat_id: str, folder: str | None = None) -> dict[str, Any]:
    """Every file of the chat's folder the picker can offer (up to MAX_PICKER)."""
    work_dir = await _work_dir(request, chat_id, folder)
    return await asyncio.to_thread(list_files, work_dir, request.app.state.data_dir, MAX_PICKER)


@router.get("/api/chats/{chat_id}/preview")
async def preview_info(
    request: Request, chat_id: str, path: str, folder: str | None = None
) -> dict[str, Any]:
    """What a file is, in the chat's folder or elsewhere on the computer, and where the pane loads
    it from. `folder`: the one the file is in; 409 if the chat works in another one."""
    work_dir = await _work_dir(request, chat_id, folder)
    found = await _locate(request, work_dir, _named(path), anywhere=True)
    rel = found.folder.rel(found.path)  # the full path, if it is outside
    with _reading(rel):
        k, size, version = await asyncio.to_thread(_info, found.path, found.outside)
    if found.outside:
        opens = file_key(_secret(request), chat_id, rel)
    else:
        opens = key(_secret(request), chat_id, work_dir)
    return {
        "path": rel,
        "url": f"{PREFIX}{chat_id}/{opens}/{quote(rel)}",
        "kind": k,
        "size": size,
        "version": version,
    }


@router.get(PREFIX + "{chat_id}/{token}/{path:path}", include_in_schema=False)
async def preview_file(
    request: Request,
    chat_id: str,
    token: str,
    path: str,
    view: bool = False,
    page: int | None = None,
) -> Response:
    """A file as it is; or with `view`, a document as a page; or `page`, a PDF's page as a
    picture."""
    work_dir = await _work_dir(request, chat_id)
    secret, given = _secret(request), token.encode()
    if hmac.compare_digest(given, key(secret, chat_id, work_dir).encode()):
        found = await _locate(request, work_dir, path)
    elif hmac.compare_digest(given, file_key(secret, chat_id, path).encode()):
        found = await _locate(request, work_dir, path, anywhere=True)
        found.outside = True  # also if the chat works in its folder by now: the key is for one file
        if found.path.as_posix() != path:  # a link to another file took its place
            raise HTTPException(404, "Not found")
    else:
        raise HTTPException(404, "Not found")
    origin = f"{request.url.scheme}://{request.url.netloc}" if view or page is not None else None
    # A page the browser goes to, not one a script fetches as data.
    shown = "text/html" in request.headers.get("accept", "")
    with _reading(path):
        return await asyncio.to_thread(_send, found, origin, page, shown)


def _send(found: Found, origin: str | None, page: int | None, shown: bool) -> Response:
    """The answer of `preview_file`: a document as a page if there is an `origin`. OSError if the
    file can't be read."""
    path, head = found.path, _head(found.path)
    size = path.stat().st_size
    k = kind(path, size, head, found.outside)
    if origin is not None:
        if k != "document":
            raise HTTPException(404, "Not a document")
        return _document(path, page, origin)
    html = path.suffix.lower() in HTML
    headers = {
        "Content-Security-Policy": OUTSIDE_POLICY if found.outside else f"sandbox {SANDBOX}",
        "X-Content-Type-Options": "nosniff",
        # Module scripts and fetch() from the sandboxed page are cross-origin requests.
        "Access-Control-Allow-Origin": "*",
        # Links the page follows mustn't carry the key away.
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }
    kind_ = content_type(path)
    if found.outside and (html or k == "text"):
        kind_ = "text/plain; charset=utf-8"  # HTML from elsewhere isn't run in a tab either
    if shown and html and not found.outside and size <= MAX_HTML:
        raw = path.read_bytes()
        if not raw.startswith(UTF16):  # UTF-16 can't be added to like this
            return Response(_with_scripts(raw), media_type=kind_, headers=headers)
    return FileResponse(path, media_type=kind_, headers=headers)


def _with_scripts(raw: bytes) -> bytes:
    bom = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
    start = PAGE_START.match(raw, bom)
    at = start.end() if start else bom
    sized, keys = (f"<script>{s}</script>".encode() for s in (SIZED, KEYS))
    return raw[:at] + sized + raw[at:] + b"\n" + keys


def _document(path: Path, page: int | None, origin: str) -> Response:
    nonce = secrets.token_urlsafe(16)
    headers = {
        "Content-Security-Policy": VIEW_POLICY.format(origin=origin, nonce=nonce),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }
    keys = f'<script nonce="{nonce}">{KEYS}</script>'
    raw = path.read_bytes()
    try:
        if page is None:
            return HTMLResponse(document_view.page(path.name, raw) + keys, headers=headers)
        if documents.kind_of(path) != "pdf":
            raise HTTPException(404, "Not a PDF")
        _, _, [picture] = documents.pdf_pages(raw, str(page))
        return Response(picture, media_type="image/png", headers=headers)
    except documents.DocumentError as exc:
        if page is not None:
            raise HTTPException(404, str(exc)) from None
        return HTMLResponse(document_view.message(f"{exc}.") + keys, headers=headers)
