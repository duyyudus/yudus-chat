# Agent reliability review 17

Reviewed the working tree based on `f4b9395` against [review 16’s Status](AGENT_RELIABILITY_REVIEW_16.md#status), the [brief](BRIEF.md#L175) and the [log](LOG.md). All four previous regression groups passed. Three additional timing cases reproduced in Edge. Prioritize the first because it lets the agent act without seeing the preceding result in the same window.

## 1. P1 — Reopening during preparation can still send a follow-up past the reply

**Reproduced in one Edge window with the real backend.** After a completed exchange, I dropped the next send and three withdrawal checks. Once Check again appeared, I left the chat. I delivered the delayed send and paused the backend after it saved the user message but before it created the assistant reply. I reopened the chat and saw the new question. A direct withdrawal check still returned `preparing`.

I released the backend and waited for the reply to finish before sending a follow-up. Both POSTs returned 200. In the six saved messages, the assistant reply and the next user message had the same parent. The follow-up skipped the assistant’s result. No second window or manual branch switch was involved.

[The backend saves the user message](../backend/yudus_chat/routes/chats.py#L823) before [creating its reply](../backend/yudus_chat/routes/chats.py#L668). During that gap, [the reopened chat](../frontend/src/features/chat/store.ts#L532) drops the unresolved entry as soon as it sees the user ID. That clears [the send guard](../frontend/src/features/chat/store.ts#L488) without checking for the reply. The [server accepts the explicit parent](../backend/yudus_chat/routes/chats.py#L793) because branching is valid.

**Fix and regression test.** Separate confirmation that the message was accepted from confirmation that its reply has loaded. Once the user ID appears, never return that draft. Keep the follow-up blocked while [withdrawal reports preparation](../backend/yudus_chat/routes/chats.py#L899), then refresh the chat. Handle a terminal preparation failure explicitly so it cannot block the chat forever. Extend [the Edge follow-up test](../tests/test_e2e.py#L655) with the pause above and assert a single continuous parent chain.

## 2. P1 — An older settings refresh can hide a newly granted permission

**Reproduced in Edge.** With a file write waiting for approval, I simulated a failed revocation of a different tool. I held the resulting settings GET after it captured the old permissions. I then clicked Always allow in this chat for `write_file`. The write finished, the grant appeared in settings and a second GET captured the updated list.

I delivered the two responses in request order. The first removed the file permission from view and the second failed to restore it. A separate GET confirmed `write_file` was still allowed. Settings no longer offered its revocation button.

[The first refresh](../frontend/src/features/chat/store.ts#L460) runs with zero writes in flight. [Always allow](../frontend/src/features/chat/store.ts#L1643) reuses [the same change record](../frontend/src/features/chat/store.ts#L452). Once that save finishes, both refreshes share the same record and see zero active writes. [The older response passes the guard](../frontend/src/features/chat/store.ts#L467), replaces the settings and deletes the record. The newer response then fails the identity check.

**Fix and regression test.** Give each chat a revision that advances when a write starts. Only a refresh for the latest revision may apply settings or clear tracking. Alternatively, serialize refreshes and repeat when a write intervenes. Extend [the permission test](../tests/test_e2e.py#L708) with two held GETs and an intervening Always grant. Deliver them in both orders and check that the confirmed grant remains visible and revocable.

## 3. P2 — A delayed 409 can return one draft twice

**Reproduced in Edge with a simulated busy response.** I sent “One draft”, switched to a new chat before the first event and returned HTTP 409 to the pending POST. After the real withdrawal endpoint answered, I reopened the original chat. The composer contained “One draft” twice, separated by a blank line. There was only one send attempt.

[The error handler](../frontend/src/features/chat/store.ts#L1012) marks the departed request unanswered before returning `busy`. Its [finally block](../frontend/src/features/chat/store.ts#L1024) starts a withdrawal check and queues the draft on `withdrawn`. [The caller](../frontend/src/features/chat/store.ts#L1513) independently queues the same draft for the busy response. [Settlement](../frontend/src/features/chat/store.ts#L519) appends both entries and [the composer receives both](../frontend/src/features/chat/store.ts#L404).

**Fix and regression test.** Give one path responsibility for resolving a departed send. Distinguish a busy rejection from an already accepted request, and make settlement idempotent by send ID even if the composer already consumed the first result. Test a delayed 409 with withdrawal completing before and after reopening. Check text and attachments exactly once, then reopen again.

## Verification

- The previous tests passed for holding follow-ups, retaining permissions after failed saves, collecting multiple drafts and isolating permission changes by chat.
- Backend tests recorded 809 passes, 6 skips and 14 deselections. The only warning concerned optional PySocks support. All 181 frontend tests and TypeScript typechecking passed.
- All 12 standard Edge tests passed. Three additional temporary Edge tests reproduced the findings with the built app, local backend, isolated test data and a fake model. I controlled request timing and simulated the HTTP failures described above. I did not use a live model or induce a real disk failure.
- Removed the temporary probes. No application or permanent test changes were made.

## Status

Added 2026-12-23, after the fixes. All three findings held. The tests are in `store.test.ts`, `tests/test_reliability.py` and, for each finding, also in `tests/test_e2e.py` (Edge). Without its fix, each of the tests in `store.test.ts` for that finding fails in at least one of its cases.

| Finding | What was done | Test |
|---|---|---|
| 1. Follow-up past a reply being prepared | The chat itself says that a reply is being prepared (`preparing` in `GET /chats/{id}`). Until that is over, the tab holds back whatever is sent, edited or regenerated, and loads the chat again every half second. A message seen in the chat is never given back. If preparing fails, the chat stops saying so and can be used. This doesn't need the tab to remember anything, so it holds after a reload and in a second window too | `test_a_follow_up_waits_for_a_reply_that_is_prepared`, `holds a message back while a reply is prepared`, `test_what_is_being_prepared_is_not_called_missing`, `test_a_reply_that_cannot_be_prepared_is_not_awaited` |
| 2. Hidden new permission | Each chat has a revision that goes up when a change of its settings begins and when it ends. What was read at an older one isn't shown, and is looked up again. That goes for every load of the chat | `test_a_new_permission_stays_listed`, `an old look at the settings doesn't hide what always runs` (both orders), `a chat loaded with old settings doesn't hide what always runs` |
| 3. Draft given back twice | Once the chat was left, only the check with the backend decides what became of the message, whatever the error was. The queue takes each message once, by its number. "This was sent already" no longer counts as refused | `test_a_refused_message_comes_back_once`, `gives a refused message back once` (text and files, known before and after coming back), `doesn't give back a message that the backend says it has` |

What remains: a second window that loaded the chat before a message came to it doesn't know of it, and can still write on another branch. If the look at the settings after a failed change fails too, the tool stays listed, as before. An upload has no time limit, and the queue of messages is in memory, so a reload loses it.
