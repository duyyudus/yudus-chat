# Agent reliability review 28

Reviewed the working tree based on `30ba5ac`, including [review 27’s Status](AGENT_RELIABILITY_REVIEW_27.md#status), [the implementation log](LOG.md#L7) and [the preview contract](BRIEF.md#L380).

**Fix download attribution first.** I reproduced two ways a single Browser Save can give the wrong result and two ways Preview can silently show stale content. The three scenarios from review 27 are covered by the new fixes.

## 1. P1 — Browser Save can write another tab’s download under the approved name

I opened the [local Files page](../tests/test_browser.py#L105) in two tabs of one chat. I delayed the active tab’s Export by 1.25 seconds and approved saving that button’s result as `report.csv`. Once the click reached the page, I triggered Data in the background tab.

| Run | Bytes saved as `report.csv` | Left waiting in the browser |
|---|---|---|
| Export alone | `a,b` | Nothing |
| Background download first, twice | `data` | The intended `made.csv` |

Both races reported success after one approval. The tool kept the approved destination but supplied the wrong data to anyone using that path.

[The browser receives the originating frame](../backend/yudus_chat/browser/session.py#L333) and uses it to identify the chat. [The stored download](../backend/yudus_chat/browser/session.py#L762) loses that association. After [clicking the approved button](../backend/yudus_chat/tools/browser.py#L1013), [the wait loop](../backend/yudus_chat/tools/browser.py#L966) accepts the last new download in the entire chat.

**Fix and verify.** Preserve the originating frame and tab on each offer. Match a click to downloads from its target or a popup attributable to it. Leave unrelated offers available. If the source is ambiguous, ask the user to select the offer before saving. Test both arrival orders, a legitimate popup and the case where only the other tab downloads. Assert the saved bytes and which offers remain.

## 2. P2 — Exhausting local filename retries can click Export again

I extended [the existing collision scenario](../tests/test_browser.py#L1172) to the model’s [approval harness](../tests/test_browser.py#L222). I counted actual button clicks and created a competing file between name selection and the no-overwrite write. This deliberately forces a rare race. Existing numbered files alone do not trigger it.

| Forced collisions | Clicks for one tool call | Outcome |
|---|---|---|
| 1 | 1 | Saved `made (1).csv` |
| 20 | 2 | Saved `made (20).csv`, one extra download waiting |
| 100 | 5 | Five downloads waiting. The tool said “The page kept changing meanwhile, so nothing was done.” |

[The final collision](../backend/yudus_chat/tools/browser.py#L900) propagates `PlanChangedError` to [the runner](../backend/yudus_chat/tools/registry.py#L517), which restarts the entire call. The harness accepted every approval request. With per-call approval the user is asked again, while [a standing grant](../backend/yudus_chat/agent_loop.py#L535) can allow each retry automatically. The page never changed in this test.

**Fix and verify.** Reserve replanning for changes detected before the website action. Once the download exists, handle exhausted retries locally, report that the export ran and the write failed, and keep the offer available for saving. Assert one click at all three thresholds, intact competing files and a truthful final result.

## 3. P2 — Continuous edits can prevent Preview from showing any update

In Edge I changed `notes.txt` on each metadata poll for 10.8 seconds. I held successful body responses for 2.6 seconds, well below the 20-second deadline. Seven revisions were announced and five HTTP 200 responses released during that interval. The pane showed only the original text with no warning. After edits stopped it caught up. With a 0.3-second delay, six updated versions appeared during the same interval.

[Each changed version](../frontend/src/features/preview/PreviewPane.tsx#L92) starts [a different content query](../frontend/src/features/preview/PreviewPane.tsx#L262). Switching queries cancels the previous read. The placeholder stays visible and the warning depends on a failed attempt. A continuously written log on slow storage can therefore look unchanged.

**Fix and verify.** Let one read finish for the current target and remember the newest pending version. If another edit arrived, mark the displayed snapshot as updating and fetch the latest next. Still cancel immediately on a target switch, confirmed disappearance or close. Test progress during sustained edits, convergence afterwards and switching files mid-read.

## 4. P2 — An atomic replacement can go undetected between polls

I replaced the open `notes.txt` with a different file containing seven `Z` bytes and preserved its size and modification time. The file ID changed. Three metadata checks returned HTTP 200 over 5.5 seconds. A direct GET returned `ZZZZZZZ` while the pane still showed `note 6`. Reload showed the replacement.

[Review 27’s test](../tests/test_e2e.py#L2055) lets Preview observe a missing file. That correctly removes the old content. An atomic replacement has no missing interval. [The metadata endpoint](../backend/yudus_chat/routes/preview.py#L173) and [the content version](../frontend/src/features/preview/PreviewPane.tsx#L92) give both files the same version, so another body read never starts during normal polling.

**Fix and verify.** Include an opaque revision value incorporating file identity where available, serialized as a string to preserve precision. Test an atomic swap with equal size and time, no intervening 404 and no manual reload. Keep an unchanged-file control to check that polling does not repeatedly fetch the body. File identity alone cannot detect an in-place rewrite that also restores the timestamp.

## Verification

- All three review 27 regressions passed. The backend covered [changes while awaiting approval](../tests/test_browser.py#L619) and [during download](../tests/test_browser.py#L679). All 77 Edge tests passed, including [reappearance after confirmed absence](../tests/test_e2e.py#L2055) and [stalled picture recovery and cancellation](../tests/test_e2e.py#L2125).
- The backend recorded 851 passes, 6 skips and 79 deselections. The only warning concerned optional PySocks support.
- TypeScript typechecking and all 257 frontend tests passed. Another 8,000 delivery orders passed over seeds 90,001–98,000.
- I used temporary probes on Windows with isolated folders, the local browser test site and a fake model. I tested two tabs in one agent browser. I did not test a live model, public sites, multiple app windows, macOS or Linux. I removed the temporary probes and left the application and permanent tests unchanged.

## Status

All four held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (Files, and 10).

1. **Another tab's file.** A download keeps its tab, and the app remembers which tab opened which. After a click only files from that tab count, or from tabs opened by it since the click, also through one another. Files from other tabs stay on offer, and the model is told which tab they are from. If several files come from the click, none is saved; the model or the user picks. Saving a file that waits takes its name (`offer`): without one, and with several waiting, nothing is guessed. The result names the file as the site called it, besides where it went.
2. **Clicking again.** Starting the call over is now only for changes found before the click. After it, a failed write says that the button was clicked, that the file still waits, and how to save it without a click. The same holds for a full disk, a taken path or a place that changed.
3. **Edits without end.** A load that runs is finished before the newest version is asked for, never more than one at a time. If what is shown has been old for 1.5 seconds, the pane says that it is updating. Reload, switching files, a missing file and closing still act at once. Web pages, PDFs and Office files do the same: a newer version waits until the frame has loaded, and for as long again so that it can be seen, at most 20 seconds each.
4. **Another file in its place.** The version is a text with the time, the size and the file's identity on the disk. It replaces the time as a number, which had lost its last digits in the browser.

**The event-order model** is `tests/test_download_orders.py`. It drives the real code for the browser's events, `browser_save`, its approval and the pane's Save, with a made-up browser. It checks that the click happens once, that the bytes are those of the click, that the result says what happened on the disk, that no other file is changed, and that everything not taken is still on offer and can be saved. Besides the 300 orders of the suite, 3,000 others passed. Taking out the tab check, the check for older pop-ups or the handling of taken names made it fail each time.

In a real browser: the other tab first, the own tab first, a pop-up, only the other tab, and two files from one click; and 1, 20 and 100 taken names. In Edge: ten seconds of edits with loads of 2.6 seconds, a page in a frame that goes on changing, switching in the middle of a load, and a swap with the same size and time, with the check that an unchanged file isn't loaded again.
