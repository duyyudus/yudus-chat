# Backlog

Open work only. Delete an item when it is done; [LOG.md](LOG.md) takes it from there. Check new features against the scope in [BRIEF.md](BRIEF.md#1-scope) first.

## Work in a folder: later

Work in a folder is built (2026-12-21), the preview pane included: how it works is in [BRIEF.md](BRIEF.md), what each step found in [LOG.md](LOG.md).

### If wanted

- **A browser the agent drives** (for computer use): Chromium through Playwright, run by the backend. The pane shows its screen (the DevTools screencast) and sends the user's clicks and keys back, and the agent uses the same browser through tools, so both see one browser. An iframe can't do this: most sites refuse frames and a frame can't be driven. pywebview can't put a second web view inside its window. This brings a large download, so it is chosen when wanted, not bundled.

- **Calculating formulas** in the workbooks `write_workbook` makes. Until Excel or LibreOffice saves such a file, the model and the preview pane see formulas without results, and the model may state a number it worked out in its head: Muse twice said savings of 530 where the file's formula gives 1,530.
- **Changing a workbook in place** (some cells, keeping formatting and charts): `write_workbook` only writes whole files.
- **Slides as they look** in the preview pane, which shows what is on them, not the layout. It would take LibreOffice or a rendering library.
- **Attached documents as files**: only their text is stored, so `run_python` can't open an attached workbook, and an attached scan is refused. In a folder both work.
- **Commands that go on in the background** (`run_command`): dev servers and long builds.

### To decide before building

- What happens to a branch's changes when the user switches to another version of a reply: nothing for now (the files are as they are; the other version's undo button still works). Offer undo on switching?
- Files the model must not touch inside the folder beyond `.git` (written by nothing now): `.env`, keys. Refuse them, or ask every time even when the chat allows writing?
- Should `edit_file` refuse a file the model hasn't read in this reply, or that changed since it read it?

## To verify

Built and covered by tests, with no record of a try against the real thing:

- **LM Studio, Ollama, vLLM**: detection was tested against recorded response shapes only.
- **Think switch** on gpt-oss and Ollama.
- **A remote HTTP MCP server**: only stdio was tried.
- **Exa, and Tavily with a key**: written from their API docs; only their answer to a bad key was seen for real. Tavily without a key was tried.
- **Zooming the desktop window with Ctrl and the wheel**, by hand. The keys work.

## To fix or watch

- **Search engines.** On 2026-12-19 ddgs's DuckDuckGo endpoint, Mojeek and Startpage all answered with a bot check, so tier 1 uses Yahoo and our own DuckDuckGo Lite and Bing engines (`tools/ddgs_engines.py`), with Firefox fingerprints pinned; tier 2 keeps ddgs's engines as fallback. Run `uv run pytest -m live` now and then, and update `ddgs` when engines break. The live test passes as long as one search engine works. Drop `tools/yahoo.py` once ddgs fixes its Yahoo engine (its issues 499, 503 and 506).
- **Log noise on Windows.** Sites that reset connections log harmless `ConnectionResetError`s from asyncio.

## To decide

- **Automatic compaction**: when leaving out tool results isn't enough, the model would summarise the older part (with the files changed, decisions and task list) and go on in the same chat. A card would show the summary, and a summary would belong to its place in the chat, so branches work. Worth it for long jobs nobody watches.
- **The summary for "Continue in a new chat" misses the work**: it reads the text only, not which files were changed, which commands ran, or the task list.
- **JS bundle size**: the main file is about 1.3 MB (Shiki and KaTeX). Loading the Markdown renderer on demand would help if start-up is ever slow.
- **Request log**: the original plan had one line per request and tool call, without message content. It was never built. Worth it only if problems are hard to trace.
- **Long chat lists**: the sidebar renders every chat. Virtualize it if it gets slow.
