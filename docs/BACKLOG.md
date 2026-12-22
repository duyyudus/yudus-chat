# Backlog

Open work only. Delete an item when it is done; [LOG.md](LOG.md) takes it from there. Check new features against the scope in [BRIEF.md](BRIEF.md#1-scope) first.

## Work in a folder: later

Work in a folder is built (2026-12-21), the preview pane included: how it works is in [BRIEF.md](BRIEF.md), what each step found in [LOG.md](LOG.md).

### If wanted

- **Read-only commands without asking**: let a short list run by themselves (`git status`, `git diff`, `git log`, `ls`), so checking doesn't need a click each time. Needs care: a harmless-looking command can be chained with others.
- **A browser the agent drives** (for computer use): Chromium through Playwright, run by the backend. The pane shows its screen (the DevTools screencast) and sends the user's clicks and keys back, and the agent uses the same browser through tools, so both see one browser. An iframe can't do this: most sites refuse frames and a frame can't be driven. pywebview can't put a second web view inside its window. This brings a large download, so it is chosen when wanted, not bundled.

### To decide before building

- What happens to a branch's changes when the user switches to another version of a reply: nothing for now (the files are as they are; the other version's undo button still works). Offer undo on switching?
- Files the model must not touch inside the folder beyond `.git` (written by nothing now): `.env`, keys. Refuse them, or ask every time even when the chat allows writing?
- Should `edit_file` refuse a file the model hasn't read in this reply, or that changed since it read it?

## Skills: later

Skills are built (2026-12-22), with switches in Settings and per chat: see [BRIEF.md](BRIEF.md). If wanted:

- **Pick a skill yourself**: type `/release-notes` in the message box to have the model use that skill, with a list of the chat's skills while typing. First in line, as smaller local models may not pick the right skill on their own. Until then, asking in words ("use the release-notes skill") does it.
- **Create and edit skills in the app**: today a skill is a folder with a `SKILL.md`, made by hand in the folder Settings shows.
- **Install skills from the internet**: from a Git address or a zip. The model follows what a skill says and may run its scripts, so show the whole content before it is added. Copying the folder in by hand works today.

## To verify

Built and covered by tests, with no record of a try against the real thing:

- **LM Studio, Ollama, vLLM**: detection was tested against recorded response shapes only.
- **Think switch** on gpt-oss and Ollama.
- **A remote HTTP MCP server**: only stdio was tried.
- **Exa, and Tavily with a key**: written from their API docs; only their answer to a bad key was seen for real. Tavily without a key was tried.
- **Skills**: the skill lists in the desktop window.
- **Save dialogs** in the desktop window, by hand.

## To fix or watch

- **Search engines.** On 2026-12-19 ddgs's DuckDuckGo endpoint, Mojeek and Startpage all answered with a bot check, so tier 1 uses Yahoo and our own DuckDuckGo Lite and Bing engines (`tools/ddgs_engines.py`), with Firefox fingerprints pinned; tier 2 keeps ddgs's engines as fallback. Run `uv run pytest -m live` now and then, and update `ddgs` when engines break. The live test passes as long as one search engine works. Drop `tools/yahoo.py` once ddgs fixes its Yahoo engine (its issues 499, 503 and 506).
- **Chat header overflows at 768px with the sidebar open**: the page scrolls sideways by about 100px. Seen while testing the preview pane; it happens without the pane too.
- **Log noise on Windows.** Sites that reset connections log harmless `ConnectionResetError`s from asyncio.

## To decide

- **JS bundle size**: the main file is about 1.3 MB (Shiki and KaTeX). Loading the Markdown renderer on demand would help if start-up is ever slow.
- **Request log**: the original plan had one line per request and tool call, without message content. It was never built. Worth it only if problems are hard to trace.
- **Long chat lists**: the sidebar renders every chat. Virtualize it if it gets slow.
