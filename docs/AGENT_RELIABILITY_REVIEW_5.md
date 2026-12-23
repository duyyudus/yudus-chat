# Agent reliability review 5

Reviewed the working tree based on `f4b9395`, including the uncommitted fixes listed in the [fourth review](AGENT_RELIABILITY_REVIEW_4.md#status). The most important remaining risk is losing user work during Undo. Two independent probes found cases where the API returned success despite a loss of data.

## Additional findings

### 1. P0 — Undo misses user edits between replies

**Reproduced through the API.** Reply A created a file containing `agent`. I added `and my own work` externally. Reply B read the updated file and changed only the first word. Undoing A included both replies and correctly proposed deletion, but returned `changed_since=false`. Confirming deleted the file and the intervening user work without the [external-change warning](../frontend/src/features/chat/UndoDialog.tsx#L107).

[Undo planning](../backend/yudus_chat/checkpoints.py#L265) compares the current file with the last write and checks each reply's internal `others` flag. The [existing test](../tests/test_reliability.py#L347) covers multiple writes inside one reply. A new checkpoint starts with a fresh baseline.

**Fix and test.** For each affected path, compare each checkpoint's `after` hash with the next checkpoint's `before` hash, skipping replies that did not touch it. Flag a mismatch, including creation or deletion, and offer to preserve a copy. Test both a file created by A and a pre-existing file that would be restored.

### 2. P0 — Undo can replace a working file with a damaged backup

**Reproduced with fault injection.** After previewing a restore, I truncated the temporary chat's checkpoint copy to zero bytes. Confirming with the original token returned HTTP 200 and replaced the working file with an empty file. This demonstrates the consequence of backup corruption. It does not establish how often corruption occurs.

[The plan token](../backend/yudus_chat/checkpoints.py#L213) identifies the backup by path. [Restore](../backend/yudus_chat/checkpoints.py#L314) rechecks the destination but does not verify the staged backup against the original `before` hash.

**Fix and test.** Carry the expected restore hash in the plan and token. Preflight every required copy before changing any file. Use [atomic.write](../backend/yudus_chat/atomic.py#L123) with `expect` to verify the bytes actually staged. On mismatch retain the checkpoints and leave the destination unchanged. Test a corrupted second backup in a multi-file Undo as well.

### 3. P1 — A dropdown can select a different option under the original approval

**Reproduced in Edge on a local page.** The prompt said “Choose Basic in select Plan.” During approval I replaced the Basic option with Basic Plus, including a different value. The tool selected Basic Plus and reported “Done: Choose Basic.” Only one prompt appeared. The page only displayed the selection.

[Sight](../backend/yudus_chat/tools/browser.py#L479) identifies the control. [Option resolution](../backend/yudus_chat/browser/page.js#L592) happens later and can fall back from an exact label to a unique substring.

**Fix and test.** Resolve the option during preview, show its concrete label, and bind approval to the option's label and value. Revalidate at selection and report the actual chosen label. Test both an exact match becoming a partial match and a reused value whose label changed.

### 4. P1 — An unrelated click can clear an unresolved browser action

**Reproduced with a local counter and a simulated lost acknowledgement.** Add incremented the counter to 1 and returned unknown. The next prompt asked about Show. Approving Show cleared the uncertainty. With the chat's standing permission, a subsequent Add incremented the counter to 2 without another warning.

The [shared browser key](../backend/yudus_chat/tools/registry.py#L392) conservatively gates subsequent actions. The same key is also used to [clear uncertainty](../backend/yudus_chat/tools/registry.py#L591) and [reconstruct history](../backend/yudus_chat/generation.py#L821). This matches the documented reset rule, but the user never confirmed the outcome of Add.

**Fix and test.** Keep the broad warning for browser changes while tracking unresolved attempts individually. Clear one only when the user explicitly resolves it or confirms a matching retry. Test Add, Show, Add both within a reply and after reloading the chat.

### 5. P1 — A failed Stop request can disconnect a different chat

**Reproduced in a temporary frontend store test.** I delayed the Stop response for A, opened B, started B's stream, then rejected A's Stop request. B's previously active abort signal became aborted. This disconnects the UI from B. Its backend generation can continue.

[The Stop error handler](../frontend/src/features/chat/store.ts#L973) reads the current shared controller when the promise rejects. Capture the original controller and view before sending Stop. Only update that view if it still owns the request. Test late failures after a chat switch and after a newer reply starts in the same chat.

### 6. P1 — Multiple failed background sends overwrite drafts

**Reproduced in a temporary frontend store test.** I started an upload in A, left, reopened A, started a second upload, and left again. Both uploads failed while B was open. Returning to A recovered only the second message. The first text and attachment were missing.

[Draft recovery](../frontend/src/features/chat/store.ts#L311) stores a single message per chat. Queue failed sends by stable send ID, retain their original order, and remove each only after recovery. Alternatively, prevent another send in a chat with a pending upload. Test both completion orders and a draft already in the composer.

## Verification

All six previous regression groups passed, including the previously intermittent popup case. The fixes cover initial checkpoint failure, row changes between browser steps, lost click acknowledgements, chat switches during sends, changing copy sources, and slow tab adoption.

| Check | Result |
|---|---|
| Default backend suite | 689 passed, 6 skipped, 10 deselected |
| Frontend unit suite | 105 passed |
| Edge end-to-end with the existing build and fake model | 8 passed separately |
| TypeScript type check | Passed |

**802 existing tests passed.** The backend emitted an optional PySocks dependency warning. The additional probes used temporary data, local browser pages, and controlled failures. The two temporary frontend tests failed as described and were removed after the probes. Live services, a live model, power loss, macOS, and Linux were outside this run.

## Status

Added 2026-12-23, after the fixes. All six findings held. The tests are in `tests/test_reliability.py`, `tests/test_browser.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Edits between replies | Undo compares what each reply left with what the next one that touched the file found, and warns if they differ. The dialog offers to keep such files as "name (before undo)", on unless unticked | `test_undo_says_what_the_user_changed_between_replies`, `test_undo_can_keep_what_someone_else_wrote` |
| 2. Damaged copies | The hash a copy must have is part of the plan and its token. All copies are checked before any file changes, and the bytes again as each is put back. If one is damaged the copies are kept and the file is left alone | `test_a_damaged_copy_is_never_put_back` |
| 3. Other option | The card shows the option that is meant, and only that label with that value is chosen; else it asks again, or stops if the steps have begun | `test_only_the_option_that_was_shown_is_chosen` |
| 4. Unrelated click | Uncertain steps are kept one by one, with their page. Only the same step, allowed and done, settles one, or the user ticking "I've checked" on the card, which names them | `test_only_the_same_step_or_the_user_settles_an_unknown_one` |
| 5. Late Stop failure | It ends only the stream that was being followed when Stop was pressed | `a late failure to stop spares ...` |
| 6. Several failed sends | They are kept apart and come back together, in the order they were sent, once none of that chat is still under way | `comes back whole if two fail, whichever is first` |

What remains: one damaged copy stops the whole undo, also for files whose copies are fine. Browser steps that were cut off by a time limit or a crash aren't known one by one, so only the user can settle them. Messages that came back are lost if the app is reloaded before their chat is opened.
