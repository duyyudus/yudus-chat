# Agent reliability follow-up

Reviewed the working tree based on `f4b9395`, including uncommitted files. This follows the original review and its implementation notes (`git show f64d91f:docs/AGENT_RELIABILITY_REVIEW.md`).

## Assessment

The changes address most original reproductions. Keep the shared agent loop, chat reservations, settled file workers, versioned Undo, per-call persistence, and branch-specific compaction. The main remaining risks arise when these mechanisms interact. A revised approval needs its own identity, uncertainty must survive a change of branch, and a stopped reply must account for every writer.

Two remaining paths can overwrite edits without fresh approval. Fix those before relying on unattended file mutation. Resumable and background tasks remain explicitly deferred in the implementation notes.

## P0 — Prevent unreviewed overwrites

### 1. An old approval can accept a revised diff

**Reproduced through the API.** I requested a file write, changed the target while the first preview was pending, and approved the original preview. The agent correctly generated a second diff. I replayed the first request verbatim, including the same message ID and call ID. Both requests returned 200 and the second overwrote the intervening edit. A delayed action from a second tab could have the same effect.

The [retry loop](../backend/yudus_chat/tools/registry.py#L451) keeps the call ID. The [approval endpoint](../backend/yudus_chat/routes/chats.py#L797) cannot distinguish the two prompts. Its message ID is optional too.

**Fix and regression test.** Issue a one-use ID per approval attempt, include it in live and replayed events, and require it alongside the reply and call IDs. Consume it before persisting any always-allow preference. Replay an old request after a revised preview and verify a conflict, unchanged file contents, and a still-pending new prompt.

### 2. Windows replacement retries can overwrite an intervening save

**Reproduced on Windows.** I held the destination open for reading and injected a user edit during the retry delay. The initial state check passed. The eventual fallback replaced the user edit with agent content.

[Atomic write](../backend/yudus_chat/atomic.py#L97) runs the check once before [the retry loop](../backend/yudus_chat/atomic.py#L67). The in-place fallback reads the new bytes for rollback but does not compare them with the approved version. This affects writes and Undo. The documented risk of a crash during an in-place write is separate.

**Fix and regression test.** Revalidate before each replacement attempt. For existing files, fail with a retryable conflict if safe replacement remains unavailable. If retaining in-place writes, validate through the opened handle under exclusive write access. Test both a later successful rename and exhausted retries with an intervening save.

## P1 — Preserve uncertain outcomes

### 3. Regenerate can repeat a call marked unknown

**Reproduced through the API with a fake changing tool.** I simulated an interrupted reply with a running call. The chat correctly displayed it as unknown. Regenerating that reply ran the identical previously allowed call without prompting.

[Regenerate](../backend/yudus_chat/routes/chats.py#L742) starts from the parent user message. The [uncertain call set](../backend/yudus_chat/generation.py#L986) comes from that branch's ancestors, excluding the interrupted sibling. The external effects survive a branch switch.

**Fix and regression test.** Track unresolved mutations independently of the prompt branch, scoped to the chat and affected resource. Exercise Continue, Regenerate, and an edited sibling prompt after the same simulated interruption. Require confirmation for each matching unresolved action.

### 4. A timed-out mutation can repeat automatically

**Reproduced with a fake changing tool.** The tool recorded a side effect and then timed out before returning. The model repeated the same arguments in the next round. Both effects ran, and both calls were stored as errors.

[The runner](../backend/yudus_chat/tools/registry.py#L523) translates timeouts into ordinary errors. [MCP transport exceptions](../backend/yudus_chat/tools/mcp_tools.py#L159) also become ordinary failures. A lost response can follow a successful remote operation. The [uncertainty check](../backend/yudus_chat/agent_loop.py#L156) misses these states.

**Fix and regression test.** Distinguish verified failure before dispatch from unknown outcome after dispatch. Immediately add ambiguous mutations to the current run's confirmation set and persist them for future runs. Simulate a server committing an operation and dropping the response. Assert exactly one effect until the user approves a retry.

## P1 — Finish cancellation reliably

### 5. Immediate Stop can leave the chat permanently busy

**Reproduced at the generation-manager level.** Calling start and then awaiting stop without yielding cancelled the task before its wrapper began. The task was cancelled, the generation stayed registered, its stream remained open, and Stop timed out. This is a narrow scheduling window. I did not reproduce it through the UI.

[Cleanup](../backend/yudus_chat/generation.py#L770) relies on a finally block inside the task. A task cancelled before its first instruction never enters that block.

**Fix and regression test.** Make finalization idempotent and guarantee cleanup for a task that never starts. Alternatively, record a pending stop until the wrapper has entered its cleanup scope. Assert a terminal reply, closed stream, empty registry, and a successful next send with no yield between start and stop.

### 6. Stopped preparation can recreate a deleted chat folder

**Reproduced through the API.** I paused folder preparation, received `stopped: true`, deleted the chat with HTTP 204, and verified the folder was gone. Releasing the worker recreated the folder and `folder-context.json`. The chat database row stayed deleted.

[Preparation](../backend/yudus_chat/generation.py#L929) still uses a cancellable thread await. [The worker](../backend/yudus_chat/folder_context.py#L178) creates directories and writes metadata. The [existing test](../tests/test_reliability.py#L340) checks that no model request occurs but lets the worker resume after Stop.

**Fix and regression test.** Separate read-only preparation from committing metadata, or settle the worker before releasing ownership. Extend the stop test to delete the chat and assert no directory reappears after all workers exit.

## P2 — Keep model context and limits accurate

### 7. Undo after compaction leaves stale facts in the next request

**Reproduced through the API with forced compaction.** I created a file, compacted the conversation, and undid its creation. Undo succeeded and the file was absent. The next model request still said the file was created and listed it under facts from the app, with no correction.

[The compacted view](../backend/yudus_chat/compact.py#L92) hides the original reply that carries [the Undo notice](../backend/yudus_chat/generation.py#L458). The saved summary predates the change.

**Fix and regression test.** Invalidate summaries covering newly undone replies or inject a deterministic correction and refresh the derived facts. Inspect the next outgoing request after Undo, including when a dependent reply is also reverted.

### 8. The 1,000-call ceiling is checked between rounds

**Code inspection.** The [budget check](../backend/yudus_chat/agent_loop.py#L551) precedes the request. The [counter](../backend/yudus_chat/agent_loop.py#L629) adds the full returned batch, while [refusal](../backend/yudus_chat/agent_loop.py#L387) only checks position within that batch. With enough rounds, 999 calls followed by 50 can admit 1,049. Refused calls also count toward the reported execution total.

**Fix and regression test.** Limit each batch to the smaller of the remaining reply budget and the round cap. Track proposed and admitted calls separately. Test a reduced budget of three with two batches of two.

## Verification

| Check | Result |
|---|---|
| Default backend suite | 648 passed, 6 skipped, 10 deselected |
| Edge end-to-end suite, existing frontend build and fake model | 8 passed separately |
| Frontend unit tests | 98 passed |
| TypeScript type check | Passed |

754 tests passed across the three suites. The backend emitted an optional PySocks dependency warning. Live external-service tests were excluded. The isolated probes above used temporary data and controlled timing. They are separate from the checked-in suite. No live model, remote MCP failure, power loss, macOS, or Linux validation was performed in this review.

## Status

Added 2026-12-23, after the fixes. All eight findings held. The tests are in `tests/test_reliability.py`.

| Finding | What was done | Test |
|---|---|---|
| 1. Old approval | Each question has an `approval_id`; an answer must name it, counts once, and gets 409 if it is an old one. "Always" is saved only after that | `test_an_answer_holds_only_for_the_question_it_was_given_to` |
| 2. Windows retries | The check runs before every try. Writing in place opens the file so that nobody else can write, and checks again first. Same for Undo | `test_a_save_between_tries_is_kept`, `test_a_file_another_program_has_open` |
| 3. Regenerate | Unknown calls are collected from the whole chat, not from the branch | `test_an_unknown_call_asks_on_every_branch` |
| 4. Timeouts | A changing call that times out, breaks or loses its connection after it began is `unknown`, and asks from then on | `test_a_change_that_failed_half_way_is_not_made_again_unasked`, `test_what_a_failed_mcp_call_may_have_done` |
| 5. Immediate Stop | A task that hasn't begun isn't cancelled; it sees the stop when it begins and ends through its cleanup | `test_stop_before_the_reply_began` |
| 6. Deleted folder | Stop waits for the preparation's thread | `test_stop_while_preparing` |
| 7. Undo after summing up | The model is told, after the notes, which files were undone since | `test_undo_of_what_a_summary_covers` |
| 8. Call limit | Calls past the limit are refused within the round; skipped and invalid calls count too | `test_a_reply_can_not_make_more_calls_than_its_limit` |

What remains: a repeated call is known by its tool and arguments, not by the resource it changes, so the same change in other words isn't recognised (the model is told to check first). Between the last check and the replacement of a file there is still a moment, far below a millisecond, in which another program could save.
