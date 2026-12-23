# Agent reliability review 4

Reviewed the working tree based on `f4b9395`, including the uncommitted implementation and [third review fixes](AGENT_RELIABILITY_REVIEW_3.md#status). The new safeguards address the original examples. Two related cases still need priority attention. A failed checkpoint can cause Undo to delete a user's intervening file, and a later browser step can act on a different item from the one originally reviewed.

## Reassessment

| Previous case | Current assessment |
|---|---|
| Moved text edit | Version and location checks handle the previous reproduction. Earlier edits in the same reply are tracked explicitly. |
| Changed browser target | Tab, page, and initial row changes are detected. Later steps omit the row check. |
| Checkpoint failure after a write | A failed final manifest update no longer reports a completed mutation as failed. The initial manifest update has a separate failure mode. |
| Duplicate mutations | Identical operations serialize across approval and execution. The history check requires a confirmed success to clear uncertainty. |
| Stop during upload | The send is cancelled in the same view. Switching chats exposes two outstanding races. |
| MCP caching | Changing tools bypass result caching. |
| Execution budget | The counter is now explicitly an attempt budget. |

## Additional findings

### 1. P0 — A failed initial checkpoint can make Undo delete user data

**Reproduced through the API with temporary files.** The agent tried to create a file. I injected an I/O error on the first manifest write, before any content was written. During the retry I created the file externally. The app correctly asked for approval to replace my file, and I approved. Undo then proposed **delete** with `changed_since=false`. Confirming deleted the file and lost my original contents.

[Checkpoint.before](../backend/yudus_chat/checkpoints.py#L92) inserts the entry into the in-memory map before saving the manifest. If saving fails, the entry remains. The next attempt sees the path as already checkpointed and skips backing up the new contents. [The caller](../backend/yudus_chat/tools/files.py#L903) has not yet entered its cleanup block when the first save fails.

**Fix.** Publish a candidate entry to the in-memory map only after the manifest write succeeds. Clean up any uncommitted backup on failure. In the regression test, fail the first manifest write, create the user's file, retry in the same reply, and assert that Undo restores the exact bytes. Also test an existing file edited between attempts.

### 2. P0 — A later browser action can target a different item

**Reproduced in Edge with a local page.** The approved steps were Refresh and Remove. Refresh changed a list item from Tea to Coffee while preserving the same Remove button. The second click ran on Coffee. The result reported both steps completed. The buttons only changed local text.

[Sight.check](../backend/yudus_chat/tools/browser.py#L501) compares `_SAME[:-1]`, dropping the row from subsequent checks. This happened deterministically between steps, well before dispatch. I also changed the row before a single-step approval. The app asked again, but [the preview text](../backend/yudus_chat/tools/browser.py#L415) said “Click button Remove” both times without identifying the item.

**Fix.** Preserve a stable item identity across steps. When the current item cannot be matched to the approved one, stop before dispatch and ask about the remaining action. Include the row or item in the approval text. Verify that the completed Refresh is never replayed and that changing the row prevents the second click.

### 3. P1 — Loss of a click acknowledgement can lead to a duplicate action

**Reproduced with a local counter and an injected browser transport error.** With automatic approval enabled, I let a real click increment the counter, then raised a browser protocol error before the tool received confirmation. The result was an ordinary error and the uncertainty set was empty. An identical retry incremented the counter to two without confirmation.

[Browser execution](../backend/yudus_chat/tools/browser.py#L692) catches protocol errors and [sets success from the completed step count](../backend/yudus_chat/tools/browser.py#L717). A lost acknowledgement after an earlier successful step can therefore also look like success.

**Fix.** Distinguish a rejected precondition from an action dispatched without confirmation. Preserve the confirmed prefix and mark the affected step unknown. Require confirmation before repeating it. Test a lost acknowledgement on both the first and second actions.

### 4. P1 — An old send can take control of the newly opened chat

**Reproduced in two temporary frontend store tests.**

- I paused an attachment upload in A, opened B, started a reply in B, then let A finish uploading. B's stream signal was aborted and its UI returned to idle while B's request was still pending. This demonstrates a lost subscription, not cancellation of the backend work.
- I paused creation of A, pressed Stop, opened B, then released A's creation response. The active chat switched back to A.

[Leaving a chat](../frontend/src/features/chat/store.ts#L685) intentionally permits a send to finish in the background. However, [stream startup](../frontend/src/features/chat/store.ts#L380) aborts the shared active controller, and [chat creation](../frontend/src/features/chat/store.ts#L677) updates the view before the caller checks cancellation.

**Fix.** Track ownership of the visible view separately from each pending send. A background send may finish without replacing the visible stream, selection, composer, or loading state. Verify both request orderings and handle late errors with the same ownership check.

### 5. P1 — A copy can publish different source bytes after approval

**Reproduced through the API.** I changed a temporary source file during destination checkpoint creation, after approval validation and before staging. The operation reported success under the original approval and copied the revised contents.

[copy_file](../backend/yudus_chat/tools/files.py#L1001) compares [path, size, and modification time](../backend/yudus_chat/tools/files.py#L1020) once, then checks only cancellation at commit. An independent writer can change the source during checkpointing or copying.

**Fix.** Bind the approval to a digest of the reviewed source version and compare it with the staged bytes before publishing. On mismatch, discard the staged file and ask again. Test a source replacement between validation and staging and a change during a large copy.

### 6. P1 — A new tab can be reported as ready while the result describes the old page

**Observed in the backend suite and reproduced with controlled timing.** [The existing tab test](../tests/test_browser.py#L202) failed once and passed three isolated reruns. I then delayed frame attachment by 1.3 seconds on the local test site. The tool reported success with Shop active and tab 2 at `about:blank`. A later read showed Prices active. An agent can base its next action on the wrong page.

[Popup creation](../backend/yudus_chat/browser/session.py#L316) schedules adoption asynchronously. [Adoption](../backend/yudus_chat/browser/session.py#L485) adds the tab to the list before initialization and selection. [Settle](../backend/yudus_chat/browser/session.py#L1032) can finish against the old tab while adoption is pending.

**Fix.** Track pending popup adoption by opener. Before reporting a click result, await the relevant adoption with a deadline, then settle the selected tab. If initialization fails or times out, report the pending or failed navigation. Keep a delayed-attachment regression test.

## Verification

| Check | Result |
|---|---|
| Default backend suite | 676 passed, 1 failed, 6 skipped, 10 deselected |
| Failed tab test in isolation | Passed three consecutive reruns. Controlled delay reproduced the failure |
| Edge end-to-end with existing build and fake model | 8 passed separately |
| Frontend unit suite | 101 passed |
| TypeScript type check | Passed |

The seven previous regression groups passed. The backend run also emitted an optional PySocks dependency warning. The additional probes used temporary data, controlled timing, and local pages. The two temporary frontend tests failed as described in finding 4 and were removed after verification. The review did not exercise live services, a live model, power loss, macOS, or Linux.

## Status

Added 2026-12-23, after the fixes. All six findings held. The tests are in `tests/test_reliability.py`, `tests/test_browser.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Failed copy for undo | A file counts as kept only once the list on disk says so; a failed copy is deleted, and the next try copies the file as it is then. Copies have names of their own, so one can't stand for another | `test_a_copy_for_undo_that_failed_is_made_anew` |
| 2. Other list item | The item is checked before every step and named on the card. It is the table row or list entry, else the nearest short text around a button | `test_a_later_step_is_only_for_the_item_that_was_shown` |
| 3. Lost confirmation | A step that was sent but not confirmed makes the call `unknown`, with the steps before it kept as done. After that every `browser_act` that does something asks, until one was allowed and worked | `test_a_click_that_was_not_confirmed_is_not_made_again_unasked`, `test_steps_that_were_done_count_even_if_the_page_can_not_be_read` |
| 4. Left chats | Each send belongs to the view it began in. In another one it's sent without touching anything on screen; if it fails, its text waits in its chat | `a message whose chat is left while it's sent` |
| 5. Copied content | The approval is for the source's hash, and the copied bytes must have it before they get their name | `test_a_copy_is_of_what_was_approved` |
| 6. New tabs | Tabs that pages open are waited for, up to 10 s, before anything is read or done. The model is told if one takes longer or can't be used | `test_a_new_tab_is_waited_for` |

What remains: an item is known by its text, so two items with the same text can't be told apart, and a button with no text near it has no item. A page that a call without approval ("Always allow") acts on isn't compared with what the model last read.
