# Agent reliability review 3

Reviewed the working tree based on `f4b9395`, including uncommitted files, after the [eight follow-up fixes](AGENT_RELIABILITY_FOLLOWUP.md#status). The regression cases for all eight pass. The two highest priorities are binding an approval to the exact target of an edit and to the browser element the user reviewed.

## Previous findings

| Previous finding | Result |
|---|---|
| Replayed approval | The API rejects the previous approval ID. The target itself can still change in cases 1 and 2 below. |
| Windows replacement retries | Revalidation on retry and the exclusive writer fallback passed. The documented crash risk during in-place writes remains. |
| Uncertain calls on other branches | Continue, Regenerate, and editing the parent now consult chat-wide history. |
| Timeout and transport loss | Sequential retry protection passed. Calls already queued in the same round need another check. |
| Stop before task startup | The generation now exits through cleanup. |
| Stop during folder preparation | Stop waits for the writer. |
| Undo after compaction | The request includes the correction after the saved notes. |
| Total call limit | The cap holds across batches. Skipped calls still consume the execution budget. |

## Findings from additional probes

### 1. P0 — An approved edit can move to another section

**Reproduced through the API.** A temporary file contained these settings.

```ini
[demo]
enabled=false
[production]
enabled=true
```

The preview changed the demo value to true on line 2. While the prompt was open, I switched the two values externally. Approving the original prompt changed the production value on line 4. Both values ended up true. The app displayed one preview and reported success.

[The edit plan](../backend/yudus_chat/tools/files.py#L1065) retains only added and removed lines for [approval comparison](../backend/yudus_chat/tools/files.py#L744). Those lines were identical even though the section and location changed. The new approval ID protects against stale responses only when the app detects a changed plan.

**Fix and test.** Revalidate the target against its original location and enclosing context. If the same target cannot be established, show a fresh diff. A conservative option is to reapprove every changed file version. If keeping [the unrelated-edit optimization](../tests/test_reliability.py#L238), test both a moved match and a changed section heading at the same line number.

### 2. P0 — Browser approval can click a different tab's button

**Reproduced in a real browser on two local test pages.** The preview showed “Click button Show details” on tab 1. I opened tab 2 before returning approval. Its first button had the same numeric reference and was labeled “Confirm order.” The tool clicked that button and reported success. Both buttons only changed their own text.

[Preview](../backend/yudus_chat/tools/browser.py#L468) releases the browser lock, and [execution](../backend/yudus_chat/tools/browser.py#L585) resolves the number against the active tab. [Reference allocation](../backend/yudus_chat/browser/session.py#L158) starts at 1 per tab. The automatic link path also separates classification from execution.

**Fix and test.** Bind the plan to the tab, document or navigation generation, frame, and target identity. Revalidate inside the execution lock immediately before the action. Reject or re-preview when the tab, document, button label, link destination, or dialog changed. Test both approved actions and automatically allowed navigation. Keep the browser usable while waiting for user input.

### 3. P1 — A committed file edit can appear to fail and run twice

**Reproduced with an injected checkpoint write failure.** I changed `second` to `second plus` and failed the first manifest update after the file replacement. The call returned an ordinary error. The fake model retried the same edit under an existing chat allowance. The resulting file contained `second plus plus`.

[Checkpoint finalization](../backend/yudus_chat/tools/files.py#L866) happens after replacement. [The runner](../backend/yudus_chat/tools/registry.py#L567) clears uncertainty for every failure of an all-or-nothing tool. A file replacement can succeed even when recording it fails.

**Fix and test.** Record the commit boundary explicitly. Preserve the committed result and file hash, report any degraded Undo metadata separately, and retry only the metadata update. If the resulting state cannot be established, require confirmation before a retry. Inject failure after replacement and assert exactly one content mutation.

### 4. P1 — Identical changing calls can bypass uncertainty checks within a round

**Reproduced with a fake changing tool.** With one execution slot and two identical calls, the first performed its effect and lost its response. The queued call then ran without asking. The stored statuses were `unknown` and `done`. In a second probe with normal concurrency, the second call succeeded before the first lost its response. The next reply ran a third identical call without asking.

[The decision to ask](../backend/yudus_chat/tools/registry.py#L506) precedes [waiting for a slot](../backend/yudus_chat/tools/registry.py#L546). [Recovery](../backend/yudus_chat/generation.py#L821) treats a later successful entry in model order as resolving the earlier one, even if the calls overlapped.

**Fix and test.** Serialize identical mutations by operation key, recheck uncertainty at dispatch, and associate a successful confirmed retry with the specific unresolved attempt. Test a queued duplicate and reversed completion order. An unrelated success must not clear the unresolved attempt.

### 5. P1 — Stop during attachment upload still sends the prompt

**Reproduced in a temporary Vitest store test.** I blocked the upload response, pressed Stop, then released the upload. The request sequence was chat creation, attachment upload, Stop, and finally a new message POST. The backend had no generation to stop during the upload.

[Send](../frontend/src/features/chat/store.ts#L748) marks the UI as streaming before uploading. [Stop](../frontend/src/features/chat/store.ts#L857) sets a flag that [stream initialization](../frontend/src/features/chat/store.ts#L372) clears.

**Fix and test.** Give each send a cancellation signal before creating the chat. Preserve it through uploads and stream creation. Check it after each await and before posting the message. Restore a usable composer on cancellation. Assert no message POST after Stop during the first or last upload.

### 6. P1 — MCP caching can hide a change and suppress a requested operation

**Reproduced with the MCP adapter and a fake counter.** In one reply, read returned 0, increment returned 1, the next read returned cached 0, and another increment returned cached 1. The counter stayed at 1.

[MCP tools](../backend/yudus_chat/tools/mcp_tools.py#L185) set `changes=True` and inherit [the default cache policy](../backend/yudus_chat/tools/registry.py#L160). [Cache hits](../backend/yudus_chat/tools/registry.py#L457) bypass dispatch and approval. The outcome carries a cached flag, but the model still gets the old result.

**Fix and test.** Disable caching for MCP by default. Exclude mutating tools from result reuse centrally. Only opt in for explicitly safe, stable reads. Verify that read, increment, read, increment yields 0, 1, 1, 2 and that both increments reach the server.

### 7. P2 — Skipped calls consume the reported execution budget

**Reproduced with a one-call budget.** I declined the first file write. The stored status was skipped. The next model request disabled tools and said one call had been made.

[The loop](../backend/yudus_chat/agent_loop.py#L744) counts admitted calls before validation, approval, or cache lookup. The maximum is enforced, but the counter measures attempts.

**Fix and test.** Either describe the budget consistently as attempts or count actual starts separately. Keep a bound on attempts to prevent endless invalid calls. Test skipped, invalid, cached, and executed calls independently.

## Verification

| Suite | Result |
|---|---|
| Default backend | 663 passed, 6 skipped, 10 deselected |
| Edge end-to-end with the existing build and fake model | 8 passed separately |
| Frontend unit tests | 98 passed |
| TypeScript type check | Passed |

**769 existing tests passed.** The backend emitted an optional PySocks dependency warning. The extra probes used temporary data and controlled timing. The temporary upload test failed as described and was removed after the probe. These probes are separate from the existing suite. This review did not exercise live external services, a live model, power loss, macOS, or Linux.

## Status

Added 2026-12-23, after the fixes. All seven findings held. The tests are in `tests/test_reliability.py`, `tests/test_browser.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Moved edit | An approval holds for one version of the file and one place. Any change by others asks again. After the reply's own edits, the place is worked out exactly, so several edits of a file at once still ask once each | `test_an_edit_is_asked_about_again_when_the_file_changed`, `test_edits_of_one_file_at_once_are_each_asked_about_once` |
| 2. Browser target | An approval holds for the tab, the page in it, its address and open question, and each target's kind, label, link and row. Checked under the lock before the first step, and before each later one. The same for `browser_save` and for links followed without asking | `test_a_click_is_only_for_what_the_user_was_shown`, `test_later_steps_and_links_are_checked_too`, `test_saving_is_only_what_the_user_was_shown` |
| 3. Edit made twice | Recording for undo is tried three times and can't fail the call any more. If it fails, undo works but says that the file has changed since | `test_a_change_that_can_not_be_recorded_is_made_once` |
| 4. Identical calls | They run one after the other, the question included. Only a call the user allowed knowing of the unknown one settles it | `test_identical_changes_wait_for_each_other`, `test_only_a_confirmed_call_settles_an_unknown_one` |
| 5. Stop while uploading | Each send has its own stop signal, checked after each step. The message goes back to the box | `stop() while sending … sends nothing` |
| 6. MCP cache | Results of tools that can change something, so all MCP tools, are never reused | `test_changes_and_what_mcp_servers_say_are_never_reused` |
| 7. Call budget | It stays a limit on attempts, and the model is told so ("tried") | `test_the_limit_counts_every_call_that_was_let_through` |

What remains: a page can still change in the few milliseconds between the last check and the click. A key pressed without naming a field goes to whatever has the focus on the approved page. If the model asks for a click and then "accept" in one call, the question the page will ask isn't known when the user is asked. A tool the user always allows in a chat isn't bound to what a page showed.
