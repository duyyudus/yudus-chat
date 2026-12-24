# Agent reliability review 21

Reviewed the working tree based on `f4b9395`, including [review 20’s Status](AGENT_RELIABILITY_REVIEW_20.md#status), the [six delivery fixes in the log](LOG.md#L7) and the [event-order rules](BRIEF.md#L241). The three previous regression groups passed. I reproduced four new cases in Edge. Prioritize the first two together because the same late response can override a privacy choice or erase a recovered draft.

## 1. P1 — Switching to Temporary chat can still save the next message

**Reproduced in both directions.** I held the POST that creates a normal chat, stopped the first send and waited for the text to return. I switched on Temporary chat, verified the button was pressed, entered different text and sent it. Only then did I release the original create request. The app used that one saved chat. After I left, the sidebar API and a separate GET confirmed that the new text was persisted.

In the reverse sequence I started with a temporary chat and turned Temporary chat off after Stop. The next exchange remained temporary, offered Keep this chat and was missing from the saved list.

[The mode switch](../frontend/src/features/chat/ChatView.tsx#L268) becomes available again when Stop removes the optimistic messages. [Changing the mode](../frontend/src/features/chat/store.ts#L1550) updates local state. [The pending create](../frontend/src/features/chat/store.ts#L1460) is reused solely because the view is the same. It already captured the previous storage choice.

**Fix and test.** Bind the pending creation to the mode and draft settings that produced it. Invalidate its right to become the active chat if the user changes mode. Ensure its late completion cannot navigate or consume new text. Test both directions, including when the server has created the chat but the response is delayed. Assert the storage mode of the chat that actually received the text.

## 2. P1 — A delayed creation response erases text recovered by Stop

**Reproduced without navigating or changing modes.** I let the backend create a saved chat but held its response. Stop restored the first message to the composer. I typed additional words into the restored draft. When I delivered the successful creation response, the address changed to the chat ID and the composer became empty. GET confirmed the chat contained no messages. Both the original and the additional text were gone.

[The composer](../frontend/src/features/composer/Composer.tsx#L341) consumes the returned draft once and holds it in local state. [The creation callback](../frontend/src/features/chat/store.ts#L1491) installs the new chat. [The composer key](../frontend/src/features/chat/ChatView.tsx#L450) then changes from `new` to the chat ID, so React replaces the component. The [existing Stop test](../frontend/src/features/chat/store.test.ts#L1639) never resolves the creation request.

**Fix and test.** Keep the composer identity stable while a logical new chat acquires its ID, or transfer the live draft including files before the remount. Preserve edits made after Stop. Resolve the delayed POST after the user types more, verify the full value in Edge and send it once. Check that switching to a genuinely different chat still isolates drafts.

## 3. P2 — Leaving during an edit can lose the replacement text

**Reproduced for an existing message and for a previously refused send.** I submitted the replacement text, held its message POST, switched to a new chat and failed the pending request. The backend confirmed `withdrawn`. On returning, the replacement appeared neither in the message box nor in the conversation. In the previously refused case, the earlier unsent version was also gone.

[Edit](../frontend/src/features/chat/store.ts#L1691) transfers an existing unsent entry to the replacement when possible. It then calls `run` without a recovery draft. [The fallback](../frontend/src/features/chat/store.ts#L798) tracks only an empty message. [Leaving](../frontend/src/features/chat/store.ts#L605) saves entries already marked as errors and clears the rest. The edit is still in flight then, so [withdrawal recovery](../frontend/src/features/chat/store.ts#L1141) has no text to restore.

**Fix and test.** Track the replacement text, original parent, edit target and attachment references until acceptance is known. On withdrawal, offer the edit again in its original context. Extend [the existing edit test](../frontend/src/features/chat/store.test.ts#L1651) by leaving before the rejection arrives. Cover both a saved original and a failed first send. Check that an accepted edit never returns as an unsent copy.

## 4. P2 — Editing after an upload failure sends a local file key to the backend

**Reproduced with a text attachment.** I failed the first upload of `source.txt`, then restored the connection and edited the failed message. The editor said the file would be sent again. The app made no second upload request. POST messages returned HTTP 422 with “Attachment not found in this chat”. As a control, I left and reopened the chat. The revised text and file returned to the composer and sending from there uploaded the file successfully.

[The optimistic message](../frontend/src/features/chat/store.ts#L1571) initially uses the local file key. [Successful upload](../frontend/src/features/chat/store.ts#L1610) replaces it with a server ID. [Edit](../frontend/src/features/chat/store.ts#L1702) assumes every attachment already has a server ID, even after upload failure. [The backend](../backend/yudus_chat/routes/chats.py#L898) correctly rejects the unknown attachment.

**Fix and test.** Share attachment preparation between send and edit. Reuse confirmed server IDs and upload any remaining local files before submitting. Fail the second of two uploads, edit, then verify only the missing file is uploaded and both attachments reach the correct message in order.

## What the event-order tests establish

The [permission rules](../frontend/src/features/chat/permissions.ts#L1) now have a single implementation. The previous three Edge regressions passed for [a repeated question](../tests/test_e2e.py#L1186), [stalled answers](../tests/test_e2e.py#L1239) and [a delayed revocation response](../tests/test_e2e.py#L1280). I found no new permission failure in this pass.

The delivery test already catches duplicate messages, unintended branches and sends during unresolved Keep. All four findings here involve behavior outside the current model. The next useful step is to expand the actions and checks before increasing the seed count again.

| Gap | Recommended check |
|---|---|
| [The action generator](../frontend/src/features/chat/delivery.test.ts#L367) can start a temporary chat but cannot change the mode of one being created. | Record the selected storage mode at each send. Compare it with the receiving chat, even after Stop. |
| [One simulated box](../frontend/src/features/chat/delivery.test.ts#L285) persists across view changes. [The final count](../frontend/src/features/chat/delivery.test.ts#L460) pools words across chats. | Track the intended chat and draft owner for each message. Keep an Edge test for the actual component remount. |
| Edits and attachments are outside the model, as the log notes. | Generate an edit target, a replacement and per-file upload outcomes. Check that a replacement survives until acceptance and every attachment ID belongs to its destination. |

## Verification

- The full backend run recorded 828 passes, 1 failure, 6 skips and 37 deselections. The only warning concerned optional PySocks support. [The nested-frame browser test](../tests/test_browser.py#L851) reported a completed click but no text change where the fixture expected “Deep done”. It passed three consecutive isolated reruns. The cause remains unconfirmed. On recurrence, compare a fresh read of the frame with the immediate action result to distinguish a missed click from a stale observation.
- All 218 frontend tests and TypeScript typechecking passed. The standard 1,000 permission orders and 500 delivery orders ran as part of that suite.
- A second run of both models passed seeds 32,001 through 33,500 inclusive, adding 1,500 orders per model. That brings this review to 4,500 modeled orders across the two tests.
- All 35 standard Edge tests passed. Six temporary Edge probes reproduced the four findings twice, using the built app, isolated backend data, a fake model and controlled network timing. I did not run a live model or simulate a physical disk failure.
- Removed the temporary probes. No application or permanent test files changed.

## Status

All four held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules.

1. **Temporary or saved.** A chat being made is remembered with the settings it was asked for with. The next message goes to it only if a chat made now would be the same; else another is made. One that comes late, with no message waiting for it, is opened only on the same condition.
2. **Lost text.** What is in the message box is in the store, not in the component, so it stays when the box is drawn anew. The box is named after the move to a chat, not after the chat's id. Files that are read late don't get into another chat's box.
3. **Edits.** An edit is tracked like a message, with what it follows and its files. If it wasn't taken, it is on screen again as not sent, in its place. An edit of a message that never was sent goes back to the message box.
4. **Files.** Sending and editing share one function, which uploads what the backend doesn't have yet, in order.

The test of orders was extended as advised, before the fixes were complete, and then found two more problems (see the log). It checks for each message whether its chat is saved, which chat it is in, what it follows and its files. With each of the four bugs put back it fails with the default 500 orders. The real message box is tested in Edge: two tests there fail with the code before.

The failure of the nested-frame browser test wasn't looked into: it didn't come up here.
