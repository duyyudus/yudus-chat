"""FastAPI app, static SPA mount and the `yudus-chat` command line."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from platformdirs import user_data_dir

from . import __version__, db, mcp_store, settings_store
from .chat_store import Chats
from .generation import Generations
from .routes import backup, chats, endpoints, mcp, settings, tools
from .tools import default_registry
from .tools.fetch_page import close_client
from .tools.mcp_tools import McpManager

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
STATIC_DIR = Path(__file__).parent / "static"


def create_app(static_dir: Path | None = STATIC_DIR, data_dir: Path | None = None) -> FastAPI:
    """Build the app. `static_dir` holds the built SPA; None or missing means API only.

    `data_dir` holds the SQLite database; None keeps everything in memory (tests).
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = await db.connect(data_dir)
        # No default timeout: each call sets its own (model listing vs. long generations).
        app.state.http = httpx.AsyncClient(timeout=None, follow_redirects=True)
        app.state.models = endpoints.ModelCache()
        app.state.chats = Chats(app.state.db)
        app.state.generations = Generations()
        app.state.tools = default_registry()
        app.state.mcp = McpManager(app.state.tools)
        # Servers connect in the background; the app is usable meanwhile.
        await app.state.mcp.apply(
            await mcp_store.list_all(app.state.db),
            bool((await settings_store.get_all(app.state.db)).get("mcp_enabled")),
        )
        try:
            yield
        finally:
            await app.state.generations.stop_all()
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

    api = APIRouter(prefix="/api")

    @api.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    api.include_router(endpoints.router)
    api.include_router(chats.router)
    api.include_router(settings.router)
    api.include_router(tools.router)
    api.include_router(mcp.router)
    api.include_router(backup.router)

    # Last, so it only catches paths no router above matched.
    @api.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def api_not_found(path: str) -> None:
        # Keep unknown /api paths from falling through to the SPA's index.html.
        raise HTTPException(status_code=404, detail="Not found")

    app.include_router(api)

    if static_dir is not None and (static_dir / "index.html").is_file():
        _mount_spa(app, static_dir)

    return app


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


def cli(argv: list[str] | None = None) -> None:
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
        default=Path(user_data_dir("yudus-chat", appauthor=False)),
        help="where chats and settings are stored",
    )
    parser.add_argument(
        "--app", action="store_true", help="open in a desktop window (not yet available)"
    )
    args = parser.parse_args(argv)

    if args.app:
        parser.error("--app (desktop window) arrives in milestone M6; run without it for now")

    args.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(data_dir=args.data_dir)
    if not (STATIC_DIR / "index.html").is_file():
        print("Frontend not built: only the API is served. Run `npm run build` in frontend/.")
    print(f"Yudus Chat running at http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    cli()
