# Agent reliability review 19

Reviewed the working tree based on `f4b9395` against [review 18’s Status](AGENT_RELIABILITY_REVIEW_18.md#status), the [brief](BRIEF.md#L104) and the [log](LOG.md). All four previous regression groups passed. I reproduced four additional cases. The first three affect whether users can rely on the storage and approval controls.

## 1. P1 — Keep can report “Not saved” after the database commit

**Reproduced in Edge with a simulated SQLite read failure.** I kept a temporary chat with one exchange. The import committed successfully. I made the subsequent read raise `sqlite3.OperationalError` once. The real Keep endpoint returned HTTP 500 and the header displayed “Not saved”. An independent GET already showed `temporary=false`.

The app let me send another message and offered “Delete and leave”. I chose it. The saved chat still had all four messages, including the text entered after “Not saved”. The browser received an actual HTTP response throughout this test.

[The import](../backend/yudus_chat/chat_store.py#L885) commits before [the final read](../backend/yudus_chat/chat_store.py#L892). A failure there escapes after the temporary entry is gone. [The client](../frontend/src/lib/api.ts#L18) treats HTTP 500 as conclusive, [stops checking](../frontend/src/features/chat/store.ts#L1872) and restores the ordinary [temporary-chat dialog](../frontend/src/features/chat/actions.ts#L65).

**Fix and regression test.** Return the saved metadata from the committed conversion without requiring a second database read. Distinguish a confirmed rollback from an ambiguous server failure. For an ambiguous outcome, keep the existing warning and send guard until a retry or authoritative read confirms the storage state. Extend [the Keep test](../tests/test_e2e.py#L921) with a failure after commit and assert the app never promises deletion or accepts new text as temporary while storage is uncertain.

## 2. P1 — A delayed Always request can override a later successful revocation

**Reproduced twice in Edge.** I clicked Always allow for `write_file`, intercepted the request before it reached the server and simulated a connection failure. Once settings showed “maybe”, I clicked “Ask before running write_file”. In a second run I used “Ask again for all”. Both PATCH requests returned 200 with an empty permission list.

I then delivered the original approval request. The backend accepted it, saved `write_file` and ran the waiting call. On the next turn the agent changed the contents of the isolated `notes.txt` again without asking. The later user decision had no effect on that turn.

[Both settings buttons](../frontend/src/features/chat/ChatSettings.tsx#L212) only change the saved list. [The revocation handler](../backend/yudus_chat/routes/chats.py#L349) removes an entry that does not yet exist. [The approval handler](../backend/yudus_chat/routes/chats.py#L1008) still recognizes the original question and can grant standing access. The permission lock serializes requests in arrival order.

**Fix and regression test.** When revoking, invalidate outstanding requests for standing access that predate the revocation. For example, associate each approval question with a per-tool permission revision, advance it on explicit revocation even when the saved list is empty, and reject older Always answers under the same lock. Leave the call available for an explicit Run or Skip. Cover both buttons in [the delayed approval test](../tests/test_e2e.py#L971) and verify that the next write waits for approval.

## 3. P1 — Leaving before an approval fails can hide the eventual grant

**Reproduced in Edge.** I held an Always request, switched to a new chat, then failed the original connection. The app’s settings check returned an empty list. I reopened the original chat while the call still waited, opened settings and delivered the delayed request. The file write completed. GET listed `write_file` as allowed, but the open settings had no button to revoke it. This case involved no revocation attempt.

[The error handler](../frontend/src/features/chat/store.ts#L1769) looks for the tool in the messages of the currently displayed chat. After navigation, it cannot find the original call and records no uncertainty. [The completion handler](../frontend/src/features/chat/store.ts#L546) only refreshes settings for calls with a recorded uncertain outcome. The permission lock cannot cover an approval request that has yet to reach the backend.

**Fix and regression test.** Capture the chat, reply, call, approval ID and tool name before sending the answer. Retain an unresolved grant against its original chat across navigation. Reconcile it when the call ends or when the chat is reopened with the reply complete. Test leaving before the failure callback, returning before delivery and checking that “maybe” becomes a visible, revocable grant. Also test a request that never arrives.

## 4. P2 — A read started just before Keep can return an empty conversation

**Reproduced with an API read overlapping an Edge conversion.** I paused GET after it selected the temporary store, at the undo check. I clicked Keep in Edge, waited for HTTP 200 and released the read. All three GETs succeeded.

| Read | Temporary | Messages | Active leaf |
|---|---|---:|---|
| Before conversion | Yes | 2 | Present |
| Overlapping conversion | Yes | 0 | Points to a missing message |
| After conversion | No | 2 | Present |

The saved messages survived. A consumer of the overlapping response sees a temporary chat with an invalid message tree.

[Store selection](../backend/yudus_chat/chat_store.py#L851) waits for a conversion already in progress. [The GET handler](../backend/yudus_chat/routes/chats.py#L307) retains that store across [an asynchronous filesystem check](../backend/yudus_chat/routes/chats.py#L1228). If Keep moves the chat during the wait, the handler falls back to the old metadata while [the old store](../backend/yudus_chat/chat_store.py#L749) returns no messages.

**Fix and regression test.** Resolve the store again after the undo check. If the chat has moved, read metadata and messages from its new location. If it was deleted, return the corresponding missing-chat response. Extend [the existing conversion test](../tests/test_reliability.py#L2837) with a GET that starts before the move and verify that any non-null active leaf exists in the returned messages.

## Verification

- Review 18’s scenarios passed for lost Keep responses, uncertain Always replies, preparation without a client ID and duplicate delivery after a 409. Seven focused backend cases also passed separately.
- The backend suite recorded 817 passes, 6 skips and 26 deselections. The only warning concerned optional PySocks support.
- All 202 frontend tests, TypeScript typechecking and all 24 standard Edge tests passed.
- Five temporary Edge probes reproduced these four findings using a local backend, isolated test data and a fake model. I delayed requests, simulated connection failures and injected a one-time SQLite read error. I did not use a live model or induce a physical disk failure.
- Removed the temporary probes. No application code or permanent tests changed.

## Status

Added 2026-12-23, after the fixes. All four findings held. The tests are in `tests/test_reliability.py`, `store.test.ts` and, for the first three, also in `tests/test_e2e.py` (Edge). With the fixes taken out, 8 of the 9 new backend cases fail, and 6 of the 9 store cases about keeping and a late "Always allow"; the ninth backend case (settings that can't be read again) and the Edge tests weren't tried that way.

| Finding | What was done | Test |
|---|---|---|
| 1. "Not saved" after the commit | Keep answers with what it saved, without reading it again. Only a 4xx or a 507 says that the chat isn't saved; the backend sends 507 only if the chat is back among the temporary ones. After any other error the tab goes on asking, with the warning, and sends and deletes nothing | `test_keeping_a_chat_does_not_depend_on_reading_it_again`, `test_a_chat_that_was_kept_is_not_called_unsaved`, `doesn't call a chat temporary when the answer to keeping it was lost` (now with errors too) |
| 2. Late Always after a revocation | Setting a tool to ask again gives the open questions about it a new `always_id`, also if the tool wasn't on the list. An "Always allow" that names the old one gets 409 under the same lock, and the call goes on waiting. Run, Skip and a new "Always allow" work. The tab takes "maybe" off the list then | `test_a_late_always_does_not_undo_asking_again` in both files (both buttons; the next write asks) |
| 3. Leaving before the answer fails | The chat, reply, call, question and tool are noted before the answer is sent, so an answer lost later still makes the tool "maybe" in its own chat. It is settled when the call ends, or when the chat is opened with the reply over | `test_a_permission_that_fails_after_its_chat_was_left` (saved later, never saved), `an Always that fails after its chat was left` (also failing after the user is back, and with the reply over) |
| 4. Read overlapping Keep | The chat is looked up again after the undo check, and once more if its newest message isn't among those read. One that was deleted gives 404. Saving settings and adding a file look it up again too | `test_a_chat_that_goes_while_it_is_read` (kept, deleted), `test_a_chat_deleted_between_its_settings_and_its_messages`, `test_what_is_saved_while_a_chat_is_kept_goes_along` |

What remains: if the database fails in the commit itself, in a way that leaves open whether it went through, the app takes it as not saved. An older client that doesn't know `always_id` can't use "Always allow" for a call that was waiting when its tool was set to ask again; Run works. A second window that loaded the chat before a message came to it can still write on another branch. An upload has no time limit, and the queue of messages is in memory, so a reload loses it.
