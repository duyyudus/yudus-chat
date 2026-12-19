# Yudus Chat: implementation plan

A minimal, chat-only web UI for local LLMs served over OpenAI-compatible APIs (llama.cpp, LM Studio, Ollama, vLLM, TabbyAPI…). It does chat, tool calling and keyless web search, and nothing else.

UI mockup: screenshots and source in [`mockup/`](mockup/README.md) (three screens: conversation, new chat, settings). Interactive version: https://claude.ai/artifact/FVm4mYxYk1PT2XjXqmrN13 (private to the owner).

### Decisions so far (2026-12-18)
- **Python backend**: confirmed.
- **React frontend**: confirmed over plain JavaScript, for streaming Markdown (`streamdown`), the amount of UI state, and no runtime cost (Node only at build time). The frontend talks to the backend over HTTP/SSE only, never through pywebview's JS bridge, so browser mode keeps working.
- **Desktop shell**: pywebview, done in M6. The same app also runs in a normal browser tab. See §2.1.
- **Reply font**: serif for replies, sans for the interface, as claude.ai does. It's a setting (serif / sans). See §8.
- **Tools**: web search and page reading are required. A Python code tool and MCP support are included because each is about a day of work on top of the tool loop (§7.3, §7.4).

---

## 1. Scope

### In scope
- ChatGPT/Claude-style layout: collapsible chat sidebar, conversation column (~760 px), bottom composer.
- Any number of **custom OpenAI-compatible endpoints** (base URL + optional API key), with **automatic model detection**.
- Streaming chat with Markdown, code highlighting, math, and collapsible reasoning ("Thought for 6s").
- **Tool calling** through the standard OpenAI `tools` API, with a visible tool timeline in each reply.
- **Web search with no API key** (metasearch through `ddgs`, the same approach as Unsloth Studio) plus a **page reader** tool.
- Optional tools, off by default: a **Python code tool** and **MCP servers**, both asking before each run.
- Runs in a browser tab or as a **desktop window** (pywebview).
- Chat history kept locally: search, rename, regenerate, edit and resend, branch versions (`‹ 2 / 2 ›`).
- **Delete chat**: one at a time, several at once (select mode), or all from Settings, and **temporary chats** that are never saved (§3.1).
- Per-chat system prompt and sampling, global defaults, per-model overrides.
- Image and text-file attachments (images only for vision models).
- Warm dark theme by default, with light mode as an option.

### Explicit non-goals (keeps it from bloating)
- No memory, personas/characters, knowledge base/RAG or "assistant" features.
- No cloud providers (OpenAI, Anthropic, Gemini…). It works with them anyway if they speak the OpenAI API, but there is no special code for them.
- No launching, downloading or managing LLM servers.
- No voice, image generation, canvas/artifacts, agents, browser automation, plugins marketplace.
- No multi-user accounts. It is a single-user, local app.

Rule of thumb: if a feature needs its own settings page, it probably doesn't belong.

---

## 2. Architecture

```
Browser (React SPA)  ──HTTP/SSE──▶  Python backend (FastAPI)  ──HTTP──▶  LLM servers (OpenAI-compatible)
                                         │                       └──▶  Web (ddgs search, page fetch)
                                         └── SQLite (chats, endpoints, settings)
```

**Why a backend, instead of a browser-only app?**
- Web search and page fetching can't run in the browser (CORS, scraping).
- Many local servers don't send CORS headers, so the browser can't call them directly.
- The tool loop (model → tool → model…) is simpler and safer server-side, and keeps running if the tab reloads.
- `ddgs` is a Python library, so Python is the natural backend language.

### Stack

| Layer | Choice | Why |
|---|---|---|
| Backend | Python 3.12, **FastAPI**, uvicorn | Small, async, SSE-friendly |
| LLM client | **httpx** (async, streaming) | Plain OpenAI REST; no SDK needed, and it tolerates server quirks |
| Web search | **ddgs** (≥ 9.16) | Keyless metasearch over Brave, DuckDuckGo, Mojeek, Wikipedia, Google, Yahoo… |
| Page reader | **trafilatura** (main-content → Markdown), fallback to a plain HTML-to-text pass | Clean article text for the model |
| Storage | **SQLite** (stdlib `sqlite3` via `aiosqlite`), data dir from `platformdirs` | Zero setup; works on Windows |
| Frontend | **React 19 + Vite + TypeScript**, **Tailwind CSS v4** | Fast dev loop, utility CSS matches the mockup tokens |
| Markdown | **streamdown** (streaming-safe Markdown; includes Shiki highlighting and KaTeX) | Same renderer Unsloth uses; handles half-finished code fences while streaming |
| State | **zustand** + TanStack Query for server data | Small, no boilerplate |
| Packaging | **uv**; the backend serves the built SPA | One command: `uvx yudus-chat` or `uv run yudus-chat` |
| Desktop shell | **pywebview** (6.x) | Native window without Electron; uses Edge WebView2 on Windows |
| MCP | official **`mcp`** Python SDK (2.x) | `stdio_client` and `streamable_http_client` are built in |

Deliberately not used: `assistant-ui` (powerful, but it pulls in far more than needed), LangChain or any agent framework, an ORM.

### 2.1 Desktop shell: pywebview

The frontend is a plain web app served by the backend, so the shell is a thin wrapper:

```python
# yudus_chat/desktop.py
import threading, uvicorn, webview
from .main import app

def run(port: int = 0):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port or 8765, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    webview.create_window("Yudus Chat", f"http://127.0.0.1:{server.config.port}",
                          width=1280, height=840, min_size=(720, 520), background_color="#262624")
    webview.start(private_mode=False)   # keep localStorage between runs
    server.should_exit = True
```

- Entry points: `yudus-chat` (browser mode, prints the URL) and `yudus-chat --app` (pywebview window). Develop in browser mode, with Vite's hot reload.
- On Windows pywebview uses the Edge WebView2 runtime, which ships with Windows 10/11. No Chromium is bundled, so the app stays small.
- Things that need care in the window (not in a browser): file save dialogs for export (use `window.create_file_dialog` through a small `js_api`), opening links in the system browser instead of inside the window, and remembering window size.
- Windows build: a PyInstaller one-folder app in `dist/Yudus Chat`, made by `build.bat` (M6). No installer: it runs from that folder. `build.sh` does the same on macOS and Linux (on Linux, browser mode only).
- If pywebview is dropped, nothing else changes: browser mode is the same app.

### Repo layout

