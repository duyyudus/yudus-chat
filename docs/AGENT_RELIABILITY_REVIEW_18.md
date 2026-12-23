# Agent reliability review 18

Reviewed the working tree based on `f4b9395` against [review 17’s Status](AGENT_RELIABILITY_REVIEW_17.md#status), the [brief](BRIEF.md#L175) and the [log](LOG.md). The three previous regression groups passed. I reproduced four additional failures in Edge. Address the storage and permission cases first because users can make decisions based on incorrect information about what is saved or allowed.

## 1. P1 — “Delete and leave” can leave later messages saved

**Reproduced with a lost Keep response.** I started a temporary chat and selected Keep this chat. The server returned `temporary=false`, but I dropped the response before the browser received it. The browser showed “Failed to fetch”, still labeled the chat temporary and let me send another message. When I selected New chat, the dialog promised deletion. I clicked Delete and leave. A subsequent GET returned the saved chat with all four messages, including the question I sent after the error.

[Keep](../frontend/src/features/chat/store.ts#L1788) rethrows an error while the chat is open, then [ends the change as successful](../frontend/src/features/chat/store.ts#L1810). The sidebar refresh leaves the open chat’s storage flag untouched. [The dialog](../frontend/src/features/chat/actions.ts#L49) trusts that flag. The [temporary cleanup endpoint](../backend/yudus_chat/routes/chats.py#L399) correctly protects a saved chat from automatic deletion.

**Fix and regression test.** Treat an unconfirmed conversion as an unknown storage state. Retry [the idempotent Keep operation](../backend/yudus_chat/routes/chats.py#L433) or confirm its final state, then update the open chat, route and sidebar together. Until resolved, warn that the chat may have been saved before accepting further messages or promising deletion. Keep automatic cleanup restricted to temporary chats. Test both a lost successful response and a failure before commit, including navigation during the request.

## 2. P1 — A lost Always response can hide a grant that commits after the settings check

**Reproduced with an isolated file write.** I clicked Always allow for `write_file` and paused the backend after it reserved the approval but before it saved the grant. I simulated a connection loss. The app fetched settings successfully and received an empty permission list. I released the save. The tool wrote the test file and the reply finished. GET now listed `write_file`, but settings offered no revocation button until reload.

[The server](../backend/yudus_chat/routes/chats.py#L984) finishes the save even if the request is abandoned. [The client](../frontend/src/features/chat/store.ts#L1710) treats the transport failure as the end of the change. [Its revision check](../frontend/src/features/chat/store.ts#L489) accepts the early GET because no newer client operation has begun. No further refresh follows the server commit. This happens with one settings read and no competing change.

**Fix and regression test.** Make the approval outcome observable until it settles. For a save already holding the chat’s permission lock, a read under the same lock can wait for it. Also reconcile uncertain grants after the call resolves or the reply stops. Keep unresolved permissions visible as uncertain if confirmation fails. Extend [the Edge grant test](../tests/test_e2e.py#L828) with a dropped response, an early read and both eventual commit and rollback.

## 3. P2 — Preparation is invisible when an API caller omits `new_id`

**Reproduced with a supported API request and an Edge reload.** I sent a question using only `content`, paused after the user message was saved and reloaded the chat. GET included the question and reported both `preparing=false` and `generating=false`. I let the reply finish and waited longer than two polling intervals. The next browser send succeeded with the question as its parent. In the six stored messages the follow-up and the assistant reply were siblings, leaving the reply out of the follow-up’s context.

[Send and regenerate](../backend/yudus_chat/routes/chats.py#L126) accept an omitted ID. [The claim](../backend/yudus_chat/generation.py#L791) only registers preparation when given an ID. [The chat response](../backend/yudus_chat/routes/chats.py#L239) therefore never triggers [the browser’s polling and send guard](../frontend/src/features/chat/store.ts#L1347). The standard browser supplies IDs. This case concerns interoperability with other API callers.

**Fix and regression test.** Allocate an ID before claiming the chat when one is omitted and use it consistently for the message or regenerated reply. Alternatively, track preparation separately from matching a client ID. Repeat [the Edge preparation test](../tests/test_e2e.py#L767) with no ID and test both endpoints. Confirm the follow-up waits, then uses the completed assistant reply as parent.

## 4. P2 — A replay can restore an accepted message as an unsent draft

**Reproduced in two Edge probes.** I simulated duplicate delivery of one browser POST with the same `new_id`. The first delivery succeeded. I tested two ways the browser could receive the replay response.

- With a different reply now preparing, the server returned 409 with the generic busy detail. The first question appeared in saved history and also came back into the composer.
- With no competing reply, the server returned 409 with “This was sent already”. I stripped just the response body before delivering it. Again the saved question appeared in the composer.

The probes deliberately replayed requests. I did not observe the browser spontaneously retrying a POST. The replay itself created no duplicate record. Pressing Send on the returned draft would issue a fresh ID and could repeat the work.

[The busy check](../backend/yudus_chat/routes/chats.py#L362) compares the incoming ID to the *current* request before [checking saved history](../backend/yudus_chat/routes/chats.py#L793). [The frontend](../frontend/src/lib/api.ts#L14) recognizes a duplicate by an exact English error string. [Other 409s](../frontend/src/features/chat/store.ts#L1053) cause [immediate draft restoration](../frontend/src/features/chat/store.ts#L1566), even if the next GET contains the original message.

**Fix and regression test.** Check persisted IDs when reporting a busy conflict and return a structured reason. For an ambiguous 409, verify the original ID through [withdrawal](../backend/yudus_chat/routes/chats.py#L902) before returning a draft. Cover both schedules alongside [the refusal test](../tests/test_e2e.py#L890), including a genuinely refused send that must come back exactly once.

## Verification

- The previous regressions passed for preparation with a supplied ID, settings reads completing out of order and returning a refused draft once.
- The backend suite recorded 810 passes, 6 skips and 19 deselections. The only warning concerned optional PySocks support. All 192 frontend tests and TypeScript typechecking passed.
- All 17 standard Edge tests passed. Five additional temporary Edge probes reproduced the four findings with the built app, local backend, isolated data and a fake model. I controlled network delivery and paused server operations as described above. I did not use a live model or simulate a disk failure.
- Removed the temporary probes. No application code or permanent tests changed.

## Status

Added 2026-12-23, after the fixes. All four findings held. The tests are in `store.test.ts`, `tests/test_reliability.py` and, for each finding, also in `tests/test_e2e.py` (Edge).

| Finding | What was done | Test |
|---|---|---|
| 1. "Delete and leave" on a saved chat | If the answer to Keep is lost, the tab asks again until it gets one. Until then the message box says that the chat may have been saved, nothing is sent there, and leaving asks without promising deletion and deletes nothing. A success updates the chat, the address and the sidebar; an error now means for certain that it isn't saved, and shows. The backend answers a second request for it, and a look at the chat, only once the first is done | `test_a_chat_whose_keeping_is_unknown_is_not_called_temporary` (saved, refused), `doesn't call a chat temporary when the answer to keeping it was lost` (also when it is left), `test_a_chat_on_its_way_to_being_saved_is_waited_for` |
| 2. Hidden grant after a lost answer | Reading a chat waits for a permission being saved. A request that is still on its way can't be waited for, so the tool is listed as "maybe", with its button, until the call is over or the reply has ended, and the settings were read after that. If that read fails, it is tried again every 5 seconds | `test_a_permission_whose_answer_was_lost_stays_listed` (saved later, never saved), `a lost answer to Always leaves it open until the call is over`, `test_a_permission_being_saved_is_waited_for` (saved, disk error) |
| 3. Preparation without `new_id` | Sending and regenerating pick an id before the chat is claimed if there is none | `test_a_follow_up_waits_for_a_reply_that_others_sent_for`, `test_a_reply_is_seen_being_prepared_without_an_id` (both endpoints) |
| 4. Replay taken for a refusal | No 409 counts as a refusal by itself, whatever its text: the tab asks what became of the id (`withdraw`) before it gives the message back. The backend looks in the saved messages too before it says that another reply is being written | `test_a_message_sent_twice_does_not_come_back`, `asks what a conflict means` (with and without a text, refused and accepted), `test_a_repeated_request_is_known_while_another_is_prepared` |

The backend gives no separate code for the reason of a 409: the check by id doesn't need one, and also works if the answer arrives damaged.

What remains: if a Keep request is lost on its way and turns up only after a later one was refused, the chat is saved then; this can't happen with a plain local connection. A chat left while keeping it can't be confirmed is asked for up to four more times. A second window that loaded the chat before a message came to it can still write on another branch. An upload has no time limit, and the queue of messages is in memory, so a reload loses it.
