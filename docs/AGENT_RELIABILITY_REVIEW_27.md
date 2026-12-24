# Agent reliability review 27

Reviewed the working tree based on `30ba5ac`, including [review 26’s Status](AGENT_RELIABILITY_REVIEW_26.md#status), [the implementation log](LOG.md#L7) and the [approval rule](BRIEF.md#L239).

**Fix the browser download destination first.** A path approved as a directory can become a filename before the write. The reverse also happens. I reproduced both with the real tool runner and a local website. Two additional findings concern how Preview handles a replacement file and a stalled image.

## 1. P1 — Browser Save can reinterpret the destination after approval

I ran `browser_save` through [the project’s approval harness](../tests/test_browser.py#L222), downloaded a CSV from its test site and checked the actual paths and contents in isolated directories. Each case below received exactly one approval. The first three reproduced twice.

| Destination shown | Change before the write | Result on disk |
|---|---|---|
| Existing directory `reports` | Renamed it to `archive` while approval was pending | Created `reports.csv` in the parent directory |
| New file `exact.csv` | Created a directory named `exact.csv` while approval was pending | Created `exact.csv/data.csv` |
| New file `exact.csv` | Created that directory immediately before the first no-overwrite write | The retry created `exact.csv/data.csv` |

The ordinary collision controls held. A competing regular file at `exact.csv` stayed intact and the tool reported an error. An unchanged explicit path saved correctly. With an explicit trailing slash, `reports/` retained directory semantics. No existing file was overwritten in these tests.

[The approval preview](../backend/yudus_chat/tools/browser.py#L909) displays a destination, but [the approval value](../backend/yudus_chat/tools/browser.py#L894) identifies the source. [Execution](../backend/yudus_chat/tools/browser.py#L957) checks that source. [The path selection code](../backend/yudus_chat/tools/browser.py#L832) decides whether the target is a directory from the filesystem at write time. [The collision loop](../backend/yudus_chat/tools/browser.py#L856) repeats that decision on every attempt. An approval can therefore authorize a different placement than the user saw.

**Fix and verify.** Record the resolved destination and whether it represents a directory or an explicit filename when preparing the approval. Recheck both before writing. If the meaning changed, stop and ask again or report that the destination changed. Restrict automatic renaming to generated names within the agreed directory. Add all three cases to [the browser approval tests](../tests/test_browser.py#L597), assert no unexpected paths exist and retain the regular-file collision control.

## 2. P2 — Deleted text can reappear as the contents of a replacement file

In Edge I opened `notes.txt`, removed it and waited for the pane to confirm it was gone. I recreated it with different bytes, preserving its original size and modification time. I let metadata checks succeed and returned HTTP 503 for text requests. The pane showed the deleted text without a warning through three failed requests. It updated to the replacement when I allowed the text request to succeed.

[Preview versions](../frontend/src/features/preview/PreviewPane.tsx#L93) use modification time, size and a reload counter. After recreation the [text cache](../frontend/src/features/preview/PreviewPane.tsx#L283) can reuse the previous entry. The failure check treats that cached result as current because it is real query data rather than placeholder data. The new metadata logic correctly remembers that the path disappeared, but that history never reaches the text cache.

**Fix and verify.** On confirmed disappearance or folder mismatch, invalidate the previous body for that target. Give a reappearing file a fresh cache identity even when its metadata matches. Keep the pane in a loading or retry state until the replacement arrives. Test a matching timestamp and byte count, multiple failed body fetches and successful recovery. Assert the old text never returns after the missing-file notice.

## 3. P2 — A stalled picture request never starts the image retries

I opened a valid PNG in Edge and held its content request without completing it. Over 65 seconds the pane made 43 metadata requests and only one image request. Metadata checks kept succeeding, while the pane showed only the filename. The image appeared when I clicked Reload and let the new request complete. In a separate 32-second run it appeared when I released the original response.

[ImageBody](../frontend/src/features/preview/PreviewPane.tsx#L255) schedules a retry only after the image element fires `onError`. A pending request does not trigger that event. [Metadata and text](../frontend/src/features/preview/store.ts#L28) already have deadlines, so this gap is specific to the image load. The documented limitation for HTML, PDF and Office frames is separate.

**Fix and verify.** Give each image attempt a deadline. Cancel or detach the expired attempt, ignore late events from it, and use the existing bounded retry schedule. Extend [the failed-picture test](../tests/test_e2e.py#L2019) by holding the first request open and allowing the second to succeed. Verify recovery without Reload and cancellation when switching files.

## Verification

- All three review 26 fixes passed their original regression cases. All 73 standard Edge tests passed, including [stalled metadata checks](../tests/test_e2e.py#L1960), [missing files and changed folders](../tests/test_e2e.py#L1979) and [temporary content failures](../tests/test_e2e.py#L2019).
- The backend recorded 840 passes, 6 skips and 75 deselections. [Manual save notifications](../tests/test_browser.py#L1052) and [automatic collision handling](../tests/test_browser.py#L1080) passed. The only warning concerned optional PySocks support.
- TypeScript typechecking and all 257 frontend tests passed, including the default 500 delivery orders. Another 8,000 orders passed over seeds 82,001–90,000.
- I tested [the offline query change](../frontend/src/lib/queryClient.ts#L6) twice in Edge by setting the browser’s reported network state to offline and dispatching the offline event while loopback remained available. With `navigator.onLine` false, the preview reflected a local edit and the sidebar loaded after a page reload. This simulates the browser signal without disconnecting the machine.
- I used isolated folders, local test sites and a fake model. I did not test a live model, public websites, multiple tabs, macOS or Linux. I removed the temporary probes and left application and permanent test files unchanged.

## Status

All three held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (Approval, Files, and 10).

1. **Place of a saved file.** The path is resolved once, together with whether it is a folder or a file (`Place` in `tools/browser.py`). The approval holds for both, besides the source. If they changed while the user was asked, they are asked again about what it means now. They are checked again before each try at the write, so also after a long download and when nothing had to be asked; if they changed by then, nothing is saved and the model is told. Only names made in the agreed folder are changed when taken. The card shows `reports/` for a folder, and says when a file will get an ending. One case goes on as before: a folder that is renamed in the instant of the write is made again, as the file then goes exactly where the user was told. `copy_file` already held to the full path it showed.
2. **Text of a deleted file.** The content is kept only while it is on screen. A missing file or another folder takes it off, so whatever comes back is loaded anew, and the pane says that it is trying again until then. Closing the pane does the same.
3. **Pictures.** They are fetched like text: 20 seconds at most, then cancelled and asked for again after 1, 2, 4 and 8 seconds, then every 15, while the window can be seen. This replaces the five tries of the last round. Switching to another file cancels the request. What arrives but isn't a picture is said to be maybe damaged, until the file changes.

Tests: all three cases of the table, with the change while asked and just before the write; the regular file, an unchanged path and a trailing slash; a rename during the download, with and without asking. In Edge, a text and a picture that come back with the same size and time while three requests fail, watched for any sight of the old one; and a picture that hangs, waited for and switched away from. They fail with the code before this round, except the controls.