```
yudus-chat/
├─ pyproject.toml                # uv project; entry point `yudus-chat`
├─ build.bat, build.sh           # build: frontend, then PyInstaller into dist/
├─ run.bat, run.sh               # run the app from the source code, no packaging
├─ packaging/                    # PyInstaller spec + entry, make_icon.py
├─ backend/yudus_chat/
│  ├─ main.py                    # FastAPI app, static SPA mount, CLI (host/port/data-dir/--app)
│  ├─ desktop.py                 # pywebview shell
│  ├─ db.py                      # schema + migrations (PRAGMA user_version)
│  ├─ routes/{endpoints,models,chats,settings}.py
│  ├─ llm/
│  │  ├─ client.py               # streaming /chat/completions, delta parsing
│  │  ├─ discovery.py            # model detection per server type
│  │  └─ reasoning.py            # reasoning_content + <think> splitting
│  ├─ tools/
│  │  ├─ registry.py             # tool specs, arg aliasing, dispatch, result truncation
│  │  ├─ web_search.py           # ddgs tiers
│  │  ├─ fetch_page.py           # SSRF guard, extraction, paging, cache
│  │  ├─ run_python.py           # code tool (asks before each run)
│  │  └─ mcp_tools.py            # MCP client: servers → tools in the registry
│  └─ agent_loop.py              # model ↔ tools loop, emits SSE events
├─ frontend/
│  ├─ src/{app,components,features/{chat,sidebar,composer,settings},lib,styles}
│  └─ vite.config.ts             # proxies /api to backend in dev
└─ tests/
```

---

## 3. Data model (SQLite)

```sql
endpoints(id TEXT PK, name TEXT, base_url TEXT, api_key TEXT NULL, enabled INT,
          kind TEXT,             -- 'auto' | 'llamacpp' | 'lmstudio' | 'ollama' | 'vllm' | 'tabbyapi' | 'generic'
          sort INT, created_at)
model_overrides(endpoint_id, model_id, hidden INT, context_len INT NULL,
          caps_json TEXT NULL,   -- {"tools":true,"vision":false,"reasoning":true}
          params_json TEXT NULL, -- temperature, top_p, min_p, max_tokens, extra body
          PRIMARY KEY(endpoint_id, model_id))
chats(id TEXT PK, title TEXT, endpoint_id, model_id, system_prompt TEXT NULL,
      params_json TEXT NULL, tools_json TEXT NULL,  -- which tools are on for this chat
      allow_tools_json TEXT NULL,                   -- tools that run without asking here (M4)
      active_leaf_id TEXT, created_at, updated_at)
messages(id TEXT PK, chat_id, parent_id NULL,       -- tree: regenerate/edit creates siblings
      role TEXT,                                    -- system|user|assistant|tool
      content_json TEXT,                            -- OpenAI content parts (text, image_url)
      reasoning TEXT NULL, tool_calls_json NULL, tool_call_id NULL, tool_name NULL,
      model_id NULL, stats_json NULL,               -- tokens, tok/s, durations, finish_reason
      created_at)
settings(key TEXT PK, value_json TEXT)
mcp_servers(id TEXT PK, name TEXT, transport TEXT,  -- 'stdio' | 'http'
      command TEXT NULL, args_json NULL, env_json NULL, url TEXT NULL, headers_json NULL,
      enabled INT, tool_policy_json NULL)          -- per-tool: auto | ask | off
-- FTS5 over messages.content for sidebar search
```

The conversation sent to the model is the path from root to `chats.active_leaf_id`. Regenerate adds a sibling assistant message; editing a user message adds a sibling user message. The `‹ n / m ›` switcher changes the active leaf.

---

### 3.1 Temporary chats and deleting

**Temporary chat**
- Started from the "Temporary chat" button on the new-chat screen. The heading changes to "Temporary chat", the composer gets a dashed accent border, and the chat never shows in the sidebar.
- Kept **in memory only** on the backend (a dict of chat id → message tree), never written to SQLite or logs. Attachments stay in memory too.
- Gone when you start another chat, close the tab/window, or restart the app. The backend also drops any temporary chat idle for 2 hours.
- Everything else works the same: tools, web search, regenerate, branches.
- "Keep this chat" in the header turns it into a normal chat (writes it to SQLite) if you change your mind.
- Leaving a temporary chat that has messages shows a small "This chat will be deleted" confirm, which can be turned off.

**Delete chat**
- From the `⋯` menu on a sidebar row (Rename · Export as Markdown · Delete) and from the chat header menu. `Ctrl+Shift+Backspace` deletes the open chat.
- A confirm dialog names the chat and says it can't be undone. Deleting the open chat goes to a new chat.
- Deletes the chat, all its messages and branches, and its attachment files, in one transaction.
- SQLite runs with `PRAGMA secure_delete = ON`, so deleted text is overwritten in the database file instead of lingering in free pages.
- Settings › Appearance & data keeps "Delete all chats" (type-to-confirm).

**Delete several chats (select mode)**
- A "Select" button above the chat list switches the sidebar into select mode: each row gets a checkbox, and the Settings link is replaced by a bar with "N selected", Select all / Clear, Cancel and "Delete N".
- Shift+click selects a range; Ctrl+click on a row in normal mode also enters select mode with that row picked. Esc leaves select mode.
- Search still works in select mode, and Select all then means "all matching chats", so you can search for a topic and delete every match.
- "Delete N" opens the same confirm dialog ("Delete 3 chats?"). Rows disappear when the request succeeds; if the open chat was among them, you land on a new chat.
- One request, one transaction: `POST /chats/delete` with the list of ids.

## 4. Backend API

All JSON, under `/api`. Streaming endpoints use Server-Sent Events.

| Method & path | Purpose |
|---|---|
| `GET/POST /endpoints`, `PATCH/DELETE /endpoints/{id}` | Manage endpoints. An empty `name` is automatic: returned as "{server} · {host}" with `auto_name: true`, following the URL and the detected server |
| `POST /endpoints/{id}/test` | Latency + model count |
| `POST /endpoints/scan` | Probe localhost defaults: 8080 llama.cpp, 1234 LM Studio, 11434 Ollama, 8000 vLLM, 5000 TabbyAPI |
| `GET /models?refresh=1` | All models from enabled endpoints, merged with overrides, cached 60 s |
| `PUT /models/{endpoint_id}/{model_id}` | Save override (hidden, context, caps, params) |
| `GET /chats?q=` / `POST /chats` `{temporary?: bool, side?: {chat_id, message_id, quote}}` | List/search (saved chats only), create (`side`: a side chat about a passage) |
| `GET/PATCH/DELETE /chats/{id}` | Read (with message tree), rename/update settings, delete (chat, messages, attachments) |
| `POST /chats/{id}/keep` | Turn a temporary chat into a saved one |
| `POST /chats/delete` `{ids: [...]}` | Delete several chats in one transaction; returns the ids deleted |
| `DELETE /chats` `{confirm: "delete all"}` | Delete all saved chats |
| `POST /chats/{id}/messages` | **SSE**: append user message, run the loop, stream the reply |
| `POST /chats/{id}/regenerate` `{message_id}` | **SSE**: new sibling reply |
| `POST /chats/{id}/stop` | Cancel the running generation |
| `GET /chats/{id}/stream` | **SSE**: re-attach to a reply still being written (replays from the start); 204 if none |
| `POST /chats/{id}/tool-approval` `{call_id, approve, always?}` | For tools that ask first; `always` allows the tool for the rest of the chat |
| `GET/PUT /settings` | Defaults, tool settings, appearance |
| `GET /export`, `POST /import` | JSON backup |
| `GET/POST /mcp-servers`, `PATCH/DELETE /mcp-servers/{id}` | Manage MCP servers |
| `POST /mcp-servers/import` `{config}` | Add servers from a pasted `{"mcpServers": {...}}` config |
| `POST /mcp-servers/{id}/restart` | Reconnect and list its tools again |
| `GET /tools` | Every available tool (built-in + MCP) with its on/off and approval state |
| `GET/POST /tools/run_python/env` `{packages}` | run_python's venv: status; create it and install packages |

