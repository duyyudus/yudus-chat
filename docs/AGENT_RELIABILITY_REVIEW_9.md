# Agent reliability review 9

Reviewed the working tree based on `f4b9395` against the [eighth review status](AGENT_RELIABILITY_REVIEW_8.md#status), [BRIEF](BRIEF.md) and [LOG](LOG.md). The first two findings share a cause. Once another program can write to a destination, reading it back cannot establish which bytes the agent wrote. The most useful fix is to carry that information out of the write operation.

## 1. P1 — Undo can delete an external edit immediately after a successful copy

**API reproduction with controlled timing.** I copied `a.txt` to `b.txt` with the real file tool and saved new contents to `b.txt` immediately after the atomic write returned, before checkpoint recording. No disk error was involved. The Undo preview proposed deletion with `changed_since=false` and `keeps=0`. Even with `keep=true`, the POST returned 200 and deleted the edited file without preserving it.

[The copy tool](../backend/yudus_chat/tools/files.py#L1037) already supplies the expected source digest. [The write wrapper](../backend/yudus_chat/tools/files.py#L933) passes no bytes to the checkpoint for a path source, so [the checkpoint](../backend/yudus_chat/checkpoints.py#L190) hashes the destination again. This attributes the external save to the reply.

**Fix and regression test.** Record the digest verified while copying, using the existing expected digest or returning the computed digest from the write. Repeat the external save at this boundary and assert that the preview flags it and Keep preserves the exact bytes.

## 2. P1 — Recovery can overwrite a save made after a partial Windows write

**Two API reproductions with fault injection.** I used the [existing Windows failure helper](../tests/test_reliability.py#L670) to fail an in-place write and its recovery, then saved fresh text after the exclusive file handle closed and before the caller handled the exception.

- During an agent write, the new text survived initially. The preview reported no outside change and zero versions to keep. Undo returned 200 and discarded the user save even with Keep selected.
- During Undo, rollback itself overwrote the new text with the pre-Undo contents. The response said “No file was changed.”

[The fallback](../backend/yudus_chat/atomic.py#L137) releases the handle before the caller inspects the file. [The file tool](../backend/yudus_chat/tools/files.py#L921) records whatever is then on disk as the agent's result. [Undo](../backend/yudus_chat/checkpoints.py#L608) similarly uses a fresh read as the [rollback guard](../backend/yudus_chat/checkpoints.py#L522). That guard detects only changes after the read.

**Fix and regression test.** Capture the damaged file's digest while the handle is exclusive and include it in the exception. If its state cannot be established, retain the recovery bytes, mark the outcome uncertain and require reconciliation before overwriting the destination. Test both schedules above and an unreadable destination.

## 3. P1 — A database failure can make a retry reapply an undone change

**API reproduction with a simulated SQLite error.** A wrote `a.txt`. B rewrote it and created `b.txt`. Undoing A restored both files. I raised a database error while saving B's Undo status after A's status committed. After reload, A showed as undone and B still offered Undo. Confirming B's plan with Keep enabled returned 200 and put A's contents back into `a.txt`. Both replies now showed as undone. The original contents survived in a side copy.

[The route](../backend/yudus_chat/routes/chats.py#L949) records success one reply at a time. [Each save commits separately](../backend/yudus_chat/chat_store.py#L432), and [the UI](../frontend/src/features/chat/Thread.tsx#L89) hides Undo on the first reply. The remaining action uses B's earlier baseline.

**Fix and regression test.** Commit all affected reply statuses together. Persist the original operation and its file outcomes so a failed finalization can be retried as a unit before allowing a different Undo on the same chain. Fail the second status update, reopen the chat and verify that recovery preserves the pre-A contents and consistent history.

## 4. P2 — A reconnect that delivers only the first event bypasses recovery

**Temporary store tests.** I opened a chat whose saved assistant reply contained partial text and had a known generation ID. When the attached stream delivered only `user_message` and closed, the store went idle but the reply stayed marked streaming. When it delivered only `message_start` and closed, the saved partial text disappeared from the view and the reply showed an error. Both cases made only the initial chat GET.

[The server emits the user message first](../backend/yudus_chat/routes/chats.py#L609). [Any event](../frontend/src/features/chat/store.ts#L547) resets the retry counter, [replay clears the saved text](../frontend/src/features/chat/store.ts#L579), and [recovery runs only for an empty stream](../frontend/src/features/chat/store.ts#L751). A reply may still be running on the server while Stop is unavailable in the view.

**Fix and regression test.** Reconcile a disconnected attachment without a terminal event against the saved chat. Bound attempts per generation even when each retry emits the same prefix. Retain the last saved text until replay catches up. Test both cut points, repeated disconnects and a completed reply on the next GET.

## 5. P2 — A checkpoint marker cannot detect a missing file entry

**API reproduction with simulated metadata loss.** A wrote `a.txt`. B rewrote it and created `b.txt`. I removed only the entry for `b.txt` from B's otherwise valid manifest, leaving the marker and other entry intact. The preview listed both replies but only `a.txt`. Confirmation returned 200, left `b.txt` in place, marked both replies undone and retired B's checkpoint. B's Undo endpoint then returned 404.

[The marker](../backend/yudus_chat/checkpoints.py#L136) records existence. [Validation](../backend/yudus_chat/checkpoints.py#L303) checks the entries still present. A structurally valid older manifest can therefore pass even if a later entry has disappeared. This probe establishes the consequence of incomplete metadata. It did not establish that normal writes produce this corruption.

**Fix and regression test.** Store an independent committed manifest revision and digest or file inventory, and check it before retiring any checkpoint. Account for failed writes that legitimately drop entries. Test a missing individual entry and a stale but well-formed earlier revision.

## Verification and limits

All six regression groups from review 8 passed. They covered partial writes, targeted Stop, empty attachments, delayed branch saves, incomplete records and cumulative Undo history.

- Backend suite recorded 732 passes, 6 skips and 11 deselections. The only warning concerned optional PySocks support. All 14 focused backend cases also passed on a separate rerun.
- All 124 frontend tests and TypeScript typechecking passed. All 9 Edge end-to-end tests passed separately using the fake model.
- The additional API probes used temporary workspaces. Two temporary store tests reproduced the reconnect behavior and were removed. No application or permanent test code changed.
- This pass used Windows. It did not exercise live providers, real device failures, macOS or Linux. The new probes establish reproducible outcomes under the stated conditions, not their frequency in production.

## Status

Added 2026-12-23, after the fixes. All five findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Edit right after a copy | A write returns the hash of what it wrote, and that is recorded. The file isn't read again | `test_a_save_right_after_a_copy_is_not_taken_for_it` |
| 2. Save after a failed write | The hash of the damaged file is taken while it is still held, and goes with the error. A file that has another one is left alone, and what was in it before the undo is kept. If the hash couldn't be taken, nothing is written over either | `test_a_save_after_a_failed_write_is_kept`, `test_a_save_after_a_failed_undo_is_left_alone` |
| 3. Database failure | All replies of an undo are noted in one transaction. A journal of the undo stays until then; as long as it is there, the undo is finished first, before the chat is shown, written in or undone further | `test_an_undo_the_chat_has_no_note_of_is_finished_first`, `test_an_undo_the_app_ended_in_is_noted_later` |
| 4. Stream that breaks off | Any stream that ends without `done` or `error` leads to a reload of the chat, up to three in a row for a reply. The saved text stays until the new stream has got as far | `finds out what became of a reply if the stream breaks off`, `gives up on a stream that always breaks off, and keeps the text`, `goes on following a reply it was sent for, if the connection breaks` |
| 5. Missing entry | The mark of a reply has the hash of its record, so a missing entry or an older version is noticed. It names the old and the new one while the record is written, so a crash in between doesn't block undo | `test_undo_notices_a_record_that_lacks_a_file`, `test_a_record_holds_whenever_writing_it_breaks_off` |

What remains: the marks of replies from before this version have no hash, so only a missing or broken record is noticed there. If the app ends in the middle of an undo, the files that are back stay so; the chat says which, and undoing again does the rest. If the journal itself is damaged, it is ignored. A damaged record still can't be repaired in the app.
