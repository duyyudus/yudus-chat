# Agent reliability review 6

Reviewed the working tree based on `f4b9395`, including the [fifth review fixes](AGENT_RELIABILITY_REVIEW_5.md#status). The top priority is protecting the copy a user explicitly asks Undo to keep. The next priorities are accurate reporting of partial changes and binding actions to the exact page or reply the user saw.

## 1. P0 — Undo can delete the copy it promised to keep

**Reproduced through the API.** One reply created two files, `notes` and `notes (before undo)`. I changed the first externally to match the second. Undo correctly flagged the external change and listed both files for deletion. I submitted the token with `keep: true`. The API returned 200 and both files were gone. No preserved copy remained.

[keep_aside](../backend/yudus_chat/checkpoints.py#L322) treats an existing candidate with identical contents as a copy from a previous attempt. It does not know that [the same Undo](../backend/yudus_chat/routes/chats.py#L922) will delete that path later.

**Fix and regression.** Reserve all destination paths before mutation. Exclude every path the plan can delete or restore when naming preserved copies. Create and verify the preserved copies before modifying any original. Assert that `notes (before undo 2)` survives with the user's bytes. Cover both file orderings.

## 2. P1 — A partial Undo can be reported as having changed nothing

**Reproduced with a timed external save.** A reply created three files. I changed the second after preflight, immediately before its individual restore check. Undo removed the first and third files, spared the edited second file, and returned 409. The reply had no `undone` metadata.

[The file loop](../backend/yudus_chat/routes/chats.py#L922) continues after a conflict. [The route](../backend/yudus_chat/routes/chats.py#L906) returns before recording completed work. [The dialog](../frontend/src/features/chat/UndoDialog.tsx#L54) interprets the refreshed token as a preflight conflict and [says nothing was undone](../frontend/src/features/chat/UndoDialog.tsx#L137). The model also receives no correction for the deleted files.

**Fix and regression.** Distinguish a stale preview with zero changes from a partial application. Record completed, failed, and untouched paths. Stop on conflict, retain the remaining checkpoints, and surface the actual outcome to the user and model. Test a conflict on the second file and a subsequent retry.

## 3. P1 — Browser actions can cross routes within one document

**Reproduced on local Edge pages.** Two cases expose different uses of page identity.

- I approved Next and Apply on `/#first`. Next used `history.pushState` to change the route to `/item/2`. The second step clicked the unchanged Apply button on the new route. The page displayed “Applied /item/2” and the tool reported success.
- I simulated a lost acknowledgement for Apply on `/#first`. The app correctly asked before Apply on `/#second`, but that success cleared the first route's unknown outcome. Repeating Apply back on `/#first` ran under standing permission without another warning.

[The later-step check](../backend/yudus_chat/tools/browser.py#L532) compares tab and document generation. [The action record](../backend/yudus_chat/tools/browser.py#L738) strips the URL fragment before [matching unresolved steps](../backend/yudus_chat/tools/registry.py#L408). Single-page applications can change the active record without replacing the document.

**Fix and regression.** Check the approved full URL before each consequential step. If navigation changes the route, stop and preview the remaining steps. Retain hash routes in unresolved-action identity. Test both history navigation and two hash routes that share button labels.

## 4. P1 — A delayed Stop can cancel a newer reply in the same chat

**Reproduced through the API.** I held the Stop request for reply A during the route's asynchronous chat lookup. A finished normally, then reply B began waiting for approval. Releasing the original request returned `stopped: true`. A's finish reason was `stop` and B's was `cancelled`.

[Stop](../backend/yudus_chat/routes/chats.py#L765) targets whichever generation currently owns the chat. The [frontend](../frontend/src/features/chat/store.ts#L1011) now captures the original stream controller, but the server still receives only a chat ID.

**Fix and regression.** Send the reply ID and compare it with the active generation immediately before cancellation. Reject stale requests harmlessly. Before the server assigns a reply ID, use a client request ID or [defer cancellation until message_start](../frontend/src/features/chat/store.ts#L530). Test both delayed and duplicate Stop requests.

## 5. P1 — Failed Stop delivery is displayed as a confirmed stop

**Reproduced in a temporary frontend store test.** I started a stream and rejected the Stop request before delivery. The chat store aborted the subscription, set the reply status to `stopped`, and returned the composer to idle. The backend had received no cancellation.

[The request failure handler](../frontend/src/features/chat/store.ts#L1011) aborts the local stream. [The stream catch block](../frontend/src/features/chat/store.ts#L669) infers cancellation from local intent. The server can continue running tools after the client disconnects.

**Fix and regression.** Keep the subscription when delivery fails. Display “Stop unconfirmed,” reconcile the specific reply with the server, and offer a safe retry. Test both failure before delivery and loss of the response after the server accepted Stop.

## 6. P1 — A background refresh can replace a newer send in the same view

**Reproduced in a temporary frontend store test.** I delayed an upload, left the chat, and reopened it. The background send began and triggered a refresh. I held that GET response, started another send, and then released the older snapshot with `generating: true`. The new request's abort signal fired and the older snapshot replaced the visible messages.

[sendBehind](../frontend/src/features/chat/store.ts#L709) checks whether the chat is idle before loading. [load](../frontend/src/features/chat/store.ts#L713) checks view identity after awaiting the response, but the view has not changed. Starting [the older attachment stream](../frontend/src/features/chat/store.ts#L730) aborts the newer controller.

**Fix and regression.** Track a send or stream revision in addition to view identity. Discard or reconcile a late snapshot if a newer operation started. Test both a generating and a completed stale snapshot. Preserve the pending message or return its draft if the server rejects the send.

## Verification

The six previous regression groups passed. They cover external edits between replies, backup integrity, dropdown selection, unresolved browser actions, delayed Stop failures in a different chat, and recovery of multiple failed sends.

| Check | Result |
|---|---|
| Default backend suite | 701 passed, 1 failed, 6 skipped, 11 deselected |
| Frontend unit suite | 109 passed |
| Edge end-to-end suite with existing build and fake model | 9 passed separately |
| TypeScript type check | Passed |

**Unresolved intermittent failure.** In [the simultaneous-edit test](../tests/test_reliability.py#L277), two of three approved edits appeared in the resulting file. The demo setting remained `enabled=false` instead of `enabled=maybe`. A targeted pytest rerun passed. Direct repetitions using the test fixture and fresh temporary chats also passed 60 times inside the sandbox and 100 times outside it. The cause remains unclear. Capture the per-call results and worker completion state alongside the final file assertion if this recurs.

The six additional findings above came from separate controlled probes. The two temporary frontend tests failed as described and were removed. Browser probes used local pages with no external effects. Live services, live models, power loss, macOS, and Linux were outside this run. The backend emitted an optional PySocks dependency warning.

## Status

Added 2026-12-23, after the fixes. All six findings held, and the intermittent failure is explained. The tests are in `tests/test_reliability.py`, `tests/test_browser.py`, `tests/test_e2e.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Kept copy deleted | A kept copy never gets the name of a file the undo changes. All of them are made before the first file is changed | `test_undo_never_deletes_the_copy_it_keeps` |
| 2. Partial undo | Undo does all files or none: everything is checked and copied first, it stops at the first failure and makes the files before it as they were. If that fails too, the user and the model are told exactly which files are back | `test_an_undo_that_fails_half_way_is_taken_back` |
| 3. Routes in one document | Steps after a change of the address, `#` included, aren't done. What an uncertain step is known by has the whole address | `test_later_steps_stay_on_the_address_that_was_shown`, `test_a_step_on_another_route_does_not_settle_an_unknown_one` |
| 4. Late Stop | Stop names the reply; any other is left alone. Before the reply has an id, Stop waits for it | `test_a_late_stop_spares_the_next_reply`, `stops a reply only once it knows which` |
| 5. False "stopped" | A Stop that wasn't answered changes nothing: the reply is still followed, the message box says the stop isn't confirmed, and it can be pressed again | `goes on following a reply that it couldn't stop`, `believes the stream if only the answer to stop() was lost` |
| 6. Old refresh | A refresh that is out of date is dropped, and made again once the newer reply is over. A message refused because the chat is busy goes back to the message box | `an old refresh spares a newer message` |
| Lost edit | Not an overwritten one: it was refused as "outside the chat's folder". While Windows replaces a file, its resolved path can come back in another form; it is asked again now. Previews wait for a change of their file under way | `test_a_file_is_found_while_another_call_replaces_it` |

What remains: if the app itself ends in the middle of an undo, the files done so far stay so, and nobody is told; undoing again does the rest. A site that shows another record without changing its address is only noticed if the thing to click, or the item it is in, reads differently.