### SSE event stream

```
event: user_message      {id, parent_id, role, content, created_at, …}   # send only
event: message_start     {message_id, parent_id, model, created_at}
event: reasoning_delta   {text}
event: content_delta     {text}
event: tool_call         {call_id, name, arguments}          # complete args
event: tool_status       {call_id, status: running|needs_approval}
event: tool_result       {call_id, ok, summary, result_preview, duration_ms}
event: message_start     {...}                               # next assistant turn after tools
event: usage             {prompt_tokens, completion_tokens, tok_per_s}
event: done              {finish_reason, think_ms}               # "cancelled" after /stop
event: error             {message}
event: title             {chat_id, title}                        # after the first reply
```

The frontend renders a reply as a sequence of blocks: reasoning → tool calls → text, possibly repeated across tool rounds.

---

## 5. Endpoints and model detection

1. `GET {base_url}/models` (OpenAI standard) gives the model IDs. This works on all target servers.
2. Server-specific extras, detected once per endpoint (`kind: auto` tries them in order and remembers what answered):
   - **llama.cpp**: `GET {root}/props` for `n_ctx`, chat template and modalities.
   - **LM Studio**: `GET {root}/api/v0/models` for `type` (llm / vlm / embeddings), `max_context_length` and load state.
   - **Ollama**: `POST {root}/api/show` per model for context length and `capabilities` (tools, vision, thinking).
   - **vLLM**: `/v1/models` already includes `max_model_len`.
   - **TabbyAPI**: recognised by `owned_by: "tabbyAPI"`, then asked for `/props` like llama.cpp. Models with a null `meta.n_ctx` are shown as not loaded.
3. Hide embedding/rerank models automatically (by type when reported, else name heuristics like `embed`, `rerank`).
4. Anything not reported can be set by the user under Overrides. Unknown capabilities default to "tools on", since most current local models handle tools.
5. The model picker groups by endpoint, has a filter box and "Refresh models", and shows a status dot per endpoint.

---

## 6. Chat completion and the tool loop

`agent_loop.run(chat, new_user_msg)`:

1. Build messages: system prompt (with `{date}` filled in) + active path. Images become `image_url` parts only if the model has vision.
2. Call `POST {base}/chat/completions` with `stream: true`, `stream_options: {include_usage: true}`, sampling params, and `tools` for the tools enabled in this chat.
3. Parse deltas:
   - `delta.reasoning_content` (llama.cpp, vLLM, LM Studio) or `delta.reasoning` → reasoning block.
   - `<think>…</think>` inside content → also reasoning (streaming-safe splitter).
   - `delta.tool_calls[i]` → accumulate `name` and `arguments` by index.
4. If the turn ended with tool calls:
   - Parse the arguments JSON (repair trailing commas or unclosed braces; on failure, return the error to the model as the tool result).
   - **Normalize argument aliases**, as Unsloth does, because local models often say `q`/`search_query` instead of `query`, or `uri`/`href` instead of `url`.
   - Run the calls (in parallel when there are several), each with a timeout; truncate results to the configured limit (default 12,000 chars).
   - Append `assistant(tool_calls)` and `tool` messages, and loop.
