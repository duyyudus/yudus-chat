# Backlog

Open work only. Delete an item when it is done; [LOG.md](LOG.md) takes it from there. Check new features against the scope in [BRIEF.md](BRIEF.md#1-scope) first.

## Next: work in a folder

A chat can be given one folder on the computer, and the model works on the files in it: the "co-work" idea from OpenWork, without its cloud, accounts, teams, marketplace or scheduled tasks. It runs in the app's own tool loop (`agent_loop.py`), not in opencode: why is in [BRIEF.md](BRIEF.md#2-architecture). The models it is meant for have long contexts (around 500k tokens), so a long system prompt is fine when it makes the agent better. Build it in this order; each step is useful alone.

1. **A folder per chat.** "Work in folder…" when starting a chat (and in the chat's settings) picks a folder; the header shows it. Without one, nothing changes. Stored on the chat (a migration). `run_python` works in the picked folder instead of the chat's own folder; attachments and tools' images stay in the chat's folder. No settings page.
2. **File tools**, on whenever the chat has a folder: `list_files` (tree, with `.gitignore` respected), `read_file` (line ranges, numbered lines), `search_files` (text or regex, and glob for names), `write_file` and `edit_file` (replace an exact passage). Every path is resolved, links included, and refused if it leads outside the folder. Reading runs by itself; writing asks, with "Always allow in this chat" as for other tools.
3. **An edit tool that forgives.** Local models copy text loosely. Port opencode's approach: try an exact match, then matches that forgive whitespace, indentation and line endings, and fail with a clear message (and the closest passage) when the match is missing or not unique. Copy opencode's tool descriptions and agent system prompt as a starting point, with its MIT notice, and tune them for local models.
4. **Diffs in approvals and cards.** A write waiting for Run shows the diff; the card shows it afterwards, collapsed.
5. **Undo per reply.** Before a tool first changes or deletes a file in a reply, the file as it was is copied under the chat's folder. "Undo this reply's changes" puts them back and deletes files the reply made, after showing which. Warn if a file changed since then outside the app.
6. **Folder context in the prompt.** At the start of a chat with a folder, the system prompt gets the folder's path, a short file tree and any `AGENTS.md`, `CLAUDE.md` or `README` at its top, cut to a set size. This saves several exploring calls.
7. **A task list.** A `todo` tool the model keeps (items with pending / in progress / done), shown pinned above the composer and saved with the reply. It keeps long tasks on track.
8. **Preview pane.** A pane beside the chat that shows a file from the folder: HTML rendered, images, Markdown and text as they are. It opens from a file name in a card or reply, reloads when the file changes, and works the same in the window and in a browser tab. Agent HTML must never run with the app's origin, or its scripts could call `/api` with the user's cookie: serve it in an iframe with `sandbox="allow-scripts"` and no `allow-same-origin` (its origin is then `null`, which `guard.py` refuses), or from a port of its own. Relative links (CSS, scripts, images) must still load from the folder. Keep the pane's frame separate from what it shows, so a browser view can take its place later.

### Later, if wanted

- **A shell tool**: one command at a time in the folder, asking before every run, with output and time limits as for `run_python`. `run_python` covers much of this already.
- **Skills**: Markdown files of instructions in a folder; the model sees their names and descriptions and reads one when it needs it.
- **A browser the agent drives** (for computer use): Chromium through Playwright, run by the backend. The pane shows its screen (the DevTools screencast) and sends the user's clicks and keys back, and the agent uses the same browser through tools, so both see one browser. An iframe can't do this: most sites refuse frames and a frame can't be driven. pywebview can't put a second web view inside its window. This brings a large download, so it is chosen when wanted, not bundled.

### To decide before building

- Can a temporary chat have a folder? The folder's files outlive the chat; the undo copies would have to stay in memory.
- What happens to a branch's changes when the user switches to another version of a reply: nothing (the files are as they are), or offer undo?
- Files the model must not touch even inside the folder (`.git`, `.env`, keys): refuse them, or ask every time?

## To verify

Built and covered by tests, with no record of a try against the real thing:

- **LM Studio, Ollama, vLLM**: detection was tested against recorded response shapes only.
- **Think switch** on gpt-oss and Ollama.
- **A remote HTTP MCP server**: only stdio was tried.
- **Exa, and Tavily with a key**: written from their API docs; only their answer to a bad key was seen for real. Tavily without a key was tried.
- **Save dialogs** in the desktop window, by hand.

## To fix or watch

- **Search engines.** On 2026-12-19 ddgs's DuckDuckGo endpoint, Mojeek and Startpage all answered with a bot check, so tier 1 uses Yahoo and our own DuckDuckGo Lite and Bing engines (`tools/ddgs_engines.py`), with Firefox fingerprints pinned; tier 2 keeps ddgs's engines as fallback. Run `uv run pytest -m live` now and then, and update `ddgs` when engines break. The live test passes as long as one search engine works. Drop `tools/yahoo.py` once ddgs fixes its Yahoo engine (its issues 499, 503 and 506).
- **Log noise on Windows.** Sites that reset connections log harmless `ConnectionResetError`s from asyncio.

## To decide

- **JS bundle size**: the main file is about 1.3 MB (Shiki and KaTeX). Loading the Markdown renderer on demand would help if start-up is ever slow.
- **Request log**: the original plan had one line per request and tool call, without message content. It was never built. Worth it only if problems are hard to trace.
- **Long chat lists**: the sidebar renders every chat. Virtualize it if it gets slow.
