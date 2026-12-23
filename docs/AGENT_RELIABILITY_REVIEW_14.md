# Agent reliability review 14

Reviewed the working tree based on `f4b9395`, including the [thirteenth review fixes](AGENT_RELIABILITY_REVIEW_13.md#status) and the [approval rules](BRIEF.md#L236). Prioritize protecting saved chats from temporary cleanup and preventing rejected approval requests from granting future permissions. Both failures occurred with successful database writes.

## 1. P1 — Leaving a chat after Keep can delete the saved conversation

**Reproduced in the store and separately through the API.** I simulated a successful Keep with its response delayed, then opened a new chat. The store sent DELETE for the saved chat. I repeated the test with a lost response and got the same result. Through the real API, Keep returned 200, the chat reported `temporary=false` and contained two messages, the stale DELETE returned 204, and the next GET returned 404.

[Keep](../frontend/src/features/chat/store.ts#L1562) updates the local temporary flag only after the response arrives. [Leaving](../frontend/src/features/chat/store.ts#L1221) trusts that flag and [discards the chat](../frontend/src/features/chat/store.ts#L313) using the [unconditional deletion endpoint](../backend/yudus_chat/routes/chats.py#L375). The server can have committed the conversion by then.

**Fix and test.** Give automatic cleanup a server-side temporary-only delete operation. Check the current storage type while holding the same chat claim used for conversion and never delete a persistent chat through this path. Track pending Keep requests in the client. Test navigation before and after commit, including lost responses, and verify the conversation survives reopening.

## 2. P1 — A rejected Always request can grant permission for later replies

**Concurrent API reproduction.** I paused the permission write for an Always answer. A competing Skip returned 200. After I released the write, Always returned 409, but the saved chat included the tool in `allow_tools`. A subsequent reply ran the tool without asking. I repeated the timing with a confirmed Stop instead of Skip. The result was the same. The test tool only recorded calls in memory.

[The approval handler](../backend/yudus_chat/routes/chats.py#L915) checks the question ID, awaits the permission write, then checks the ID again. [Skip](../backend/yudus_chat/routes/chats.py#L934) can resolve the question during that wait. By the [second check](../backend/yudus_chat/routes/chats.py#L950), the new grant has already been committed and published. The conflict response leaves the user unaware of the grant.

**Fix and test.** Reserve the exact approval before awaiting storage and coordinate competing answers, cancellation and permission publication. A 409 must leave no new grant. If the grant wins, report that outcome consistently. Test Skip and Stop at the write boundary, then check persisted permissions and the next call's approval behavior.

## 3. P1 — Granting one tool can reactivate another tool after a failed revocation

**API reproduction with an injected database error.** Tool B was permitted. While the reply awaited approval for A, I revoked B and failed the save. The running reply correctly had no live grants. I then selected Always for A. Both A and B became allowed and B ran in that same reply without a prompt.

[Always rebuilds the list from storage](../backend/yudus_chat/routes/chats.py#L939), which still contains B. [Permission publication](../backend/yudus_chat/generation.py#L768) replaces the entire live set. The [known limitation](AGENT_RELIABILITY_REVIEW_13.md#status) concerns the next reply. This case breaks the current reply's protection as well.

**Fix and test.** Keep failed revocations effective for the running generation until explicitly reversed. Apply an Always grant as a change to the requested tool only. Extend the failed-revocation regression with an unrelated successful grant followed by a call to the revoked tool.

## 4. P2 — Stop failures during reconnection disappear without a warning

**Store reproduction with simulated time.** I interrupted an attached stream and pressed Stop while the recovery GET was pending. The GET returned the same live reply. All eight Stop attempts returned 503. After two simulated minutes the reply was still streaming, with both `stopping` and `stopFailed` false.

[Recovery](../frontend/src/features/chat/store.ts#L965) routes Stop through [the background retry loop](../frontend/src/features/chat/store.ts#L1065) even when the user is still viewing the chat. It discards the final failure. [Reattachment](../frontend/src/features/chat/store.ts#L975) resets the visible state.

**Fix and test.** Carry cancellation state across subscriptions by chat and reply ID. If attempts fail while that reply remains visible and active, show the unconfirmed warning and allow a retry. Confirm that a late failure cannot affect a newer reply.

## 5. P3 — Check again loses draft recovery after an early Stop

**Store reproduction with simulated time.** I stopped a send before the first event. The send stalled and all three withdrawal checks failed. After connectivity returned, Check again received `withdrawn`. The message remained on an error bubble and `takeUnsent()` returned null. The text was still in the thread.

[The recovery state](../frontend/src/features/chat/store.ts#L1027) drops the draft and Stop intent when the outcome remains unknown. [Check again](../frontend/src/features/chat/store.ts#L1469) therefore cannot use [the draft restoration path](../frontend/src/features/chat/store.ts#L1010) when withdrawal is finally confirmed.

**Fix and test.** Retain the draft, attachments and Stop intent until delivery is resolved. Test three failed checks followed by a confirmed withdrawal, and separately a confirmed acceptance. Restore the draft once only for withdrawal.

## Verification and limits

All six previous regression groups passed. They cover permission changes during preparation, failed permission saves, temporary chat conversion, stopped request replay, Stop deadlines and immediate draft recovery.

- Backend suite recorded 797 passes, 6 skips and 12 deselections. The only warning concerned optional PySocks support. All 12 focused backend cases passed separately.
- All 161 frontend tests and TypeScript typechecking passed. All 10 Edge end-to-end tests passed separately with a fake model.
- Additional probes used temporary data, harmless test tools, controlled request timing, an injected database error and four temporary frontend store tests. The Keep race was tested in the store and API separately. These exact timings were not tested in Edge.
- I removed the temporary tests. No application or permanent test code changed. This Windows review did not exercise live providers, real disk failures or other operating systems.

## Status

Added 2026-12-23, after the fixes. All five findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Leaving after Keep | Leaving uses an endpoint of its own, `DELETE /chats/{id}/temporary`. It waits if the chat is being kept, looks at what the chat is while nothing else can change it, and leaves a saved one alone. The app doesn't send it at all while Keep has no answer yet, and tries Keep again if that fails after the chat was left | `test_leaving_a_chat_does_not_delete_it_once_kept` (before, during and after, and after a restart), `doesn't delete a temporary chat left while it is kept` |
| 2. Rejected Always | The question is reserved while the permission is saved, so Skip gets a 409 then. An Always whose question was answered or stopped before the saving begins gets a 409 and saves nothing. If the reply is stopped during the saving, the permission is saved and the answer says so, but the call doesn't run | `test_nothing_else_answers_while_always_is_saved`, `test_always_that_comes_too_late_allows_nothing` (Skip and Stop) |
| 3. Revoked tool back | A running reply gets only what is new compared with what was saved before, not the whole list | `test_allowing_one_tool_does_not_bring_back_another` (Always and the chat settings) |
| 4. Stop during reconnection | That Stop was pressed goes over to the stream that follows the reply again, which stops it with the usual warning and retry. A Stop in the background that fails for good shows the warning too, if its reply is on screen | `a stop during reconnection that fails is told about the reply it was for` (the same reply, and a newer one) |
| 5. Check again | The draft and the Stop are kept until it is known what became of the message | `gives a stopped draft back once it is known` (withdrawn and accepted) |

What remains: if a permission taken back can't be saved, the running reply asks, but the next one doesn't, as it is still saved; the app shows it as allowed. If the chat is left while it is kept and all four tries fail, nothing says so: the chat stays temporary and goes after a while without use. If the window is closed then, the request goes on, but it isn't tried again.
