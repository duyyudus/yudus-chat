# Agent reliability review 10

Reviewed the working tree based on `f4b9395`, including the [ninth review fixes](AGENT_RELIABILITY_REVIEW_9.md#status), [BRIEF](BRIEF.md#L173) and [LOG](LOG.md#L7). The highest priority is to make recovery distinguish a completed file restore from a completed Keep request. A second priority is to prevent follow-up messages from using an unresolved local reply ID.

## 1. P1 — Recovery can delete the only saved user version before Keep runs

**Reproduced with an interrupted Undo.** A changed a file from `initial` to `model`. I replaced it with `user work`. B wrote `initial` again. The preview correctly showed an unchanged destination with one version to keep. I requested Keep and interrupted the operation immediately after the initial journal write, before the copy was made. On the next chat GET, recovery marked both replies undone and deleted B's checkpoint containing `user work`. Only `initial` remained.

[The journal](../backend/yudus_chat/checkpoints.py#L734) records file hashes but omits the Keep request and its progress. [Recovery](../backend/yudus_chat/checkpoints.py#L767) infers completion when every destination matches its original hash. In this case that was true before Undo began. [Cleanup](../backend/yudus_chat/checkpoints.py#L787) then retires the only source of the requested copy.

**Fix and test.** Journal the required versions and record a durable phase after all kept copies have been verified. Before that phase, retain the source checkpoints and resume or offer a retry. Interrupt before the first copy and between multiple copies, including when every destination already matches its original contents. Verify the preserved bytes after reopening.

## 2. P1 — A locked manifest can make an already-undone reply change files again

**Reproduced with a simulated file lock.** X wrote `a.txt`. A changed it. B changed it again and created `b.txt`. I denied deletion of B's manifest during Undo of A. The API returned 200 and both A and B were marked undone. After releasing the lock, B's Undo preview still returned 200. I created a new `b.txt` and previewed Undo of X. The preview included B again and proposed deleting the new file. Confirming with Keep moved the user contents to a side copy and removed the working file.

[Cleanup](../backend/yudus_chat/checkpoints.py#L790) logs individual deletion failures and still removes the journal. [Discovery](../backend/yudus_chat/checkpoints.py#L362) accepts the leftover manifest, and [planning](../backend/yudus_chat/routes/chats.py#L856) does not exclude replies already committed as undone. The expanded scope was visible in the preview.

**Fix and test.** Exclude committed, undone replies from planning regardless of cleanup success. Retry failed cleanup independently. Deny deletion of a marker and a manifest separately, reopen, then assert B is ineligible and Undo of X leaves the new file untouched.

## 3. P1 — Losing the start of a reply can strand the next message

**Two temporary store reproductions.**

- When the send request failed at the network layer before the first event, the store performed no reconciliation GET. It became idle with a temporary reply selected. A request accepted just before a connection failure can still be [running on the server](../backend/yudus_chat/routes/chats.py#L556).
- When the stream delivered only `user_message` and closed, reconciliation started. I delayed that GET and sent a follow-up. The second POST used a `tmp-` parent ID. After the mock returned the [server's 422 response for an unknown parent](../backend/yudus_chat/routes/chats.py#L705), the store still had a temporary leaf and no returned draft. Releasing the delayed GET did not repair it.

[The stream catch block](../frontend/src/features/chat/store.ts#L756) requires a received event for a new send to enter recovery. Once recovery starts, [the store clears streaming](../frontend/src/features/chat/store.ts#L766) before resolving the real parent. [Send](../frontend/src/features/chat/store.ts#L978) takes the selected ID directly, and [deferred refresh](../frontend/src/features/chat/store.ts#L847) waits for temporary messages to disappear.

**Fix and test.** Reconcile ambiguous transport failures before offering a retry. Keep the composer usable for drafting, but queue or return a follow-up until its parent is a persisted message. Use a request ID to distinguish accepted and rejected sends without double execution. Test both cut points with a delayed GET and verify that no POST carries a temporary parent.

## 4. P2 — A concurrent reader can see half of the Undo transaction

**Reproduced through concurrent API requests.** I paused the database writer after the first of two reply updates and fetched the same chat. The GET returned Undo flags `[true, false]`. Releasing the writer produced a successful POST and a subsequent GET returned `[true, true]`. No database exception was needed. A second window can retain the inconsistent snapshot.

I repeated the pause and forced a rollback. The GET again showed `[true, false]`, while the database after rollback showed `[false, false]`. The next GET correctly recovered both from the journal.

[The writer](../backend/yudus_chat/chat_store.py#L432) commits both statuses together. [Message reads](../backend/yudus_chat/chat_store.py#L378) use the same connection without taking its write lock. [The read-side recovery check](../backend/yudus_chat/routes/chats.py#L1029) suppresses the busy response and lets the GET proceed during an active Undo.

**Fix and test.** Serialize the relevant reads with the stats transaction or use a separate read connection with committed snapshots. Pause after the first update and test both commit and rollback. Readers must see either the complete prior state or the complete new state.

## 5. P2 — Slow, empty connections bypass the retry limit

**Reproduced with a simulated clock.** I repeatedly returned the same generating reply and advanced the clock by 11 seconds for each empty 204 attachment. The store made seven attachment attempts. I ended the probe by returning a complete stream on attempt seven. No earlier attempt delivered content.

[The elapsed-time check](../frontend/src/features/chat/store.ts#L774) resets the counter after ten seconds even without progress. [The three-retry limit](../frontend/src/features/chat/store.ts#L793) can therefore keep resetting during a slow outage.

**Fix and test.** Reset the failure count when the generation changes or makes measurable progress. Test slow 204s, slow network errors and repeated identical prefixes with a simulated clock. Verify a bounded request count and a visible retry option.

## 6. P3 — Replay temporarily erases saved text while catching up

**Reproduced with a paused stream.** The saved snapshot contained `partial`. I replayed `message_start` and one delta containing `p`, then held the stream open. The displayed store content shrank to `p` until I supplied the remaining text. It recovered on completion. This was a display regression with no observed persistent data loss.

[Replay](../frontend/src/features/chat/store.ts#L594) schedules a reset that runs on [the next event](../frontend/src/features/chat/store.ts#L562). The comparison with the longer snapshot [runs on disconnect](../frontend/src/features/chat/store.ts#L768). The current regression test checks the resulting text after interruption and misses the interval while the stream remains open.

**Fix and test.** Accumulate replay separately until it catches up with the visible snapshot or reaches an authoritative terminal event. Pause after each short prefix and assert that visible text and completed tool history stay intact throughout replay.

## Verification and limits

All five prior regression groups passed. They cover copy and partial-write attribution, database recovery, interrupted streams and manifest integrity.

- Backend suite recorded 749 passes, 6 skips and 11 deselections. The only warning concerned optional PySocks support. All 17 focused backend cases passed separately.
- All 129 frontend tests and TypeScript typechecking passed. All 9 Edge end-to-end tests passed separately with the fake model.
- Additional probes used temporary application data, controlled interruption and file-lock failures, concurrent API requests and four temporary store tests. The store tests used mock responses and a simulated clock for the slow-connection case. I removed those tests after the run.
- This Windows review did not exercise live providers, other operating systems or actual power loss. No application or permanent test code changed.

## Status

Added 2026-12-23, after the fixes. All six findings held. The tests are in `tests/test_reliability.py`, `tests/test_e2e.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Interrupted undo | The journal notes when all copies the user asked for are made, just before the first file is changed. If the app ended before that, nothing counts as undone, whatever the files look like: the checkpoints stay, and undo can be done again. If that note can't be written, no file is changed | `test_an_undo_that_ended_early_keeps_what_the_user_wrote`, `test_an_undo_that_cannot_note_its_start_changes_nothing` |
| 2. Locked record | Replies the chat has as undone are left out when an undo is planned, whatever is still there of them. Leftovers are deleted the next time an undo is looked at | `test_an_undone_reply_stays_undone_if_its_record_cannot_be_deleted` |
| 3. Lost start of a reply | The client picks the id of what it sends, and the backend refuses one it has. If the answer is lost, the client looks in the chat for that id. Until it knows, the next message goes back to the message box. A parent is always a message the backend has | `finds out whether a message was taken before the next`, `goes on after a message that never got there, which keeps its text`, `doesn't send on while the backend can't be asked, and asks again`, `isn't held up by a message that has no reply`, `gives back a message that never got there if its chat was left`, `test_what_was_sent_already_is_not_sent_again`, `test_a_message_whose_answer_was_lost` |
| 4. Half an undo seen | The replies are noted in one SQL statement, and messages are read under the lock that writing holds | `test_a_reader_sees_an_undo_whole_or_not_at_all` |
| 5. Slow connections | Time doesn't count any more, only whether the reply got further than ever. After giving up, the message has "Check again" | `gives up on slow connections that bring nothing new, until asked` |
| 6. Replay | The replay is built apart from the message on screen, and replaces it once it has got as far, is over, or asks the user something | `keeps what is shown while a reply replays` |

What remains: if the app ends between making the copies and noting that, the copies stay in the folder; undoing again uses them. If the user leaves a chat before the backend has answered at all, and the message didn't get there, its text isn't given back; it is if they leave while the app is finding out. A power cut can still lose the last writes of the database.
