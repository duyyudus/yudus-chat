# Agent reliability review 26

Reviewed the working tree based on `30ba5ac`, including [review 25’s Status](AGENT_RELIABILITY_REVIEW_25.md#status), [the implementation log](LOG.md#L7) and [the folder and preview rules](BRIEF.md#L262).

**All three review 25 regressions passed.** I also saved a real CSV from a local HTTP server through the browser pane. Save stayed disabled during the folder change and the correct bytes landed only in the new directory. The expanded delivery model caught the attachment regression when I removed its limit check in a temporary copy.

I found three remaining reliability issues. Start with Preview because it can show deleted content without warning when a request hangs.

## 1. P2 — Preview can stop recovering or restore an invalid link after a failure

The normal Undo and recreation sequence works. I varied which request failed and when, using real files in isolated directories and controlled Edge responses.

| Sequence | Observed result | Expected result |
|---|---|---|
| Hold one metadata poll open, then undo the write | One request stayed pending for 35 seconds. The old text remained visible without a stale warning. Releasing the request let the pane detect the deletion. | Bound the wait, flag stale data and keep checking. |
| Undo, wait for the missing-file notice and link removal, then return 503 on the next metadata check | The “Open in a new tab” link returned for the deleted file. The body reported 404. | Keep the confirmed missing state until a successful check finds a file. |
| Return 503 once for the text itself, then allow all requests | Three subsequent metadata checks succeeded. Only one body request ran and the pane still showed the 503. Manual Reload recovered immediately. | Retry a temporary body failure even when the file version is unchanged. |

[The metadata query](../frontend/src/features/preview/PreviewPane.tsx#L68) polls every 1.5 seconds, but [the request](../frontend/src/features/preview/store.ts#L24) has no deadline. An unresolved request prevents another poll. [The rendering decision](../frontend/src/features/preview/PreviewPane.tsx#L88) uses the latest error to hide cached data. Once a 503 replaces a 404, the previous successful metadata becomes eligible again. [The text request](../frontend/src/features/preview/PreviewPane.tsx#L256) has a separate cache key, no automatic retry and no polling of its own.

**Fix and verify.** Remember the last confirmed state for each chat, folder and path. A missing file or folder mismatch should invalidate the previous link and body until the next successful check. Add deadlines and cancellation to both fetches. Retry temporary body failures with bounded backoff while the pane is visible. Test the three sequences above, plus a folder mismatch followed by a network failure. Check the visible contents, link and eventual recovery without clicking Reload.

## 2. P2 — A filename collision disconnects the browser pane during Save

I downloaded `report.csv` from a local website in Edge. After the app chose its destination, a test hook created another file at that path immediately before the real write. The competing file survived intact. The server logged an unhandled `PlanChangedError` and the browser WebSocket closed. After reconnecting, the pane offered Save again without explaining the failure. Retrying saved the correct bytes as `report (1).csv`.

[The name selection](../backend/yudus_chat/tools/browser.py#L832) handles files already present. [The final write](../backend/yudus_chat/tools/files.py#L917) also protects against a file appearing later, translating that collision into `PlanChangedError`. [The pane’s save handler](../backend/yudus_chat/routes/browser.py#L64) and [WebSocket loop](../backend/yudus_chat/routes/browser.py#L129) let that exception escape.

**Fix and verify.** Handle this collision inside the save operation. Either retry with a fresh unused name and the same no-overwrite guarantee, or tell the user the name was taken and keep the offer available. Verify that the socket stays connected, the competing file is unchanged and the success notice names the file actually written.

## 3. P2 — The agent can miss a manual save after seeing the download offer

I used the browser test site to download `data.csv`. A real `browser_read` reported that the file was waiting and suggested calling `browser_save`. I then saved it through the pane’s backend handler and verified its contents on disk. The next `browser_read` omitted the save and destination. This leaves the agent with an obsolete instruction and can prompt another download.

[Reporting the offer](../backend/yudus_chat/tools/browser.py#L112) sets `d.told`. [Manual Save](../backend/yudus_chat/routes/browser.py#L69) uses the same flag to suppress the completion note. [The existing test](../tests/test_browser.py#L997) saves the file before the agent reads the offer, so it exercises only one order.

**Fix and verify.** Record the user’s successful save independently of whether the agent heard about the offer. Include the final name and confirmed folder exactly once. Run both event orders, including a renamed download. Check that a refused save emits no success note and a second read does not repeat a consumed note.

## Attachment model and verification

[The generator](../frontend/src/features/chat/delivery.test.ts#L518) now selects full batches, restores files before later picks and checks [the send limit](../frontend/src/features/chat/delivery.test.ts#L587). In a temporary copy I changed [the simulated send guard](../frontend/src/features/chat/delivery.test.ts#L469) to wait for pending reads while ignoring the count. **25 of 500 default orders caught the regression.** Seed 30 attempted to submit eleven files after Stop and one removal. This was an intentional test mutation, separate from the passing unmodified suite.

- All 67 standard Edge tests passed, including [browser destinations](../tests/test_e2e.py#L1816), [Undo and recreation](../tests/test_e2e.py#L1889) and [restored attachment limits](../tests/test_e2e.py#L1924).
- The backend recorded 832 passes, 6 skips and 69 deselections. The only warning concerned optional PySocks support.
- TypeScript typechecking and all 254 frontend tests passed. The original model passed its default 500 orders and 8,000 additional orders covering seeds 74,001–82,000.
- The probes used Windows, Edge, isolated folders, local HTTP sites, a fake model and controlled timing. I did not test a live model, external websites, other operating systems or multiple tabs. I removed the temporary probes and left the application and permanent tests unchanged.

## Status

All three held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (10).

1. **Preview.** A clear no from the backend (missing, or another folder) is now an answer like any other, and is kept until the next one; errors don't replace it. So the link and content of a deleted file can't return through a 503. A check is given up after 10 seconds, and loading text after 20; both cancel the request. Text that fails is asked for again after 1, 2, 4 and 8 seconds, then every 15, while the window can be seen. Pictures too, 5 times. HTML, PDF and Office files are in a frame that doesn't say whether it failed, so these still need Reload.
2. **Name taken.** The save picks the next free name and tries again, up to 20 times, never over another file. If that isn't enough, the pane says so and the file stays on offer. The connection stays open either way.
3. **What the model hears.** Each save by the user is noted, also if the model knew of the offer, with the folder, and the final name if it is another one. A file it knew of that the user didn't want is noted too. A refused save isn't.

Tests in Edge hold two checks, answer with 503 and broken connections after a deletion and after a change of folder, fail text and a picture twice, and take the name just before the write. Tests with the real browser run both orders of the offer and the save, with a renamed file, and check that the note comes once. They fail with the code before this round.
