"""FastAPI app, static SPA mount and the `yudus-chat` command line."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
import secrets
import sys
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from platformdirs import user_data_dir

from . import __version__, build_info, db, mcp_store, settings_store
from .browser import Browsers
from .chat_files import ChatFiles, move_in
from .chat_store import Chats
from .data_lock import DataLock
from .db_backups import Backups
from .generation import Generations
from .guard import AccessGuard, is_loopback
from .routes import backup, browser, chats, endpoints, mcp, preview, settings, skills, tools
from .tools import default_registry, run_command
from .tools.fetch_page import close_client
from .tools.mcp_tools import McpManager

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
TOKEN_ENV = "YUDUS_CHAT_TOKEN"
STATIC_DIR = Path(__file__).parent / "static"


def create_app(
    static_dir: Path | None = STATIC_DIR, data_dir: Path | None = None, token: str | None = None
) -> FastAPI:
    """Build the app. `static_dir` holds the built SPA; None or missing means API only.

    `data_dir` holds the database and the chats' files; None keeps everything in memory (tests).
    `token` is the access token needed beyond loopback (see `guard.py`); None means only
    loopback names are accepted.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        asyncio.get_running_loop().set_exception_handler(_ignore_resets)
        app.state.db = await db.connect(data_dir)
        # No default timeout: each call sets its own (model listing vs. long generations).
        app.state.http = httpx.AsyncClient(timeout=None, follow_redirects=True)
        app.state.models = endpoints.ModelCache()
        backups = Backups(data_dir / db.DB_FILENAME) if data_dir is not None else None
        files = ChatFiles(data_dir) if data_dir is not None else None
        if files:
            await asyncio.to_thread(files.finish_deletes)
            await move_in(app.state.db, files)
        app.state.chats = Chats(app.state.db, backups=backups, files=files)
        if backups:
            backups.start()
        await app.state.chats.saved.forget_events()
        app.state.generations = Generations()
        app.state.browsers = Browsers(data_dir)
        app.state.tools = default_registry()
        app.state.mcp = McpManager(app.state.tools)
        current = await settings_store.get_all(app.state.db)
        # Servers connect in the background; the app is usable meanwhile.
        await app.state.mcp.apply(
            await mcp_store.list_all(app.state.db), bool(current.get("mcp_enabled"))
        )
        # Finding run_command's shell runs it once (about a second for PowerShell): done now,
        # in the background, so the first reply's prompt doesn't wait for it.
        shell = run_command.settings_of(current)["shell"]
        warm = asyncio.create_task(asyncio.to_thread(run_command.find_shell, shell))
        # Asked now, not when Settings opens: by then there may be a newer commit.
        build = asyncio.create_task(asyncio.to_thread(build_info.build))
        try:
            yield
        finally:
            warm.cancel()
            build.cancel()
            await app.state.generations.stop_all()
            await app.state.browsers.close()
            if backups:
                await backups.close()
            await app.state.mcp.close()
            await app.state.http.aclose()
            await close_client()
            await app.state.db.close()

    app = FastAPI(
        title="Yudus Chat",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.data_dir = data_dir
    # Signs the preview pane's addresses (routes/preview.py).
    app.state.preview_secret = token or secrets.token_urlsafe(32)

    api = APIRouter(prefix="/api")

    @api.get("/health")
    async def health() -> dict[str, str | None]:
        build = await asyncio.to_thread(build_info.build)
        return {"status": "ok", "version": __version__, "build": build}

    api.include_router(endpoints.router)
    api.include_router(chats.router)
    api.include_router(settings.router)
    api.include_router(tools.router)
    api.include_router(browser.router)
    api.include_router(skills.router)
    api.include_router(mcp.router)
    api.include_router(backup.router)

    # Last, so it only catches paths no router above matched.
    @api.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def api_not_found(path: str) -> None:
        # Keep unknown /api paths from falling through to the SPA's index.html.
        raise HTTPException(status_code=404, detail="Not found")

    # Before `api`, whose catch-all would take /api/chats/{id}/preview, and before the SPA.
    app.include_router(preview.router)
    app.include_router(api)

    if static_dir is not None and (static_dir / "index.html").is_file():
        _mount_spa(app, static_dir)

    app.add_middleware(AccessGuard, token=token)
    return app


def _ignore_resets(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """On Windows asyncio reports every connection a site drops while it is being closed. The
    browser's sites do that all the time, and it would fill the log."""
    if isinstance(context.get("exception"), ConnectionResetError):
        return
    loop.default_exception_handler(context)


def _mount_spa(app: FastAPI, static_dir: Path) -> None:
    index = static_dir / "index.html"
    root = static_dir.resolve()

    if (static_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        # Serve real files (favicon, fonts…) and fall back to index.html for client routes.
        candidate = (static_dir / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


def _default_data_dir() -> Path:
    return Path(user_data_dir("yudus-chat", appauthor=False))


def _ensure_streams(log_dir: Path) -> None:
    """A windowed build (no console) has no stdout/stderr; send them to a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "yudus-chat.log"
    with contextlib.suppress(OSError):
        if path.stat().st_size > 1_000_000:
            path.replace(path.with_suffix(".log.old"))
    stream = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (lives with the app)
    sys.stdout = sys.stdout or stream
    sys.stderr = sys.stderr or stream


def cli(argv: list[str] | None = None, *, default_app: bool = False) -> None:
    """`yudus-chat` command. `default_app` makes the desktop window the default (`--browser`
    then picks browser mode), for the windowed build."""
    _ensure_streams(_default_data_dir())
    parser = argparse.ArgumentParser(prog="yudus-chat", description=__doc__)
    parser.add_argument(
        "--host", default=DEFAULT_HOST, help=f"bind address (default {DEFAULT_HOST})"
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"port (default {DEFAULT_PORT})"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=_default_data_dir(),
        help="where chats and settings are stored",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--app", action="store_true", default=default_app, help="open in a desktop window"
    )
    mode.add_argument(
        "--browser", action="store_false", dest="app", help="serve for a browser tab (default)"
    )
    parser.add_argument(
        "--open", action="store_true", help="browser mode: open the app in the default browser"
    )
    parser.add_argument(
        "--token",
        default=os.environ.get(TOKEN_ENV),
        help=f"access token, needed when --host isn't loopback (or set {TOKEN_ENV}); "
        "'new' makes a random one",
    )
    parser.add_argument("--debug", action="store_true", help="desktop window: allow DevTools")
    parser.add_argument("--version", action="store_true", help="show the version and build")
    args = parser.parse_args(argv)
    if args.version:  # not argparse's own, which would run git at every start
        print(f"{parser.prog} {build_info.full_version()}")
        return
    token = _check_token(parser, args.host, args.token)

    args.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("yudus_chat").setLevel(logging.INFO)
    if not (STATIC_DIR / "index.html").is_file():
        print("Frontend not built: only the API is served. Run `npm run build` in frontend/.")

    if args.app:
        from . import desktop

        desktop.run(
            lambda: create_app(data_dir=args.data_dir, token=token),
            args.host,
            args.port,
            args.data_dir,
            debug=args.debug,
            token=token,
        )
        return

    host = "127.0.0.1" if args.host in ("", "0.0.0.0", "::") else args.host
    sign_in = f"/?token={token}" if token else ""
    if ":" in host:
        host = f"[{host}]"
    url = f"http://{host}:{args.port}"

    lock = DataLock(args.data_dir)
    if not lock.acquire():
        running = lock.running_url()
        print(f"Yudus Chat is already running on {args.data_dir}", file=sys.stderr)
        if running and args.open:
            import webbrowser

            print(f"Opening {running}", file=sys.stderr)
            webbrowser.open(running)
            return
        where = f"Open {running}, close it" if running else "Close it"
        raise SystemExit(f"{where}, or use another --data-dir.")
    try:
        lock.set_url(url)
        app = create_app(data_dir=args.data_dir, token=token)
        print(f"Yudus Chat running at {url}{sign_in}", flush=True)
        if token and args.host in ("", "0.0.0.0", "::"):
            print("From another device, use this machine's address in place of 127.0.0.1.")
        if args.open:
            import webbrowser

            threading.Timer(1.0, webbrowser.open, [f"{url}{sign_in}"]).start()
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        lock.release()


TOKEN_RE = re.compile(r"[A-Za-z0-9._~-]{16,}")


def _check_token(parser: argparse.ArgumentParser, host: str, token: str | None) -> str | None:
    """A token is required beyond loopback; `new` makes one. Tokens go in a URL and a cookie,
    so they're limited to URL-safe characters."""
    if token == "new":
        return secrets.token_urlsafe(24)
    if token:
        if not TOKEN_RE.fullmatch(token):
            parser.error("--token: use at least 16 letters, digits or . _ ~ -")
        return token
    if not is_loopback(host):
        parser.error(
            f"--host {host} lets other machines connect: set an access token with --token "
            f"(or {TOKEN_ENV}); --token new makes a random one"
        )
    return None


if __name__ == "__main__":
    cli()
