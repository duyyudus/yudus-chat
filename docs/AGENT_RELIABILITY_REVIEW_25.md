# Agent reliability review 25

Reviewed the working tree based on `30ba5ac`, including [review 24’s Status](AGENT_RELIABILITY_REVIEW_24.md#status), [the latest log entry](LOG.md#L7) and [the delivery rules](BRIEF.md#L257).

**Prioritize the browser pane’s Save action.** The agent now waits for the chosen folder to be confirmed. A manual download can still go to the previous folder while the header displays the new one. I also reproduced a stale preview after Undo and a recovered draft that exceeds the server’s attachment limit.

## 1. P1 — Browser Save can write to the previous folder

I opened the browser pane in a saved chat working in A and supplied a ready three-byte CSV using the backend’s download object. I selected folder B, held its PATCH and verified that the chat header showed B. I clicked “Save it in the working folder” before releasing the request. Only A contained the file. In the control I waited for B to be saved before clicking Save. Only B contained the file.

This used the real Edge UI, WebSocket handler and disk write. The offered download was a local fixture. No external download was needed.

[The settings store](../frontend/src/features/chat/store.ts#L2039) shows the chosen folder immediately. [The pane](../frontend/src/features/preview/BrowserPane.tsx#L345) enables Save as soon as the download is ready and sends only the download ID. [The WebSocket handler](../backend/yudus_chat/routes/browser.py#L108) reads the persisted chat at that instant. It has no expected destination to compare with the stored one. [The success message](../frontend/src/features/preview/BrowserPane.tsx#L368) only says “in the working folder”, so it cannot reveal the mismatch.

**Fix and test.** Keep the download available while the requested folder is pending or rejected. Enable Save once the displayed destination is confirmed. Include that expected folder in the save request and reject a mismatch before copying, as [Preview does](../backend/yudus_chat/routes/preview.py#L224). Report the actual destination on success. Cover delayed success, refusal, Discard and another change between clicking Save and receiving the WebSocket command. Check both directories and verify a refused save leaves the download available.

## 2. P2 — Undo deletes a file but Preview still presents it as current

**Reproduced twice in Edge.** I approved a new `notes.txt`, opened its preview and used Undo file changes. The file disappeared from the isolated working directory. The pane received two consecutive HTTP 404 responses from the preview endpoint and still showed the original text with no warning. Its “Open in a new tab” link also returned 404. This can make a successful Undo look incomplete.

[OpenPane](../frontend/src/features/preview/PreviewPane.tsx#L68) polls for metadata. It hides cached data specifically for a folder mismatch (409). On a missing file (404), the [rendering branch](../frontend/src/features/preview/PreviewPane.tsx#L87) still prefers the last successful result over the error. The previous file contents stay visible even after the server has confirmed their absence.

**Fix and test.** Clear the body and link on a definitive missing-file response. Explain that the file is gone and keep polling so recreation works. If old data is retained during a temporary connection problem, label it as stale. Test Undo while the preview is open, then recreate the same path with different contents. Assert the old text disappears, the link is unavailable while missing and the new contents appear on recovery.

## 3. P2 — Stop can merge attachments into a message the server will always reject

**Reproduced in Edge.** I delayed creation of a new chat, sent ten small text files, selected ten more while the first send waited and pressed Stop. All twenty came back together. I sent again, added one file and stopped again. The composer showed twenty-one removable files and enabled Send. I sent and released creation. The request included 21 uploaded attachment IDs and the server returned HTTP 422. The composer was empty and the failed message’s editor only allowed changing text.

[The picker](../frontend/src/features/composer/attach.ts#L54) limits a selection against the current draft using [a ten-file maximum](../frontend/src/lib/files.ts#L13). [Recovery](../frontend/src/features/composer/Composer.tsx#L320) prepends the earlier files to those already in the box. [Readiness](../frontend/src/features/composer/attach.ts#L35) then checks only for pending reads and nonempty content. [The API](../backend/yudus_chat/routes/chats.py#L140) allows at most twenty files. [Editing the failed message](../frontend/src/features/chat/Messages.tsx#L218) resends its original attachments.

**Fix and test.** Preserve all recovered files, but keep the draft editable and prevent submission before upload if the combined count exceeds the intended limit. Show the count and how many files to remove. Alternatively, restore separate drafts. Test ten plus one and twenty plus one, including unfinished reads. Verify zero uploads while over the limit, then remove files and check that the remaining attachments are sent once in order.

## Delivery model

[The model now checks ordered ready files against the independent selection list](../frontend/src/features/chat/delivery.test.ts#L662) and compares each visible reply’s folder with the backend record. Seed 199, which exposed reversed attachments in review 24, passed both in the suite and in isolation.

The next useful check is that every sendable draft meets the API constraints **after restoration**. [Generated picks](../frontend/src/features/chat/delivery.test.ts#L518) add one or two files and stop at ten. [Returned files](../frontend/src/features/chat/delivery.test.ts#L637) can take the total higher. Include full batches and make the simulated backend enforce the same maximum as the real endpoint. Keep the browser save and Undo checks in integration tests where actual paths and pane state are observable.

## Verification

- All four review 24 fixes held in their regression cases. All 62 standard Edge tests passed, including [Temporary chat](../tests/test_e2e.py#L1666), [folder changes](../tests/test_e2e.py#L1694), [approval and preview](../tests/test_e2e.py#L1751) and [attachment order](../tests/test_e2e.py#L1788).
- The backend recorded 832 passes, 6 skips and 64 deselections. The only warning concerned optional PySocks support.
- TypeScript typechecking and all 252 frontend tests passed. The default 500 delivery orders and another 8,000 orders covering seeds 66,001–74,000 passed.
- A separate Edge probe confirmed that opening the browser pane after a folder change preserved the original working directory for a running reply waiting on approval. Switching between two text previews with the second fetch held showed a loading state as expected.
- I removed the temporary probes. No application or permanent test files changed. I used the built frontend on Windows, isolated data and a fake model. I did not repeat mutation tests, use a live model, exercise the native desktop picker or test network folders, multiple tabs or other operating systems.

## Status

All three held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (7 and 10).

1. **Browser Save.** The button is off while a change of the folder isn't saved, or couldn't be; Discard or another folder settles that. Its tooltip names the folder. The request names it too, and the backend compares it with the chat's before anything is copied. If they differ, it says so and the file stays on offer. The note after saving, and what the model is told, name the folder that has it.
2. **Preview after Undo.** Any clear no from the backend takes away the content and the link; for a missing file it says so. The pane goes on asking, so a file made again is shown with its new content. An answer that never came, or an error of the backend itself, leaves the content there with a line that it may be out of date.
3. **Too many files.** All files that come back are kept. While there are more than 10, those being read included, the box says how many to remove, and Send and Enter do nothing, so nothing is uploaded.

The model sometimes picks 10 files at once, can have all of them read in one step, and takes some out when there are too many. It fails if such a message can be sent. The new Edge tests cover a late, refused and changed folder with both directories checked, Undo and a file made again, and 10 files plus 2. Ten and twenty plus one, with one still being read, are tested directly. The Edge tests fail with the code before this round, also without their checks of the new wording.
