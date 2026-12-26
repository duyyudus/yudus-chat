# Yudus Chat

A minimal, chat-only web UI for local LLMs served over OpenAI-compatible APIs (llama.cpp, LM Studio, Ollama, vLLM, TabbyAPI…). What it does and how it works: [docs/BRIEF.md](docs/BRIEF.md). Changes: [docs/LOG.md](docs/LOG.md). Open work: [docs/BACKLOG.md](docs/BACKLOG.md).

## Requirements

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Node.js 22+ (build time only)

## Run

Double-click `run.bat` (Windows), or run `./run.sh` (macOS, Linux). It opens the app from the current source code, in its own window (on Linux, in a browser tab), and installs packages when needed. Close the built app first: if it is running, the window connects to it instead.

By hand:

```sh
cd frontend && npm ci && npm run build && cd ..
uv run yudus-chat            # http://127.0.0.1:8765
```

`npm run build` writes the SPA into `backend/yudus_chat/static/`, which the backend serves.

Desktop window instead of a browser tab (pywebview; Edge WebView2 on Windows):

```sh
uv run yudus-chat --app
```

Other options: `--open` (open the browser), `--port`, `--data-dir`, `--host`; `--help` lists them.

Only this machine can connect by default, and only through `127.0.0.1` or `localhost`: other websites open in your browser can't call the app. To use it from other devices, serve on your LAN with an access token:

```
uv run yudus-chat --host 0.0.0.0 --token new
```

`--token new` makes a random token (or pass your own, at least 16 characters, or set `YUDUS_CHAT_TOKEN`). Open the printed `…/?token=…` link once in each browser: it signs that browser in with a cookie. Scripts can send `Authorization: Bearer <token>`.

One app runs per data folder. Starting a second one opens the running app (`--app`, `--open`) or says where it is.

## Database backups

The data folder (`%LOCALAPPDATA%\yudus-chat` on Windows, or `--data-dir`) has a `backups` folder with copies of the database: the last 3 days the app was used, and the last 2 from before a schema upgrade. Chats you delete are deleted from the copies too, so a backup can't bring those back. Like the database itself, the copies hold your saved API keys.

To restore one: close the app, delete `yudus-chat.sqlite3` and any `yudus-chat.sqlite3-wal` / `-shm` next to it, then copy the backup there under the name `yudus-chat.sqlite3`. Attached files, images and files written by Python aren't in these copies: they are in the `chats` folder, one folder per chat, so keep that. These copies are on the same disk; for one elsewhere, use Settings › Appearance & data › Export.

## Build the app

Double-click `build.bat` (Windows), or run `./build.sh` (macOS, Linux). It says at the end whether the build worked, and builds everything into `dist\Yudus Chat\` (PyInstaller, 110–150 MB). Nothing is installed: run it from there, or move the folder anywhere.

On macOS and Linux the programs have no `.exe`, and on Linux only `yudus-chat-browser` is useful: the window isn't supported there.

- `yudus-chat.exe` is the standalone desktop app (its own window); `yudus-chat-browser.exe` serves the app for a browser tab and prints its URL (`--open` opens it, `--help` lists options).
- Chats and settings live in `%LOCALAPPDATA%\yudus-chat`, apart from the app folder, so rebuilding or moving it keeps them.
- The window app writes its log to `%LOCALAPPDATA%\yudus-chat\yudus-chat.log`.
- `run_python` in the built app needs Python 3 or uv installed on the computer (it builds its own venv from one).

## Develop

Double-click `run-dev.bat` (Windows), or run `./run-dev.sh` (macOS, Linux). The app stays open while you edit: frontend changes show at once, and Python changes restart the backend (which stops a reply in progress). `--browser` uses a browser tab instead of the window (always so on Linux).

It uses your real chats and settings, so close the app first. To keep both open, give it its own: `--data-dir .dev-data --port 8770`.

By hand, in two terminals:

```sh
uv run yudus-chat            # backend on :8765
cd frontend && npm run dev   # Vite on :5173, proxies /api to :8765
```

## Checks

```sh
uv run ruff check . && uv run ruff format --check . && uv run pytest -n 4 --dist worksteal
cd frontend && npm run lint && npm run format:check && npm run typecheck && npm test
```

`-n 4` runs the tests in four processes: about 4 minutes instead of 12 for the backend, and 3 for the `e2e` tests below. Don't go higher: with 8, browser tests failed under the load. For a single file or test, leave it out.

Two more, left out of the normal run. Worth doing before a release:

```sh
uv run --group e2e pytest -m e2e -n 4 --dist worksteal   # the built frontend in a real browser (Edge; E2E_BROWSER=chrome)
uv run pytest -m live                                    # web search against the real engines
```
