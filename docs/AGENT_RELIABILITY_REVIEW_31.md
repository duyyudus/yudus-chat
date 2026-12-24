# Agent reliability review 31

Reviewed commit `39bf39c` against [review 30's Status](AGENT_RELIABILITY_REVIEW_30.md#status), [the log](LOG.md#L7), and [the browser file rules](BRIEF.md#L375). All four Review 30 fixes held under the focused suites, 2,000 additional download-order seeds, Edge E2E tests, and local probes (including cross-origin iframe popups and downloads in a real browser). I found three new reproducible issues and one minor formatting snag.

**Prioritize the `browser_save` executable blocklist bypass first.** A model can save blocked script/program extensions (`.bat`, `.ps1`, `.cmd`, `.exe`, `.sh`) without an approval prompt when `browser_save` is auto-allowed by adding trailing whitespace, quotes, or (on Windows) a trailing dot to `path`.

## 1. P1 — `browser_save` `PROGRAMS` blocklist is bypassed by whitespace, quotes, or trailing dots in `path`

I ran [browser_save](../backend/yudus_chat/tools/browser.py#L1095) in a real local browser (via `offer` and `url`) and through `CallRunner` with `needs_approval=False` (simulating "Always allow"):

| Source | `path` argument | Prompted (`_asks_save`) | Result | Written on disk |
|---|---|---|---|---|
| `offer: data.csv` | `evil_plain.bat` | No | Blocked | *(none)* |
| `offer: data.csv` | `evil_space.bat ` | No | Saved | `evil_space.bat` |
| `offer: data.csv` | `"evil_quoted.ps1"` | No | Saved | `evil_quoted.ps1` |
| `offer: data.csv` | `'evil3.exe'` | No | Saved | `evil3.exe` |
| `url: /file` | `"sub/u2.cmd"` | No | Saved | `sub/u2.cmd` |
| `url: /file` | `u4.sh\t` | No | Saved | `u4.sh` |
| `offer: payload` (no ext) | `evil_dot.bat.` | No | Saved | `evil_dot.bat.` and `evil_dot.bat` (Windows trailing-dot / ADS normalization) |

[The blocklist check](../backend/yudus_chat/tools/browser.py#L1213-L1219) inspects `Path(wanted).suffix.lower()` on the raw `wanted` string, whereas [Place.of](../backend/yudus_chat/tools/browser.py#L868-L872) strips whitespace and surrounding quotes (`wanted.strip().strip("\"'").strip()`) when building the destination path. For extensionless offers on Windows, `Path("evil_dot.bat.").suffix` is `""`, so `place.free()` passes `evil_dot.bat.` straight to Win32, creating a trailing-dot file that also normalizes to `evil_dot.bat` for `:Zone.Identifier` and fails standard `shutil.rmtree` cleanup.

**Fix and verify.** Check `PROGRAMS` against the resolved destination filename(s) — `safe_name(d.name)` and `place.path.name.rstrip(" .")` (or the final `place.free(folder, d.name)` path) — and reject or strip trailing dots/spaces in destination filenames on Windows. Test trailing spaces/tabs, single/double quotes, subdirectories, mixed case, and trailing dots with extensionless offers for both `offer` and `url` (including auto-allowed `CallRunner` runs).

## 2. P2 — Model `browser_save` (and `browser_act`) waiting on a busy folder or download is unprotected from idle shutdown and `MAX_HELD` eviction

Commit `39bf39c` added `d.waiting` checks to [ChatBrowser.idle](../backend/yudus_chat/browser/session.py#L493-L495) and [ChatBrowser.offered](../backend/yudus_chat/browser/session.py#L817-L823) so a pane save waiting on a busy folder is neither killed by `_watch_idle` nor evicted when 10 other downloads arrive. The agent's own `browser_save` waits on the same `workspace.claim` (and in `_came`/`_finished`), yet neither protection covers it:

| Active operation (pane closed) | `chat.used` refreshed? | `chat.idle(now)` past `IDLE_SECONDS` | Observed outcome |
|---|---|---|---|
| Pane `save_file` waiting on busy folder | Yes (`Viewer.handle`) | `False` (`d.waiting=True`) | Protected |
| Model `browser_save` (`offer`) waiting on busy folder | No | `True` (`lock.locked()=True`, `d.waiting=False`) | `_watch_idle` stops browser mid-call → `_NotSavedError: You didn't save data.csv: the browser was closed.` |
| Model `browser_save` (`ref`) waiting on busy folder | No (even after completion) | `True` | Same idle-kill exposure |
| Model `browser_act` running a `wait` step | Only after steps finish (`_after`) | `True` during execution | Same idle-kill exposure |
| In-progress download (`done=False`), pane closed | No | `True` | Browser stopped mid-download |
| Model `browser_save` waiting on busy folder while 10 other offers arrive | — | — | Target download evicted and unlinked; `browser_save` falsely reports `"You didn't save data.csv: the user has just saved or removed it in the browser pane."` |

[ChatBrowser.used](../backend/yudus_chat/browser/session.py#L507) is updated only in `ready()` and `Viewer.handle()`, never when entering [browser_save](../backend/yudus_chat/tools/browser.py#L1095) or [browser_act](../backend/yudus_chat/tools/browser.py#L745). Meanwhile [ChatBrowser.idle](../backend/yudus_chat/browser/session.py#L493-L495) ignores `self.lock.locked()` and in-progress downloads (`not d.done.is_set()`), and [ChatBrowser.offered](../backend/yudus_chat/browser/session.py#L818-L819) only skips `d.taken` and pane `d.waiting`.

**Fix and verify.** Refresh `self.used` on every browser tool entry (or lock acquisition) and treat `self.lock.locked()` and in-progress downloads (`not d.done.is_set()`) as busy in `idle()`. Protect a download that `browser_save` is waiting to write from `MAX_HELD` eviction without falsely triggering the pane's `"Waiting for the folder…"` UI state. Test `idle()` and `MAX_HELD` eviction while `browser_save` waits on `workspace.claim`, plus `idle()` during `browser_act` and in-progress downloads.

## 3. P2 — A popup destroyed right after `Target.attachToTarget` leaves a permanent zombie tab in `chat.tabs`

**Reproduced over a real `Cdp.connect()` loopback WebSocket.** When the browser sends a `Target.attachToTarget` success response immediately followed by `Target.targetDestroyed` (as happens when a download-only popup closes right after attach):

- `lost("P1")` runs before [adopt](../backend/yudus_chat/browser/session.py#L539-L545) appends the tab: it pops `"P1"` from `self.opening` and returns because `"P1"` is not yet in `self.tabs`.
- `adopt("P1")` then appends the dead `Tab("P1", "sP1")` to `self.tabs`, registers `browsers.sessions["sP1"]`, and fails on `Page.enable` (`CdpError`).
- [popup](../backend/yudus_chat/browser/session.py#L569-L573) catches `CdpError`, checks `if target in self.opening:` (now `False`), and skips `self.lost(target)`.

Observed impact after `P1` closes:
- `chat.tabs` permanently retains `('P1', 'sP1')` and `browsers.sessions` leaks `'sP1'`.
- `chat.source('P1')` returns the dead `Tab('P1')`, so [_from](../backend/yudus_chat/tools/browser.py#L125-L135) reports `'tab 3'` instead of `'a tab that is closed by now, opened by the page,'`.
- Opening a grandchild `G1` from `P1` and closing `G1` switches `chat.tab` to the dead `P1` instead of surviving ancestor `A`; the next `browser_read` fails with `The page couldn't be read: Session with given id not found`.

**Fix and verify.** Track destroyed/cancelled popup targets (or check `target not in self.opening` after `Target.attachToTarget` when adopting a popup) so a destroyed target is never added to `self.tabs` or `browsers.sessions`, and always run cleanup (`self.lost(target)`) in `popup()`'s error path even if `target` was already popped from `self.opening` (gating only the user-facing error note on `target in self.opening`). Test back-to-back `attachToTarget` + `targetDestroyed` over `Cdp`, asserting no zombie tab/session remains, `_from` reports a closed popup, and closing a grandchild returns to `A`.

## Minor note

- In [tools/browser.py](../backend/yudus_chat/tools/browser.py#L135) and [line 1264](../backend/yudus_chat/tools/browser.py#L1264), `_from()` includes a trailing comma (`"a tab that is closed by now, opened by the page,"`) for `_head()`'s `"… offers"`, producing a stray `,.` in `browser_save`'s late-file message (`Another file waits now: 'data.csv', from a tab that is closed by now, opened by the page,.`).

## Verification

All four Review 30 regression scenarios passed, including [pane save during Python runs](../tests/test_browser.py#L1466), [rechecking after folder wait](../tests/test_browser.py#L1518), [second file while folder is busy](../tests/test_browser.py#L1559), [nested popup close orders](../tests/test_browser.py#L1614), [originating tab wording](../tests/test_browser.py#L1648), [browser pane busy/removed saves in Edge](../tests/test_e2e.py#L1817), and [stylesheet deletion/restoration in Edge](../tests/test_e2e.py#L2287).

- All 126 tests in `test_browser.py`, `test_download_orders.py`, and `test_preview.py` passed. An additional 2,000 download orders passed over seeds `30000-32000`.
- All 21 selected Edge tests, 257 frontend Vitest tests (26 files), TypeScript typechecking, `ruff check`, and `ruff format --check` passed.
- Ran focused backend and Edge suites on Windows using isolated temp folders, local HTTP/WebSocket servers, and a fake model. Did not run the full backend or Edge suite, a live model, public websites, or macOS/Linux. Temporary probe scripts and directories were kept outside the repo and cleaned up; application code and permanent tests are unchanged.

## Status

All three held, and so did the comma. They are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (Browser).

1. **Programs.** `Place.of` now checks the resolved path, before anything is asked, clicked or loaded, and the file's own name is checked as before. Names that end in a dot or a space are refused rather than changed, and so are names with a colon: `evil.bat::$DATA` also got through, and is `evil.bat` to Windows. Also found: a path without an ending gets the file's, so `AGENTS` became `AGENTS.md`, and `server` became `server.pem`, without the question that these names always bring. Now the model has to give the whole name, and the user is asked. A quoted `"page.html"` is now taken for a page, as without quotes.
2. **Idle stop and the limit of ten.** Every browser tool call now goes through `ChatBrowser.at_work`, which counts as use from its start to its end. A call's own files aren't pushed out by newer ones. This is kept apart from the pane's `waiting`, so the pane doesn't say that the user's save waits. One difference from the advice: a download counts as use while data comes. After 20 minutes with none it doesn't, or a dead one would keep the browser open for good.
3. **Pop-ups that close at once.** `adopt` looks after attaching whether the tab still exists, and adds nothing if not. `popup` always cleans up, and only the note depends on whether the tab closed by itself.
4. **The comma** belongs to the one sentence that needs it.

**Tests**, which fail on the reviewed commit: 14 ways to write a path, each with a waiting file, an address and a link, with "Always allow"; added endings; a call that waits for the folder, long after the last use and with 13 more files coming, for a named file, a click and a wait; a wait step; a download that goes on and one that stopped; and a pop-up destroyed right after the answer, over a real WebSocket, with a file and a pop-up of its own. One that closes a little later was handled before, and is tested too. Another 1,000 download orders passed.
