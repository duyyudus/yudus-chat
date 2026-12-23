# Agent reliability review 13

Reviewed the working tree based on `f4b9395`, including the [twelfth review fixes](AGENT_RELIABILITY_REVIEW_12.md#status) and the [documented reply lifecycle](BRIEF.md#L174).

**Prioritize the first finding.** A successful permission revocation can leave the next tool call in the same chat free to run without asking. The previous fix protects the app-wide settings snapshot. Per-chat permissions also live in the running generation, which can diverge from the database.

## 1. P1 — A successful revocation can miss a reply being prepared

**Concurrent API reproduction without a database failure.** I allowed a harmless test tool in the chat, paused reply preparation during history loading, then cleared `allow_tools` through the chat PATCH. The PATCH returned 200. After preparation resumed, the tool ran once without asking. The chat GET still showed an empty permission list. In the control run the tool waited for approval and recorded no calls.

[Ask again for all](../frontend/src/features/chat/ChatSettings.tsx#L203) updates the saved chat and [any registered generation](../backend/yudus_chat/routes/chats.py#L328). During preparation there is no registered generation yet. [Reply startup](../backend/yudus_chat/routes/chats.py#L629) later copies the earlier chat snapshot into the generation.

**Fix and test.** Coordinate permission updates with generation registration. Use a committed permission revision or a per-chat lock so a successful revocation applies to all calls that have yet to start. Pause before registration, revoke access and assert the very first call waits. Cover both send and regenerate.

## 2. P1 — Failed permission updates can still enable automatic execution

**Two API reproductions with injected write failures.**

- I paused a running reply before its next tool call, attempted to grant the test tool through PATCH and failed the database commit. The permission was absent from the saved chat, yet the next call ran without asking.
- I answered a pending approval with Always and failed the chat update. The approval request raised an error. Both the originally approved call and a second call with different arguments ran. The saved chat still lacked that permission.

[PATCH changes the live permission set](../backend/yudus_chat/routes/chats.py#L328) before saving. [The approval endpoint](../backend/yudus_chat/routes/chats.py#L913) likewise [releases waiting calls and adds the grant](../backend/yudus_chat/agent_loop.py#L240) before the persistent update succeeds. Database rollback cannot reverse an executed tool.

**Fix and test.** Publish new automatic grants only after the write commits. Define whether an Always failure leaves the original call pending or allows it once, report that result explicitly, and keep subsequent calls gated. Test commit failure, cancellation and concurrent calls for both endpoints.

## 3. P1 — Keeping a temporary chat can lose its withdrawal history

**API reproduction with an injected SQLite error.** I withdrew an ID in a temporary chat and verified the response was `withdrawn`. I failed the first saved withdrawal during Keep. The operation raised an error, but the chat was already persistent. Retrying Keep returned 200. Posting the withdrawn ID then returned 200 and invoked the fake model once.

[Keep](../backend/yudus_chat/chat_store.py#L856) commits [the chat, messages and attachments](../backend/yudus_chat/chat_store.py#L602) before copying withdrawals in separate transactions. Its recovery block covers only the initial import. [The route](../backend/yudus_chat/routes/chats.py#L391) treats an already-persistent chat as complete, so retry skips the missing records.

**Fix and test.** Insert all withdrawal records inside the chat import transaction. Keep the memory entry recoverable until the whole transaction commits. Fail the first and last withdrawal insertions, retry Keep, reopen the database and verify each old ID still returns 409 without a model request.

## 4. P2 — Stop during preparation can leave the same request eligible to run later

**API reproduction with delayed preparation.** I paused endpoint lookup before the user message was inserted. Stop returned `stopping=true`. Releasing the request produced 409 with “This was stopped before it began”. Replaying the identical POST with the same `new_id` returned 200 and reached the model.

[Stop during preparation](../backend/yudus_chat/generation.py#L845) sets a flag that [claim cleanup clears](../backend/yudus_chat/generation.py#L775). [The route](../backend/yudus_chat/routes/chats.py#L834) skips durable withdrawal in this case. There is neither a saved message nor a withdrawal record to reject a delayed duplicate. This reproduction explicitly replayed the request. It does not establish an automatic retry by the current UI.

**Fix and test.** When stopping preparation, record withdrawal for the original request ID if no message has been inserted. Use the store's atomic add-or-withdraw decision and retain the live cancellation flag for an insertion that already won. Repeat the POST immediately and after restart.

## 5. P2 — An unanswered Stop can leave the UI stuck indefinitely

**Two store probes with a simulated clock and a silent message stream.** With a Stop fetch that never settled, two simulated minutes passed with one request, `stopping=true` and no failure warning. When the first response said `stopping=true` and every later poll failed, the client issued 25 requests in two minutes and still showed no warning.

[The polling loop](../frontend/src/features/chat/store.ts#L591) waits for [an unbounded request](../frontend/src/lib/api.ts#L487) before starting its timers. Once any poll has succeeded, subsequent exceptions skip the failure branch. The three-second stream fallback starts only after a terminal response.

**Fix and test.** Give each request a deadline and bound consecutive failed polls. Continue following the stream, expose an unconfirmed state and allow a targeted retry. A valid response reporting ongoing work should remain distinct from loss of contact. Test a never-resolving fetch and a transition from confirmed stopping to repeated network errors.

## 6. P3 — An early Stop can leave the draft on an error bubble

**Store reproduction with a stalled send.** Stop returned both flags false before any stream event. The client aborted the held send after three seconds, and withdrawal confirmed `withdrawn`. The store became idle with an error message and `takeUnsent()` returned null. The text remained in the thread. The [documented composer recovery](LOG.md#L12) did not occur.

[A direct 409](../frontend/src/features/chat/store.ts#L884) takes the path that restores the draft. [The timeout path](../frontend/src/features/chat/store.ts#L880) instead goes through [reconciliation](../frontend/src/features/chat/store.ts#L980), which marks the placeholder as an error after confirmed withdrawal.

**Fix and test.** Carry explicit Stop intent into reconciliation. On confirmed withdrawal, restore text and attachments exactly once using the same path as a direct refusal. Cover both response orders and ensure an accepted request never returns as an unsent draft.

## Verification and limits

All five previous regression groups passed. They cover Stop lookup races, early Stop dispatch, committed settings reads, follow-up branch selection and durable withdrawal.

- Backend suite recorded 785 passes, 6 skips and 12 deselections. The only warning concerned optional PySocks support. All 7 focused backend cases passed separately.
- All 155 frontend tests and TypeScript typechecking passed. All 10 Edge end-to-end tests passed separately with a fake model.
- For finding 4 I also repeated the interruption in a separate test and reopened the app on the same data directory before replay. The original POST returned 409 and the replay after restart returned 200 with one model request.
- Additional probes used temporary workspaces, a harmless in-memory tool, controlled timing, simulated database errors and three temporary store tests with a simulated clock. The store schedules were not tested through Edge. No live providers, physical disk failures or other operating systems were tested.
- The temporary tests were removed. No application or permanent test code changed.

## Status

Added 2026-12-23, after the fixes. All six findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Revocation during preparation | A lock per chat is held while its permissions change, and while a reply is registered. The reply takes what is saved at that moment, not what was when preparing began | `test_a_reply_has_the_permissions_of_when_it_begins` (sending and regenerating) |
| 2. Permission that wasn't saved | A new permission counts only once it is saved. One taken back stops counting before that, and stays so if saving fails. If "Always allow" can't be saved, no call is answered: the error says that the call still waits, the card shows it, and the same question can be answered again | `test_a_permission_that_was_not_saved_does_not_count`, `test_always_that_was_not_saved_leaves_the_calls_waiting`, `test_a_permission_whose_saving_is_cancelled_is_not_given`, `says why an answer to a tool call didn't count` |
| 3. Keeping a temporary chat | The withdrawn ids are written in the same transaction as the chat. If any fails, the chat stays temporary, with all of them | `test_keeping_a_chat_keeps_what_was_withdrawn` (the first and the last, and after a restart) |
| 4. Stopped request sent again | Stop during preparation withdraws the id in the database too, unless the message is there already; then the reply is stopped as it begins | `test_what_was_stopped_while_prepared_does_not_begin_when_sent_again` |
| 5. Stop without an answer | Each request has 15 seconds. Three failures in a row after a first answer count as not confirmed as well. The stream is followed all the while, and Stop can be pressed again. "Still stopping" goes on waiting | `says so if a stop can't be confirmed, and can try again`, `keeps waiting while the backend says that it is still stopping` |
| 6. Draft on an error bubble | That Stop was pressed is known when it is found out what became of the message. If it was withdrawn, text and files go back to the message box the same way as after a direct refusal | `gives the draft back if a held-up message was stopped` |

What remains: what tools ask app-wide (Settings) is read when a reply begins, so a change there holds from the next reply on. A side chat has its own copy of the chat's permissions, made when it is opened. If a permission taken back can't be saved, the running reply asks, but the next one doesn't, as it is still saved. An edited message that is stopped before it is sent shows an error and keeps its text in the chat, not in the message box.
