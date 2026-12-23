# Agent reliability review 11

Reviewed the working tree based on `f4b9395`, including the [tenth review fixes](AGENT_RELIABILITY_REVIEW_10.md#status) and the [documented reply lifecycle](BRIEF.md#L173). The highest priority is keeping the client and server in agreement about whether a request was accepted. A user can be offered an already accepted request to send again, or lose the ability to stop it.

## 1. P1 — A failed message insert can be committed by an unrelated action

**Reproduced through the API with an injected SQLite error.** I failed search indexing immediately after the user message row was inserted. The POST raised an error, yet the next GET returned the message with no active leaf. Retrying the same ID returned 409. I verified two outcomes in separate runs.

- Explicitly rolling back the open transaction made the message disappear.
- Changing the chat title committed the incomplete message. A subsequent rollback left it present with no active leaf, and the original ID still returned 409.

[Message insertion](../backend/yudus_chat/chat_store.py#L391) holds the write lock through indexing and leaf selection, but an exception releases the lock without rolling back. [Reads on the same connection](../backend/yudus_chat/chat_store.py#L379) can then return the uncommitted row. The client's new acceptance check depends on this row being durable.

**Fix and test.** Roll back every failed or cancelled insertion before releasing the lock, including assistant insertion. Fail indexing and leaf selection separately. Verify the transaction is closed, an unrelated update cannot persist the failed row, and retrying the ID succeeds exactly once.

## 2. P1 — An accepted message can return to the composer as unsent

**Two temporary store reproductions.** In each case reopening the chat showed the saved message and its completed reply. The same text was also available from `takeUnsent()`. Resending that draft creates another request, which can repeat tool work.

- The stream delivered both `user_message` and `message_start`, then disconnected. I left during reconciliation and all three reads failed. [The fallback](../frontend/src/features/chat/store.ts#L894) requires an unnamed reply to count the message as present. It returns the draft even though the server already supplied both IDs.
- I left during an attachment upload. The background POST was accepted but returned an empty stream. [Background sending](../frontend/src/features/chat/store.ts#L951) checks the ID when reading throws, but a clean end with zero events skips that check and returns the draft.

**Fix and test.** Keep positive acknowledgement across navigation and subsequent network failures. Use the same ID lookup for an empty response and a transport exception. Before returning an uncertain draft on reopen, check its ID against the loaded messages. Cover both schedules and assert that the accepted message appears only in history.

## 3. P1 — A pending Stop can disappear when the user leaves and the stream breaks

**Temporary store reproduction.** The stream delivered the user message. I pressed Stop, opened a new chat and closed the old stream before `message_start`. The client issued zero Stop requests and no follow-up chat GET. The fake server was prepared to return the running reply linked to the acknowledged user ID.

[Leaving keeps the subscription alive](../frontend/src/features/chat/store.ts#L522) until the reply ID arrives. [The departed stream](../frontend/src/features/chat/store.ts#L603) only sends Stop if it receives that event. [Disconnect handling](../frontend/src/features/chat/store.ts#L803) skips recovery for the departed view, even though [reconciliation](../frontend/src/features/chat/store.ts#L855) can locate a reply by its parent. A server reply can keep running after disconnect. This is a narrower case of the earlier connection-loss limitation, with a known persisted user ID and an available recovery path.

**Fix and test.** Keep the cancellation request independent of the visible view. On early EOF or read failure, resolve the acknowledged user ID and stop only its matching live reply. Test a different generation becoming active before the lookup returns and verify it is spared.

## 4. P2 — Three empty snapshots can incorrectly settle a send that is still starting

**Separate API and store reproductions.** I paused the real POST during endpoint lookup, before the message insert. Three GETs on the client's retry schedule each reported zero messages and no generation. Releasing the POST returned 200 and saved the requested ID and reply. In the store test, a lost POST response followed by those three snapshots produced an error with `unsure=false`. Sending the same text again used a different ID and the old parent. The original ID cannot deduplicate that second request.

[The server claims the chat](../backend/yudus_chat/routes/chats.py#L715) before inserting a message. [The chat snapshot](../backend/yudus_chat/routes/chats.py#L227) reports running generations, while [preparation is tracked separately](../backend/yudus_chat/generation.py#L743). [The client](../frontend/src/features/chat/store.ts#L868) treats absence after the retry window as a definitive rejection.

**Fix and test.** Track the pending request ID during preparation or expose a status lookup that waits for the matching claim to settle. Keep an unresolved send checkable and reuse its ID on an explicit retry. Hold admission beyond the retry window and verify the original reply becomes visible without a second execution.

## 5. P2 — Reusing a client ID across chats raises a database exception

**API reproduction without fault injection.** I sent a valid 32-character hexadecimal `new_id` in one persistent chat, then used the same ID in a second chat. The first POST returned 200. The second raised `IntegrityError: UNIQUE constraint failed: messages.id` and left the connection in a transaction. The second chat contained no message. Randomly generated IDs are unlikely to collide, but a client retry can reuse an ID.

[The duplicate check](../backend/yudus_chat/routes/chats.py#L707) searches only the target chat. [The database primary key](../backend/yudus_chat/db.py#L44) is global. Two simultaneous requests in different chats can also pass separate prechecks.

**Fix and test.** Handle the unique message-ID violation at insertion, roll back, and return the documented 409 without disclosing the owning chat. Test sequential and simultaneous collisions for sends and regenerations. Verify that unrelated integrity failures remain distinguishable.

## Verification and limits

All six prior regression groups passed. They cover interrupted Keep operations, locked checkpoint cleanup, lost send responses, concurrent Undo reads, retry limits and replay continuity.

- Backend suite recorded 761 passes, 6 skips and 12 deselections. The only warning concerned optional PySocks support. All 12 focused backend cases passed separately.
- All 141 frontend tests and TypeScript typechecking passed. All 10 Edge end-to-end tests passed separately with the fake model.
- The additional probes used temporary application data, controlled API timing and four temporary frontend store tests with mock responses. The indexing error was injected. No live model, real disk failure or other operating system was tested.
- I removed the temporary tests. No application or permanent test code changed.

## Status

Added 2026-12-23, after the fixes. All five findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Half a message | Every write of the app goes through one helper that holds the lock, commits, and rolls back if anything fails or is cancelled. That includes settings, endpoints, models and MCP servers, which used the same connection without the lock | `test_a_message_that_failed_half_way_leaves_nothing`, `test_others_do_not_commit_half_a_message` |
| 2. Accepted message comes back | A message whose reply had begun never comes back. Otherwise the backend is asked, after an empty answer too. If it can't be reached, the text waits, and is asked about when the chat is opened again | `never gives back a message whose reply had begun`, `knows what became of a message sent behind the user's back`, `gives an uncertain message back only once it is known` |
| 3. Lost Stop | The backend knows a reply by the id of what was sent for it. Leaving sends a pending Stop at once with that id, without waiting for the stream, and tries again for about 40 seconds | `delivers a stop after the chat was left`, `a stop outlives leaving, and a stream that breaks off`, `test_a_reply_can_be_stopped_while_it_is_prepared`, `test_a_reply_is_stopped_by_what_was_sent_for_it` |
| 4. Send still starting | `POST /chats/{id}/withdraw` replaces the three looks at the chat. It says `preparing` as long as that lasts. If the backend doesn't have the message, it says so and refuses it from then on, so sending the text again can't make two | `test_what_is_being_prepared_is_not_called_missing`, `test_what_was_withdrawn_does_not_begin_later`, `waits for a message that is still being prepared` |
| 5. Id of another chat | The database's own check of the id is turned into the 409, without naming the other chat. Other broken rules stay errors | `test_an_id_of_another_chat_is_refused`, `test_another_broken_rule_is_not_taken_for_a_known_id` |

What remains: text that waits to be given back is only in the window's memory, so it is gone if the window is closed or reloaded first. A Stop that can't be delivered within its tries is given up. The edited text of a message isn't given back if the chat is left before the backend answers.
