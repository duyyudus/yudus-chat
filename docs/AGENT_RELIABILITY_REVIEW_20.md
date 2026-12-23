# Agent reliability review 20

Reviewed the working tree based on `f4b9395` against [review 19’s Status](AGENT_RELIABILITY_REVIEW_19.md#status), the [brief](BRIEF.md#L239) and the [log](LOG.md). All four previous regression groups passed. I reproduced three additional issues in Edge. The first is the highest priority because a saved grant can remain invisible after the reply finishes.

## 1. P1 — Replaying an earlier attempt can hide a later Always grant

**Reproduction.** I changed `notes.txt` while a write was awaiting approval, then clicked Run. The backend detected the change and asked again. I clicked Always allow on the second question, simulated a lost connection and held that request for later delivery. Settings showed “maybe”. I left the chat and returned while the second question was still open.

The warning disappeared before the request reached the backend. I then delivered the exact delayed answer. The test file changed and GET listed `write_file` as allowed. Settings showed no button to revoke it after the reply finished.

**Control.** I repeated the sequence without changing the file. With only one question, the warning stayed visible until delivery and the grant remained revocable afterwards.

**Cause.** [The tool runner](../backend/yudus_chat/tools/registry.py#L519) can retry one call when the proposed change becomes stale. [The stream](../backend/yudus_chat/agent_loop.py#L524) reports the first attempt as running before it encounters the change. Reconnecting replays that event. [The store](../frontend/src/features/chat/store.ts#L1028) treats it as evidence that the pending decision is over. [The matching logic](../frontend/src/features/chat/store.ts#L549) checks chat and call ID. [The pending record](../frontend/src/features/chat/store.ts#L410) lacks the approval ID that distinguishes two questions about the same call. The early read clears the warning and leaves no pending record to trigger a refresh when the grant really commits.

**Fix and regression test.** Retain the reply, call and approval IDs together. Only settle the decision from an event for that question or an authoritative terminal state. One option is to include the approval ID in the event that acknowledges an answer. Combine [the changed-file test](../tests/test_e2e.py#L516) with [the navigation test](../tests/test_e2e.py#L1095). Check visibility before delivery, after delivery and after revocation. Verify that a subsequent write asks again.

## 2. P2 — Run and Skip can leave the card stuck while the server waits for an answer

**Reproduction.** In separate Edge runs I intercepted Run and Skip before delivery and left the requests pending for 16.5 seconds. Both answer buttons disappeared. The backend still reported `needs_approval` and Stop generating remained visible. When I explicitly aborted the request, the buttons returned and I could skip the call.

[The store](../frontend/src/features/chat/store.ts#L1758) immediately marks the call running or skipped. [The card](../frontend/src/features/chat/ToolCards.tsx#L358) hides its controls. [Only Always gets a 15-second deadline](../frontend/src/features/chat/store.ts#L1774). The underlying [approval POST](../frontend/src/lib/api.ts#L535) supplies no deadline, and the tool’s execution timeout starts after approval. As long as the request stays pending, the user cannot retry from that card. Stop remains available for the whole reply.

**Fix and regression test.** Show “Sending answer” until confirmation. Apply a deadline to Run and Skip and reconcile the same approval ID before offering a retry. Never automatically resubmit a Run just because the response was lost. Test both a request held before delivery and a successful answer whose response stalls. In the latter case a confirmed running tool must stay running.

## 3. P2 — A delayed revocation response can temporarily hide a newer confirmed grant

**Reproduction.** I dropped an Always request and clicked Ask before running on the uncertain tool. The server applied the revocation, but I delayed its PATCH response. After the stream issued a fresh `always_id`, I clicked Always again. The server returned 200 and the grant appeared in settings. I delivered the older PATCH response and failed the follow-up settings GET. The button disappeared even though GET from a separate client still listed `write_file`. When the automatic retry succeeded, the button returned.

This is a display error with working recovery. The server accepted the fresh decision and retained the grant. [The grant handler](../frontend/src/features/chat/store.ts#L1776) records the successful grant, then [the PATCH handler](../frontend/src/features/chat/store.ts#L1865) removes it in response-arrival order. [The revision guard](../frontend/src/features/chat/store.ts#L518) protects reads but leaves the two write responses unordered.

**Fix and regression test.** Associate permission changes with a server revision or the affected approval generation. Until a newer authoritative snapshot is available, retain a visible revocation control for grants that could still apply. Extend [the late Always test](../tests/test_e2e.py#L1049) with a fresh grant before the old PATCH response, and check the UI during a failed refresh as well as after recovery.

## Why more bugs keep appearing

The last four rounds reported 15 findings. Grouping by the user outcome gives six permission issues, six message delivery or recovery issues and three Keep issues. That concentration makes a targeted change practical.

| Prior reviews | Permissions | Message delivery or recovery | Keep |
|---|---:|---:|---:|
| [16](AGENT_RELIABILITY_REVIEW_16.md) | 2 | 2 | 0 |
| [17](AGENT_RELIABILITY_REVIEW_17.md) | 1 | 2 | 0 |
| [18](AGENT_RELIABILITY_REVIEW_18.md) | 1 | 2 | 1 |
| [19](AGENT_RELIABILITY_REVIEW_19.md) | 2 | 0 | 2 |

- **Older gaps surface when coverage expands.** The baseline at `f4b9395` already set Run and Skip optimistically and awaited the answer without a deadline in `frontend/src/features/chat/store.ts` around lines 828–852. Finding 2 predates this fix cycle.
- **Two individually tested behaviors can fail together.** A changed file causes a new approval question. Reconnection replays earlier attempts. Each behavior works in isolation. The combination exposes the difference between a call and a question about it.
- **Each recovery path adds more possible event orders.** A server write, an HTTP response, a stream event and a later GET can arrive in different orders. A test that checks only the final state after a successful refresh misses the interval in finding 3.
- **The review counts cannot establish a regression rate.** Recent rounds share the same Git baseline. The Status sections document fixes, but separate commits are unavailable for dating every failure. The probes deliberately force unusual timings. They do not measure how frequently a user encounters them.

### How to reduce repeat reviews

Start with one approval test harness that can pause a request before delivery, pause its response after commit, disconnect the stream and replay events. Use the existing fake model and store tests for the combinations. Keep a smaller set of Edge checks for what the user actually sees.

| Always check | Vary in the same test |
|---|---|
| Every effective or uncertain standing grant has a visible revocation control. | First or repeated question, navigation, old stream events, delayed write responses, failed refresh |
| A user message appears once in history or once as an unsent draft. A follow-up uses the intended parent. | Before insertion, during preparation, after commit, conflict, Stop, reopening |
| A saved chat never promises temporary deletion. An unresolved conversion never accepts a message as temporary. | Before commit, rollback, lost response, concurrent read, navigation |

Assert these conditions after each event and after recovery. Commit each fix with its regression test so the next review can distinguish a new regression from an older uncovered case. Once these checks pass, use focused reviews of changed behavior and a periodic broader pass. Track reproducible failures and their impact separately from the number found per review.

## Verification

- All four [review 19 regression groups](AGENT_RELIABILITY_REVIEW_19.md#status) passed, covering Keep after commit, invalidation of late grants, leaving before a failed approval response and overlapping reads. Eight focused backend cases passed separately.
- The backend suite recorded 826 passes, 6 skips and 31 deselections. The only warning concerned optional PySocks support.
- All 208 frontend tests and TypeScript typechecking passed. All 29 standard Edge tests passed.
- Temporary Edge probes used an isolated local backend, a fake model, a test file and controlled request timing. I verified both Run and Skip, compared replay with and without a changed file, and confirmed automatic recovery after the delayed PATCH. I did not test a live model or a real disk failure.
- Removed the temporary probes. No application or permanent test files changed.

## Status

Added 2026-12-23, after the fixes. All three findings held, and had one cause: the tab concluded from the order in which things came. The backend now says when each answer about a chat was so (`as_of`) and which questions were open then (`asking`), and the tab goes by that only. The rules are in [BRIEF.md](BRIEF.md), under Approval, and in `frontend/src/features/chat/permissions.ts`.

| Finding | What was done | Test in `tests/test_e2e.py` (Edge) |
|---|---|---|
| 1. A replayed attempt hides a later grant | An answer is kept with its chat, call, question and offer. An event settles nothing, it only makes the tab ask; "maybe" goes only once the backend, asked after the answer was sent, no longer has that offer open | `test_a_late_permission_for_a_question_asked_again_stays_listed` |
| 2. Run and Skip leave the card stuck | "Sending your answer…" until the reply goes on, 15 seconds at most; then the tab looks whether the question is still open, and only then offers the buttons again. Nothing is sent again by itself. The same for answers to the model's questions | `test_an_answer_that_hangs_does_not_leave_the_card_stuck` (Run and Skip; held before delivery, and with only the answer missing) |
| 3. A late revocation response hides a newer grant | The answer with the higher `as_of` counts, whichever came last. "Always allow" answers with the settings too, so no look is needed after it | `test_a_late_answer_to_asking_again_does_not_hide_a_newer_permission` |

The advised test of orders is `frontend/src/features/chat/permissions.test.ts`: the real store against a small model of the backend, 1000 random but repeatable orders in about 4 seconds, with the rules checked after each step; 9000 others passed too. It fails when what fixes any of the three findings is taken out. It found one more gap, a changed setting whose request hangs, which now has the same time limit.

What remains: the model of the backend in that test is written by hand, so it only finds what goes wrong in the tab; the backend's side is in `tests/test_reliability.py`. A revocation that was given up on and gets there later leaves the tool listed though it asks again, until the chat is loaded anew. The other two rows of the matrix above, sending messages and keeping chats, have such a test since: `delivery.test.ts`, which led to six more fixes ([LOG.md](LOG.md)). It has no files, edits or new versions of replies yet.
