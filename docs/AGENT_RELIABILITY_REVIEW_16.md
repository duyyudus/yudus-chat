# Agent reliability review 16

Reviewed the working tree based on `f4b9395` against [review 15’s Status](AGENT_RELIABILITY_REVIEW_15.md#status), the [brief](BRIEF.md#L175) and the [log](LOG.md). The three previous regression scenarios passed. I reproduced four additional failures. Prioritize keeping follow-ups on the intended branch and showing permissions that still apply.

## 1. P1 — A follow-up can bypass an earlier message after reopening a chat

**Reproduced in Edge with the real backend and a fake model.** I started with one completed exchange, delayed the next send and failed three withdrawal checks. Once Check again appeared, I switched chats and came back. I held the new withdrawal check, delivered the delayed request to the backend and let its reply finish. Then I sent a follow-up in the browser.

The follow-up used the same parent as the delayed message. The server stored six messages across two branches. The active branch omitted the delayed exchange, so the agent answered without that context. If the first request changed a file, the follow-up could act on a file whose change is missing from its history.

[Reopening](../frontend/src/features/chat/store.ts#L1197) starts [background checks](../frontend/src/features/chat/store.ts#L449) that remove entries from the queue while they run. [The send guard](../frontend/src/features/chat/store.ts#L1077) only checks recovery in the current view. It lets [send](../frontend/src/features/chat/store.ts#L1294) use the old leaf. The [API](../backend/yudus_chat/routes/chats.py#L793) accepts that explicit parent because creating branches is valid.

**Fix and regression test.** Track unresolved sends by chat and request ID through navigation, pending checks and the reload after a `here` result. Preserve follow-up text and files in the composer until the earlier request is withdrawn or its reply is loaded. In the Edge scenario above, assert that no second POST occurs during either delay and that the next send uses the recovered reply as parent. Also test `withdrawn` and repeated network failure.

## 2. P1 — A failed revocation can leave an active permission hidden

**Reproduced in Edge.** I allowed `run_command` and `write_file` in one chat. I held the request to revoke `run_command`, revoked `write_file` successfully, then returned a simulated HTTP 500 for the first request. Settings showed the error but the entire “Runs without asking in this chat” section disappeared. GET still listed `run_command`. Reloading restored its removal button. I did not execute a command.

[The successful response](../frontend/src/features/chat/store.ts#L1601) removes every pending revocation from the displayed list. [The failure handler](../frontend/src/features/chat/store.ts#L1604) removes the failed name from the tracking set but never restores the displayed permission. [Settings](../frontend/src/features/chat/ChatSettings.tsx#L203) hide all controls when that list is empty. The user cannot see which grant survived or retry it there.

**Fix and regression test.** Keep confirmed permissions separate from pending requests. Reconcile with the server when overlapping changes finish, especially after errors. If reconciliation fails, mark the state unknown and keep retry available. Test both response orders and a lost response after the save actually succeeded. Preserve the [existing protection against late responses](../frontend/src/features/chat/store.test.ts#L1075).

## 3. P2 — Two returned drafts can overwrite each other, including attachments

**Reproduced in the frontend store with simulated network timing.** I sent a draft with a file, failed the send and withdrawal checks, left the saved chat, then repeated with a second draft and a different file. On the next visit both checks returned `withdrawn` together. After 30 simulated seconds, `takeUnsent()` returned only the second text and file. A further visit returned nothing.

[The queue](../frontend/src/features/chat/store.ts#L422) sorts entries that are ready together, but [each check](../frontend/src/features/chat/store.ts#L449) finishes independently. [Each completion](../frontend/src/features/chat/store.ts#L440) removes its draft from the queue and replaces the single `unsent` value. The [composer](../frontend/src/features/composer/Composer.tsx#L338) consumes that value asynchronously. Both completions can run before the first draft is consumed.

**Fix and regression test.** Keep recovered entries until the composer takes them, ordered by send sequence. Drain them together with files intact and preserve newly typed text. Test two withdrawals in the same turn and in reverse order, then one accepted and one withdrawn. Assert each withdrawn draft appears once. Cover multiple pending sends even after fixing finding 1, since messages can also be sent in the background.

## 4. P2 — Revoking a tool in one chat can hide its grant in another

**Reproduced in the frontend store.** Both chats allowed `run_command`. I delayed the revocation response in A, opened B and saved an unrelated setting. B’s response still included `run_command`, but the displayed list became empty and stayed empty after A finished. B’s saved permission was unchanged. This case needs no failed requests.

[The pending tool names and update count](../frontend/src/features/chat/store.ts#L416) belong to the entire store. [Every settings response](../frontend/src/features/chat/store.ts#L1594) uses the same set, even after navigation. [Always allow](../frontend/src/features/chat/store.ts#L1530) can also remove a name from that shared set. The list controls both [settings](../frontend/src/features/chat/ChatSettings.tsx#L203) and [which tools the thread says will ask](../frontend/src/features/chat/Thread.tsx#L142).

**Fix and regression test.** Scope pending changes and response ordering to each chat. Delay A’s revocation, change B’s system prompt, and verify B still shows its grant throughout. Repeat with the same tool and an Always answer in B, then return to A and verify its revocation.

## Verification

- The full backend rerun outside the sandbox recorded 809 passes, 6 skips and 12 deselections. The only warning concerned optional PySocks support.
- The [previous regression tests](AGENT_RELIABILITY_REVIEW_15.md#status) passed for per-tool revocation, Stop on a regenerated sibling and returning a single unresolved draft after navigation. All three focused backend cases passed separately.
- All 173 frontend tests and TypeScript typechecking passed. All 10 standard Edge tests passed outside the sandbox after the sandboxed browser exited during setup.
- Four temporary store probes reproduced the findings. Two additional Edge probes reproduced findings 1 and 2 with the built app, a local fake model and controlled network timing. Findings 3 and 4 were tested at the store level only. No live model or real disk failure was involved. The temporary probes were removed.

## Status

Added 2026-12-23, after the fixes. All four findings held. The tests are in `store.test.ts` and, for the first two, also in `tests/test_e2e.py` (Edge).

| Finding | What was done | Test |
|---|---|---|
| 1. Follow-up on the wrong branch | Whatever was sent stays tracked by chat and id until it is refused, or loaded with its reply: through leaving, the checks, and the loading, which is tried again if it fails. Until then nothing is sent, edited or regenerated in that chat; text and files go back to the message box, which says why | `test_a_follow_up_waits_for_the_message_before_it`, `holds a message back while the one before it is loaded, however often that fails`, `holds the next one back while it is sent` |
| 2. Hidden permission | A tool is taken off the list only when that is confirmed. If changes overlap or one fails, the chat's settings are looked up after the last one. If that fails too, the tool stays listed with its button | `test_a_permission_that_could_not_be_taken_back_is_shown`, `shows a permission that couldn't be taken back` (refused or answer lost, both orders, and offline afterwards) |
| 3. Drafts overwriting each other | Messages stay in the queue, by the order they were sent in, until the message box takes them, all at once | `comes back whole if two fail, whichever is first`, `holds the next one back while it is sent` |
| 4. Permissions of another chat | What is being saved is tracked for each chat by itself | `taking a permission back in one chat leaves the other's alone`, `an answer from before it doesn't hide what always runs` |

What remains: two unresolved messages in one saved chat, as in finding 3, can't come about in one window any more, so that is tested with messages from two new chats instead. Another window doesn't know of this one's unresolved messages and can still write on another branch. An upload has no time limit: if one hangs after its chat was left, nothing can be sent there until it ends or the app is reloaded. The queue is in memory, so a reload loses it.
