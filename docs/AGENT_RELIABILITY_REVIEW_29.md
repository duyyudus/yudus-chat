# Agent reliability review 29

Reviewed commit `ef660d9` against [review 28’s Status](AGENT_RELIABILITY_REVIEW_28.md#status), [the log](LOG.md#L7) and [the browser file rules](BRIEF.md#L375). All four original regression scenarios passed. I found five additional issues, four in browser tests and one in a simulated browser event sequence.

**Fix the unnamed download wait first.** An older popup can still supply the bytes saved under an approved filename. The new check protects the click path, while a call that waits for a file uses a different rule.

## 1. P1 — Waiting for an unnamed offer can save another tab’s file

I opened a popup from the Files page, returned to Files and approved `browser_save({"path":"orders.csv"})` with no downloads waiting. The approval identified Files and “the file the page offers”. The existing popup downloaded `data.csv` after 700 ms. The active page offered `orders.csv` 850 ms later.

Twice, the tool reported success, wrote the popup’s four bytes `data` to `orders.csv` and left the actual `orders.csv` waiting. With only the active page downloading, the same call wrote the expected six bytes `orders`.

[The unnamed wait](../backend/yudus_chat/tools/browser.py#L1123) passes an empty collection of pre-existing popups. [The ownership check](../backend/yudus_chat/browser/session.py#L778) consequently accepts every descendant of the approved tab, however long it has been open.

**Fix and verify.** Snapshot existing popup IDs before waiting, as the click path does. Alternatively, require a concrete offer before approval. Add a no-ref, no-offer branch to [the order model](../tests/test_download_orders.py#L227). Test the older popup alone, both arrival orders and the active page alone. Assert the saved bytes and remaining offers.

## 2. P2 — The pane and agent can both consume one download

Using [the real waiting-file fixture](../tests/test_browser.py#L1124), I paused the agent’s write at two boundaries and sent the pane’s normal commands for the same download ID.

| Agent paused | Pane action | Observed result |
|---|---|---|
| After the write, before removing the offer | Save | Both succeeded. The folder contained identical `data.csv` and `data (1).csv`. |
| After staging the bytes, before [creating the destination](../backend/yudus_chat/atomic.py#L232) | Dismiss | The pane removed the offer and recorded that the user did not want it. The agent then created `data.csv` and reported success. |
| At the same pre-creation boundary | Save | One file survived and the agent reported that the pane had already handled it. |

[The agent](../backend/yudus_chat/tools/browser.py#L1162) and [the pane](../backend/yudus_chat/routes/browser.py#L46) both leave the offer available during disk I/O. [The model](../tests/test_download_orders.py#L113) awaits each pane action to completion and misses these overlaps.

**Fix and verify.** Claim the download ID before starting a write. Have both paths honor that claim, disable conflicting actions while busy and release it on recoverable failure. Test both actors as the first writer with barriers before and after file creation. Require one destination and consistent status messages.

## 3. P2 — A delayed second download bypasses the multiple-file decision

I varied only the delay in [the two-file Export test](../tests/test_browser.py#L1237). At 60 ms both files waited for selection. At 1.3 seconds the tool had already written `made.csv` as `report.csv` and reported success. The second file, `data.csv`, was left waiting. Both came from one click.

[The collection loop](../backend/yudus_chat/tools/browser.py#L1016) counts three quiet polls after completion. This is a timing heuristic. [The documented behavior](BRIEF.md#L375) promises that the tool will ask which file to save when a click produces several.

**Fix and verify.** Decide whether automatic selection is acceptable after a bounded wait. For a strict guarantee, separate clicking from committing an ambiguous export and select a specific offer. For a bounded policy, document the window and surface late arrivals. Test both delays. A longer timer alone cannot guarantee that another file will never arrive. [The model’s check](../tests/test_download_orders.py#L217) currently accepts any one of the click’s files even if several arrived.

## 4. P2 — A nested popup can lose its download before its parent attaches

**Simulated event sequence.** I sent two successive `Target.targetCreated` events through [the real dispatcher](../backend/yudus_chat/browser/session.py#L322), first for a child of tab A and then for its child. I held the first [tab attachment](../backend/yudus_chat/browser/session.py#L512) open. The dispatcher omitted the grandchild from the opener map and requested cancellation of its download. Allowing the first attachment to complete before the second event retained the file.

The dispatcher looks for the opener in attached tabs even when it has already recorded that opener as a pending popup. [The model’s popup helper](../tests/test_download_orders.py#L91) populates both maps directly, bypassing this decision. I could not establish this ordering in a real browser. The live nested-popup control also failed to produce the second popup.

**Fix and verify.** Resolve a new popup’s owner from pending popups as well as attached tabs. Drive target creation through the dispatcher in the model, vary attachment completion independently and check that an unknown opener still cannot claim a download.

## 5. P2 — Deleting a stylesheet can leave a page visibly stale

In Edge I opened an HTML page linked to an older `theme.css`, then deleted the stylesheet. Three successful metadata checks over 5.5 seconds left the heading in its old color, `rgb(123, 45, 67)`. Reload immediately showed black.

[The directory scan](../backend/yudus_chat/routes/preview.py#L150) keeps only the newest modification time. [The HTML revision](../backend/yudus_chat/routes/preview.py#L178) adds the main file’s identity. Removing an older sibling changes neither value. This case requires no preserved timestamps.

**Fix and verify.** Within the existing scan limits, include a stable summary of relative names and file metadata so additions, deletions and renames count. Test deletion and restoration of an older linked stylesheet, along with an unchanged-directory control that counts frame loads.

## Verification

- All 76 tests in `test_browser.py`, `test_download_orders.py` and `test_preview.py` passed, including [tab attribution](../tests/test_browser.py#L1240) and [collision retries](../tests/test_browser.py#L1289). An additional 2,000 download orders passed over seeds 10,000–11,999.
- All 18 selected Edge tests passed, including [sustained edits](../tests/test_e2e.py#L2162) and [equal-size, equal-time replacements](../tests/test_e2e.py#L2225). All 257 frontend tests and TypeScript typechecking passed.
- I ran focused backend and Edge suites on Windows with local sites, isolated folders and a fake model. I did not run the entire backend or Edge suite, a live model, public sites or other operating systems. I removed the temporary probes. Application code and permanent tests are unchanged.

## Status

All five held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (Files, and Preview pane).

1. **Waiting without a name.** The call notes which pop-ups are open when it runs, as a click does. Their files stay on offer. If the page itself offers nothing, the answer names what other tabs offer.
2. **One at a time.** Whoever starts to save a file has it until the write has ended, and it leaves the list before anyone else can take it. The pane shows "Saving…" with both buttons off, and refuses if it is asked all the same. The model's call waits for the user's save to end, then says that the user took the file, or saves it if that failed. A failed write puts the file back on offer for both.
3. **A late second file.** A bounded wait was chosen, since asking twice for every export would cost more than it gives. After the first file nothing may come for 2 seconds, not counting up to 10 more while the page loads or a tab opens. It is looked at once more right before the write. A file that comes after that is reported in the result, or by the next browser tool, as maybe from the same click as the one saved. At 60 ms and 1.3 seconds both files wait. This is written down as a limit.
4. **Nested pop-ups.** The opener is looked for among pop-ups that aren't tabs yet too. A tab that nobody knows still can't claim a download. What is known of a chat's pop-ups is forgotten with the chat.
5. **A stylesheet that goes.** A page's version now covers the names, times, sizes and identities of the files near it, so deleting, renaming, restoring and swapping count. That also ends review 28's limit for a CSS or script file replaced by one with the same time. Files beside the page count before those in folders, if there are more than 500.

**Found on the way:** when a pop-up closed, as it does after bringing a file, the chat's last tab was shown, and the model went on there. Now it is the page that opened the pop-up. One of review 28's tests had failed now and then under load because of this.

**The event-order model** now sends new tabs through the real dispatcher, and lets each become a tab at a time of its own. It has calls that wait without a name, nested pop-ups, tabs that nobody knows, a full disk, and user actions in the middle of a write by either side. It checks that no file is taken twice, that what the pane says is what it did, and that a late file is reported. Five of the old bugs were put back one by one, and it found each within its 300 orders: old pop-ups counting, no claim on a file, the pane ignoring the claim, not looking again before the write, and not looking for openers among pop-ups. So did a missing report of a late file. Another 3,000 orders passed.

In a real browser: an older pop-up alone, first and second, and the page alone; the second file after 60 ms and 1.3 seconds, during the write and later; and the model and the user each as the first to write, before and after the file is made, with and without a failure. In Edge: a stylesheet deleted and restored, with the check that an unchanged page keeps its frame, and the pane's buttons during a save.
