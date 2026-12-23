# Yudus Chat: brief

What the app is, how it works now, and why. Update it in the same commit as the behaviour it describes. What changed and when is in [LOG.md](LOG.md); what is left to do is in [BACKLOG.md](BACKLOG.md); running, building and checking are in the [README](../README.md).

A minimal UI for local LLMs served over OpenAI-compatible APIs (llama.cpp, LM Studio, Ollama, vLLM, TabbyAPI…). It does chat, tool calling and web search that needs no key. It also works on files in a folder the user picks, and in a browser it shares with the user.

## 1. Scope

**In scope**
- Any number of OpenAI-compatible endpoints, with automatic model detection.
- Streaming chat with Markdown, code highlighting, math and collapsible reasoning.
- Tool calling: web search without an API key (Exa and Tavily as optional fallbacks), a page reader, and (off by default) a Python tool and MCP servers.
- Local chat history: search, rename, pin, branches, temporary chats, deletion that really deletes.
- System prompt and sampling per app, model and chat; image, PDF, Office and text-file attachments.
- A desktop window or a browser tab, from the same code.
- A browser the model and the user share, in a pane beside the chat (§7).
- Work in a folder: a saved chat can be given one folder on the computer. File tools list, read, search, write and edit files only inside it, `run_python` works there (§7), and `run_command` runs shell commands there. A reply's file changes can be undone.

**Non-goals** (these keep it small)
- No memory, personas, knowledge base / RAG or "assistant" features.
- No special code for cloud providers. They work if they speak the OpenAI API.
- No launching, downloading or managing LLM servers.
- No voice, image generation, canvas or plugin marketplace.
- No agents beyond one folder: no background or scheduled tasks, no agents that start other agents, no work across several folders at once.
- No computer use beyond the app's own browser: the model never controls the desktop or the user's own browser.
- No accounts, cloud services or team features: a single-user, local app.

Rule of thumb: if a feature needs its own settings page, it probably doesn't belong. Work in a folder is chosen per chat, not on a settings page.

## 2. Architecture

```
Browser or window (React SPA) ──HTTP/SSE──▶ Python backend (FastAPI) ──HTTP──▶ LLM servers
                                                 │                   └───────▶ Web, MCP servers
                                                 └── SQLite
```

**Why a backend:** search and page fetching can't run in a browser (CORS), many local servers send no CORS headers, and a server-side tool loop is simpler, safer and survives a tab reload. Python, because `ddgs` is a Python library.

| Layer | Choice | Why |
|---|---|---|
| Backend | Python 3.12+, FastAPI, uvicorn | Small, async, good for SSE |
| LLM client | httpx, plain REST | No SDK needed, and it tolerates server quirks |
| Search / pages / PDFs | `ddgs` / `trafilatura` / `pypdf` | Keyless metasearch / clean article text / pure Python |
| Documents | `openpyxl`, `lxml`, `pypdfium2`, `mammoth`, `python-docx`, `markdown-it-py` | Excel / Word and PowerPoint, which are zips of XML / pictures of PDF pages / Word as HTML for the preview / making Word files / reading the Markdown for them |
| Storage | SQLite through `aiosqlite` | Nothing to set up |
| Frontend | React 19, Vite, TypeScript, Tailwind v4 | Streaming Markdown and a lot of UI state; Node only at build time |
| Markdown | `streamdown` (Shiki, KaTeX) | Copes with half-finished code fences while streaming |
| State | zustand, TanStack Query | Small |
| Browser for the model | An installed Chrome or Edge, over the DevTools protocol (`websockets`) | Nothing to download: Edge comes with Windows. Playwright would add its own driver and a browser |
| Desktop | pywebview (Edge WebView2 on Windows) | A native window without bundling Chromium |
| MCP | the official `mcp` SDK | stdio and streamable HTTP built in |

Deliberately not used: `assistant-ui` (far more than needed), LangChain or any agent framework, an ORM.

Also not used: opencode (or OpenWork, which is built on it) as the engine for working in a folder. It would bring a second tool loop, a second history next to the message tree (branches and regenerate), its own approvals, and a Node or Bun program in the build. Instead the app's own loop gets file tools, and takes what makes opencode's agent work well, which is MIT-licensed: its system prompt, its tool descriptions and the way its edit tool matches text. Keep its licence notice with anything copied.

The frontend talks to the backend over HTTP and SSE, and a WebSocket for the browser pane only. pywebview's JS bridge is used just for what a page can't do (§9), so browser mode stays the same app.

### Where things are

```
backend/yudus_chat/
  main.py             app, SPA mount, command line
  desktop.py          window, BackendKeeper
  guard.py            who may connect
  db.py               schema and migrations        db_backups.py, data_lock.py
  chat_store.py       chats: SQLite (saved) and in memory (temporary), one interface
  *_store.py          endpoints, models, MCP servers, settings
  generation.py       running replies, request building, titles
  agent_loop.py       model ↔ tools loop, approvals
  lifecycle.py        the phases of a reply, and its log
  context_fit.py      leaving out old tool results before the context is full
  compact.py          a summary in place of older messages, when that isn't enough
  settle.py           work in threads that Stop waits for
  workspace.py        which chat may change a folder now
  atomic.py           replacing a file in one step
  work_dir.py         which folder a chat works in, checking a picked one
  side.py, summary.py side questions, "Continue in a new chat"
  llm/                client (streaming), discovery (models), reasoning (<think>)
  folder_prompt.py    the system prompt for a chat in a folder
  folder_context.py   the folder's file tree and instruction files, for that prompt
  tools/              registry, web_search, fetch_page, run_python, run_command, draw, files, todo, mcp_tools
  routes/             the HTTP API; preview.py serves the folder's files to the preview pane
frontend/src/
  app/                shell, shortcuts, appearance
  features/           chat, composer, sidebar, settings, preview
  lib/                API, SSE, citations, files, desktop bridge…
packaging/            PyInstaller spec, icon         scripts/dev.py   dev mode
docs/mockup/          the original design            tests/           pytest
```

## 3. Data

The schema is in `db.py` (`MIGRATIONS`, versioned by `PRAGMA user_version`; append only, never edit a shipped one). Tables: `endpoints`, `model_overrides`, `chats`, `messages`, `messages_fts` (search), `attachments`, `settings`, `mcp_servers`.

