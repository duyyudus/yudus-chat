# Backlog

Open work only. Delete an item when it is done; [LOG.md](LOG.md) takes it from there. Check new features against the scope in [BRIEF.md](BRIEF.md#1-scope) first.

## To verify

Built and covered by tests, with no record of a try against the real thing:

- **LM Studio, Ollama, vLLM**: detection was tested against recorded response shapes only.
- **Think switch** on gpt-oss and Ollama.
- **A remote HTTP MCP server**: only stdio was tried.
- **Extra `run_python` packages**: installing them from Settings.
- **Exa, and Tavily with a key**: written from their API docs; only their answer to a bad key was seen for real. Tavily without a key was tried.
- **Save dialogs** in the desktop window, by hand.

## To fix or watch

- **Search engines.** On 2026-12-19 DuckDuckGo, Mojeek and Startpage all answered with a bot check, so search leans on Yahoo, then on the fallbacks. Run `uv run pytest -m live` now and then, and update `ddgs` when engines break. The live test passes as long as one search engine works. Drop `tools/yahoo.py` once ddgs fixes its Yahoo engine (its issues 499, 503 and 506).
- **Log noise on Windows.** Sites that reset connections log harmless `ConnectionResetError`s from asyncio.

## To decide

- **PDFs in `fetch_page`**: now refused with a message. `pypdf` would do it.
- **JS bundle size**: the main file is about 1.3 MB (Shiki and KaTeX). Loading the Markdown renderer on demand would help if start-up is ever slow.
- **Request log**: the original plan had one line per request and tool call, without message content. It was never built. Worth it only if problems are hard to trace.
- **Long chat lists**: the sidebar renders every chat. Virtualize it if it gets slow.
