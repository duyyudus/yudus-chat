# Backlog

Open work only. Delete an item when it is done; [LOG.md](LOG.md) takes it from there. Check new features against the scope in [BRIEF.md](BRIEF.md#1-scope) first.

## Work in a folder: later

Work in a folder is built (2026-12-21), the preview pane included: how it works is in [BRIEF.md](BRIEF.md), what each step found in [LOG.md](LOG.md).

### If wanted

- **More of the browser**: uploading files to a site, opening pages on the local network, tabs that survive a restart of the app.

- **More of a Word file to change:** headers and footers, notes and comments, new tables and pictures, rows in or out where cells are merged over rows, and changes marked as tracked. Empty table rows aren't in the text the model reads, so it can't take them out.
- **More of a workbook**: pictures, pivot tables, drop-down lists, print settings, a chart's colors and size. The preview pane shows cells' own fonts and colors, but not charts, theme colors, highlighting by value or widths. `read_file` lists charts, but not how cells look.
- **Slides as they look** in the preview pane, which shows what is on them, not the layout. It would take LibreOffice or a rendering library.
- **Files that `run_python` makes in a temporary chat**: they are gone after the run, and the model is told so. Keeping them in memory, up to a size, would let the user download them.
- **Big attached tables**: up to 200,000 characters are sent with every message (a workbook of 9,000 rows is about 100,000 tokens), also when a tool can open the file. The first rows would do then.
- **Commands that go on in the background** (`run_command`): dev servers and long builds.

### To decide before building

- What happens to a branch's changes when the user switches to another version of a reply: nothing for now (the files are as they are; the other version's undo button still works). Offer undo on switching?
- Private files (`.env`, keys) are read without asking, and `run_python` and `run_command` can change them once the chat allows those tools. Ask for these too?

## To verify

Built and covered by tests, with no record of a try against the real thing:

- **LM Studio, Ollama, vLLM**: detection was tested against recorded response shapes only.
- **Think switch** on gpt-oss and Ollama.
- **A remote HTTP MCP server**: only stdio was tried.
- **Exa, and Tavily with a key**: written from their API docs; only their answer to a bad key was seen for real. Tavily without a key was tried.
- **Zooming the desktop window with Ctrl and the wheel**, by hand. The keys work.

## To fix or watch

- **The backend suite is slow, mostly `tests/test_browser.py`** (noted 2026-12-25). Its 138 tests run one after the other, and most start a browser of their own (the `ctx` fixture); four that were timed took 2 to 7 seconds each. First measure how much of that is the browser's start. Then likely `pytest-xdist` with 3 or 4 workers: more load makes tests with time limits fail now and then. One shared browser would need tabs, cookies and downloads reset between tests, one event loop for the file, and still a browser of their own for the tests about restarts, crashes and profiles. `test_local_files_and_servers` failed once while other tests ran, then passed three times; why isn't known.
- **Search engines.** On 2026-12-19 ddgs's DuckDuckGo endpoint, Mojeek and Startpage all answered with a bot check, so tier 1 uses Yahoo and our own DuckDuckGo Lite and Bing engines (`tools/ddgs_engines.py`), with Firefox fingerprints pinned; tier 2 keeps ddgs's engines as fallback. Run `uv run pytest -m live` now and then, and update `ddgs` when engines break. The live test passes as long as one search engine works. Drop `tools/yahoo.py` once ddgs fixes its Yahoo engine (its issues 499, 503 and 506).

## To decide

- **Background and resumable tasks**: the last step of the first reliability review (LOG.md). After a crash the model knows what each call did, and the user can say "go on". Open: whether the app should go on by itself, what it may do then without anyone to ask, and where such tasks are shown.
- **Connect to an MCP server from the chat** (wanted, for later): the user pastes a server's URL, and a tool lets the model connect to it, instead of adding it in Settings first. A card asks "Connect to mcp.exa.ai?", always, and the server's tools are then there in that chat, each call asking as usual. Only addresses the user typed: a page the model reads must not be able to talk it into connecting somewhere. Open: whether the server is kept for other chats (added to Settings), servers that need a key or a sign-in, and that new tools change the prompt in the middle of a chat.
- **Left from the reliability review**: MCP servers that reconnect by themselves, browser tabs that survive a browser crash, a time limit and Stop per helper, the skill version a reply used, a hint when a branch and the folder's files no longer match, and saying that a call waits for another chat's command (it shows as running).
- **The summary for "Continue in a new chat" misses the work**: it reads the text only, not which files were changed, which commands ran, or the task list.
- **JS bundle size**: the main file is about 1.3 MB (Shiki and KaTeX). Loading the Markdown renderer on demand would help if start-up is ever slow.
- **Long chat lists**: the sidebar renders every chat. Virtualize it if it gets slow.