- **Messages are a tree.** The conversation is the path from the root to `chats.active_leaf_id`. Regenerate adds a sibling reply, editing adds a sibling user message, and `‹ n / m ›` changes the active leaf.
- **A reply is one assistant message**, however many tool rounds it takes. Each round that ended in tool calls is kept in `tool_calls_json` as `{content, reasoning, think_ms, calls}`; the last round's text is the message's content. Going back to the model, rounds become `assistant(tool_calls)` + `tool` messages. This keeps the tree and regenerate simple.
- **Chat folders** (`chat_files.py`). Each saved chat has `<data dir>/chats/<chat id>`: `uploads/` (attached files, under their own names; a document itself, and its text as `name.pdf.txt`), `tool-images/` (images tools returned), `checkpoints/` (files as they were before a reply changed them, for undo), `folder-context.json` (the folder's context for the prompt) and `workspace/`, the chat's own working folder. Files `run_python` wrote before there was a workspace are moved into it when it is made. The database has the names. Only made when there is something to put in it. Files from before this are moved out of the database at startup, each written before its row changes.
- **Working folder** (`chats.work_dir`, `work_dir.py`): the absolute, resolved path of a folder the user picked for the chat, or null: then it works in its own `workspace/`, with the same tools. Saved chats only: a temporary or side chat can't have one, since nothing of them is meant to stay on disk. A path must be a folder that exists and isn't in the data folder. It is in an export but not taken from an import, since a backup could come from anywhere.
- **Per-browser choices** (theme, reply font and size, notifications, last model) live in the browser's localStorage, not in the database. The theme is applied before the first paint.

### Temporary chats
Kept in memory only, files included, never in SQLite, a folder or the logs. Gone when left, when the tab closes, when the app restarts, or after 2 hours idle. Everything else works the same. They get no model-written title. "Keep this chat" saves one. Leaving one with messages asks first (can be turned off).

Keeping one can be asked for again. After a 4xx or a 507 ("nothing was saved") it isn't saved; any other error may have come after it was. While it is moved, whoever asks for the chat waits, and what was begun before that looks up again where the chat is. If the answer is lost, or doesn't tell, the tab doesn't know which it is. It asks again until it gets an answer, says that the chat may have been saved, sends nothing in it, and doesn't offer to delete it.

### Deleting
One chat, several (select mode: checkboxes, Shift for a range, Ctrl+click to enter, Select all = all search matches) or all (type to confirm). Each is one transaction (chat, branches, search index), then the chat's folder goes. A folder that is in use gets a `.deleted` marker and is deleted at the next start; folders are never deleted just for being unknown to the database, since it may be the database that is wrong. Deleted means gone: `PRAGMA secure_delete` and FTS5 `secure-delete` overwrite the text, and it is deleted from the database copies too.

### Database copies and the data folder
- `<data dir>/backups`: one copy before a schema upgrade (last 2 kept) and one per day of use (last 3), checked before older ones go. A database with no chats isn't copied, so a lost one can't push out good copies. A copy that can't be cleaned of a deleted chat is removed. Chat folders aren't copied: a restored database uses the ones that are there.
- One app per data folder: an OS lock on `app.lock`, dropped when the process ends, even in a crash. The file says where the running app is.

### Export and import
One JSON file: settings, endpoints, model overrides, MCP servers, saved chats with attachments and tools' images, but not the files `run_python` wrote. Secrets are left out (API keys, and env / header values, whose names are kept). Import only adds: chats whose id exists are skipped, endpoints are matched by base URL, MCP servers by name.

## 4. API

JSON under `/api`; the generated reference is at `/api/docs`.

| Path | Purpose |
|---|---|
| `GET /health` | Status and version |
| `POST /folders/check` | `{path}` → the folder as a chat would store it, or 422 saying why not |
| `GET/POST /endpoints`, `PATCH/DELETE /endpoints/{id}` | Endpoints. The API key is never returned (`has_api_key`) |
| `POST /endpoints/{id}/test`, `POST /endpoints/scan` | Latency and model count; probe localhost's usual ports |
| `GET /models?refresh=1`, `PUT /models/{endpoint_id}/{model_id}` | Models with overrides merged (cached 60 s); save an override |
| `GET /chats?q=`, `POST /chats` | List / search saved chats (with `generating`, `needs_approval`); create (`temporary`, `side`; `new_id`: the id it gets) |
| `GET/PATCH/DELETE /chats/{id}` | Read with its message tree, update (`work_dir`: null or "" for none; `ask_tools`: tools to take off `allow_tools`, however that is by then), delete. `generating_id` is the reply being written, `generating_for` the `new_id` it was sent for; `preparing`: one is about to be |
| `POST /chats/{id}/keep`, `DELETE /chats/{id}/temporary` | Save a temporary chat (`attempt`: which try it is; one that comes after a later one gets 409); delete it when it is left (does nothing to a chat that is saved by then) |
| `POST /chats/delete`, `DELETE /chats` | Delete several chats; delete all |
| `POST /chats/{id}/messages`, `POST /chats/{id}/regenerate` | **SSE**: send / write another version (`once`: another model for this reply only) |
| `GET /chats/{id}/stream`, `POST /chats/{id}/stop` | **SSE**: re-attach to a running reply, from its start (204 if none); cancel it (`{message_id}`: only that reply): `{stopped, stopping}`, where `stopping` means that a change is still being finished |
| `POST /chats/{id}/tool-approval` | `{call_id, message_id, approval_id, approve, always?, answer?}`: 409 if the call has been asked about again since |
| `GET /chats/{id}/files` | The folder's files for the preview's file picker (`files`, relative; `truncated` past 20,000), skipping what the file tools skip |
| `GET /chats/{id}/preview?path=` | A file of the chat's folder for the preview pane: `path`, `url`, `kind` (html, image, document, markdown, text, other), `size`, `mtime` |
| `POST /chats/{id}/withdraw` | What became of something sent as `message_id` (its `new_id`) whose answer was lost: `here`, `preparing`, or `withdrawn`: it wasn't taken and won't be if it still comes (kept in the table `withdrawn` as long as the chat) |
| `GET/POST /chats/{id}/messages/{message_id}/undo` | What undoing a reply's file changes does (`replies`, `files`, `token`); do it (`{token, keep}`: that plan, for the files as they were then, or 409) |
| `GET /chats/{id}/messages/{message_id}/run` | What a reply did and when, without content: its phases, requests and tool calls |
| `POST /chats/{id}/attachments`, `GET …/{attachment_id}` | Upload (base64 JSON), then send by id; serve a file |
| `GET /chats/{id}/made-files?path=` | A file made in the chat's own workspace |
| `GET /chats/{id}/tool-images/{file}` | An image a tool returned |
| `POST /document-text` | The text of a PDF, Word, Excel or PowerPoint file (name and base64 JSON), and whether it is a scan: the composer shows its size and problems before the file is uploaded |
| `POST /chats/{id}/summary` | Summary for "Continue in a new chat" |
| `GET/PUT /settings` | App-wide defaults (`settings_store.py`) |
| `GET/PUT /settings/search-keys` | Exa and Tavily keys. Only says which are set |
| `GET /tools`, `GET/POST /tools/run_python/env` | Available tools; run_python's venv (`reset: true` deletes it first) |
| `GET /tools/run_command/shells` | The OS, and the shell each choice of `run_command` runs (`git_bash`: null if not installed) |
| `GET/POST /mcp-servers`, `PATCH/DELETE …/{id}`, `POST …/{id}/restart`, `POST …/import` | MCP servers |
| `GET /export`, `POST /import` | JSON backup |

### Reply events

```
user_message     the saved message                                  # send only
message_start    {message_id, parent_id, model, created_at}         # once per reply
prompt_progress  {processed, total}                                 # llama.cpp, TabbyAPI
reasoning_delta  {text}
content_delta    {text}
tool_call        {round, call_id, name, arguments, think_ms}        # complete arguments
tool_status      {call_id, status: queued | running | needs_approval, approval_id?, always_id?, arguments?, meta?, started_at?}
tool_progress    {call_id, meta}   (what a helper has done so far)
tool_result      {call_id, ok, status, summary, meta, duration_ms, cached}
usage            {prompt_tokens, completion_tokens, tok_per_s, context_tokens}
context_trimmed  {count}
compacting       {}                                                 # summing up older messages
compacted        {summary}                                          # null: it didn't work
stopping         {}                                                 # done follows
done             {finish_reason, think_ms}                          # "cancelled" after /stop
error            {message}
title            {chat_id, title}                                   # may follow done
```

Replies run as background tasks, at most one per chat, not inside the request: closing the tab doesn't stop them. A tab that attaches late, or falls far behind, gets the reply so far in a few events.

**The life of a reply** (`lifecycle.py`): preparing → generating ⇄ executing ⇄ waiting → finalizing → completed or failed; from any of them stopping → stopped. Sending, regenerating, undo and deleting claim the chat first, so of two at once one gets 409. The title is written after the reply is over, and gives way to the next message. Stop names the reply it is for, so a late request can't stop the next one. The backend also knows a reply by what was sent for it, from when that comes in, so Stop goes out at once, by that if the reply has no name yet. What is still being prepared then doesn't begin, also if it is sent again. If Stop gets no answer within 15 seconds, or three times in a row while the backend is finishing something, the message box says that it isn't confirmed, and it can be pressed again. If the stream doesn't end soon after the backend says that the reply is over, the tab gives up on it and loads the chat. The chat says which reply is being written (`generating_id`), and a tab attaches to that one only; if it is over by then, or the stream breaks off before `done` or `error`, the tab loads the chat again and goes on following the reply if it is still written (three times in a row at most, unless it got further than ever; then the message has a "Check again"). What is on screen stays until the new stream has got as far. The tab picks the id of what it sends (`new_id`). If the answer is lost, it asks the backend what became of that id (`withdraw`), and until it knows that and has the reply, nothing is sent on top of it: the next message goes back to the message box. That goes for the chat, not only for what is on screen: after leaving and coming back too, until what was sent before is refused, or loaded with its reply. The message box says that it is still checking. While a reply is being prepared the chat says so (`preparing`), whoever sent for it; until that is over the tab sends nothing either, and loads the chat again every half second. A message whose chat was left comes back to the message box only once the backend has said that it won't take it, and stays in a queue until the message box has it; each comes back once at most. The backend refuses an id it has already, in whichever chat. A 409 alone doesn't say whether that is why, so the tab asks (`withdraw`) before it gives the message back. What is sent without an id gets one before it is prepared. Everything written to the database goes through `writing` (`db.py`), one at a time and whole or not at all, since the app shares one connection. Reads wait for that too (`reading`), or a reply could go by settings that are then taken back; it reads all its settings at one moment. Which branch is shown is saved with the newest message the tab knew (`newest_id`), and doesn't count if there is a newer one. If the backend doesn't answer, the reply is still followed and the message box says the stop isn't confirmed.

**Stop** saves the partial reply. A reply counts as stopped only when nothing of it can still change a file: a write under way is finished and recorded, programs are killed. Until then the reply is `stopping` and the chat takes no new message.

**Tool calls** are saved with their status before and after each call that can change something. So when the app dies, the reply reads back as interrupted, with calls that are done, never ran (`cancelled`), or were running (`unknown`: they may have done all or part of their work). A call that timed out or lost its connection after it began is `unknown` too, unless its tool can't have changed anything or works whole or not at all. The model is told which, and an `unknown` call always asks before it is made again, later in the same reply or on any branch of the chat: what it did is there whichever version of a message is shown. Only a call the user allowed knowing of the first (`confirmed`) settles it. Identical calls that change something run one after the other, and never reuse an earlier result. For `browser_act`, which can split the same steps up in many ways, any call but those that only move about warns, and the card names the steps nobody knows the outcome of. Such a step is settled when the same one on the same page is allowed and works, or when the user ticks "I've checked" and runs the call; another step says nothing about it. Otherwise "the same call" means the same tool and arguments; the model could still do the same thing in other words.

The log of each reply (`run_events`: phases, requests, tool calls, times; no content) is kept for 90 days.

## 5. Endpoints and models

- A base URL with no path gets `/v1`. An endpoint with an empty name is named after its server and address, and follows both.
- `GET {base}/models` gives the ids. The rest comes from the server's own API:

| Server | Asked | Gives |
|---|---|---|
| llama.cpp | `/props` (per model in router mode) | context per slot, vision, tools, reasoning |
| LM Studio | `/api/v0/models` | type, context, tool use, load state |
| Ollama | `/api/version`, `/api/show` per model | context (`num_ctx` first), capabilities |
| vLLM | nothing more | `max_model_len` is in `/models` |
| TabbyAPI | `/props`; known by `owned_by: "tabbyAPI"` | as llama.cpp; a null `meta.n_ctx` means not loaded |

- `kind: auto` starts from the `owned_by` hint or the last answer, then tries llama.cpp, LM Studio and Ollama. A fixed kind asks only that server; `generic` asks nothing.
- Embedding, rerank and speech models are hidden, by type or by name.
- **Overrides** per model: hidden, context length, capabilities, sampling, `extra_body` (can't replace `model`, `messages`, `tools`…), text tool calls and extra instructions (added to the system prompt). Sampling layers: app < model < chat.
- Unknown tool support counts as on, since most current local models have it. A model marked "no tools" gets none.

## 6. Writing a reply

1. **Request:** the system prompt (`{date}` filled in), plus the date and short notes on citing and untrusted web text when tools are on, then the active path. A reply that failed before any tool ran is left out; one that failed, was stopped or was interrupted later keeps its tool rounds, with a note, since files it changed stay changed. Images go only to vision models; others get a note. Text files go inline as `<file name="…">`, cut at 200,000 characters.
2. **Stream:** `reasoning_content`, `reasoning` and `<think>` tags become reasoning. Tool calls are put together from deltas.
3. **Tools:** a round's calls run in parallel, then the loop goes on. After **max tool rounds** (8; 100 in a chat with a folder, a setting of its own) the model gets `tool_choice: "none"` and a note saying why, and must answer with what is done and what is left. The reply is saved when a round's calls start and end, so closing the app loses at most the text being written.
4. **Title:** the first message is a provisional title; after the first reply the model writes a 2–6 word one, unless the chat was renamed, is temporary, or the setting is off.

**Loose arguments.** Local models are careless, so broken JSON is repaired, aliases are mapped (`q` → `query`) and types coerced. `"true"` / `"false"` become booleans. An identical call within a reply reuses the first result, except for the file tools, whose results change as files do. Any failure goes back to the model as the tool's result and never ends the reply. Calls written as `<tool_call>{json}</tool_call>` text are read only if turned on (app-wide or per model).

**Optional fields.** If the server answers 400 / 422 before streaming, the request is sent again without the think and progress fields.

**Think (auto / on / off), per chat.** Auto sends nothing. gpt-oss gets `reasoning_effort` high / low (it can't be switched off), Ollama `reasoning_effort` high / none, the others `chat_template_kwargs.enable_thinking`.

**Timeouts.** Local servers are slow to start (loading, long prompts) and then steady, so there are two limits per model request: until the first token (600 s) and between chunks (180 s). Both are settings. What streamed before a stall is kept.

**Waiting.** After 3 s the reply shows how long it has waited, after 20 s a note that the server may be loading the model. llama.cpp and TabbyAPI report how much of the prompt they have read (`return_progress`); each report restarts the first-token limit.

### Long conversations
- The header shows used / total context: amber from 70 %, red from 90 %. From 85 % a bar offers Continue in a new chat and New chat.
- **Making room** (`context_fit.py`). When a request would fill 80 % of the context, the oldest tool results are replaced by a short note until it is down to 60 %. That much at once, so the server doesn't have to read a changed prompt again at every step. The note tells the model not to quote the result from memory but to call the tool again. With the result of an old `write_file`, `edit_file` or `write_workbook` goes the long text (or the rows) in its call, since the file has it. Messages, the model's text and its other calls stay, as do short results, loaded skills, the user's answers to questions, helpers' reports and the results being answered. The model could copy the note for left-out text into a file, so these tools refuse a text that has it.
  - The folder prompt tells the model that results and old edits' texts go, so it writes down what it needs from them.
  - What is left out stays out in later replies. Each reply saves how many of the conversation's first results are left out (`left_out` in its stats), so every branch has its own number. The reply that left them out says how many.
  - Sizes are estimated from characters, with the ratio learned from the server's token counts. A context size that isn't known, or is wrong, only shows when the server refuses the request.
  - Instructions of a subfolder that were left out come again with the next `read_file` there.
- **Summing up** (`compact.py`). When the request still fills 90 % after that, the model writes notes on everything before the message being answered, and on the reply's own older rounds except the last two. A conversation that long is read in parts (up to 8, each with the notes so far), so nothing said is skipped; only long tool results are shortened. If the user later undoes changes the notes tell of, the model is told so right after them. The app adds what it knows for certain: the user's messages, files changed, the task list, calls with an unknown outcome. From then on this goes to the model instead. It is saved with the reply (`stats.compaction`), so it holds for the branches with that reply, and the chat keeps and shows every message. The reply has a line that opens to show the summary.
- **Context full** is recognised from the server's error. More is left out and the request is sent again, until it fits or nothing is left to leave out; then older messages are summed up, and if that fails too, the reply fails, with the token counts when known. Ollama cuts the prompt itself and says nothing, so there it depends on the detected context size being the real one (it can be set per model).
- **Continue in a new chat:** the model summarises the active branch and the summary goes into a new chat's message box to edit. Nothing is sent and the old chat doesn't change. The transcript has no tool results, reasoning or file contents, long messages are cut in the middle (the question is usually at either end), and it is shrunk and sent again if it doesn't fit. If the answer is empty (a model that thinks even when told not to), it is asked once more with room to think.
- Automatic compaction in place was left out: it gets tangled with branches and regenerate, is slow at the worst moment, and hides what the model is told.

### Side questions
Select text, then "Ask side question": a movable popup with a chat of its own. It is a temporary chat with `Chat.side` set, so everything in it is the same code as the main chat (`Thread.tsx`, one store per chat). The model gets the main chat up to the selected message, then the side chat with the passage; the main chat never changes. One per chat. It lasts until its popup is closed, the chat is deleted or the page reloads, and doesn't expire when idle.

## 7. Tools

Plain OpenAI function definitions in a registry (`tools/registry.py`). Results are cut at 12,000 characters (setting), except the file tools', which keep to limits of their own. Tools are switched app-wide in Settings and per chat in the composer.

**Approval.** A tool that asks pauses its call (`needs_approval`) until Run or Skip; other calls keep going, and its time limit starts after the answer. The answer holds for what the card showed: if the file has changed so that the call would now do something else, nothing is done and it asks again. Each time it asks is a question of its own (`approval_id`), and an answer counts only for the question it names, so a late click can't approve a diff nobody has seen. What it holds for (`Preview.approves`): a change of a file, for that version of the file; only the reply's own other edits may come in between, since where the place is after them is known. Steps in the browser, for that page of that tab and for the things as they were shown (what they say, where they lead, and the item they are part of, which the card names: "Remove (in “Tea”)"), checked again right before each step. If the page's address changes on the way, also within one document as single-page sites do, the steps left aren't done. If a step changes the item a later one is for, the later one isn't done, and the model has to ask for it anew. For a list to choose from, the card shows the option that is meant now, and only that one (its label and value) is chosen; if a step before it has yet to bring the option, only one of just the name shown. Copying a file, for its content (a hash), which is compared with what was copied before that gets its name. "Always allow in this chat" is stored per chat and can be revoked in the chat's settings. A tool can have a `preview` that works out what the call would do without doing it; it runs before the question, its result goes with it (`tool_status.meta`) for the card, and if it fails the call fails at once, without asking. Search, page reading and reading files run by themselves; `run_python`, `run_command` (except git commands that only read, §run_command), writing files and MCP tools ask by default. What runs without asking in a chat (`allow_tools`) is changed and handed to a reply under one lock (`Generations.permissions`): a reply takes over what is saved when it begins, a permission taken back stops counting before that is saved, and a new one counts only once it is. One whose taking back couldn't be saved goes on asking in that reply, whatever else is allowed. The chat settings only say which tool should ask again, never the whole list, which another window may have changed. A tool stays on that list on screen until taking it back is confirmed; if a change fails or gets no answer for 15 seconds, the tab looks up what is saved. While "Always allow" is being saved nothing else can answer the call; if the reply is stopped meanwhile, the call doesn't run but the permission holds. If "Always allow" can't be saved, the call goes on waiting and its card says so. From when "Always allow" is sent until it is known what became of it, the tool is listed in the chat's settings as "maybe". Reading a chat waits for a permission that is being saved. Setting a tool to ask again also cancels every "Always allow" from before that, even one still on its way: the open questions about the tool get a new `always_id` (`tool_status`), which the next one has to name. Run and Skip go on naming the question only.

**What the tab knows of permissions** (`features/chat/permissions.ts`). Requests, their answers and a reply's events can come late, twice, in another order or never, and a stream that is followed again begins with what is long over. So the tab never concludes anything from when something came. Whatever the backend says of a chat's settings (loading it, changing it, keeping it, "Always allow") is taken under the lock above and says when it was so (`as_of`: `{run, n}`; the higher `n` is newer, and a restart is another `run`) and which questions were open then (`asking`: `[{id, always_id}]`). The rules:

1. Of two such answers the newer one is right, whichever came last.
2. A tool that runs without asking, or may because of an "Always allow" that is still on its way, can always be seen and taken back in the chat's settings. An "Always allow" is settled only by an answer that was asked for after it was sent and doesn't have its `always_id` open any more; events only make the tab ask.
3. After Run, Skip, "Always allow" or an answer to the model's question the card says "Sending your answer…" until the reply goes on. If the request fails or takes 15 seconds, the tab asks what is so. If the question is still open, the buttons are back, with the reason; the tab never sends an answer again by itself.

`permissions.test.ts` checks these rules after each step of 1000 random but repeatable orders of clicks, lost and late requests, broken streams, leaving and coming back, and files that change (`VITE_ORDERS=9000 npx vitest run permissions` for more). A change to how permissions work should add what is new to that test.

**Sending and keeping, in any order.** `delivery.test.ts` checks these rules in the same way, with 500 orders of sending, Stop, keeping, going to other chats, lost and late requests and broken streams:

1. What the user sent is in a chat once, or it is back in the message box or on screen as not sent, once. If a chat is left with a message on screen that wasn't sent, its text is in the message box when the user is back. Only what is in a temporary chat may be gone once that is left.
2. A message follows the one before it: a chat in which nobody edits has no branches. For that the tab gives each message and each new chat its id (`new_id`), so it knows them if it sees them before it has an answer, and holds a message back while one before it is on its way.
3. A chat that is saved is never shown as one that will be deleted, and nothing is sent in a chat while it isn't known whether it was saved. Each try to keep a chat has a number, and the backend leaves out one that comes after a later one.
4. The user is never stuck: Stop works from the moment a message is sent, also while its chat is made or files are uploaded (at most 15 seconds, and 2 minutes a file).

### web_search
- Each engine is asked separately, in two tiers of 7 s: `duckduckgo_lite, yahoo, bing`, then `duckduckgo, mojeek, startpage` if there are too few results, with Yahoo asked again if it was empty. Merged without duplicates, cached 10 minutes.
- With fewer than 3 results, the fallbacks follow. First Exa, only if the user has set a key, then Tavily, with the user's key or else its free keyless access, which has a tight limit per IP address. They cost credits, so one at a time (`tools/search_apis.py`). Last Wikipedia and Grokipedia, since full-text Wikipedia finds something loosely related for nearly anything. The search card says when a service fails although it has a key.
- Wikipedia refuses clients that don't identify themselves, so the app sends its name and repository address there.
- Engines refuse scripts at times. The app doesn't try to get around that. When nothing comes back, the model is told to say search isn't working, not to answer as if it had searched.
- Yahoo, DuckDuckGo Lite and Bing are read by our own engines (`tools/yahoo.py`, `tools/ddgs_engines.py`): ddgs misses one of Yahoo's two page layouts, runs results together and lets ads through; its DuckDuckGo engine asks the HTML endpoint, which answers scripts with a bot check, while the Lite endpoint works; and ddgs disables Bing. The Lite and Bing engines pin Firefox's fingerprint: ddgs picks one at random, and Chrome and Edge get the challenge.
- Brave is left out: ddgs returns its results as cloaked links.
- Results are numbered **across the conversation**, so `[n]` always means one source and follow-ups can cite earlier searches.

### fetch_page
- HTML as Markdown through trafilatura, with a plain-text fallback; text, JSON and XML as they are. 15 s, 5 MB and 5 redirects at most, in pages of up to 12,000 characters, cached 10 minutes.
- PDFs through pypdf, text only, with a `[PDF page n of m]` line before each page. Over 20 MB is refused; after 15 s of reading the model gets the pages read so far and is told so. Scans (no OCR), password-protected and damaged files give a clear message.
- **SSRF guard** in the connection layer: every connection, redirects included, resolves the host, refuses any non-public address and connects to the address it checked. A prompt-injected page can't make the model probe the LAN, and DNS rebinding can't slip through.
- It sends browser headers first. If the site answers 401, 403 or 429, it asks once more as Firefox (TLS and HTTP/2 fingerprint included) through a local proxy that keeps the SSRF guard. If that is refused too (401, 403), the model is told to open the page in the browser; without one (a side chat, or the browser turned off), and after a 429, to use another source.

### run_python
- **Not a sandbox:** it runs with the user's rights, so it is off by default and asks before every run.
- Its own venv (`<data dir>/python-env`, made on first use), none of the app's environment, a time limit of 30 min (setting, up to a day) and 20,000 characters per output stream. The last expression is printed, as in the REPL. Stop kills the process tree. The limit is only there for code that hangs; after it, the model still gets what was printed.
- It works in the chat's working folder, picked or its own, which is first on `sys.path`, as with plain `python`, so code can import the folder's own modules (`-I` would leave it off). Files stay for later runs. One run at a time per folder. If the working folder is gone, it says so instead of running.
- Images are looked for in the working directory before and after the run; folders starting with `.` or `_`, `node_modules` and venvs are skipped, and the search stops after 20,000 files. Its home and temp folders are new each time and deleted. In a temporary chat the working folder is too, with the attachments copied in.
- **Files it makes.** In a chat's own workspace, other files a run made or changed (up to 20), and those the file tools wrote, are shown below the card with Open (the preview pane) and Download buttons, as they are now: a later run may have changed them. They are deleted with the chat. In a picked folder they are in the user's reach already. In a temporary chat they are gone after the run, and the model is told.
- **Images:** matplotlib figures, and image files the snippet writes or changes in its folder, are kept with the call (`meta.images`, at most 8 of 3 MB) and shown below its card. `plt.show()` is replaced, since there is no window to show; figures never shown are picked up at the end. The model is told their names, and one that sees images gets the first 4 (PNG and JPEG) for one round, to check them, as with `draw`.
- **Packages:** the standard library, plus what the model names in `packages`: installed into the venv before the code runs, under the same approval (the card lists them), and kept for all chats. The venv has no pip when uv made it, so code can't install by itself. Settings installs extras too. It also shows the venv's folder, and Reset deletes the venv and makes it again with just the packages listed there.
- The packaged app is not a Python, so it needs Python 3 or uv on the computer.

### Skills (`skills.py`, `skill_edit.py`, `skill_install.py`, `tools/skill.py`)
- The Agent Skills format: a folder per skill with a `SKILL.md` whose YAML front matter gives `name` (else the folder's name) and `description` (required), then instructions; other files of the folder are references, templates or scripts.
- The app's skills are in `<data dir>/skills/`, for every chat. A chat with a folder also gets that folder's, in `.agents/skills`, `.claude/skills`, `.opencode/skills` or `.opencode/skill` (links leading out of the folder are skipped); a skill of the folder wins over an app skill of the same name. Settings lists the app's skills with a switch each (`skills_off`) and says why a folder isn't used (`GET /skills`).
- A chat can switch any skill on or off for itself (Chat settings, Skills; `chats.skills_json`, name → on/off). These count over `skills_off`, and skills not listed follow Settings, so a skill can be off in Settings and on in the chats that need it. The panel lists the app's and the folder's skills (`GET /skills/available?work_dir=`). Side chats and "Continue in a new chat" take the chat's switches along; backups have them.
- The prompt gets a "Skills" section with each name and description (in a folder chat, before the folder's context). The `skill` tool loads one: SKILL.md without its front matter, its folder's full path and its files (up to 100); `file` reads another text file of the skill (500 kB at most, not outside its folder). Both give full paths, so the model can run the skill's scripts with `run_command` or `run_python`, which ask first as usual. The tool is only given to a reply when there is a skill to load. The folder's skills that are off (all of them when the tool is off) are named with "don't follow them", as the model can come across their files. The card shows the text loaded.
- **Picking one:** a message that starts with `/name` uses that skill. Typing `/` in an empty message box lists the skills the chat uses. The backend finds the name again in the sent text and stores the skill's instructions as a part of the message (`{"type": "skill"}`), so the model gets them without calling the tool, also a model that can't call tools, and a later change to the skill doesn't change the conversation. A `/name` the chat doesn't use is just text.
- **Making and editing:** Settings has a form for name, description and instructions (`/skills/app/…`). Other front matter keys are kept, and a broken `SKILL.md` can be mended there. A save is refused if the file changed since it was opened. Renaming takes the folder and the switch in Settings along, but not the switches of single chats. Deleting removes the folder for good, or only the link if it is one.
- **Installing:** from a public repository on GitHub, GitLab, Codeberg or Gitea (or a folder in it), or a zip by address or from the computer (100 MB at most). The repository is downloaded as a zip through `fetch_page`'s guarded client; git isn't run. The backend keeps it in memory, Settings shows every file, and only the chosen skills are written, with the bytes that were shown. Links in the zip are left out; a skill with a file name that could leave the folder is refused; characters that don't show are marked. A skill with the name of one that's there replaces it. A branch with a slash in its name can't be given as an address.

### run_command
- **Not a sandbox**, like `run_python`: off by default, asks before every run (but see git below), and only given to chats with a folder. One command per call, in the folder or a folder inside it (`workdir`), in a new shell each time.
- **The shell**, found once (at startup, in the background) and kept: on Windows PowerShell 7 (`pwsh`) if installed, else Windows PowerShell 5.1; Settings can pick Git Bash when Git for Windows is installed (its `bin\bash.exe`, never System32's `bash.exe`, which is WSL). On macOS and Linux, bash, else sh. Settings shows which one runs.
- **The model is told** the OS and the shell in the folder prompt ("Windows PowerShell 5.1 on Windows 11"), with a few lines on what trips models up in that shell: no `&&` in 5.1, `ls`/`rm`/`curl` being PowerShell commands, `$env:NAME`; Git Bash's path conversion; BSD tools on macOS. These are facts about the shell, not advice for a model.
- **PowerShell** runs the command from a temporary `.ps1` file with `-NoProfile -NonInteractive -ExecutionPolicy Bypass`, output set to UTF-8. Not `-Command`: with its output in a pipe, 5.1 writes errors as CLIXML. The exit code is the last program's, else 1 if the last command failed.
- **Limits:** no input (stdin is empty, PowerShell is non-interactive, git and pagers are told not to prompt); a time limit of 2 min (setting, up to 10), which the model can raise for one command up to 10 min; stdout and stderr together, at most 30,000 characters, keeping the first quarter and the end. Whatever the command started is stopped when it ends (on Windows a job object, plus every process descended from the shell found by parent id, since the winget/Store PowerShell 7 is a packaged app whose children leave the job; elsewhere the process group), so servers and watchers can't stay behind; the model is told when that happened. One command at a time per folder.
- **Environment:** the user's own (PATH and the rest), so the project's tools work, minus the app's variables (`YUDUS…`), names that look like secrets (`KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `CREDENTIAL`) and the app's virtual environment (`VIRTUAL_ENV`, its folder on PATH). `NO_COLOR`, `TERM=dumb`, `PAGER=cat`, UTF-8 for Python.
- **Git's read-only commands run without asking** (`git_read.py`; `run_command.git_unasked`, on by default). The rule is to ask unless everything about the command is known to be harmless:
  - only `git status`, `diff`, `log`, `show` and `branch` lists, also joined by `&&` or `;`, in plain words and simple quotes. A pipe, redirection, variable or anything else for a shell asks;
  - every option is on a list for that command, spelled in full. `--output` (writes a file), `--no-index` and paths out of the folder (read elsewhere), `--ext-diff` and `%G?` (start programs) aren't;
  - the repository is in the chat's folder as a whole, with no submodules, and its own config has only settings known to be harmless: a repository's filters, diff programs, fsmonitor or includes can make `git status` run anything;
  - it then runs without a shell, with git's ways to start programs, write the index or use the network turned off. The tool's `unasked` gives the approval step this other way to run the call.
  - The model is told which commands these are, and the card says "Ran without asking". Left over: the model can read the repository's whole history, old secrets included.
- **The card** shows the shell and folder while it asks (the tool's preview), the command highlighted for its shell, and the output. Undo doesn't cover what a command changes, and the card says so while it asks.

### The prompt for a chat in a folder (`folder_prompt.py`)
- After the usual paragraph about the tools, a chat with a picked folder gets a longer prompt in sections with headings (about 1,200 words): working in a folder, doing the task, using the file tools, writing code, checking your work (with `run_python` and/or `run_command`), running commands (with `run_command`: the OS, the shell and its traps, a new shell per call, no input, the time limit, no servers, file tools rather than commands for files), being accurate, writing to the user. A section is left out when its tools are; a temporary chat gets only the paragraph. In its own workspace a chat gets a short section on what the folder is for, and those on tools: not the ones on doing tasks, code and writing, which would make ordinary answers short, nor the folder's context.
- **One prompt for every model.** A capable model should do well with a well-written general prompt, so there are no prompts per model family. It is merged from all of opencode's agent prompts (MIT, notice in the file): its baseline and its per-model ones (GPT, Claude, Muse, Kimi, Trinity), keeping what holds for any model and fits this app. Where they disagree one rule was picked: the final answer leads with the outcome and is short (about ten lines) but complete; comments follow the code around them. Left out: opencode's skill texts (the Skills section is the app's own), its harness tags, commentary channels and its shell (the section on running commands is the app's own).
- What it asks for, in short: a question gets an answer, not a change; a request gets done in full, with the smallest change, nothing extra (no unasked tests or docs); read before changing; fit the surrounding code and reuse it; check by running code, and report numbers from code; nothing destructive unless asked; base claims on the files; say what changed, what was assumed and what wasn't checked.
- **The folder's context** (`folder_context.py`) comes last: a file tree (as `list_files` shows it, ignored files left out, folded past 150 entries), then `AGENTS.md` in full as the folder's instructions (up to 20,000 characters; names matched whatever their case; `CLAUDE.md` stands in where there's no `AGENTS.md`, as in opencode), then the first of `README.md`, `.rst`, `.txt` or `README` as context, not instructions (up to 6,000). It says the tree is current at the start and the files are given in full, or the model lists and reads them again anyway. It is worked out at the chat's first reply in the folder and kept as `folder-context.json` in the chat's folder, so the prompt doesn't change during the chat: llama.cpp and the like reuse a prompt only up to its first change. A new folder gets a new one; a folder that can't be read gets none and is tried again.
- **Instructions that change, and instructions in subfolders** (as opencode does). When the top's instructions differ from what the model was last told, a notice goes after the text of the user message being answered: a diff, or the new text if that is shorter, marked as from the app. It is kept in `folder-context.json` under that message's id, so later requests send it in the same place (the prompt cache holds) and another branch gets its own. When `read_file` reads a file in a subfolder, the `AGENTS.md` (or `CLAUDE.md`) of each folder between it and the top comes with the result, the top's nearest first, once per chat: the call's `meta.instructions` lists them, and the next reply rebuilds the list from the history. Changes to a subfolder's instructions aren't followed.
- **Per model:** a model's override in Settings can add **extra instructions** (`params.instructions`, up to 20,000 characters), put at the end of the system prompt of every chat with that model, folder or not. For a habit a model shows, not as a second prompt.

### File tools (`tools/files.py`)
- Given to the model in every chat but temporary ones (`Tool.needs_folder`); the composer shows them under "Files" there, and Settings has one switch for all five. How the model is told to use them is in the folder prompt above.
- **Paths** are relative to the folder (absolute ones inside it work too). Each is resolved, links and junctions included, and refused if it ends up outside the folder or in the app's data folder. Nothing inside `.git` is written.
- **Links** while listing and searching: a linked file is shown only if it leads to a place in the folder, and linked folders (symlinks, and Windows junctions, which Python doesn't count as symlinks) aren't gone into. Without this, a link in the folder could let a search print a file from elsewhere.
- `list_files`: an indented tree with sizes, the folder itself as `./` (its name led models to put it in front of paths). Folders are folded ("12 files not shown") at the deepest level that fits 400 entries.
- `read_file`: numbered lines (number, tab, text), 2,000 lines or 100,000 characters at a time, with the offset to read on; lines over 2,000 characters are cut. Images go to models that see them; other binary files and files over 20 MB are refused.
- **Documents** (`documents.py`). `read_file` gives the text of PDF, Word (`.docx`), Excel (`.xlsx`) and PowerPoint (`.pptx`) files, their macro versions included, numbered and paged like any text (a line may have 20,000 characters, since a paragraph is one line).
  - Word: headings, lists and tables as Markdown, foot- and endnotes, and comments with the text they are about; tracked changes as if accepted. PowerPoint: the slides in order, tables, the numbers behind charts, diagrams' texts, speaker notes, hidden slides marked. Excel: every sheet with row numbers and column letters, saved values, and up to 40 formulas a sheet listed below it; it stops after 15 s and says so.
  - `pages` (e.g. `2-4`, at most 4) shows a PDF's pages as pictures instead, for scans, charts and layout. A PDF without text shows its first pages without being asked. A model that can't see images gets nothing from a scan: there is no OCR.
  - Not trusted: XML entities aren't resolved, and a zip that unpacks to over 400 MB is refused. The old formats (`.doc`, `.xls`, `.ppt`) and files with a password say so.
  - Texts are kept in memory while the file stays the same. `write_file` and `edit_file` refuse these types, as they would write a file no program opens.
- **Excel files** (`tools/workbook.py`). `write_workbook` makes or replaces an `.xlsx` from sheets of rows: numbers, text, true/false, dates as `2026-06-30` and percentages as `12.5%` (stored as real ones), and formulas starting with `=`. The first row is a bold, frozen header, columns get a fitting width, and number formats can be given by column, row or range. Formulas are checked before anything is written: brackets, commas, function names Excel knows, sheets that exist. Functions and references that reach outside the workbook (`WEBSERVICE`, other files) are refused. The formulas' results (see below) are saved in the file, and the first 60 are in the tool's answer, with a warning for errors such as `#DIV/0!` and a list of what couldn't be calculated; without them the model guessed. Excel calculates everything again when it opens the file. The answer also says when a row has more cells than the header. The card's diff compares the two workbooks' text, and undo works as for text files. Replacing a workbook loses its formatting and charts; the card says so.
- **Changing a workbook** (`tools/workbook_edit.py`). `edit_workbook` changes cells of an `.xlsx` or `.xlsm`, adds rows below the last one, inserts rows or columns (`insert_before`), deletes them (`delete`), and adds sheets. It edits the XML of the sheets it changes and copies every other part of the file as it is, so charts, pictures, macros and formatting stay; loading and saving with openpyxl would lose some. A changed cell keeps its look, and a new one takes that of the cell above. Inserting and deleting (`workbook_shift.py`) moves what refers to the cells behind: formulas in all sheets, named ranges, merged cells, tables, filters, charts, conditional formats, column widths, notes. A range that ends right before new rows or columns grows, so a total takes them in. It grows only in the direction it runs: a column of numbers doesn't take in a new column beside it. A delete that would leave a formula with `#REF!` is refused and the formulas are named, so the model changes them first or asks. The delete is the last change to its sheet in a call, so its numbers can't be meant in two ways, and the answer says what was in the deleted cells. Formulas that depend on a change get new results from `calc.py`, and the answer lists them with the old ones; where it can't calculate, the old result is removed rather than left wrong. The answer also warns when a total stops right above a new number. It refuses cells inside merged ones, column names of tables, and inserting or deleting in a sheet with a pivot table. It can't change charts and formatting. **The order of the fields in a tool's schema matters:** llama.cpp makes the model write them in that order, and one it has passed can't be written any more. So what says where comes before what is written there.
- **Word files** (`tools/document.py`). `write_document` makes or replaces a `.docx` from Markdown, which models write well: headings, lists, tables, quotes, code, links, and pictures from the folder (SVG too, as a picture). They become real Word styles and numbering, so the user can restyle the file. A4 or Letter, upright or wide, with page numbers unless turned off; `\pagebreak` starts a new page. A single line break is kept as one, as in an address, unless the text looks wrapped at some width. Replacing a document loses its own formatting, pictures and comments, and the card says so. The diff compares the documents' text, and undo works as for text files.
- **Changing Word files** (`tools/document_edit.py`). `edit_file` works on `.docx` and `.docm` too: the model gives old and new text as `read_file` shows it. The app builds the same text knowing which character of the file each piece is from, compares the lines before and after, and changes only the words that differ, which keep their look. New paragraphs, list items, headings and table rows are made like the nearest of their kind; `**bold**` works in new text. All other parts of the file are copied as they are.
  - The new file is read again before it is saved, and refused unless it says what was asked. Also refused: new tables, footnotes and pictures, new rows or deleted rows where cells are merged over rows, and one change over several paragraphs of a cell. Headers, footers, notes and comments can't be changed. In a file set to track changes, the change isn't tracked, and the result says so.
- **How a workbook looks** (`tools/workbook_format.py`). `format_workbook` changes fonts, fills, borders, number formats, alignment, widths and heights, merged cells, frozen rows, filters and hidden lines, highlights cells by value (`when`: "> 100", "is Paid", "top 10", a color scale, bars, a formula), and adds, replaces or deletes charts (column, bar, stacked, line, area, pie, doughnut, scatter). It works on the XML like `edit_workbook`: a cell keeps what a change doesn't name, and all other parts stay byte for byte. It is a tool of its own because `edit_workbook` has as many fields as local models handle well.
  - A whole row or column means its used cells. Text on a dark fill gets white unless a color is given. A filter on just the header row reaches down to the last row. A chart without a place goes right of the data, below other charts, and the answer says if one covers data.
  - The card lists the changes in place of a diff. `read_file` lists each sheet's charts with their number, title, place and cells.
- **Calculating formulas** (`calc.py`), for workbooks no spreadsheet program has saved yet: the ones `write_workbook` makes, and any that `read_file`, the search or the preview pane meets without results (Python libraries write such files). It knows about 120 common functions and follows Excel. What it doesn't know (`INDIRECT`, `OFFSET`, names, tables), or where the answer depends on the computer's language, gets no result, nor do the cells that use it; the formula is shown instead. Results the file already has are never replaced. It stops after 5 seconds.
- **The `calculate` tool** (`tools/calculate.py`) gives the model that calculator by itself, in every chat: up to 50 formulas at once, on their own (`=3200-1100-450`) or, in a chat with a folder, on the cells of a workbook there. It only reads and runs no code, so it doesn't ask. Cells without a workbook are an error, not zero, and what can't be calculated is said. The system prompt tells the model to call it before it writes a number it worked out itself. Helpers have it too.
- `copy_file`: a copy of one file, from the folder or attached to the chat, into the folder. It asks first, replaces nothing, and can be undone.
- `search_files`: text in files (the query matches as a regular expression or as it is written, so the model needn't say which), as `path:line: text`, up to 200 matches; or file names by a glob in `.gitignore` syntax; or both. Documents are searched too, for 10 s per search, with `read_file`'s line numbers. Text files over 2 MB and other binary ones aren't searched.
- `write_file` makes or replaces a whole file, folders on the way included. `edit_file` replaces a passage that must be found once (or every match, with `replace_all`), and says where it is when it's found several times. A file with Windows line ends or a BOM keeps them.
- **Forgiving match** (`tools/edit_match.py`). Local models copy text loosely, so `edit_file` tries, each only when the one before found nothing: the text exactly; with typographic quotes, dashes and spaces taken as plain ones; whole lines with spaces at their ends ignored; whole lines with indentation off by the same amount on every line (new_text is then indented to match); and all of these again with `read_file`'s line numbers taken off. Matching works on the file as `read_file` shows it, with Windows line ends made plain, and the replacement gets the line ends of the passage it replaces. The result says when a match was loose.
- Indentation that is off by different amounts on different lines isn't guessed, since in Python a wrong guess changes what the code does: the tool says where the lines are and shows them with their indentation. When nothing matches, it shows the closest lines (where most of old_text's lines are, numbered as `read_file` numbers them), or says new_text is in the file already.
- The tiers up to trailing spaces, the line-end handling and the closest-lines hint are ported from opencode's edit tool (MIT, notice in the file); the indentation and line-number tiers are this app's.
- Listing and searching skip what `.gitignore` files exclude (each folder's own, deepest first) and `.git`, `node_modules`, venvs and caches, unless asked for that folder by path; they stop after 50,000 files. Changes to one file wait for each other, since a round's calls run in parallel (8 at once at most). `run_python` and `run_command` have the folder to themselves, also against other chats that work in it or in a folder inside it (`workspace.py`); git commands that only read don't.
- **Writing** (`atomic.py`): the new content goes to a temporary file next to the old one, which then takes its place in one step, so a crash or a full disk leaves the old file. On Windows a file that another program holds open can't be replaced that way: it is tried a few times, then written over instead if that program only reads it (its old content is put back if that fails), else the change is refused. If putting it back fails too, the file is damaged (`PartialWriteError`): the call's outcome is `unknown`, the copy for undo stays, the error says what the write left in the file (its hash, taken while nobody else could write to it), and the model tells the user; without undo the old content is saved as "name (recovered)". Whether the file is still as it was planned for is checked before every try; and before writing over it, with the file held so that nobody else can write to it.
- **Diffs.** `write_file` and `edit_file` work out the change before writing (`plan_write`, `plan_edit`), so their preview is the same code as the run. The diff (unified, 3 lines of context, line ends ignored; cut at 400 lines or 40,000 characters) and its counts are in the call's meta, never sent to the model. The card shows it collapsed, while the change waits for Run and afterwards, with +added −removed in its header; a click opens it. When `write_file` would replace a binary file (an image, a document), the header says "replaces a binary file" in red instead of the counts, and a note above the diff says the whole file becomes text. A change that can't be made (old_text not found, a folder, `.git`) fails before anyone is asked. Between the question and the run the file may change; the change is worked out again then, and if its effect isn't the one shown, it asks again. An edit elsewhere in the file doesn't matter to `edit_file`.
- **Private files** (`files.is_private`): a change to `.env`, a key file, `credentials.json` and the like by one of the file tools always asks, also when the chat or the settings let the tool run without asking. The card has no "Always allow" then. Samples such as `.env.example` don't count. Reading isn't asked about, and `run_python` and `run_command` aren't checked.
- **Changed since read.** The app keeps a hash of each file as the model last read or wrote it, in the call's `meta.seen`, so it holds for later replies too. If the file is different when the model wants to change it, nothing is written and the model is told to read it again. It is checked before the question and again before writing. A file the model never read isn't checked.
- **Undo per reply** (`checkpoints.py`). Before `write_file`, `edit_file` or one of the tools for Excel and Word files first changes a file in a reply, the file is copied to `checkpoints/<reply id>/` in the chat's folder, with a `manifest.json`: the path, whether it existed, folders made for it, and hashes of the file before and of what the reply last wrote (as the write gave it, not read again: someone may have saved the file by then). A copy is only put back if it still has the hash of the file before; if one is damaged, nothing is undone. It is all files or none: everything that can fail is tried first, and if one fails after that, those done before it are made as they were. If even that fails, the user and the model are told which files are back, and which something else has changed meanwhile, can't be read or are damaged (what was in those stays in `checkpoints/now-…`, and the message says where). For the model this is worked out from the files after each undo, for every reply concerned (`stats.undone_part`), so several failed ones add up. All notes of an undo are saved in one transaction. From before the first file is changed until then, `checkpoints/undoing.json` says what the undo does, whether all copies the user asked for were made (`begun`; without that no file has been changed, and the undo doesn't count as done) and how it ended. If it is still there (saving failed, or the app ended), the notes are made up for when the chat is opened, and before a message, a new reply or another undo. The dialog says which files someone else changed too, since these replies or between them (one found the file not as the one before left it), and offers to keep each such version as "name (before undo)", a name no file of the undo has: the file as it is, and those in between, which later replies' checkpoints have or, within one reply, its own (`versions`). Such copies stay if the undo fails. If the manifest of this reply or a later one is missing, incomplete or can't be read, undo is refused, since that reply's files may belong to it. `<reply id>.kept` next to the folder has the hash of the manifest that must be there, so one that lacks a file is noticed too; a folder without either is ignored. A file over 200 MB isn't changed. A reply's undo button opens a dialog with what undo does, then puts each copy back and deletes files the reply made (and the empty folders made for them). Undo goes back to here: it also undoes every later reply that changed one of the same files, and so on for those replies' files, since restoring only the older copy would wipe the later changes. Each file gets the copy of the earliest of those replies. A file whose hash isn't what the last of them wrote was changed since, outside this chat; the dialog says that change will be lost. If a file changes while the dialog is open, nothing is undone and it shows the new state (the plan's `token` stands for the files' hashes). The replies get `stats.undone` (`{at, files}`), and the model is told in the reply's text when the conversation goes back to it, so it reads the files again. Their checkpoints are deleted, and don't count any more even if that fails (another program has one open); it is tried again later. If a file can't be put back, nothing is marked and the copies stay, so undo can be tried again. Only the file tools keep copies: what `run_python` and `run_command` change isn't undone. Replies from before this have nothing to undo, and say so.
- Listings and searches keep a preview of what the model got.
- **Task list** (`tools/todo.py`, from opencode's `todowrite`, MIT). `todo_write` takes the whole list each time (items with content and status: pending, in progress, completed, cancelled; at most 50) and replaces the one before. It changes nothing on disk, so it doesn't ask, and it is given only in chats with a folder, where the folder prompt tells the model to write the list first for work of three or more steps. Loose lists are taken: a JSON string, plain strings, `task` for content, `done` or "in progress" for a status. The model gets a line of counts and what's in progress. The list is the call's meta, saved with the reply; nothing else keeps it. The latest list on the shown branch is pinned above the message box ("3 of 5 done" and the step in progress; a click opens the items) until every item is completed or cancelled. Each call is a card that opens to the list as it was then.
- **Questions** (`tools/question.py`; the idea is opencode's). With `question` the model asks the user something in the middle of its work and waits, instead of ending its reply. One question per call, with up to 6 options, one or several to choose. The card has a button per option, a box for an answer of the user's own, and Skip. It waits the way an approval does (same route, same "Waiting for you" in the sidebar and the notification), without a time limit, but "always allow" doesn't apply. The answer is the call's result. Only in chats with a folder.
- **Helpers** (`tools/task.py`, `helper.py`; the idea is opencode's `task`). With `task` the model gives a helper something to find out. The helper is the same model in a conversation of its own, with the folder's context; only its report goes back, so the files it reads don't fill the chat. It can only look: list, read and search files, and the git commands that run without asking (when `run_command` is on). So it never asks and never changes anything. Three work at once, further ones wait; 40 rounds each; a report is cut at 40,000 characters. The card shows its steps while it works, then the report. Its steps and report are saved with the call, the rest of its conversation isn't. Stop stops the helpers too.

### MCP
- stdio and streamable HTTP servers, each connected once and kept running. Config can be pasted as `{"mcpServers": {…}}`. One switch for all (off by default), one per server.
- Tools are `server__tool`, each with a policy: ask (default), auto or off. Text goes to the model, images below the card (same limits as `run_python`). A call may take 30 min.
- Saved env and header values are shown as `********`.
- Only tools: no resources, prompts or sampling.

## 8. Interface

Three screens: conversation, new chat, settings (Endpoints, Models, Tools, Chat defaults, Appearance & data). The original design is in [`mockup/`](mockup/README.md).

- **Sidebar:** pinned chats, then by date; search in titles and text; `⋯` menu and select mode. A dot marks chats that are writing, waiting for approval or have an unseen reply.
- **Messages:** reasoning, text and tool cards in order; two or more tool calls with no text or reasoning between them (across rounds too) share one closed line, "Used N tools", that opens to show each card; it opens by itself while a call waits for Run, and the calls' images stay shown below it while closed; copy as Markdown or plain text (tables tab-separated), regenerate (also with another model), versions, stats. `[n]` links to its search result.
- **Working folder:** a button in the header. On the new-chat screen it says "Work in folder" and opens the folder dialog in the desktop window, or the chat settings in a browser tab, where the path is pasted; once set it shows the folder's name and opens the chat settings. Hidden for temporary chats; turning one on clears the folder. "Continue in a new chat" keeps the folder. "Use the chat's own folder" in the chat settings goes back to the workspace.
- **Browser** (`browser/`, `tools/browser.py`, `routes/browser.py`, `features/preview/BrowserPane.tsx`). The app runs an installed Chrome, else Edge, without a window (`YUDUS_CHAT_BROWSER` names another), started when first needed and stopped after 20 minutes without use. Every chat has its own tabs; a reply of the model and the pane use the same tab. Side chats have none. If no browser is installed, the model isn't given the tools.
  - **Tools.** `browser_open` and `browser_read` give a page as text, in parts of 12,000 characters, or only lines with some text, or as a picture. What can be used has a number that stays with it until the page is left: `[button 12: Search]`. `browser_act` takes a list of steps with these numbers (click, type, select, press, scroll, tabs, answers to a page's question) and gives back only what changed on the page. The script that reads pages (`browser/page.js`) runs apart from the page's own scripts. It runs in frames from other sites too (up to 15, three deep), and `session.py` puts their texts where the frames are, with numbers shared by the whole page. Frames of checks that the user is human aren't read: only the user can do them.
  - **Files.** `browser_save` (not in temporary chats) puts a file from the web into the chat's folder: from a link or button on the page, from an address, or the one the page just offered. An address is loaded with the page's sign-in, so PDFs are saved too. It asks first, like other tools that write, and can be undone. A file a page offers waits in the browser's own folder until then; the pane shows it with a Save button for the user. No file is replaced, names from sites are made harmless, programs and scripts aren't saved by the model, 500 MB is the most, and Windows is told that the file came from the internet.
  - **Asking.** A file outside the chat's folder and a server on this computer ask, each once in a chat, whatever is allowed. Otherwise opening pages, following links to other pages and scrolling don't ask, like `fetch_page`. Other clicks and typing ask, with the steps in words on the card; a chat or Settings can allow them. The model never fills in passwords, card numbers or sign-in codes, whatever is allowed: it asks the user to do it in the pane.
  - **What it can reach.** All its traffic goes through the guard of `fetch_page`, so neither the model nor a page reaches private addresses. On this computer (`browser/local.py`) it opens files (`file:///`) and ports of `localhost`: files in the chat's folder freely, the rest once the user allows the call or types the address in the pane. A port stays open for every page until the browser stops; a file is allowed by itself. A page that leads to a file that isn't allowed, also in a frame, is closed. Never: the app's own port (a page there could use the app as the user), its data folder, the browser's own controls, and files on other computers. Downloads are refused, and the model gets their address.
  - **Its data.** The profile is in the data folder (`browser/`), apart from the user's own browser and not in backups. Sign-ins there hold for all chats; Settings deletes them. Temporary chats get a private context that leaves nothing.
  - **The pane** gets the page as pictures (the DevTools screencast) and sends mouse and keyboard back. A page is at least 1000 pixels wide and made smaller to fit, so sites don't switch to their phone layout. Menus of drop-down lists and a page's questions aren't in the pictures, so the pane draws them. It never opens by itself: the browser works in the background until the user opens the pane, with Show on a browser card or the globe button in the header.
- **Preview pane** (`features/preview/`, `routes/preview.py`): a pane on the right that shows one file of the chat's folder. A file name in inline code in a reply (`site/index.html`) and the eye button on a file card open it; so does the file picker, for any file of the folder: the eye button in the header, the pane's search button, or Ctrl+P (not in a temporary chat, where Ctrl+P is the browser's). A web page that a reply wrote or changed opens by itself when the reply ends, unless the browser pane is open or the window is narrow. The picker lists the folder as the file tools do (no `.gitignore`d files, `node_modules`, venvs or caches), asks again each time it opens, and ranks by what's typed: a file name that starts with it, then one that contains it, then folders, then its letters in order; every word must match. HTML runs in a sandboxed frame; images show as images; Markdown is rendered; other text is highlighted (plain past 300,000 characters). PDF, Word, Excel and PowerPoint files up to 20 MB show as a page the backend makes (`document_view.py`): PDF pages as pictures, loaded as they scroll into view; Word with its headings, lists, tables and pictures, but not its fonts and margins; Excel as a grid with a tab per sheet (1,000 rows and 60 columns each; not its colours or charts); slides as what is on them, not their layout, which the page says. Other files over 2 MB, and binary ones, only get "open in a new tab". The pane asks every 1.5 s, while the window is visible, whether the file changed (for a page, any file beside or up to two folders below it, at most 500), and reloads when it did; the header also has Reload, open in a new tab, and close. It is dragged wider or narrower (double-click resets), gives way to keep the chat 420px wide, and covers the chat in windows narrower than 1024px. The frame and what it shows are separate components (`PaneFrame`, `PreviewBody`), so a browser view can take the body's place later.
- **Composer:** attachments (button, drop, paste), Web search, Tools, Think, Send / Stop. 10 files per message; images to 20 MB, scaled to 2048 px in the browser; UTF-8 text to 20 MB; PDF, Word, Excel and PowerPoint files to 20 MB (`documents.py`). A document is stored itself, with its text beside it, and the model gets the text. Of a scan, models that see images get the first 8 pages as pictures; other models can't take one. The text comes with the file's path if a tool can open it: `uploads/…` for `run_python` and `calculate` in a chat without a folder; in a chat with one, the full path, which `read_file`, `calculate` and `copy_file` accept too. Attached files can be read, never changed: a copy in the folder can. The model gets up to 200,000 characters per file. The composer shows each file's rough token count and warns when the files won't fit the context.
- **Background replies:** when the window isn't in front, the tab title says so, a system notification is shown if turned on, and the desktop window flashes its taskbar button.
- **Shortcuts** are in `app/shortcuts.ts`; Ctrl+/ lists them.
- **Streaming:** `fetch` with an SSE parser (`EventSource` can't POST), applied once per animation frame. The view follows the reply only while the user is at the bottom.

### Look
Warm dark by default; light is the same roles on ivory. Tokens for both are in `frontend/src/styles/index.css`:

| Token | Dark | Light | Use |
|---|---|---|---|
| `bg` | `#262624` | `#FAF9F5` | Main background |
| `sidebar` | `#1F1E1D` | `#F3F1EA` | Sidebar, code blocks |
| `surface` | `#30302E` | `#FFFFFF` | User bubble, composer, menus |
| `surface-2` | `#3A3936` | `#EBE8DF` | Hover, selected |
| `card` | `#2B2A28` | `#F6F4EE` | Tool cards |
| `border` | `#45433F` | `#DAD7CD` | Inputs, menus |
| `text` | `#F3F1EA` | `#141413` | Primary text |
| `text-muted` | `#A8A69C` | `#5E5D58` | Secondary |
| `text-faint` | `#8C8A80` | `#83827C` | Labels, meta |
| `accent` | `#D97757` | `#C96442` | Send, toggles |
| `link` | `#E8A386` | `#B4532F` | Links, citations |

Source Serif 4 for replies (or sans, a setting), Inter for the interface, JetBrains Mono for code. They are free fonts in the roles claude.ai gives its own. They are bundled, so nothing is fetched at runtime.

## 9. Desktop window

`--app` runs the backend in a thread of the same process and loads it over HTTP, like a tab.

- If an app already has the data folder, the window uses its server. When that app closes, `BackendKeeper` starts a server here, on the same port if possible, because localStorage belongs to the address.
- The JS bridge (`lib/desktop.ts`) is for save and folder dialogs, the taskbar flash and the zoom level (shown in the header when it isn't 100%; click to reset; Windows only). pywebview turns the browser's own shortcut keys off, so the page handles Ctrl and +, - or 0 there itself. Backups are streamed to the chosen file by the backend.
- Links to other sites open in the system browser.
- Size, position and maximized are kept in `<data dir>/window.json`; a position off every screen is dropped.
- On Linux the scripts use browser mode: the window needs GTK or Qt bindings, which uv doesn't install.
- Builds are a PyInstaller folder with two programs, window and browser mode. No installer: it runs from where it is, with the data elsewhere.

## 10. Security

- **Other websites** (`guard.py`, in front of everything): a request from another `Origin` gets 403. Without a token, `Host` must be a loopback name (else 421), which stops DNS rebinding; otherwise any web page could reach MCP commands, `run_python` and `run_command`.
- **LAN:** a host beyond loopback needs `--token`. The `/?token=…` link sets an HttpOnly, SameSite=Strict cookie; scripts send `Authorization: Bearer`. With a token every request needs it, loopback included.
- API keys (endpoints, search services) are in SQLite in the user data folder, and so also in its copies. They never go back to the frontend.
- **The preview pane's pages** (`routes/preview.py`): HTML the model wrote must never run as the app, or its scripts could call `/api` with the user's cookie. Files are served from `/preview/{chat id}/{key}/{path}`, outside `/api`, so a page's relative links work. Each response has `Content-Security-Policy: sandbox allow-scripts allow-forms allow-modals` (an opaque origin even when opened in its own tab), `nosniff`, `no-referrer` and `Access-Control-Allow-Origin: *`, and the pane's iframe has the same sandbox. A sandboxed page's requests carry `Origin: null`, which `guard.py` allows only under `/preview/`. The key is an HMAC of the chat id with the access token (or a secret made at each start), so the guard lets `/preview/` through without the token cookie, which a sandboxed frame doesn't send. Documents can come from anywhere, so their page (`?view=1`; `?page=n` for a PDF page's picture) loads nothing but the pictures of that address, and its policy lets only one script run, by a nonce that is new each time. That script, which opened HTML pages get too, passes Ctrl+P on to the pane as a message, since keys pressed in a frame don't reach the app; opening the file picker is all the message can do. Paths resolve as the file tools' do: inside the folder, links followed, not in the app's data folder.
- Replies are rendered without raw HTML. Links get `rel="noopener noreferrer"`. Attachments are served with `nosniff` and a sandbox CSP.
- Fetched text is marked as untrusted data, in each result and in the system prompt.
- Logs have warnings and a few status lines, never conversations. The windowed build writes them to `yudus-chat.log`.

## 11. Testing

- **pytest:** a fake OpenAI server (`respx`) for streaming and the tool loop, a fake DDGS for search, a stdio MCP server in `tests/mcp_echo_server.py`.
- **Vitest:** stream parser, stores, text helpers.
- **Opt-in:** `-m e2e` (the built frontend in Edge) and `-m live` (real search engines).
- **By hand before a release:** llama.cpp, LM Studio and Ollama, each with a tool-capable and a vision model.

Commands are in the [README](../README.md#checks).