5. Stop after **max tool rounds** (default 8). On the last allowed round send `tool_choice: "none"` so the model must answer.
6. Fallback for servers or templates that don't produce native tool calls: detect `<tool_call>{json}</tool_call>` (Hermes/Qwen style) in content and treat it the same. This is behind a per-model override, off unless needed.
7. Duplicate-call guard: an identical call (same name and args) within one reply returns the cached result.
8. Cancellation: `/stop` cancels the httpx stream and any running tool; the partial reply is saved with `finish_reason: "cancelled"`.
9. Timeouts (added after M6): local servers can be slow to start a reply (loading the model, reading a long prompt) and then stream steadily, so there are two limits per model request instead of one. **Until the first token** (reasoning, content or a tool-call delta; default 600 s, from the request, headers included; chunks with no token don't count) and **between chunks** after it (default 180 s). Each round of the tool loop starts the first-token clock again. A timeout fails the reply with a message that says which limit ran out; what streamed before a stall is kept. Both are in Settings › Chat defaults (`timeouts: {first_token, between_tokens}`). While the reply waits, it shows "Waiting for the model · 12s" after 3 s, and after 20 s a note that a local server may be loading the model.
10. Context full (added after M6): a request the server refuses because the conversation is too long is recognised from its error (llama.cpp `exceed_context_size_error`, vLLM / OpenAI "maximum context length", LM Studio "context length of only"; Ollama cuts the prompt itself and doesn't say). The loop then retries once with older tool results replaced by a one-line note (the round being answered keeps its results; short results stay), since fetched pages are usually most of a long chat. The reply's stats say "N older tool results left out to fit" (`stats.context_trimmed`, SSE `context_trimmed {count}`). If it still doesn't fit, or there was nothing to drop, the reply fails with "This conversation no longer fits in the model's context (33,012 tokens; the server allows 32,768). Start a new chat…", with the numbers when the server gives them. A reply that stops for length with the context ≥ 97 % used says "context full" instead of "hit max tokens". From 85 % of the context, a bar above the composer says the chat is nearly full and offers Continue in a new chat and New chat.
11. **Continue in a new chat** (added after M6; in the nearly-full bar, under a context-full error, and in the chat's `⋯` menu): `POST /chats/{id}/summary` has the chat's model summarise the active branch (`summary.py`) in one non-streamed request, with thinking off (sent again without the switch if refused), at most 1,500 tokens, and the first-token timeout as its limit. It reads a plain transcript: user messages and final replies (with earlier rounds' text), attachment names, but no tool results, reasoning or file contents, each message cut to 6,000 characters from the middle (what the user asks is usually above or below a long paste). The transcript is sized to the model's context (≈3 characters a token, room left for the summary). If the server still refuses, it's shrunk by how far over the server says it was, or halved, up to 4 tries, keeping the first message and the latest ones. The app then opens a new chat on the same model and settings (system prompt, sampling, tools; temporary if the original was), with "Continuing from an earlier chat, “title”. Summary: …" in the message box for the user to edit and add to. Nothing is sent until they send it, and the original chat isn't changed. Automatic compaction in place was considered and left out: it gets tangled with branches and regenerate, it's slow at the worst moment on local models, and it hides what the model is told.
12. **Prompt progress** (added after M6): llama.cpp and TabbyAPI endpoints get `return_progress: true` and answer with `prompt_progress` chunks while they read the prompt, passed on as `prompt_progress {processed, total}` without the cached part. The wait line shows "Reading the prompt · 45% · 12s" with a bar, and each report restarts the first-token limit. A server that rejects the field gets the request again without it; `extra_body` can turn it off. `model_info` now says which server software a model runs on, which also makes the Think switch send Ollama its own field (before, it never did).

Small conveniences (added after M6):

- **Regenerate with another model**: the arrow next to Regenerate. `POST /chats/{id}/regenerate` with `once: true` uses that model for one reply; the chat keeps its own.
- **Pinned chats**: `chats.pinned` (migration 5), a "Pinned" group at the top of the sidebar, Pin / Unpin in both chat menus; kept in exports.
- **Replies in the background** (`notify.ts`): `GET /chats` says which chats are `generating` or `needs_approval`, and the list is polled every 2 s while another chat is writing. Those chats get a dot in the sidebar, also when a reply is ready and not seen yet. When the window isn't in front, the tab title says so, and a system notification is shown if turned on (Appearance & data, per browser). The desktop window flashes its taskbar button instead, if Windows says it isn't in front (`document.hasFocus()` isn't reliable in WebView2): WebView2 refused the notification permission there.
- **Copy as plain text** (`plainText.ts`, from the Markdown syntax tree; tables become tab-separated) next to Copy, which copies Markdown.
- **Ctrl+↑** in an empty message box edits the last message.
- **Side questions** (`side.py`, `side.ts`, `SideQuestion.tsx`): select text in a chat, then "Ask side question" opens a popup to discuss it (movable, resizable; the chat stays usable). A side chat is a temporary chat with `Chat.side` set, so tools, approvals, files, edit, branches and regenerate are the same code (`Thread.tsx`, and one store per chat from `store.ts`, picked by `ChatContext`). For each request the model gets the main chat up to the selected message, then the side chat with the passage in its first message; citations number on from the main chat's. It starts with the main chat's settings and allowed tools. One per chat: it stays, and goes on answering, while other chats are open (side chats don't expire when idle); closing the popup, deleting the chat, leaving a temporary chat or reloading deletes it.

**Thinking control** (composer "Think: auto/on/off"): sent only where the model supports it, e.g. `chat_template_kwargs: {enable_thinking: false}` for Qwen3-style templates on llama.cpp/vLLM, or `reasoning_effort` for gpt-oss. "auto" sends nothing.

---

## 7. Tools

Tools are plain OpenAI function definitions in a small registry. Each has `name`, `description`, JSON schema, `needs_approval`, `timeout`, and an async `run(args) -> ToolResult(text, summary, meta)`.

### 7.1 `web_search` (keyless)

```json
{"name": "web_search",
 "description": "Search the web. Returns numbered results with title, URL and snippet. Use fetch_page to read a result in full.",
 "parameters": {"type": "object",
   "properties": {"query": {"type": "string"}, "max_results": {"type": "integer", "default": 5}},
   "required": ["query"]}}
```

Implementation, following Unsloth Studio's approach:
- One `DDGS().text(…, backend=<engine>)` per engine, each in its own daemon thread, 7 s per tier, so a slow or refusing engine doesn't affect the others. (Brave was planned for tier 1 but ddgs returns cloaked Brave links; see M3 notes in §9.)
- **Tiered engines** (reworked after M6): `duckduckgo, yahoo, mojeek` together, then `startpage, wikipedia` if there are fewer than N results, with Yahoo asked once more if it was empty. Merge and dedupe by URL. On 2026-12-19 DuckDuckGo (HTTP 202) and Mojeek (captcha) refused automated searches and Startpage had no results; Yahoo worked but was empty now and then. The app doesn't try to get around refusals.
- Nothing from any engine is a failed result that tells the model to say search isn't working, and not to cite sources or answer as if it had searched.
- Format results compactly for the model: `[1] Title — url\nsnippet`. The UI gets the structured list for the expandable "Searched the web" card and citation chips.
- Cache identical queries for 10 minutes.
- Settings: results per search, region (`wt-wt` default), safe search.
- Risk: scraped engines change or rate-limit. Keep `ddgs` pinned, update it on a schedule, and show "Search failed: try again" as a normal tool result rather than an error that breaks the reply.

### 7.2 `fetch_page`

```json
{"name": "fetch_page",
 "description": "Read a web page as Markdown. If the result says it was cut off, call again with start set to the given offset.",
 "parameters": {"type": "object",
   "properties": {"url": {"type": "string"}, "start": {"type": "integer", "default": 0}},
   "required": ["url"]}}
```

- httpx GET with a browser-like User-Agent, 15 s timeout, 5 MB cap, at most 5 redirects.
- **SSRF guard**: resolve the host, refuse private, loopback, link-local and multicast addresses, and re-check after every redirect. Since the app runs on your LAN, this stops a prompt-injected page from making the model probe your network.
- Extract with `trafilatura.extract(html, output_format="markdown", include_links=True)`, falling back to a plain text pass. Plain text and JSON pass through; PDFs are optional (pypdf) later.
- Paginate by characters (12k a page). Append `[Page cut off: call fetch_page again with start=12000]`.
- Cache by URL for 10 minutes so paging doesn't refetch.

(Unsloth folds both into one `web_search` tool with an optional `url` parameter. Two tools with tight descriptions are clearer for small models; it's a one-line change if a model does better with one.)

### 7.3 `run_python` (included, off by default)

```json
{"name": "run_python",
 "description": "Run a Python snippet and return stdout, stderr and the value of the last expression. Use for maths, data wrangling and checking code.",
 "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}}
```

- Runs `python -I -c` (or a temp file) in a **separate subprocess** with its own temp working directory, a 30 s timeout, an output cap (20k chars) and a minimal environment (no API keys from the app's env).
- Uses its own small venv in the data dir, created on first use, so it can't break the app. `numpy`, `pandas` and `sympy` are optional extras the user can add from Settings.
- **Asks before every run by default**, showing the code in the tool card with Run / Skip. "Always allow in this chat" is a per-chat switch.
- Not a real sandbox. On Windows the process runs with your user's rights, so it stays off until you turn it on, and asking stays the default. The Settings card says so plainly.
- Effort: about a day, mostly the approval flow, which MCP tools reuse.

### 7.4 MCP servers (included)

- Uses the official `mcp` Python SDK: `stdio_client` for local servers (`command` + `args` + `env`) and `streamable_http_client` for remote ones (`url` + headers).
- Config can be pasted in the common `{"mcpServers": {...}}` JSON shape, so existing server configs copy straight in.
- On startup (and on "Restart") each enabled server is connected once and kept running; `list_tools()` results go into the registry as `servername__toolname`, with the server's description and JSON schema.
- Calls go through `call_tool()`. Text content becomes the tool result, image content is shown in the card, and errors are returned to the model as text.
- Every MCP tool **asks first by default**; Settings lets you switch each tool to auto or off.
- Only tools are supported. Resources, prompts and sampling stay out, to keep it small.
- Effort: about a day, plus the Settings screen.

### Approval
`web_search` and `fetch_page` run automatically. `run_python` and MCP tools ask by default: the stream pauses with `tool_status: needs_approval` and the tool card shows Run / Skip.

---

## 8. Frontend

### Screens (as in the mockup)
1. **Conversation**: sidebar (new chat `Ctrl+K`, search, chats grouped Today / Yesterday / Previous 7 days / older, Settings at the bottom); header with model picker, context meter (`6.4k / 32k`) and chat settings (system prompt, sampling); message column; floating composer.
2. **New chat**: centered heading and composer, endpoint/model status line.
3. **Settings**: Endpoints (with Scan localhost), Models (detected values and overrides), Tools, Chat defaults, Appearance & data (theme, reply font, shortcuts, backup).

### Main components
- `Sidebar`, `ChatList` (virtualized once it's long), `ChatSearch`
- `ModelPicker` (grouped listbox, filter, refresh, keyboard navigation)
- `MessageList`, `UserMessage` (edit), `AssistantMessage` = blocks of `ReasoningBlock` | `ToolCallCard` | `MarkdownBlock`, plus `MessageActions` (copy, regenerate, branch, `‹ n/m ›`, stats)
- `ToolCallCard` variants: `WebSearchCard` (query, result count, expandable numbered results), `FetchPageCard` (URL, page, timing), generic JSON card for other tools
- `Composer`: auto-growing textarea, attach, Web search toggle, Tools toggle (count), Think control, Send/Stop; Enter sends, Shift+Enter newline; drag-and-drop and paste images
- `CitationChip`: `[1]` in the answer links to the matching search result
- `SettingsPage` sections

### Streaming
- `fetch` + ReadableStream SSE parser (not `EventSource`, because it needs POST).
- Deltas buffered and flushed once per animation frame, so long replies don't re-render on every token.
- Auto-scroll only while the user is at the bottom; a "Jump to latest" button otherwise.

### Theme tokens (from the mockup)

| Token | Dark | Use |
|---|---|---|
| `bg` | `#262624` | Main background |
| `sidebar` | `#1F1E1D` | Sidebar, code blocks |
| `surface` | `#30302E` | User bubble, composer, menus |
| `surface-2` | `#3A3936` | Hover, selected |
| `card` | `#2B2A28` | Tool cards |
| `border` | `#45433F` | Inputs, menus |
| `text` | `#F3F1EA` | Primary text |
| `text-muted` | `#A8A69C` | Secondary |
| `text-faint` | `#8C8A80` | Labels, meta |
| `accent` | `#D97757` | Send, toggles, active pills |
| `link` | `#E8A386` | Links, citations |

Fonts: claude.ai uses Anthropic's own typefaces, a serif for replies and a sans for the interface. Those aren't freely licensed, so this app uses free fonts in the same roles: **Source Serif 4** for replies, **Inter** for the interface, **JetBrains Mono** for code. Fonts are bundled (no Google Fonts call at runtime), so the desktop app works offline. Settings › Appearance has "Reply font: serif / sans" and a size slider. A light theme uses the same roles on an ivory base (`#FAF9F5` / `#141413`).

---

## 9. Milestones

Each milestone ends in something usable.

**Progress (2026-12-18):** M0 is done and merged into `main`. What it delivered:
- Backend: FastAPI app in `backend/yudus_chat/main.py` with `/api/health`, a JSON 404 for unknown `/api` paths, and the built SPA served with client-route fallback. CLI: `--host`, `--port` (default 8765), `--data-dir` (default from `platformdirs`); `--app` is reserved for M6.
- Frontend: React 19, Vite 8, TypeScript, Tailwind v4 with the theme tokens from §8. `npm run build` writes into `backend/yudus_chat/static/` (gitignored, shipped in the wheel); `npm run dev` proxies `/api` to the backend.
- Tooling: ruff, ESLint, Prettier; pytest (6 tests) and Vitest (2 tests). No CI: checks run locally (commands in `README.md`). `.gitattributes` keeps LF line endings.

M1 is done (2026-12-18), tested against llama.cpp serving Qwen4-35B-A3B. What it delivered:
- Backend: SQLite (`db.py`, migrations by `PRAGMA user_version`) with the `endpoints` table only; endpoints CRUD and `POST /endpoints/{id}/test`; `GET /models` (per-endpoint status, latency, detected server, models with context length and vision where `/v1/models` reports them, embedding/rerank models hidden; cached 60 s, `?refresh=1` bypasses). A base URL with no path gets `/v1`. API keys are never returned (`has_api_key` only).
- Streaming chat: `POST /api/chat` takes the whole conversation (no persistence yet) and streams the §4 events (`message_start`, `reasoning_delta`, `content_delta`, `usage`, `done`, `error`). `reasoning_content` / `reasoning` and `<think>` tags are split out already (`llm/reasoning.py`), since thinking models are the norm; tok/s comes from llama.cpp `timings` when present. Closing the stream (Stop) closes the upstream request, so the server stops generating. M2 replaces `/api/chat` with `/chats/{id}/messages` and keeps the same events.
- Frontend: TanStack Query for endpoints/models, zustand for the chat; model picker (grouped by endpoint, filter, keyboard navigation, refresh, context size); Settings › Endpoints (add, edit on blur, enable toggle, test, remove); composer (Enter / Shift+Enter, Stop); replies via `streamdown/core` (no raw HTML) with Shiki code blocks and KaTeX (`$…$`, `$$…$$`, and `\(…\)` / `\[…\]` rewritten); collapsible "Thought for Ns"; copy, retry, tok/s; auto-scroll with "Jump to latest"; deltas applied once per frame.
- Tests: pytest 21 (respx fake server), Vitest 14 (SSE parser, chat store, math delimiters).
- Not done yet, by plan: sidebar history (M2), think control, server-specific `/props` probes and the context meter (M5), bundled fonts (M5). The JS bundle is ~1.2 MB (Shiki + KaTeX); lazy-loading the Markdown renderer is an option if it matters.

M2 is done (2026-12-18), tested against llama.cpp serving Qwen4-35B-A3B. What it delivered:
- Backend: migration 2 adds `chats`, `messages` (tree), `settings` and an FTS5 index (`messages_fts`, with FTS5 `secure-delete` on, alongside `PRAGMA secure_delete`). `chat_store.py` has one interface over SQLite (saved) and an in-process dict (temporary, dropped after 2 h idle); routes in `routes/chats.py` and `routes/settings.py` as in §4. `/api/chat` from M1 is gone.
- Replies run as background tasks (`generation.py`), not inside the request: closing or reloading the tab doesn't stop them, `GET /chats/{id}/stream` re-attaches, and `/stop` cancels and saves the partial reply (`status: stopped`, `finish_reason: cancelled`). A reply left `streaming` by a crash reads back as "interrupted". Stats saved per reply: tokens, tok/s, think_ms, duration, status, error.
- Titles: the first message becomes a provisional title at once; after the first reply the model writes a 2–6 word title (non-streamed, `chat_template_kwargs.enable_thinking: false`, retried without it on HTTP 400/422). Skipped for temporary chats and renamed chats; on by default (Settings › Chat defaults).
- Frontend: routes `/`, `/chat/{id}`, `/settings` (history API); sidebar with Today / Yesterday / Previous 7 / 30 days / month groups, search (title substring + message words as prefixes), `⋯` menu (Rename inline, Export as Markdown, Delete), select mode (checkboxes, Shift range, Ctrl+click to enter, Select all = all matches, Esc); confirm dialogs; temporary chats (toggle on the new-chat screen, dashed composer, Keep this chat, leave confirm with "Don't ask again", deleted on leave / tab close); edit and resend, regenerate, `‹ n / m ›` on every message with siblings; chat settings panel (system prompt, sampling) that also works before the first message; Settings › Chat defaults and Appearance & data (Delete all chats, type-to-confirm). Shortcuts: Ctrl+K, Ctrl+Shift+Backspace.
- Tests: pytest 39 (tree, branching, edit, errors, search, delete cascade including deleted text gone from the DB file, temporary chats leave SQLite untouched, keep, stop saves partial, late subscribers, titles); Vitest 25 (store: create-on-first-message, branches, edit, stop, re-attach, temporary, drafts; tree helpers; grouping; export).
- Not done, by plan: attachments in messages (M5), tools (M3). Per-model overrides and the context meter are still M5.

M3 is done (2026-12-18), tested against llama.cpp serving Qwen4-35B-A3B (multi-round search → read → paged read → cited answer; follow-ups; stop mid-tool). What it delivered:
- Backend: `tools/registry.py` (specs, JSON repair, alias mapping and type coercion, per-call timeout, result truncation, duplicate-call reuse within a reply), `tools/web_search.py`, `tools/fetch_page.py`, `agent_loop.py`; `GET /tools`; chat `tools` switches (`POST/PATCH /chats`); settings `tools_enabled`, `max_tool_rounds`, `tool_result_limit`, `search`, `text_tool_calls`. Tool calls stream in as deltas (`llm/client.py` accumulates them by index; Ollama-style whole calls and missing ids handled).
- **A reply is still one assistant message**, however many tool rounds it takes: each round that ended in tool calls is kept in `tool_calls_json` as `{content, reasoning, think_ms, calls}` (calls with arguments, result text, summary, UI meta, timing, status); the last round's text is the message's content. Going back to the model, rounds expand to `assistant(tool_calls)` + `tool` messages (with `reasoning_content` for the reply in progress only). This keeps the tree, regenerate and branches exactly as in M2.
- SSE adds `tool_call {round, call_id, name, arguments, think_ms}`, `tool_status`, `tool_result {call_id, ok, summary, meta, duration_ms, cached}`; there is one `message_start` per reply (not one per round, unlike §4's sketch). `usage` is totalled across rounds.
- `web_search`: tiers `duckduckgo, mojeek, wikipedia` then `google, yahoo, startpage`. **Brave is left out**: ddgs 9.16 returns its results as cloaked `search.brave.com/go/…` links. Wikipedia is skipped when the region is `wt-wt` (ddgs would ask `wt.wikipedia.org`). Results without an absolute http(s) URL are dropped. Search runs in a daemon thread with a 15 s budget; cached 10 min. **Results are numbered across the conversation**, so `[n]` in any reply points at one source and follow-ups can cite earlier searches.
- `fetch_page`: the SSRF guard is a custom httpcore network backend: every connection (first request and each redirect) resolves the host, refuses any non-public address (private, loopback, link-local, CGNAT, multicast, IPv4-mapped), and connects to the IP it checked, so DNS rebinding can't slip through; proxies are ignored. trafilatura Markdown with a plain-text fallback; pages end at a line break; untrusted-data note in each result.
- When tools are on, the system prompt gets today's date and a short note on citing `[n]` and treating web text as untrusted.
- Text tool-call fallback (`<tool_call>{json}</tool_call>`, held back from the streamed text): a global setting, off by default. Per-model comes with overrides in M5.
- Frontend: rounds rendered as reasoning → text → tool cards (`WebSearchCard` with numbered results, `FetchPageCard` with page n of m, generic JSON card); citation chips link to the result; composer Web search pill (web_search + fetch_page) and Tools menu (per chat, also before the chat exists); Settings › Tools (availability, results per search, region, safe search, max rounds, result limit, text fallback).
- Tests: pytest 88 (argument repair and aliases, streamed tool-call deltas, text fallback, search tiers/dedupe/numbering with a fake DDGS, SSRF guard incl. redirect to a private host, paging, loop: rounds, history, max-round cutoff, parallel/duplicate/unknown calls, chat switches, stop during a tool); Vitest 30 (rounds in the store, saved rounds, citation linking).
- The page reader sends the headers a browser sends (Chrome user agent, `Accept-Language`, `Sec-Ch-Ua*`, `Sec-Fetch-*`) and nothing more: it doesn't fake a browser's TLS fingerprint. Sites whose bot protection still refuses it (seen: IGN, Wikipedia 403; Reuters 401) get a clear "the site refused automated access; use another source" result.
- Known: on Windows, remote sites resetting connections log harmless `ConnectionResetError` noise from asyncio's proactor.

M4 is done (2026-12-18), tested against llama.cpp serving Qwen4-35B-A3B (Python runs approved, "Always allow" mid-reply, approval after a page reload, MCP calls run and skipped, per-tool policy change). What it delivered:
- **Approval flow**: a tool call that asks first emits `tool_status {status: needs_approval, arguments}` and waits on a future held by the running reply (`agent_loop.Approvals`); `POST /chats/{id}/tool-approval` answers it. Other calls of the round keep running meanwhile; the tool's timeout starts after the answer. Skip returns a "the user chose not to run this" result to the model (`status: skipped`). "Always allow in this chat" is stored per chat (`chats.allow_tools_json`, migration 3) and also answers the reply's other waiting calls of that tool; the chat settings panel lists and revokes them. Stop while waiting saves the call as cancelled; re-attaching after a reload replays the wait, so the buttons come back.
- **`run_python`**: off until turned on in Settings, asks by default (`tool_approval: {run_python: "ask" | "auto"}`). Runs `python -I -X utf8` in its own venv (`<data dir>/python-env`, made with `uv venv` when uv is on PATH, else `python -m venv`, on first use), in a fresh temp directory, with a minimal environment (nothing from the app's, so no API keys), a time limit (default 30 s, Settings) and 20k characters per stream. The last expression is printed like the REPL; tracebacks show the snippet's frames only. Stop kills the process tree. Packages: standard library by default, extras installed from Settings (`uv pip install` or pip).
- **MCP** (`mcp` SDK 2.x): `McpManager` keeps one task per enabled server holding a `Client` over `stdio_client` or `streamable_http_client` (headers via its own httpx2 client); tools go into the registry as `server__tool` and leave it when the server stops or fails. A global switch (`mcp_enabled`, off by default) and one per server; per-tool policy auto / ask (default) / off, applied without reconnecting. Connecting times out after 60 s; errors show with the tail of the server's stderr. Results: text for the model, images shown in the card. Env and header values are never sent back to the UI (`********`, which keeps the saved value on save).
- Frontend: `PythonCard` (code highlighted, output / errors / result) and a generic card for MCP tools (`server › tool`, arguments, result, images), both with Skip / Always allow in this chat / Run; the Tools menu groups MCP tools by server and marks the ones that ask; Settings › Tools has run_python's warning, ask switch, time limit and packages, and the MCP servers card (add form, paste JSON, edit, restart, remove, per-tool policy, status). The reply now follows content that grows after rendering (code highlighting), so the Run button stays in view.
- Tests: pytest 107 (approvals, run / skip / always / stop while waiting through the API, run_python output, tracebacks, timeout, cap, env stripping, kill on stop, MCP against a stdio test server in `tests/mcp_echo_server.py`: tools, policies, env, errors, bad command, the `/mcp-servers` API incl. masking); Vitest 32 (approval events and answering, skipped and still-waiting calls).
- Not tried live: installing extra packages into run_python's venv (the code path is the same `uv pip install` command), and a remote HTTP MCP server (only stdio was tried against a real server).

M5 is done (2026-12-18), tested against llama.cpp serving Qwen4-35B-A3B (image and text file in one message, Think on / off, web search with Think off, context meter, model overrides, light theme, scan, export then import). What it delivered:
- **Detection** (`llm/discovery.py`): after `/v1/models`, each endpoint's server is asked for what it knows. llama.cpp `/props` (per-slot `n_ctx`, `modalities.vision`, `chat_template_caps.supports_tools`, thinking from the template; `/props?model=` per model in router mode), LM Studio `/api/v0/models` (type, loaded context, `tool_use`, load state), Ollama `/api/version` + `/api/show` per model (capabilities, context length, `num_ctx`), vLLM needs nothing extra. `kind: auto` starts from the `owned_by` hint, then tries llama.cpp, LM Studio, Ollama, and remembers what answered (in memory); a fixed kind asks only that server, `generic` asks nothing. Each endpoint card has a Server type select.
- **Overrides** (`model_store.py`, migration 4 `model_overrides`): `PUT /models/{endpoint_id}/{model_id}` (ids may contain `/`); hidden, context length, caps (tools / vision / reasoning), sampling, `extra_body` (merged into each request, never over `model`, `messages`, `tools`…) and `text_tool_calls` per model. `GET /models` returns each model merged, with `detected` and `override` beside it; an all-empty override is deleted. Sampling layers: app defaults < model < chat. A model marked "no tools" gets no `tools` (the composer greys the toggles); unknown tool support still counts as on. Settings › Models lists every model with a show/hide switch and an editor.
- **Think control**: per chat, kept as `params.think` (`on` / `off`; `auto` removes it and sends nothing). Qwen3-style templates get `chat_template_kwargs.enable_thinking`, gpt-oss `reasoning_effort` low / high, Ollama `reasoning_effort` none / high. If the server answers 400 / 422 before streaming, the request is sent again without those fields. The composer's Think pill (auto → on → off) shows unless the model is known not to reason.
- **Context meter**: each reply saves `context_tokens` (the last round's prompt + its completion); the header shows `used / context` with a ring that turns amber at 70 % and red at 90 %.
- **Attachments**: images (PNG, JPEG, WebP, GIF, ≤ 20 MB; scaled to 2048 px on the long side in the browser) and UTF-8 text files (≤ 2 MB, no NUL bytes), 10 per message, by the paperclip, drag and drop or paste. Uploaded first (`POST /chats/{id}/attachments`, base64 JSON, so no multipart dependency), then sent by id; the message keeps `{type: "attachment", id, name, mime, size}` parts and the bytes live in the `attachments` table (cascade, `secure_delete`, part of the delete transaction) or in memory for temporary chats (moved on Keep). Going to the model: images as `image_url` data URLs for vision models, a short note otherwise; text files inline as `<file name="…">` (cut at 200k chars); with no image the parts are joined into one string. `GET /chats/{id}/attachments/{aid}` serves them with `nosniff` and a sandbox CSP. Edit and resend keeps a message's files. (The plan said attachment *files*; a table is simpler and deletes atomically.)
- **Endpoint scan**: `POST /endpoints/scan` probes 127.0.0.1 on 8080, 1234, 11434, 8000, 5000, 5001, 8001, 8081 and marks servers already added; Settings › Endpoints › Scan localhost adds one with a click.
- **Export / import**: `GET /export` is one JSON file: settings, endpoints (no API keys), model overrides, MCP servers (env / header names kept, values left out), saved chats with messages and attachments (base64). `POST /import` only adds: endpoints matched by base URL (chat and override endpoint ids remapped), chats skipped when their id exists, MCP servers by name (disabled when they had secrets), settings validated like `PUT /settings`. In Settings › Appearance & data.
- **Appearance**: light theme (ivory, same roles; `data-theme` on `<html>`, set before first paint from localStorage; Tailwind's `dark:` follows it so Shiki switches github-light / github-dark), Dark / Light / System; reply font serif / sans and size 14–20 px with a live sample. Kept per browser (localStorage), not in the backend. Inter, Source Serif 4 and JetBrains Mono are bundled via `@fontsource-variable/*`, so no font is fetched at runtime.
- **Keyboard shortcuts** (`app/shortcuts.ts`, Ctrl+/ lists them; ⌘ on macOS): Ctrl+K new chat, Ctrl+Shift+K new temporary chat, Ctrl+Shift+F search chats, Ctrl+B sidebar, Ctrl+, settings, Shift+Esc focus the message box, Esc (in the box) stop, Ctrl+Shift+C copy the last reply, Ctrl+Shift+Backspace delete the chat.
- Tests: pytest 123 (`tests/test_m5.py`: probes for each server, generic kind, scan, overrides API and cascade, think fields and retry, params layering and `extra_body`, attachments through the API incl. no-vision note, rejected types, temporary → keep, context tokens, export → import into a fresh app and again); Vitest 38 (uploads then ids, edit keeps files, think in params, context used, file helpers, Markdown export).
- Not tried live: LM Studio, Ollama and vLLM (their probes are tested against recorded response shapes only), and the Ollama / gpt-oss think fields.

M6 is done (2026-12-18). What it delivered:
- **Desktop window** (`desktop.py`, `yudus-chat --app`): the backend runs in a thread of the same process on a socket bound before the window opens (the given port when free, else any free port); the window loads it over HTTP like a tab. If the port already answers `/api/health` as Yudus Chat (browser mode, or a second launch), the window uses that server instead of starting another on the same data. Closing the window stops the server and waits for its lifespan (DB, MCP servers). WebView2 data is kept in `<data dir>/webview` (`private_mode=False`), so localStorage (theme, font, drafts) survives restarts. `--debug` enables DevTools.
- **External links** open in the system browser (`OPEN_EXTERNAL_LINKS_IN_BROWSER` for `target="_blank"`); a capture-phase click handler gives any other off-origin link `target="_blank"`, so the app is never replaced (also in browser mode).
- **Save dialogs**: the page talks to the window only for these, through `window.pywebview.api` (`frontend/src/lib/desktop.ts`): `save_text` (Markdown export) and `save_url` (backup: the backend streams `/api/export` straight to the chosen file, so a big backup doesn't pass through the page; only `/api/` paths are accepted). In a browser the same helpers download as before. Other downloads get pywebview's save dialog (`ALLOW_DOWNLOADS`).
- **Window state**: size, position and maximized in `<data dir>/window.json`, saved on close; bounds are tracked only while the window is in its normal state, so un-maximizing goes back to the right size; a position that is off every screen is dropped (centered instead).
- **CLI**: `--app` / `--browser`, `--open` (browser mode opens the default browser), `--debug`, `--version`. A process with no console (the windowed build) sends stdout/stderr to `<default data dir>/yudus-chat.log` (rotated at 1 MB).
- **Windows build** (`build.bat`, `packaging/`): `npm ci` + `npm run build`, then PyInstaller (`packaging/yudus-chat.spec`) makes `dist/Yudus Chat/` with two executables sharing one `_internal` folder: `yudus-chat.exe` (windowed: the standalone desktop app) and `yudus-chat-browser.exe` (console: serves the app for a browser tab, the usual command line). ~110 MB. No installer: the folder runs where it is and can be moved; data stays in the user data dir. App icon: `backend/yudus_chat/icon.ico`, drawn from the favicon by `packaging/make_icon.py`.
- `run_python` in the packaged app: the exe is not a Python, so the venv is made from an installed Python (`py -3`, `python3`, `python`, skipping the WindowsApps Store stub) or by uv; with neither, the tool says so.
- Tests: pytest 138 (`tests/test_desktop.py`: window state load/save/off-screen/garbage, maximize tracking, save dialogs incl. cancel and path checks, `/api/export` saved through a real server thread, busy-port fallback, CLI modes, log redirection, run_python without Python); Vitest 40 (desktop bridge vs browser download).
- Tried: the PyInstaller build serving the SPA and API, a tool reply through a fake model server (`fetch_page` with trafilatura works in the build), the window opening and closing cleanly with `window.json` written. Not tried: the save dialog by hand.
- Known: ddgs 9.16.1 disables its `google` engine ("backends do not exist or are disabled"), so tier 2 runs as yahoo + startpage; both tiers returned no results on the day of testing, in dev and in the build alike.

| # | Milestone | Contents | Size | Status |
|---|---|---|---|---|
| M0 | Scaffold | uv project, FastAPI app serving a Vite build, dev proxy, lint/format (ruff, eslint, prettier), tests (checks run locally, no CI) | ½ day | ✅ Done (2026-12-18) |
| M1 | Talk to a model | Endpoints CRUD, `/v1/models` detection, model picker, streaming chat (no persistence), Markdown + code | 1–2 days | ✅ Done (2026-12-18) |
| M2 | Real chat app | SQLite, sidebar with history and search, rename, delete chat (single and multi-select, confirm, cascade, secure_delete), temporary chats, auto-title, regenerate, edit and resend, branches, stop, per-chat system prompt and sampling | 2–3 days | ✅ Done (2026-12-18) |
| M3 | Tools + web search | Tool registry, agent loop, `web_search` (ddgs tiers), `fetch_page` (SSRF guard, trafilatura, paging), tool cards, citations, composer toggles, arg aliasing, text tool-call fallback | 2–3 days | ✅ Done (2026-12-18) |
| M4 | More tools | Approval flow, `run_python`, MCP client and its Settings screen | 2 days | ✅ Done (2026-12-18) |
| M5 | Polish | Reasoning blocks + think control, server-specific detection (llama.cpp/LM Studio/Ollama), overrides, context meter, image and text attachments, endpoint scan, export/import, light theme, font setting, keyboard shortcuts | 2–3 days | ✅ Done (2026-12-18) |
| M6 | Desktop app | pywebview window (`--app`), external links, save dialogs, window state; PyInstaller build via `build.bat` | 1 day | ✅ Done (2026-12-18) |

---

## 10. Testing

- **Backend unit tests** (pytest): SSE delta parsing (reasoning_content, `<think>` split across chunks, tool-call deltas split across chunks), argument repair and aliasing, SSRF guard (IPv4/IPv6, redirects to private IPs, DNS rebinding), page pagination, message-tree path building, delete cascade (no rows or files left), temporary chats never touching SQLite (assert the DB is unchanged after a temporary conversation).
- **Agent loop tests** against a fake OpenAI server (`respx`) that scripts multi-round tool calls, max-round cutoff and cancellation.
- **Search**: mock `DDGS` for the tier logic; one opt-in live test (`-m live`) to notice when engines break.
- **Manual matrix** before each release: llama.cpp, LM Studio and Ollama, each with one tool-capable model (Qwen3, Gemma 3, gpt-oss) and one vision model.
- **run_python**: timeout, output cap, env stripping, approval required. **MCP**: a tiny stdio test server in `tests/` checks list/call/error paths and restart.
- Frontend: Vitest for the stream parser and stores. End to end: `tests/test_e2e.py` (`-m e2e`, Playwright with the installed Edge) sends a message to a fake model server and checks the search card, the cited reply, the title and a reload.

---

## 11. Security and ops

- Binds to `127.0.0.1` by default. `guard.py`, an ASGI middleware in front of the SPA and `/api`, decides who may connect (added after M6):
  - **Other websites**: a request whose `Origin` is another site (or `null`) gets 403; loopback origins pass, for the Vite dev proxy. Without a token, `Host` must be a loopback name (`127.0.0.1`, `localhost`, `[::1]`, `*.localhost`), else 421. That stops **DNS rebinding**, where a page rebinds its own name to 127.0.0.1 and would otherwise reach the whole API (MCP stdio commands, `run_python`).
  - **LAN**: a host that isn't loopback needs `--token` (or `YUDUS_CHAT_TOKEN`; `--token new` makes one, at least 16 URL-safe characters). The printed `/?token=…` link sets an HttpOnly, SameSite=Strict cookie and redirects without the token; scripts send `Authorization: Bearer`. With a token every request needs it, loopback included, and `Host` isn't checked (the token covers rebinding). The desktop window signs itself in the same way.
- **Database copies** (`db_backups.py`, added after M6) in `<data dir>/backups`: one before a schema upgrade (last 2 kept) and one a day while the app is used (last 3), made with SQLite's backup API and checked before older ones are dropped. A database with no chats isn't copied, so a lost one can't push out good copies. Deleting chats deletes them from the copies too (`secure_delete`); a copy that can't be cleaned is removed.
- **One app per data folder** (`data_lock.py`, added after M6): an OS lock on `<data dir>/app.lock`, dropped when the process ends, crash included. The file holds the running app's address: a second window uses that app (and starts its own server when that app is closed: `BackendKeeper`), a second browser-mode start opens it (`--open`) or stops and says where it is.
- API keys are stored in SQLite in the user data dir, never sent to the frontend after saving (shown masked).
- Model output rendered as Markdown with raw HTML disabled; links open with `rel="noopener noreferrer"`.
- Fetched page text goes to the model wrapped as untrusted data, and the system prompt tells the model to treat it as such.
- Logs: one line per request and tool call, no message content unless `--debug`.

---

## 12. Still open

1. ~~pywebview or browser-only~~: decided in M6: both. `--app` opens the pywebview window; browser mode is unchanged.
2. ~~Python packages for `run_python`~~: decided in M4: standard library only by default; Settings › Tools installs extras (e.g. `numpy pandas sympy`) into its venv.
