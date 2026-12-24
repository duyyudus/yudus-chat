# Agent reliability review 32

Reviewed the working tree based on `39bf39c`, including [review 31's Status](AGENT_RELIABILITY_REVIEW_31.md#status), [the log](LOG.md#L7), and [the browser file rules](BRIEF.md#L373). All three Review 31 fixes and the comma fix held under the focused suites and probes (all 14 `PROGRAMS` path variants, added-ending guards, active-tool `at_work` idle protection, `browser.wanted` eviction protection for the primary file, and back-to-back popup destruction over `Cdp`). I found four new reproducible issues in the new code, plus a deterministic seed failure in `test_download_orders.py` over `40000-42000`.

**Prioritize the `_asks_save` always-ask bypass first.** When `browser_save` is auto-allowed ("Always allow"), wrapping a protected path in single-outside-double quotes (`'"AGENTS.md"'`, `'"CLAUDE.md"'`, `'"SKILL.md"'`, `'"server.pem"'`, `'"credentials.json"'`, `'".env"'`, `'".claude/note.txt"'`) writes those files directly to disk with zero approval prompt.

## 1. P1 — `_asks_save` always-ask guardrail is bypassed by single-outside-double quotes in `path`

I ran [browser_save](../backend/yudus_chat/tools/browser.py#L1125) through `CallRunner` with `needs_approval=False` (both in a real local browser for `url`/`ref` and via waiting `offer`):

| Source | `path` argument | Prompted (`_asks_save`) | Result | Written on disk |
|---|---|---|---|---|
| `url` (`/file`) | `AGENTS.md` | Yes (1) | Saved | `AGENTS.md` |
| `url` (`/file`) | `'"AGENTS.md"'` | No (0) | Saved | `AGENTS.md` |
| `ref` (`Data`) | `'"CLAUDE.md"'` | No (0) | Saved | `CLAUDE.md` |
| `url` (`/file`) | `'"SKILL.md"'` | No (0) | Saved | `SKILL.md` |
| `url` (`/file`) | `'"server.pem"'` | No (0) | Saved | `server.pem` |
| `offer` (`data.txt`) | `'"credentials.json"'` | No (0) | Saved | `credentials.json` |
| `offer` (`data.txt`) | `'".claude/note.txt"'` | No (0) | Saved | `.claude/note.txt` |
| `url` (`/file`) | `'".env"'` | No (0) | Saved | `.env.html` (or `.env` for binary) |
| `write_file` control | `'".env"'` | Yes (1) | Failed (`Invalid argument`) | *(none)* |

[_asks_save](../backend/yudus_chat/tools/browser.py#L1048-L1053) resolves `args["path"]` via [Folder.resolve](../backend/yudus_chat/tools/files.py#L129-L132), whose `.strip('"').strip("'")` strips `"` then `'` only once—leaving `'"AGENTS.md"'` intact so `_is_special` returns `False`. [Place.of](../backend/yudus_chat/tools/browser.py#L881-L883), however, runs `wanted.strip().strip("\"'").strip()`, stripping both quote styles in any nesting order and writing `AGENTS.md`, `server.pem`, `.env`, etc. Even [Place.free's added-ending guard](../backend/yudus_chat/tools/browser.py#L920-L927) misses `'".env"'` because it computes `asked = _is_special(self.path.relative_to(folder.root))` on the already-stripped `Place.path` (assuming `_asks_save` asked when it did not). Notably, [files.is_private_change](../backend/yudus_chat/tools/files.py#L699-L704) already handled `.strip("\"'")`.

**Fix and verify.** Have `_asks_save` resolve through `Place.of(folder, str(args["path"])).path` (or share one canonical normalization helper with `Place.of` and `Folder.resolve`) so `_asks_save`, `Place.of`, and `Place.free` can never disagree on path normalization. Test nested quotes (`'"AGENTS.md"'`, `' ".env" '`, `'"server.pem"'`, `'"credentials.json"'`, `'".claude/note.txt"'`) across `offer`, `url`, and `ref` with `needs_approval=False`, asserting `asked == 1`.

## 2. P2 — A long download that finishes past `IDLE_SECONDS` immediately becomes eligible for idle shutdown before it can be saved

I simulated a 25-minute active download (`chat.used = now - (IDLE_SECONDS + 300)`, pane closed, no tool lock held) with bytes arriving up to completion:

- While downloading (`state="inProgress"`, `receivedBytes=1000`): `chat.idle(now)` was `False` (protected by `d.moved`).
- **0 ms after completion** (`state="completed"`, `receivedBytes=2000`): `d.done.set()` ran, removing `d` from `moved = [d.moved for d in self.downloads if not d.done.is_set()]` in [ChatBrowser.idle](../backend/yudus_chat/browser/session.py#L496-L504), while `self.used` remained 25 minutes old. `chat.idle(now)` flipped straight to `True`.
- On the next `_watch_idle` tick (0–60 s later), `browsers.stop()` kills the browser, sets `d.problem = 'the browser was closed'`, and clears `chat.downloads`, losing the just-finished file before the user or model can save it.

[ChatBrowser.progress](../backend/yudus_chat/browser/session.py#L884-L900) updates only `d.moved`, never `self.used`.

**Fix and verify.** Update `self.used = time.monotonic()` in `ChatBrowser.progress()` whenever new bytes arrive (`d.size != size`) or when a download completes (`state == "completed"`). Stalled downloads with zero new bytes still time out after `IDLE_SECONDS`, while a completed download gets a fresh `IDLE_SECONDS` grace period to be saved. Extend [test_a_download_that_goes_on_keeps_its_browser](../tests/test_browser.py#L1731) to complete the download past `IDLE_SECONDS` and assert `not chat.idle(time.monotonic())`.

## 3. P2 — A second file from the same click/wait arriving during a busy folder wait can be evicted at `MAX_HELD`, causing `browser_save` to silently save the first file

I held `workspace.claim(work, alone=True)`, started an unnamed `browser_save({"path": "report.csv"})`, let Tab A deliver `made.csv` (`d1`, added to `chat.wanted` by [_came](../backend/yudus_chat/tools/browser.py#L1087)), and waited until `browser_save` queued on `workspace.claim`. While it waited:

1. Tab A delivered a second file `data.csv` (`d2`, with `d2.click is chat.clicked == True`, `d2 in chat.wanted == False`).
2. `MAX_HELD` (10) unrelated downloads arrived from Tab B. [ChatBrowser.offered](../backend/yudus_chat/browser/session.py#L845-L851) protected `d1` (`d1 in self.wanted`), evicted and deleted `d2`.
3. When the folder lock released, [browser_save's post-claim recheck](../backend/yudus_chat/tools/browser.py#L1258-L1262) saw only `d1` in `browser.downloads` and silently wrote `FIRST` to `report.csv` (`ok=True`) instead of declining to guess between `made.csv` and `data.csv`.

**Fix and verify.** Protect downloads matching the active click/wait (`d.click is self.clicked` while a call is active, or add matching arrivals to `self.wanted` in `offered()`) from `MAX_HELD` eviction until the call exits `at_work()`. Extend [test_a_call_that_waits_keeps_its_browser_and_its_file](../tests/test_browser.py#L1688) for `click` and `wait` with a second same-tab file arriving before the `MAX_HELD + 3` unrelated offers, asserting `"2 files came"` and nothing written.

## 4. P2 — Non-popup `adopt()` leaks a dead tab and session if setup fails after `Target.attachToTarget` before `Target.targetDestroyed`

Over a real `Cdp.connect()` loopback WebSocket, I called `chat._new_tab()` where `Target.createTarget` and `Target.attachToTarget` succeeded and `Page.enable` returned a `CdpError` (`Target closed`) without a preceding `Target.targetDestroyed` event:

- `_new_tab()` raised `CdpError`, leaving `chat.tabs = [('T1', 'sT1', frame='')]`, `chat.tab = None`, and `browsers.sessions = ['sT1']`.
- Unlike [popup](../backend/yudus_chat/browser/session.py#L592-L598), [adopt](../backend/yudus_chat/browser/session.py#L551-L580) has no error handler removing `tab` from `self.tabs` and `self.browsers.sessions` if any CDP command after `self.tabs.append(tab)` (`Page.enable`, `getFrameTree`, `Runtime.evaluate`, `Emulation.*`, or `pick`) fails. (In [test_a_popup_that_closes_while_it_is_taken_over_leaves_nothing](../tests/test_browser.py#L1780), the fake server explicitly emitted `Target.targetDestroyed` before failing `Page.enable`, masking this path.)

**Fix and verify.** Wrap the post-append setup in `adopt()` in `try ... except BaseException: self.lost(target); raise` so any failed adoption (popup or `_new_tab()`) cleans up `self.tabs` and `self.browsers.sessions` regardless of event ordering. Test `_new_tab()` / `adopt()` failing on `Page.enable` without `Target.targetDestroyed` and assert `chat.tabs` and `browsers.sessions` remain empty.

## Download-order seed `41263` (`DOWNLOAD_SEEDS=40000-42000`)

Running 2,000 additional seeds (`40000-42000`) hit 1 failure on seed `41263` (`AssertionError: the file came and wasn't saved`):

- With `pace = 0.25` and two multi-step `run()` chains queued, `_came`'s `left = 100` polls ran out while `new0` was still in `chat.opening` and `d2` was still queued (`remaining_events = 3 [4, 2, 1]`).
- Two related causes: (a) [_came](../backend/yudus_chat/tools/browser.py#L1076-L1099) only extends its wait for `tab.loading or browser.opening` (`loads`) after a first file arrives, not while waiting for the first file from an opening popup; and (b) `test_download_orders.py` asserts `said.ok` unconditionally even when random `pace = 0.25` delays the own download past 100 pauses.

## Verification

All Review 31 regression tests passed, including [program path variants](../tests/test_browser.py#L1114), [added-ending special-name checks](../tests/test_browser.py#L1146), [waiting call idle/eviction protection](../tests/test_browser.py#L1688), [active `browser_act` idle protection](../tests/test_browser.py#L1721), [ongoing vs stalled download idle checks](../tests/test_browser.py#L1731), and [popup closing during `adopt`](../tests/test_browser.py#L1746).

- All 137 tests in `test_browser.py`, `test_download_orders.py` (default seeds `0-300`), and `test_preview.py` passed.
- Extra download-order seeds (`40000-42000`): 5/6 parts passed; part 3 failed deterministically on seed `41263`.
- `ruff check .` and `ruff format --check .` passed.
- Ran on Windows with local HTTP/WebSocket servers, isolated temp folders, and a fake model (did not re-run Edge E2E or frontend suites since no frontend/E2E files changed in this round, nor the full backend suite, a live model, public websites, or macOS/Linux). Probe scripts stayed in scratch storage outside the repo; application code and permanent tests were left unchanged.

## Status

All four held, and so did both causes for the seed. They are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (Browser).

1. **Quotes around a path.** `files.bare` takes off quotes and spaces, however they are nested. `Folder.resolve`, `Place.of`, `copy_file` and the check for private files all use it, so they can't disagree. This also makes `write_file` with `'".env"'` ask and then write `.env`, where it failed before.
2. **A long download that ends.** New data and the end of a download now count as use of the browser. That also made the separate time for each download needless.
3. **A second file pushed out.** A file that comes from the click or wait of a running call is kept from the moment it is offered until the call ends.
4. **Tabs that fail.** `adopt` takes back what it added if anything after it fails. The tab is then closed in the browser too, as nobody could see it. A pop-up's is closed only after the app has looked whether it closed by itself, or the model wouldn't hear of the failure.

**The seed.** For the first file, a call now waits up to 10 seconds more while the page, or a tab opened from it, still loads; other tabs don't count. After that it still gives up, so the test no longer asks for a file that hadn't begun to come by then. It does ask that the call waited for its 10 seconds.

**Tests**, which fail on the code as reviewed: seven paths, six of them in nested quotes, with a waiting file, an address and a link, each asking once; a download that pauses, goes on and ends, long after the last use; a second file followed by 13 others, for a click and a wait; a pop-up and a new tab that fail without news of their end, over a real WebSocket; and how long a call waits while a tab opens or loads. The seeds 40000-42000 pass.

**After a second look** at these fixes, one minor point was left, and it is fixed. Using an unrelated tab, in the pane or by the model, made the app forget the last click. `ChatBrowser.touched` now forgets it only if the tab shown is the click's own or was opened from it. Even a key press in the click's own tab also took away the protection of a second file while the save waited. So what a running call waits for is now kept apart (`awaited`), until the call ends. Tested with a key, a click and a new page in another tab, a key in the same tab, and with 13 other files coming during a click's or a wait's save.
