# Agent reliability review 22

Reviewed the working tree based on `47e2173`, including [review 21’s Status](AGENT_RELIABILITY_REVIEW_21.md#status) and [the implementation log](LOG.md#L7). All four prior fixes held in this run. I reproduced three additional issues in Edge. **Fix the pending file read first.** It can silently change which message carries a document.

## 1. P1 — Stop can move a pending attachment to the following draft

I held the response that creates the first chat, selected a PDF while the first message was pending and paused `/api/document-text`. The composer showed “Reading the file…”. I clicked Stop. The text came back and Send was enabled while the read was still pending. I pressed Enter, released chat creation and then completed the read.

The message POST contained only the text and model/request identifiers. The saved chat had no PDF. The next draft showed a removable `late.pdf` chip. The user could submit an incomplete request and later send the document with an unrelated question. This happened within one chat.

[The empty layout](../frontend/src/features/chat/ChatView.tsx#L498) and [the conversation layout](../frontend/src/features/chat/ChatView.tsx#L538) mount the composer in different places. The [store](../frontend/src/features/chat/store.ts#L1802) preserves the draft across this transition. The [pending read count and errors](../frontend/src/features/composer/Composer.tsx#L305) live in the old component. Its callback can still append the file to the same place, while the [new Send guard](../frontend/src/features/composer/Composer.tsx#L380) sees zero reads.

**Fix and verify.** Track reads and failures alongside the draft. Give each selection an identity and let completion update only the draft that owns it. Keep Send disabled across Stop until the read settles or the user cancels it. In Edge, repeat the sequence with success and failure. Check that Enter cannot send early, the successful retry stores the PDF exactly once, and a failed read leaves a visible error. Also leave the chat during a read and check that the next chat stays empty.

## 2. P2 — A rejected settings update silently erases a new system prompt

I held the first chat creation response, entered a system prompt in Chat settings and pressed Tab. The field retained the text. I released creation and returned HTTP 500 for the follow-up PATCH. The request contained the correct prompt. The field went blank, the panel showed no error and a fresh GET confirmed the prompt was absent. The first reply completed normally. The loss affects future turns regardless of which settings the first turn should use.

[Before creation completes](../frontend/src/features/chat/store.ts#L1920), saving changes the local draft and resolves. [Creation then clears the draft](../frontend/src/features/chat/store.ts#L1590) and [discards the follow-up error](../frontend/src/features/chat/store.ts#L1608). The [settings panel](../frontend/src/features/chat/ChatSettings.tsx#L130) has already finished its save. The [regression test](../frontend/src/features/chat/store.test.ts#L1775) checks the outgoing PATCH body only.

**Fix and verify.** Keep the latest pending settings for that chat until confirmed. If reconciliation shows the change was lost, keep the edited value visible with an unsaved indicator and Retry. Test a rejected PATCH and a lost response after a successful write. Check the displayed value and a fresh GET after retry. A late response must leave any newer edit intact.

## 3. P2 — Successful sends retain attachment data and image previews

I sent a 68-byte PNG, waited for the answer, opened New chat and forced garbage collection in Edge. Fetching the old preview URL still returned all 68 bytes. This demonstrates the preview’s lifetime. I did not measure total memory growth or reproduce a crash.

There are two retention paths with different lifetimes.

- **While the chat stays open**, [delivery](../frontend/src/features/chat/store.ts#L1638) stores the draft and its [base64 data](../frontend/src/lib/files.ts#L26) under the temporary user ID. [Acknowledgement](../frontend/src/features/chat/store.ts#L1001) replaces the message ID, but [rekey](../frontend/src/features/chat/store.ts#L776) leaves the old entry in `written`. Successful sends accumulate until [leaving the chat](../frontend/src/features/chat/store.ts#L653). This part follows from code inspection.
- **Across chats**, [image preparation](../frontend/src/lib/files.ts#L109) creates a blob URL. [Removing a chip](../frontend/src/features/composer/Composer.tsx#L344) revokes it. A successful send keeps the preview on the message and leaving the chat never revokes it. Repeated image sends can retain blobs for the document’s lifetime.

**Fix and verify.** Release the temporary draft once acceptance is confirmed, including acceptance learned during reconciliation. Prefer the stored image once available. Revoke the preview after its last consumer releases it, including a read that finishes after navigation. Protect retries, restored drafts and sibling edits that still need it. Test repeated sends with tracked URL creation and revocation, then leave the chat and verify that the old URLs no longer resolve.

## What the delivery model now covers

The expanded [delivery checks](../frontend/src/features/chat/delivery.test.ts#L365) compare storage mode, destination, parent and ordered files at backend arrival. The prior regressions cover the mode switch, recovered text, rejected edits and partial upload retries. The author reports that restoring each bug independently fails the default 500 orders. I ran the fixed tree and did not repeat those mutations.

The next useful extension is small. [The generator](../frontend/src/features/chat/delivery.test.ts#L389) supplies fully prepared files at send time. Split selection, read completion and read failure into independent events. Keep the expected file list from selection through submission. Retain an Edge test for the component remount. More seeds alone cannot expose a pending read when the generator always starts with a ready file.

## Verification

- Frontend typecheck and all 227 frontend tests passed. The delivery model passed its default 500 orders and 2,000 additional orders with seeds 48,001–50,000.
- All 37 standard Edge tests passed. Three temporary probes reproduced the findings against the built app with isolated data and a fake model. I controlled the PDF extraction response and the settings failure. I removed the probes and left application and permanent test files unchanged.
- The backend suite recorded 829 passes, 6 skips and 39 deselections. The only warning concerned optional PySocks support. The nested-frame failure from review 21 did not recur.
- I did not test a live model, other operating systems or multiple tabs.

## Status

All three held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (7 to 9).

1. **Files being read.** They are in the store with the text and files of the message box, each with a key of its own (`composer/attach.ts`). A file that is read, or can't be, changes only the box it was picked in, and only if it wasn't taken out. Send waits for all of them.
2. **Settings.** What changed while the chat was made is kept for that chat until the backend has it, and shown in the meantime. Requests for it go one after the other, so neither a late answer nor a late Retry can undo a newer change. After an error the chat is read again: if it has the settings, all is well; else the user sees the error, with Retry and Discard.
3. **Files in memory.** What was sent is dropped when the message is accepted, or found in the chat later. Previews are no longer addresses that someone has to free: the picture's data goes with the message until its upload is done, and it has an address only while it is on screen.

The test of orders has picking, reading, failed reading, taking out and changed settings as steps of their own. With each fix undone, a test fails; for the third, that is a direct test, which checks that the data can be collected. Three new Edge tests (five cases) follow the checks asked for above, and all fail with the frontend of the last commit. In them the refused settings are real requests; a lost answer after a write is tested only in the store.
