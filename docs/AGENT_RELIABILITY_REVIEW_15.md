# Agent reliability review 15

Reviewed the working tree based on `f4b9395` against [review 14’s Status](AGENT_RELIABILITY_REVIEW_14.md#status), the [brief](BRIEF.md) and the [log](LOG.md). The five previous regression scenarios passed. Three additional cases reproduced. Fix the permission update first because it lets a tool run without asking after the user successfully revoked it.

## 1. P1 — Two successful revocations can restore the first tool

**Reproduced through the API with a running reply.** I allowed two harmless test tools, `dummy` and `gate`, and paused a reply in `gate`. I calculated both removals from the same settings snapshot, as happens with two tabs or a second click before the first response arrives.

| Action | List sent | HTTP | Saved list |
|---|---|---|---|
| Remove dummy | gate | 200 | gate |
| Remove gate | dummy | 200 | dummy |

When I released the reply, it ran `dummy` without asking. Both writes succeeded. The failure also affects future replies.

[Chat settings](../frontend/src/features/chat/ChatSettings.tsx#L227) send the whole filtered list. The [store](../frontend/src/features/chat/store.ts#L1582) updates it only after the response. The [route](../backend/yudus_chat/routes/chats.py#L337) serializes writes but accepts the second stale list. Against the latest saved list, [the live permission update](../backend/yudus_chat/generation.py#L784) correctly computes `dummy` as an addition. Nothing in the request distinguishes that stale entry from an intentional grant.

**Fix and regression test.** Send the name to revoke and remove it from the latest list under the existing permission lock. Alternatively, reject stale permission revisions and reapply the requested removal. Test two clients starting with the same list in both write orders. Assert an empty saved list and an approval prompt for each tool in the running reply and the next one.

## 2. P1 — Reconnecting can redirect Stop to a newer regeneration

**Reproduced in the frontend store and checked separately against the API.** I held the original send response, pressed Stop and got a successful Stop for user message U. The stream then closed without identifying its assistant reply. On reconnect the chat contained a stopped reply A and a streaming regeneration B, both under U. The store issued a second Stop targeting B. In the API probe, repeating Stop with U left B running. Sending B’s ID stopped it.

[The reconnect check](../frontend/src/features/chat/store.ts#L565) accepts a matching parent as proof that the current stream belongs to the original send. After attaching to B, [the Stop handoff](../frontend/src/features/chat/store.ts#L1012) therefore substitutes B’s ID. A regeneration shares the parent but has [its own request ID](../backend/yudus_chat/routes/chats.py#L663). The [server’s identity check](../backend/yudus_chat/generation.py#L879) can protect B only if the client preserves the original target.

**Fix and regression test.** Retry Stop with the original identifier across reconnects, or expose the running request ID and require an exact match before handing off Stop or its warning. Extend the [reconnection test](../frontend/src/features/chat/store.test.ts#L1271) with two assistant siblings. Verify that B keeps streaming, receives no Stop or warning for A, and that reconnecting to A itself still retries Stop.

## 3. P2 — Leaving before Check again loses a stopped draft

**Reproduced in a saved chat with simulated network failures.** I sent text, stopped before the send was acknowledged and made all three withdrawal checks fail. Once the uncertain message appeared, I switched chats, restored connectivity and reopened the original chat. The server would now answer `withdrawn`. After 30 seconds of simulated time there had still been only three checks. The message was absent from history and `takeUnsent()` returned nothing.

[Recovery](../frontend/src/features/chat/store.ts#L1035) retains the draft for Check again in the current view. [Leaving](../frontend/src/features/chat/store.ts#L1241) clears that state. [Reopening](../frontend/src/features/chat/store.ts#L1191) checks [queued drafts](../frontend/src/features/chat/store.ts#L444), but the unresolved draft never entered that queue. Staying in the chat and using Check again works.

**Fix and regression test.** On leaving a saved chat, transfer the unresolved stopped draft to the existing queue once, keyed by chat and request ID. On return, restore it alongside newer text only after withdrawal is confirmed. Test navigation after the third failure with both `withdrawn` and `here`, then reopen twice to check for duplicates.

## Verification

- Backend suite had 806 passes, 6 skips and 12 deselections. The only warning concerned optional PySocks support. All nine focused backend cases passed separately.
- All 167 frontend tests and TypeScript typechecking passed. All 10 Edge end-to-end tests passed separately with a fake model.
- The previous tests covered leaving during Keep, competing approval answers, a failed revocation followed by another grant, Stop during reconnect and Check again with a stopped draft.
- I used temporary API and store probes for the additional findings. I controlled timing in the store tests and tested server behavior separately. I did not reproduce those timings in Edge or use a live model. No application or test changes were retained.

## Status

Added 2026-12-23, after the fixes. All three findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Two revocations | The app sends only the name to take back (`ask_tools`). It is taken off the latest saved list, under the chat's permission lock. The app never sends a list any more; "Ask again for all" clears it. An answer that comes late doesn't show a tool that was taken back meanwhile | `test_taking_back_one_permission_leaves_the_others_taken_back` (both orders, the running reply and the next), `a late answer doesn't show a permission that was taken back` |
| 2. Stop and a regeneration | The chat says what the running reply was sent for (`generating_for`). Stop and its warning go over to a stream only if that, or the reply's own id, is exactly the one that was to stop. What it replies to doesn't count | `test_a_chat_says_what_its_reply_was_sent_for`, `a stop before the reply had a name is for that reply only` (the same reply, and a regeneration) |
| 3. Leaving before Check again | On leaving, the message goes to the queue of those whose fate isn't known, stopped or not. When the chat is opened again the backend is asked until it answers, and text and files come back once if it wasn't sent | `finds out about an unsure message after leaving its chat` (withdrawn and accepted, stopped or not, reopened twice) |

What remains: `PATCH /chats/{id}` still takes a whole `allow_tools` list, for other clients of the API; one that is out of date can allow a tool again. The queue is in memory, so an unsure message is lost if the window is closed or reloaded. An edited message, and one in a temporary or side chat, isn't put in it. A message the backend certainly refused stays in the chat with its error, and is gone when the chat is left.
