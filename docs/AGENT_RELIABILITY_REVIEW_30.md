# Agent reliability review 30

Reviewed the working tree based on `ef660d9`, including [review 29’s Status](AGENT_RELIABILITY_REVIEW_29.md#status), [the log](LOG.md#L7) and [the browser file rules](BRIEF.md#L375).

**Prioritize the pane’s interaction with Python runs.** An image saved manually in one chat can be included in another chat’s next model request when the chats share a working folder. I reproduced the image entering the second tool result locally. No live model received it.

## 1. P1 — A pane save can become another chat’s Python output

I used two tool contexts with distinct chats and the same working folder. Chat A had a browser download named `manual.png`. Chat B ran only `print(2 + 2)`. Immediately after Python took its initial directory snapshot, I saved the image through A’s pane handler. I used the local Python interpreter and synchronized the save at that boundary.

| Test | Chat B stdout | Images on B’s Python result | Entries in B’s `model_images` |
|---|---|---|---|
| No pane save | 4 | None | 0 |
| A saves during B’s run | 4 | `manual.png` | 1 |

I also reproduced this within a single chat. In a chat’s own workspace a manually saved CSV appeared in the list of files that Python made.

[Python takes an exclusive folder claim](../backend/yudus_chat/tools/run_python.py#L669) and [attributes new images to the snippet](../backend/yudus_chat/tools/run_python.py#L537). [The pane](../backend/yudus_chat/routes/browser.py#L67) claims the download ID but writes without a folder claim. [The agent loop collects those images](../backend/yudus_chat/agent_loop.py#L753) and [includes them in a subsequent eligible vision request](../backend/yudus_chat/agent_loop.py#L643). The observed failure was incorrect attribution and model input preparation. Actual transmission depends on the model and turn.

**Fix and verify.** Coordinate pane writes with the same workspace claims as agent writes. Use a consistent order for acquiring the folder and download, then recheck the offer and destination after waiting. Avoid holding one claim while waiting for another actor that needs it. Test two chats sharing a folder, an unrelated-folder control and a failed write. Assert the pane save completes once and the Python result contains no unrelated files or model images.

## 2. P2 — An unnamed save picks a file even when two are waiting before the write

I held an exclusive workspace claim, started `browser_save({"path":"report.csv"})` with no pending offers and let the active page generate `made.csv`. After the tool finished collecting downloads and queued for the folder, I triggered `data.csv` from that same page. I verified both were ready before releasing the folder.

Twice, the unnamed call saved `made.csv` as `report.csv` and left `data.csv` waiting. The equivalent call with an Export button ref declined to choose and kept both offers. This difference occurs before either call starts writing.

[The unnamed branch](../backend/yudus_chat/tools/browser.py#L1156) checks the number of candidates once. [The final check after waiting](../backend/yudus_chat/tools/browser.py#L1205) runs only for clicks. [The model’s ambiguity assertion](../tests/test_download_orders.py#L271) has the same restriction. [Its wait branch](../tests/test_download_orders.py#L368) checks ownership but permits either eligible file.

**Fix and verify.** Retain the original tab and popup snapshot for an unnamed wait. Recheck eligible offers after the folder and download waits. Require selection if multiple candidates are ready. Exercise this schedule for unnamed waits and clicks, with an explicit named offer and an older popup as controls.

## 3. P2 — Closing nested popups can switch the agent to an unrelated tab

I opened ordinary tabs A and B, returned to A, opened a child from A and a grandchild from the child. With the child still open, closing the grandchild correctly returned to the child. When I closed the child first and then the grandchild, **B became active** even though A was open. The next browser read or action would target B.

[The close handler](../backend/yudus_chat/browser/session.py#L627) checks only the immediate opener and falls back to the last tab. The browser retains the full opener chain for download attribution.

**Fix and verify.** Walk the opener chain to the nearest surviving ancestor in the same chat before falling back. Extend [the popup return test](../tests/test_browser.py#L1439) with both close orders and a case where no ancestor survives. Check the active tab again after asynchronous selection finishes.

## 4. P2 — Browser Read identifies an older popup’s download as the current page’s

I kept Files active in tab 1 while its existing Prices popup in tab 3 downloaded `data.csv`. The download’s recorded tab ID matched Prices. Browser Read listed Files as current and Prices as tab 3, then said “The page offers the file 'data.csv'” and recommended saving it by name.

[The offer description](../backend/yudus_chat/tools/browser.py#L116) uses the same ancestry check as click attribution without excluding earlier popups. A parent therefore gets credit for a live child’s file. This can steer the model toward the wrong named offer even though the unnamed wait now correctly excludes that popup.

**Fix and verify.** Prefer the exact originating tab when describing offers. If it closed, identify the source as a closed tab or popup and preserve available source context. Test the parent active, the child active and the source closed. Assert the words returned to the model alongside the saved bytes.

## Verification

All five original regression scenarios passed, including [older popups](../tests/test_browser.py#L1330), [overlapping writes](../tests/test_browser.py#L1368), [late files](../tests/test_browser.py#L1293), [nested registration](../tests/test_browser.py#L1458) and [stylesheet deletion and restoration](../tests/test_e2e.py#L2258).

- All 100 tests in `test_browser.py`, `test_download_orders.py` and `test_preview.py` passed. Another 2,000 download orders passed over seeds 20,000–21,999.
- All 19 selected Edge tests, 257 frontend tests and TypeScript typechecking passed.
- I ran focused backend and Edge suites on Windows using isolated folders, local browser pages and a fake model. I did not run the entire backend or Edge suite, a live model, public websites or other operating systems. I removed the temporary probes and left application code and permanent tests unchanged.

## Status

All four held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (Files).

1. **The pane's save during a run.** It takes the same claim on the folder as the file tools, so it waits for snippets and commands, and they wait for it. The order is always folder, then download. After waiting it looks again whether the file is still on offer and the folder still there, and says so if the model saved it first, the browser was closed or the folder is gone. It runs apart from the pane's other messages, so the page can be used meanwhile. The pane shows "Waiting for the folder…", and "Don't save" calls it off. A browser with such a save isn't stopped for being idle. Files attached to messages don't have this problem: they are kept outside what Python's run is compared with.
2. **A second file before the write.** A wait without a name now remembers its tab and the pop-ups open when it began, as a click does, and both look once more when they have the folder. If several came, none is saved. A file named with `offer`, or the only one that waited when the call began, is saved whatever comes after it, since that one was meant.
3. **Closing nested pop-ups.** The nearest open tab among those a pop-up came from is shown, and the last tab only if none is left. A tab that closes just before it would be shown no longer takes the place of the right one.
4. **Which tab a file is from.** The model hears the exact tab, "a new tab that the page opened" while that isn't ready, or "a tab that is closed by now, opened by tab 1".

**The event-order model** now has other chats that run things in the folders, for shorter or longer, while the model and the user save. It fails if a run finds a file that isn't its own. Both saves wait for such runs, and files, clicks and the user go on meanwhile. With the claim taken out of the pane's save, or the second look taken out for waits or for clicks, it failed within its 300 orders. Another 3,000 orders passed.

In a real browser, with the real Python tool: a save during a run in the same folder, in another folder, and with a full disk; a second file from the same tab, from an older pop-up, or none, for a wait, a click and a named file; nested pop-ups closed in either order, at once, and with no opener left; and a file from a pop-up, open or closed, with the parent, the pop-up or another tab shown. In Edge: a save that waits while the pane opens another tab, and one that is called off.
