# Agent reliability review 12

Reviewed the working tree based on `f4b9395`, including the [eleventh review fixes](AGENT_RELIABILITY_REVIEW_11.md#status) and [reply lifecycle](BRIEF.md#L174). **Prioritize finding 3.** A failed settings update affected an agent's tool approval decision. Findings 1 and 2 cover two ways Stop can arrive too late or miss a running reply.

## 1. P1 — Stop can miss a reply that starts during the lookup

**Concurrent API reproduction.** I paused a targeted Stop after its initial generation lookup found nothing. I then started a send with that request ID, waited until its generation was running, and resumed Stop. It returned `{"stopped":false,"stopping":false}`. The matching generation was still running with its stopping flag clear. A second Stop cancelled it.

[The route](../backend/yudus_chat/routes/chats.py#L823) retries cancellation only if [the subsequent lookup](../backend/yudus_chat/routes/chats.py#L833) returns `preparing`. A request that has already reached the running state returns `here`. [The background client](../frontend/src/features/chat/store.ts#L988) treats any successful HTTP response as final. A separate store probe confirmed that the false/false response produced only one request.

**Fix and test.** After the awaited lookup, recheck the matching generation for both `preparing` and `here`. Keep the ID check so a later, unrelated reply is spared. Test starting the requested reply during the lookup, then repeat with a different reply already running.

## 2. P1 — Foreground Stop waits for the first reply event

**Store reproduction.** I held the message POST response after capturing its client-generated `new_id`. Pressing Stop while staying in the chat set `stopping=true` but sent no Stop request. Releasing the response triggered Stop only after `message_start`. A stalled or buffered response can leave the agent working while the UI says it is stopping.

[Leaving the chat](../frontend/src/features/chat/store.ts#L575) sends Stop using the request ID. [The foreground handler](../frontend/src/features/chat/store.ts#L598) waits for the reply ID, even though [the server](../backend/yudus_chat/generation.py#L842) accepts the request ID during preparation and execution.

**Fix and test.** Dispatch Stop immediately using the known reply ID or the original request ID. Coordinate the foreground, navigation and reconnect paths so they share the result and retry only when necessary. Hold the stream open without events and assert the server receives Stop before the first event is released.

## 3. P1 — Reply preparation can use settings that later roll back

**API reproduction with an injected commit failure.** I paused reply preparation after history loading. A concurrent settings write changed the system prompt and paused before commit. I let the reply read the new prompt, then failed the settings commit. The settings GET showed the original empty prompt, while the outgoing fake-model request contained the rolled-back text.

**Approval impact.** I repeated the timing with a harmless test tool that only recorded a call in memory. In the control run it waited for approval and was never called. When the pending settings write selected automatic approval, the tool ran once without asking even though the write rolled back. The persisted approval settings remained empty.

[The transaction helper](../backend/yudus_chat/db.py#L180) serializes writers. [Settings reads](../backend/yudus_chat/settings_store.py#L52) use the same SQLite connection without that lock, so [reply preparation](../backend/yudus_chat/routes/chats.py#L590) can observe an uncommitted value. The same snapshot supplies [tool approval settings](../backend/yudus_chat/tools/registry.py#L365).

**Fix and test.** Load a committed settings snapshot for each reply, including search keys. Use a separate reader connection or acquire the writer lock once around the snapshot. Keep internal reads performed inside a write transaction from reacquiring the same lock. Test both commit and rollback while preparing a reply and assert the actual outgoing prompt and effective tool settings.

## 4. P2 — A confirmed send can still put the follow-up on the wrong branch

**Store reproduction.** I dropped the first POST response before any events, returned `here` from withdrawal, then failed all three chat reloads. The UI marked the reply uncertain. When I sent a follow-up, its POST used `u2`, the leaf from before the accepted send. If the original reply has completed, the backend can accept that parent and create a sibling branch missing the original exchange.

[Recovery](../frontend/src/features/chat/store.ts#L927) knows the request was accepted but has not recovered its reply ID. [The send guard](../frontend/src/features/chat/store.ts#L964) blocks only uncertain acceptance. [Parent selection](../frontend/src/features/chat/store.ts#L982) walks past both temporary messages to the previous saved leaf.

**Fix and test.** Track acceptance separately from whether the intended parent is known. Retain the follow-up as a draft pending a successful refresh or an explicit branch choice. Test a lost response, confirmed acceptance, three failed reads and eventual recovery. Verify the next POST names the recovered reply.

## 5. P2 — Withdrawal expires without telling the client

**API and generation-manager reproduction.** I withdrew a request through the API and received `withdrawn`. I added 1,000 other distinct withdrawals directly through the generation manager. The original ID was forgotten. Sending it through the API returned 200 and invoked the fake model once.

**Restart reproduction.** In a separate run the API refused the withdrawn ID with 409. I closed the test app and reopened it against the same data directory. The identical request returned 200 and invoked the fake model once.

[The API contract](BRIEF.md#L135) says a withdrawn request cannot begin later. [The implementation](../backend/yudus_chat/generation.py#L755) uses a process-local queue shared across chats, capped at 1,000 entries. [Admission](../backend/yudus_chat/routes/chats.py#L717) accepts the old ID after eviction or restart.

**Fix and test.** Define an enforceable lifetime for request IDs. Persist withdrawal records for that lifetime and reject expired requests, or retain withdrawn IDs for the lifetime of the chat. Test eviction and restart with a delayed original request, including churn from other chats. Verify that the delayed request never reaches the model.

## Verification and limits

All five previous regression groups passed. They covered message rollback, duplicate draft recovery, targeted Stop, delayed preparation and cross-chat ID conflicts.

- Backend suite recorded 778 passes, 6 skips and 12 deselections. The only warning concerned optional PySocks support. All 17 focused backend cases passed separately.
- All 151 frontend tests and TypeScript typechecking passed. All 10 Edge end-to-end tests passed separately with a fake model.
- The additional probes used temporary data, controlled timing, a simulated database commit failure, an in-memory test tool and three temporary frontend store tests. These exact schedules were not run through Edge.
- No application or permanent test code changed. I removed the temporary tests. This Windows review did not use live providers or real disk failures.

## Status

Added 2026-12-23, after the fixes. All five findings held. The tests are in `tests/test_reliability.py` and `store.test.ts`.

| Finding | What was done | Test |
|---|---|---|
| 1. Reply that begins during Stop's lookup | After the lookup Stop looks again, whatever that said, for the same id only | `test_a_stop_finds_a_reply_that_begins_meanwhile` |
| 2. Stop that waits | Stop goes out at once, with the id of the reply or of what was sent. It is only sent again if it didn't get there, or if the backend is still finishing something after 5 seconds. If the stream says nothing 3 seconds after the reply is over, the chat is loaded instead | `stops a reply before anything is heard of it`, `ends a stop whose request or stream is held up` |
| 3. Settings that were taken back | Settings, endpoints, models and MCP servers are read only when nothing is half written; just the writer itself sees its own changes. A reply reads all its settings, search keys included, at one moment | `test_a_reply_goes_by_settings_that_were_saved` (the outgoing prompt, and whether the tool asks), `test_nobody_reads_what_is_not_saved_yet` |
| 4. Follow-up on the wrong branch | That a message was taken no longer counts as knowing its reply. Until the chat could be loaded, the next message goes back to the message box | `holds the next message back until it knows the reply it follows` |
| 5. Withdrawal that expires | Withdrawn ids are in the database as long as their chat, without a limit. Adding a message checks that in the same transaction, so an id is either added or withdrawn, never both. Keeping a temporary chat takes them along | `test_what_was_withdrawn_stays_so` |

What remains: a temporary chat is only in memory, with its withdrawn ids, and both are gone after a restart. A database restored from a backup doesn't know what was withdrawn since. If the backend can't be reached, Stop says that it isn't confirmed, and has to be pressed again unless the stream breaks off or the chat is left.
