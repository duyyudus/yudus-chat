# Agent reliability review 8

Reviewed the uncommitted working tree based on `f4b9395`, including the [seventh review fixes](AGENT_RELIABILITY_REVIEW_7.md#status). All six previous regression groups passed. Two issues deserve priority because one can destroy the recovery copy of a user's file and the other can stop a different reply.

## 1. P1 — A failed Windows write can discard the original file's backup

**Reproduced with injected I/O failures.** I forced the Windows in-place fallback by setting the replacement retry count to zero in a test process. I let the first write transfer two bytes before raising an I/O error, then failed the recovery write. The real file tool changed `a1\r\nsecond\r\n` to `MO\r\nsecond\r\n` while trying to write `MODEL`. Only the manifest remained in the checkpoint directory. The Undo endpoint returned 404.

The same fault during Undo turned `model` into `a1del`. The API returned 500 with “No file was changed.” It recorded no partial history and removed the temporary recovery directory.

[The Windows fallback](../backend/yudus_chat/atomic.py#L97) writes directly to the destination and tries to restore it on error. If that second write also fails, [the file tool](../backend/yudus_chat/tools/files.py#L907) drops its new checkpoint. [Undo](../backend/yudus_chat/checkpoints.py#L543) tracks a file only after the call returns, then removes recovery copies even if the failing destination is indeterminate.

**Fix and test.** Distinguish a verified no-change failure from a possible partial write. Retain the original checkpoint and recovery bytes on an uncertain outcome, check the failing destination too, and tell the user and model where recovery is possible. Test short writes followed by failed restoration in both paths. This probe simulated a device error. It does not measure how often the fallback fails on real hardware.

## 2. P1 — Stop during reconnection can cancel a different reply

**Reproduced in the frontend store.** A chat snapshot showed A streaming. I delayed the attachment response, pressed Stop while A was visible, then returned a stream starting with B, as can happen when another client starts B after A finishes. The only Stop POST contained B's ID.

[The chat snapshot](../backend/yudus_chat/routes/chats.py#L213) provides a generating flag. [Attachment](../backend/yudus_chat/routes/chats.py#L957) selects whichever generation is live when that request arrives. [The store](../frontend/src/features/chat/store.ts#L588) assigns the pending Stop to the first ID received. The server's targeted Stop check then correctly accepts the wrong target selected by the client.

**Fix and test.** Include the running generation ID in the snapshot, bind attachment and Stop to that ID, and refresh if it has finished. The selected branch can differ from the running branch, so use the generation's own ID. Test A finishing and B starting between the two GETs, both with and without navigation after Stop.

## 3. P2 — Finishing during reconnection leaves a stale reply on screen

**Reproduced separately in the API and store.** I loaded a chat while a tool awaited approval, approved it, and let the reply finish before attaching. The stream returned 204 and a fresh chat GET showed `done`. In the matching store test, the global streaming flag became false but the message retained its partial content and `streaming` status.

[The stream reader](../frontend/src/lib/chatStream.ts#L158) ends silently on 204. [The attachment path](../frontend/src/features/chat/store.ts#L828) starts without a reply ID, so [stream cleanup](../frontend/src/features/chat/store.ts#L719) cannot reconcile the unfinished message. A completed tool result or final answer can remain invisible until the next reload.

**Fix and test.** On an empty attachment, fetch the authoritative snapshot once with the existing view and turn guards. Bound repeated attempts if the server still advertises a live reply. Verify the final content, tool statuses and selected branch after the 204.

## 4. P2 — Branch saves can still arrive out of order

**Two store reproductions.** I held a branch PATCH, sent a message on the chosen branch and completed the reply. Releasing the PATCH moved the simulated server leaf back to the earlier message while the store showed the new reply. I separately confirmed through the API that a late PATCH to an ancestor returns 200 and replaces the newer active leaf.

I also held a branch save in chat A, switched branches in B and reopened A. A loaded its old branch before its pending save completed. [One shared save slot](../frontend/src/features/chat/store.ts#L321) lets [B replace A's pending work](../frontend/src/features/chat/store.ts#L1101). [Loading](../frontend/src/features/chat/store.ts#L803) waits only for the current slot. [Sending](../frontend/src/features/chat/store.ts#L1025) does not sequence its active-leaf change with these writes.

**Fix and test.** Track outstanding selections per chat. Order them with sends, edits and regenerations, or condition the [server update](../backend/yudus_chat/routes/chats.py#L293) on the expected revision. Test both schedules and verify the reopened leaf and the next message's parent.

## 5. P2 — An incomplete manifest can still split a dependent Undo

**Reproduced with damaged checkpoint metadata.** A wrote `a.txt`. B rewrote it and created `b.txt`. The preview initially covered both. Removing only B's `started` field from otherwise valid JSON dropped B from A's plan. Removing B's manifest entirely while leaving its backup also dropped B. Confirming the latter preview returned 200, restored `a.txt` and left `b.txt` in place. The reduced scope was visible, with no indication that dependency history was incomplete.

[Manifest validation](../backend/yudus_chat/checkpoints.py#L265) checks only the outer object and file map. [Discovery](../backend/yudus_chat/checkpoints.py#L289) skips missing manifests and sorts missing start times as zero. The prior fix correctly blocks invalid JSON and read errors. A missing record for a completed change still looks like an abandoned folder.

**Fix and test.** Validate ordering and entry fields. Track committed checkpoint IDs independently of the manifest, including when an Undo retires one. Block incomplete history for affected replies while continuing to ignore genuinely unused folders. Test missing ordering metadata and deletion of a committed manifest.

## 6. P2 — Retrying a partial Undo can erase the first result from model history

**Reproduced through the API with injected file locks.** A reply created three files. The first Undo failed on file 2 and rollback could not recreate file 1. The retry failed on file 3 and could not recreate file 2. Only file 3 remained. The saved partial result listed only file 2, and the next model request said “Its other changes stand.”

[Undo skips already restored files](../backend/yudus_chat/checkpoints.py#L507). [The route](../backend/yudus_chat/routes/chats.py#L930) replaces the previous partial result with the current attempt's list. [The model note](../backend/yudus_chat/generation.py#L429) interprets that list as the complete outcome.

**Fix and test.** Recompute the cumulative state of all affected paths after a failed retry. Compare current bytes with the original and agent-written versions, accounting for external edits and unreadable files. Assert both the stored result and the next model request after two partial attempts.

## Verification and scope

- Backend suite passed with 718 passed, 6 skipped and 11 deselected. The only warning concerned optional PySocks support.
- All 9 Edge end-to-end tests passed separately with a fake model. All 119 frontend tests and TypeScript typechecking passed.
- The previous regression groups covered preservation of external versions, Stop after navigation, retained copies after failure, unreadable manifests, rollback conflicts and branch refreshes.
- Four temporary store probes reproduced findings 2 through 4. The API probes used temporary workspaces. The timing tests used controlled responses, and the file failure tests injected faults. These specific schedules were not run through Edge.
- No application or permanent test changes. This review focused on file recovery, branch persistence and stream reconnection. It did not exercise live providers or process termination during Undo.

## Status

Added 2026-12-23, after the fixes. All six findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Backup lost after a failed write | A write that fails is put back and compared, several times if needed. If that doesn't work, it counts as a damaged file and not as "nothing changed": the copy for undo stays, the call's outcome is unknown, and the model is told that Undo helps. Undo checks the file it failed on too, tries to put it back, and otherwise keeps what was in it and says where | `test_a_half_written_file_can_be_undone`, `test_a_half_written_file_without_undo_leaves_its_old_content`, `test_a_write_that_fails_once_is_put_back`, `test_an_undo_that_damages_a_file_says_so_and_keeps_its_content` |
| 2. Stop for another reply | The chat says which reply is being written. Following it and Stop are for that one only | `stops the reply it showed, not the next`, `test_attaching_only_to_the_reply_that_was_meant` |
| 3. Stale reply | If there is nothing to follow, the chat is loaded again, up to three times in a row; after that the reply is shown as cut off | `shows a reply that ended before it could be followed`, `gives up on a reply that is never there to follow` |
| 4. Late branch saves | The backend leaves out a choice made before a newer message. Choices are kept apart by chat, and a chat opened again waits for its own | `test_a_branch_chosen_before_a_newer_message_comes_too_late`, `keeps the branches chosen in several chats apart` |
| 5. Incomplete record | The order and every entry are checked. A marker outside the reply's folder says that it kept something, and goes when the reply is undone | `test_undo_needs_whole_records` |
| 6. Forgotten first attempt | After each undo, how the files are now is compared with what every reply concerned found and left, and noted with each | `test_a_second_failed_undo_adds_to_the_first`, `test_a_failed_undo_is_noted_with_every_reply_it_took_in` |

What remains: replies from before this version have no marker, so if one's record is deleted, that isn't noticed. If a branch is chosen in one window while another has just added a message, the choice isn't saved. If the app or the computer stops in the middle of writing over a file on Windows, the file can stay half written; the copy for undo is there. A damaged record still can't be repaired in the app.
