# Agent reliability review 7

Reviewed the working tree based on `f4b9395`, including the uncommitted [sixth review fixes](AGENT_RELIABILITY_REVIEW_6.md#status). All six prior regression groups passed. The highest priorities are preserving user edits across multiple replies and delivering Stop when the user navigates away.

## Findings

### 1. P1 — Keep a copy can discard the only saved version of a user edit

**API reproduction.** Reply A wrote `model` to an existing file. I replaced it with `my notes`. Reply B read it and wrote `model` again. I verified that B's checkpoint held `my notes`. Undoing A with `keep=true` correctly flagged an external change and returned 200. The original file was restored, the kept copy contained `model`, and B's checkpoint was gone. Neither surviving file contained my notes.

[Planning](../backend/yudus_chat/checkpoints.py#L277) detects the gap between writes but retains only a flag. [Keep](../backend/yudus_chat/checkpoints.py#L328) copies the current file, then [cleanup](../backend/yudus_chat/routes/chats.py#L934) removes the intervening version. This matters even when the file on disk already matches the original, since the [dialog](../frontend/src/features/chat/UndoDialog.tsx#L44) then hides the option.

**Fix and test.** Include each distinct external version available in later checkpoints in the plan and confirmation token. Verify and preserve those copies before cleanup. Test multiple intervening edits and assert the actual bytes kept, including when the final write returns to the original contents.

### 2. P1 — Leaving a chat can silently drop a requested Stop

**Store reproduction with a delayed fetch.** I sent a message, waited for the POST to begin, pressed Stop before the first reply event, then opened a new chat. The store showed `stopping=true` before navigation. The POST signal was aborted and the client issued zero Stop requests. If the backend already accepted the message, [disconnecting only ends the subscription](../backend/yudus_chat/routes/chats.py#L547). The agent can continue using tools.

[Stop waits for the reply ID](../frontend/src/features/chat/store.ts#L452) inside the current stream. [Leaving](../frontend/src/features/chat/store.ts#L826) aborts that stream, and the [event handler](../frontend/src/features/chat/store.ts#L508) also exits when the chat changes.

**Fix and test.** Keep cancellation pending independently of the visible chat. Either follow the original request until its ID arrives or let the server match cancellation to a client request ID. Delay the first event after server acceptance, navigate away, then assert exactly one targeted Stop and no effect on the new chat.

### 3. P1 — Rollback can delete new work saved to a kept copy

**Injected failure through the API.** During a two-file Undo with Keep enabled, I wrote fresh contents to the newly created `a (before undo).txt` and raised a file error on the second restore. The first restore rolled back. The API returned 500 with “No file was changed.” The newly edited copy had been deleted.

[Rollback cleanup](../backend/yudus_chat/checkpoints.py#L451) unlinks every newly kept path unconditionally. An editor or sync process can replace that path while Undo copies or restores other files.

**Fix and test.** Retain copies on failure, or remove only copies verified to be unchanged and still owned by this operation. Report any retained paths. Extend the halfway failure test with an external save to the kept path.

### 4. P2 — A damaged checkpoint silently splits a dependent Undo

**Injected manifest damage through the API.** A changed `a.txt`. B changed it again and created `b.txt`. The initial preview covered both files. After I truncated B's manifest, a fresh preview listed only `a.txt`. Confirming returned 200, restored A's original file and left B's dependent file in place. The narrower preview was visible, but there was no warning about incomplete history.

[Manifest discovery](../backend/yudus_chat/checkpoints.py#L241) silently skips parse and I/O failures. [Dependency planning](../backend/yudus_chat/checkpoints.py#L255) consequently treats that history as complete. Backup integrity checks never see the missing entry.

**Fix and test.** Distinguish empty or abandoned checkpoint directories from unreadable records of committed changes. Block Undo with an actionable error when dependency coverage cannot be established. Test both corrupted JSON and temporary read failures before preview.

### 5. P2 — A rollback conflict can give the model false file history

**Injected concurrent edit through the API.** A reply created three files. After Undo removed the first two, I recreated `1.txt` with fresh edits and failed the third operation. Rollback correctly left the external save intact. The API said only `1.txt` was undone, and the next model request said “Back as they were before it: 1.txt.” Before the reply that file did not exist.

[Every rollback exception](../backend/yudus_chat/checkpoints.py#L445) puts the path in `left`, including a detected external edit. The [route](../backend/yudus_chat/routes/chats.py#L919) saves that as a confirmed restoration and [prompt construction](../backend/yudus_chat/generation.py#L471) repeats it.

**Fix and test.** Recheck affected paths against both known versions. Report restored, rolled back, externally changed and unverifiable paths separately. Assert the API response and the next model request for a recreated file.

### 6. P2 — A busy-chat refresh can reverse a branch switch

**Store reproduction with a delayed GET.** A send received 409. While the recovery GET was pending, I switched from sibling `u2` to `u1` and verified the active leaf changed. Releasing the older snapshot reset it to `u2`. The next message can follow the wrong branch.

[Refresh validation](../frontend/src/features/chat/store.ts#L761) relies on a counter incremented by sends and streams. [Branch switching](../frontend/src/features/chat/store.ts#L1045) updates the leaf and starts a PATCH without advancing it.

**Fix and test.** Track branch selection independently and preserve the user's chosen leaf when merging an older snapshot. If reloading, wait for the selection PATCH to settle. Test both response orders and assert the next send's parent ID.

## Verification and scope

- Backend suite passed with 711 passed, 6 skipped and 11 deselected. One warning concerned optional PySocks support.
- All 9 Edge end-to-end tests passed separately with the fake model. All 115 frontend tests and TypeScript typechecking passed.
- The prior cases covered kept-name collisions, rollback, browser route changes, targeted Stop, failed Stop delivery and late refreshes. The previously intermittent concurrent edit case also passed 50 consecutive runs with fresh chats.
- Additional probes used temporary workspaces, the local test API and temporary Vitest store tests. These probes reproduced the behaviors above and were removed after review. The frontend races were exercised at the store level. The Edge suite did not exercise those exact timings.
- No application changes. This review focused on failure recovery around the latest fixes. It did not test live providers or process termination during Undo. The previously documented same-address browser limitation remains outside this pass.

## Status

Added 2026-12-23, after the fixes. All six findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Lost edit despite "Keep a copy" | Each distinct version from outside the chat is in the plan and its token, checked, and saved before the first file is changed. Also when the file is as it was already, and for edits between two changes of one reply | `test_every_version_of_someone_else_can_be_kept`, `test_a_version_of_someone_else_within_a_reply_is_kept_too` |
| 2. Dropped Stop | If the chat is left after Stop but before the reply has an id, its stream is followed unseen until the id comes; then one Stop is sent, again only if that fails | `delivers a stop after the chat was left` |
| 3. Kept copy deleted | A failed undo leaves the copies it made and names them | `test_an_undo_that_fails_half_way_is_taken_back` |
| 4. Damaged record | Undo is refused if the record of this reply or a later one can't be read. Folders without a record, and older replies, don't matter | `test_undo_needs_to_know_what_later_replies_did` |
| 5. False file history | After a failed undo each file is looked at again. The user and the model are told separately which are back, and which were changed by something else or can't be read | `test_what_others_change_during_a_failed_undo_is_not_called_undone` |
| 6. Reversed branch switch | The branch the user went to stays through a refresh, also when that finds a reply being written on another one. Choices are saved one after the other, and a chat opened again waits for that | `a refresh keeps the branch the user went to`, `a chat opened again waits for the branch that was chosen in it` |

What remains: if the connection breaks, or the app's window is closed, after Stop was pressed but before the reply has an id, the Stop is lost. A damaged record blocks undo for that reply and all before it in the chat; there is no way to repair it in the app. Versions between two changes of one reply are kept from now on, not for older replies. If the app itself ends in the middle of an undo, the files done so far stay so.
