# Agent reliability review 23

Reviewed the working tree based on `47e2173`, including [review 22’s Status](AGENT_RELIABILITY_REVIEW_22.md#status), [the latest log entry](LOG.md#L7) and [delivery rules 7–9](BRIEF.md#L257).

**Prioritize the Web search race.** I reproduced a successful search on a second turn while Web search was visibly off. The new settings queue protects the order of some writes, but message submission can still pass those writes. Three other findings concern overlapping prompt edits, file cancellation and memory after Stop.

## 1. P1 — A later turn can run Web search while the switch shows off

**Reproduced twice in Edge.** I held the first chat creation request, turned off Web search and released creation. I held the resulting PATCH, which set both `web_search` and `fetch_page` to false. The switch showed off. I waited for the first reply to finish, verified the switch still showed off and sent a second message.

The second reply showed “Searched the web”. A fresh GET confirmed that the chat still had default tool settings and that the second reply’s `web_search` call finished with `ok: true`. After releasing the PATCH and verifying the saved setting, I sent a third message. The same model requested the same tool and the backend rejected it as “Unknown tool”. The test used the project’s fake search service. No query reached the public web.

The second turn matters because the first message was already underway when I changed the switch. [The store overlays pending choices](../frontend/src/features/chat/store.ts#L558) on the chat and [starts the save in the background](../frontend/src/features/chat/store.ts#L1667). [The composer](../frontend/src/features/chat/Thread.tsx#L175) renders those choices. [The submission checks](../frontend/src/features/chat/store.ts#L1435) do not wait for the settings, and [generation selects tools from the persisted chat](../backend/yudus_chat/routes/chats.py#L736). With a real provider this can send a search query outside the app against the user’s stated choice.

**Fix and test.** Keep requested and confirmed settings distinct. Before starting a subsequent turn, confirm the execution settings it depends on. Preserve the draft while waiting. If the save fails, let the user retry or explicitly discard and show the confirmed settings before proceeding. Apply the same rule to edits and regeneration. Exercise delayed success, rejection and a lost response. Assert which tools the backend actually enabled for each turn.

## 2. P2 — An earlier system prompt save can overwrite newer text

**Reproduced in Edge in an existing chat, with and without committing the second edit.** I entered a first prompt, pressed Tab and held its PATCH before it reached the server. I then entered a second prompt.

- After pressing Tab again, I confirmed by GET that the server held the second prompt. Releasing the first request changed both the field and the server back to the first prompt.
- With the second edit still focused, releasing the first request replaced the text under the cursor and removed focus. No second save had been requested.

[The serialized path](../frontend/src/features/chat/store.ts#L1994) applies only while the chat has an outstanding entry from creation. Ordinary saves issue independent requests. Separately, [the textarea is keyed by the saved value](../frontend/src/features/chat/ChatSettings.tsx#L91), so an acknowledgement can remount it while the user types. The System prompt label fix works independently of these races.

**Fix and test.** Use the same ordered writer for ordinary chat settings and creation-time changes. Keep a dirty editor keyed to the chat and field, with a revision for each user edit. An earlier acknowledgement can update the confirmed value without replacing newer local text. Repeat both sequences, checking focus, field value and an independent GET. Include an edit back to the original value while the first write is pending.

## 3. P2 — Removing a stalled PDF still blocks the remaining file

**Reproduced in Edge.** I selected a PDF and a small text file together, held the PDF extraction request and removed the PDF. The text file stayed under “Reading the file…” with Send disabled. Releasing the removed PDF’s request immediately let the text file finish and enabled Send.

[The attachment loop](../frontend/src/features/composer/attach.ts#L41) waits for one preparation before starting the next. [Removal](../frontend/src/features/composer/Composer.tsx#L310) drops the key and prevents late insertion, but cannot end that wait. [Document extraction](../frontend/src/lib/api.ts#L725) receives no cancellation signal or application deadline. A stalled request can therefore block the rest of its batch indefinitely.

**Fix and test.** Let removal unblock the next preparation immediately. Abort extraction where possible and bound the wait. Keep successful files in selection order. Hold the first request indefinitely, remove just its file and assert the second becomes sendable before the first settles. A late result or error from the removed file must have no effect.

## 4. P2 — A stopped upload retains the discarded file until navigation

**Reproduced with a store test using V8 garbage collection.** I stopped an upload in an existing chat, consumed the returned draft and dropped the file. The message list, composer files and unsent queue were empty. A weak reference to the file survived six forced collections. After opening New chat the same reference cleared. This is a separate lifetime from the successful-send and preview fixes in review 22. I did not measure total heap growth.

[Delivery records the draft](../frontend/src/features/chat/store.ts#L1694) under the temporary message ID. [Stop during upload](../frontend/src/features/chat/store.ts#L1741) calls [takeBack](../frontend/src/features/chat/store.ts#L1419), which removes the message and returns the draft but leaves that ID in `written`. A retry uses a new ID, so [successful acknowledgement](../frontend/src/features/chat/store.ts#L1059) cannot free the abandoned entry. Large files from repeated cancellations can accumulate within a chat.

**Fix and test.** Delete the old entry when ownership transfers to the returned draft. Keep the file available while it is still in the composer or a restored edit. Extend [the existing collection test](../frontend/src/features/chat/store.test.ts#L2012) with Stop followed by removal and Stop followed by successful resend. Both should release the original file while the chat remains open.

## What to add to the delivery model

The new [selection and read events](../frontend/src/features/chat/delivery.test.ts#L405) exercise the real attachment helper. The file membership check is useful. Two additional checks would make the model sensitive to these failures.

1. **When a turn starts**, compare the effective tool set with the choices that preceded that send. [The current settings check](../frontend/src/features/chat/delivery.test.ts#L542) checks a prompt and allows a difference while unsaved. [The generator](../frontend/src/features/chat/delivery.test.ts#L593) also suppresses a second ordinary edit during a pending save. Allow overlapping edits and record the user’s revision when they type.
2. **When a read is removed**, check that the remaining wanted files can finish without resolving the removed read. [The current membership check](../frontend/src/features/chat/delivery.test.ts#L539) counts a file as present whether reading or ready. Keep focus and garbage collection in direct tests.

## Verification

- All 43 standard Edge tests passed. The original review 22 cases held, including [pending reads](../tests/test_e2e.py#L1309), [rejected settings and Retry](../tests/test_e2e.py#L1374) and [image cleanup](../tests/test_e2e.py#L1446). [Clicking System prompt](../tests/test_e2e.py#L1418) focused the field and preserved its value.
- TypeScript typechecking and all 238 frontend tests passed, including the default 500 delivery orders. Another 8,000 delivery orders passed in four batches covering seeds 50,001–58,000.
- The backend recorded 829 passes, 6 skips and 45 deselections. The only warning concerned optional PySocks support.
- Four temporary Edge cases each reproduced twice using the built app, isolated backend data, a fake model and controlled request timing. The stopped-file lifetime was checked separately in Vitest. I removed the probes and left application and permanent test files unchanged.
- I did not repeat the author's mutation tests, test multiple tabs, use a live model or test other operating systems.

## Status

All four held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (7 to 9).

1. **Web search.** Sending, editing and regenerating wait until the backend has confirmed all changed settings, before the upload of files and again right before the message. If saving fails or is stopped, the message goes back to the message box and nothing is sent. A change that gets no answer is sent once more by itself.
2. **System prompt.** All settings of a chat have one writer, not only those changed while it is made. Each request has a number, and the backend refuses one that comes after a later one; Discard sends a number too. A field keeps what is being typed, whatever is saved meanwhile.
3. **Stuck file.** Taking a file out cancels its reading, and so does leaving the chat. There is a limit of 2 minutes. Files stay in the order they were picked.
4. **Stopped upload.** The entry goes when the text and files are given back. Tests check that the file can be collected after it is taken out, and after it is sent again.

The model was extended as advised: the backend in it notes the settings each reply begins with, and they must be what the user had chosen when they sent the message, or later. Changes may overlap, and may be refused, lost or late. It also has the cancelling of reads. With the waiting, the numbers or the cancelling undone it fails with the default 500 orders. It found one more bug (see the log). The new Edge tests fail with the last commit: Web search in a new and an existing chat, with a late, refused and lost answer, both orders of prompt edits, and the stuck file.
