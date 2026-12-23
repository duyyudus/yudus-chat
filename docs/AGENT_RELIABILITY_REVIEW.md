# Yudus Chat agent architecture and reliability review

## Overall assessment

Keep the current architecture and harden it incrementally. The separation between model communication, agent execution, tool registration, and persistence is a good foundation for a local-first application.

The next milestone should be **reliability under interruption**. After Stop, a crash, or a model failure, the app should be able to tell the user what finished, what changed, which outcomes are uncertain, and whether anything is still running.

The review covers the local implementation, including features inspired by OpenCode and OpenWork. It does not assess upstream feature parity. Findings marked **Reproduced** were checked with isolated probes. The other findings come from code inspection.

## 1. Architecture

```text
React chat store
    │ SSE
    ▼
Chat routes ─────────── Chat store / SQLite
    │
    ▼
Generation manager ─── Stream replay / Stop
    │
    ▼
Agent loop ─────────── Context management
    │                       └── Context trimming
    ├── LLM client
    └── Tool runner
          ├── Approval / Question
          ├── File tools / Checkpoints
          ├── Python / Shell
          ├── Browser / MCP
          └── Helper agents
                └── Restricted agent loop
```

| Component | Assessment |
|---|---|
| Agent loop | Good separation of responsibilities |
| Tool registry | Centralizes approvals, argument normalization, caching, timeouts, and result handling |
| Model compatibility | Supports heterogeneous local servers |
| Context management | Preserves recent tool results and learns from context errors. Long-session recovery is limited |
| Helper agents | Reuse the main loop with restricted tools, bounded concurrency, and no recursive delegation |
| Approval system | Useful previews, with gaps between approval and execution |
| File operations | Checkpoints account for dependent changes across replies. Writes need stronger atomicity |
| Session persistence | Server-owned generations survive client disconnects. Crash recovery is incomplete |
| Cancellation | Outstanding work can outlive the reported stop |
| Observability | Limited execution diagnostics |

The [shared agent loop](../backend/yudus_chat/agent_loop.py), [restricted helpers](../backend/yudus_chat/helper.py), [tool registry](../backend/yudus_chat/tools/registry.py), and [context management](../backend/yudus_chat/context_fit.py) are worth preserving. The app also retains earlier tool activity when preparing model history after a failed reply.

## 2. Priority findings

P0 covers potential loss of user work or changes outside the user's approval. P1 covers execution correctness and recovery. P2 covers operational resilience and user experience.

### P0 — Undo can delete edits made after the preview

**Reproduced.** An agent created a file, Undo previewed its deletion, and the file was edited before confirmation. The rebuilt plan correctly detected the edit, but the reply IDs still matched. Undo deleted the edited file.

The [confirmation dialog](../frontend/src/features/chat/UndoDialog.tsx#L41) submits only the affected reply IDs. The [undo route](../backend/yudus_chat/routes/chats.py#L811) compares those IDs, then applies the newly computed [file actions](../backend/yudus_chat/checkpoints.py#L183).

**Fix.** Bind the preview to the affected paths, file hashes, existence states, and intended actions. Acquire the affected locks in a stable order and revalidate the entire plan before changing any file. Return a conflict and show a fresh preview if the plan is stale.

### P0 — File approval can authorize a different operation

**Reproduced.** A preview reported that a file would be created. Another writer created it while approval was pending. Execution reported a replacement and overwrote the contents. The existing file history check did not cover a file the agent had never read.

The [tool runner](../backend/yudus_chat/tools/registry.py#L430) obtains approval for a preview. The [write operation](../backend/yudus_chat/tools/files.py#L817) independently [plans the change](../backend/yudus_chat/tools/files.py#L739) again.

**Fix.** Bind approval to an immutable plan containing the destination, expected state, and proposed change. Revalidate under the file lock. Ask again if the operation changed. Apply this rule to document and workbook tools too.

### P0 — Stopping an agent can leave file writes running

**Reproduced.** A controlled worker paused before writing. Cancelling its coroutine released the file lock. After the worker resumed, it changed the file even though the task was already cancelled.

[File writes](../backend/yudus_chat/tools/files.py#L817) use an asynchronous lock around a worker thread. Coroutine cancellation does not stop an active thread. A subsequent reply or Undo can overlap that worker. Separately, [direct writes](../backend/yudus_chat/tools/files.py#L769) can leave partial contents if interrupted.

**Fix.** Keep the lock until the worker finishes. Stage writes in a temporary file on the same filesystem and replace the destination atomically. Keep the generation in a stopping state until outstanding mutations settle. Make [Stop](../backend/yudus_chat/generation.py#L682) report cleanup timeouts accurately.

### P1 — Multiple generations can start in the same chat

**Reproduced.** Two concurrent sends both returned HTTP 200. The stored message sequence was user, user, assistant, assistant.

The [send route](../backend/yudus_chat/routes/chats.py#L651) checks for an active generation before several asynchronous operations. [Registration](../backend/yudus_chat/generation.py#L668) replaces any existing entry. An earlier generation can keep running while Stop and approvals reach only the later one.

**Fix.** Reserve the chat atomically before modifying chat state. Release the reservation on every failure path. Coordinate send, regenerate, undo, and deletion through the same mechanism.

### P1 — Duplicate tool call IDs can strand an approval

**Reproduced.** Two approvals used the same provider ID. Answering one left the other blocked indefinitely with an empty pending list.

The [LLM client](../backend/yudus_chat/llm/client.py#L233) preserves supplied IDs. The [approval map](../backend/yudus_chat/agent_loop.py#L157) overwrites the earlier future on collision. The [frontend](../frontend/src/features/chat/store.ts#L337) also patches matching IDs across rounds.

**Fix.** Generate a unique internal execution ID for every invocation. Preserve provider IDs separately for protocol compatibility. Scope approval responses to the generation and execution.

### P1 — Incomplete model streams can be accepted as successful

**Reproduced.** A simulated server returned a tool call followed by EOF without a finish reason or a `[DONE]` marker. The parser emitted the call and a successful `stop` event, making the call eligible for dispatch.

The [SSE reader](../backend/yudus_chat/llm/client.py#L353) exits on EOF and silently skips malformed JSON. [Finalization](../backend/yudus_chat/llm/client.py#L241) defaults a missing finish reason to `stop`.

**Fix.** Require explicit completion evidence before dispatching calls. Preserve partial text and surface interrupted responses. Support providers that legitimately omit the end marker but supply a finish reason. Test malformed chunks separately.

### P1 — Crash recovery can misrepresent completed operations

**Code inspection.** The [agent loop](../backend/yudus_chat/agent_loop.py#L457) persists progress before and after a [parallel batch](../backend/yudus_chat/agent_loop.py#L490). A file write can finish while another call waits for approval. If the app crashes then, the saved record can still show the write as running. Recovery can present it as cancelled, and a later agent may repeat it.

**Fix.** Persist each tool transition, prioritizing completed side effects. Record an unknown outcome if interruption prevents verification. Never automatically repeat a mutation whose outcome is unknown.

## 3. Other reliability improvements

| Priority | Issue | Recommendation |
|---|---|---|
| P1 | Parallel rounds launch all calls together | Bound concurrency and serialize conflicting operations |
| P1 | Generation preparation falls outside the main error handler | Cover preparation, execution, and finalization with one lifecycle handler |
| P1 | Stop reports success even if its wait expires | Distinguish stopping, stopped, and cleanup failure |
| P2 | Automatic title generation blocks the next message | Run title generation independently after reply completion |
| P2 | Every SSE event stays in memory | Use sequence numbers, snapshots, and bounded replay |
| P2 | Round limits leave total tool executions unbounded | Add per-generation tool and execution budgets |
| P2 | Repeated failures can consume the whole round budget | Detect repeated identical failures and rounds without progress |
| P2 | Trimming has limited fallback | Add structured compaction and continuation |
| P2 | Diagnostics are limited | Record structured run events without sensitive content |

**Reproduced title delay.** The previous assistant reply was already saved as `done`, but the next send returned HTTP 409 while [automatic title generation](../backend/yudus_chat/generation.py#L893) was still running.

## 4. Feature roadmap

The current feature set supports substantial local work. The next investments should make long tasks and interrupted sessions more dependable.

| Feature | Recommended next step |
|---|---|
| Agent loop | Execution budgets and repeated-failure detection |
| File editing and approvals | Atomic, version-checked operations bound to the approved diff |
| Undo | Validated and recoverable restoration |
| Helper agents | Independent deadlines and cancellation |
| Skills | Record the skill version used during execution |
| MCP | Connection recovery and failure isolation |
| Browser automation | Consistent ownership and recovery of browser state |
| Python and shell | Stronger process lifecycle guarantees |
| Todo tracking | Durable task progress linked to executions |
| Context management | Automatic structured compaction |
| Branching | Make divergence between chat history and workspace files explicit |
| Session recovery | Durable execution journal |
| Background tasks | Add after lifecycle hardening |

### Durable execution journal

Give every generation a persistent identity and record each tool execution. A recovered run could show the following history.

```text
Generation
  ├── Round 1
  │     ├── read_file        succeeded
  │     └── search_files     succeeded
  ├── Round 2
  │     ├── edit_file        succeeded
  │     └── run_command      outcome_unknown
  └── Interrupted
```

This supports recovery, debugging, cancellation, and eventually background tasks.

### Explicit execution lifecycle

Generation state currently spans the generation manager, reply state, tool entries, database statistics, and frontend. Define the transitions in one place.

```text
Preparing
    ↓
Generating ←────────────┐
    ↓                   │
Waiting for approval    │
    ↓                   │
Executing tools ────────┘
    ↓
Finalizing
    ↓
Completed / Failed / Interrupted

Any active state → Stopping → Stopped
```

Approval is optional. A final answer can move directly from generating to finalizing. Each terminal state should specify what has been persisted and whether outstanding operations can still change the workspace.

### Resource-aware scheduling

| Operation | Suggested execution policy |
|---|---|
| Independent file reads | Parallel |
| Search and calculation | Bounded parallel |
| Writes to the same file | Sequential |
| Browser interactions on the same tab | Sequential |
| Shell and Python mutations | Coordinated per workspace |
| Helper agents | Bounded parallel |
| Undo | Exclusive access to affected files |

### Automatic context compaction

Preserve the user's objective and later instructions, completed and outstanding tasks, modified files, decisions, constraints, failed approaches, pending approvals, and unresolved issues. Retain original history and associate summaries with their branch so the conversation can be reconstructed.

## 5. Verification and test gaps

The default backend suite ran in two groups after sandbox restrictions affected subprocess and browser tests. The browser and Git group passed outside the sandbox. Live search and browser-driven end-to-end tests were excluded.

| Test group | Result |
|---|---:|
| Backend browser and Git | 37 passed |
| Remaining backend | 576 passed |
| Frontend | 97 passed |
| **Total passed** | **710** |
| Skipped | 6 |
| Deselected live and end-to-end tests | 9 |

The isolated reproductions above were separate from the automated suite. Add regression tests for the following cases.

- Simultaneous sends and regenerations.
- Stop during preparation, approval, file writing, and final persistence.
- File changes between preview and execution, including creation of a previously missing target.
- Crash after one parallel tool succeeds while another waits.
- Truncated and malformed model streams.
- Duplicate, missing, and reused tool call IDs.
- Database failures and disk-full conditions.
- Browser and MCP process termination.
- Hundreds of tool calls in one model response.
- Repeated reconnects during active generation.
- A follow-up message while title generation is still running.

## 6. Recommended implementation order

### Phase 1 — Prevent data loss

1. Bind file approvals to version-checked plans.
2. Validate the complete undo plan at confirmation.
3. Replace files atomically.
4. Keep locks until cancelled workers finish.
5. Reserve each chat before starting a generation.

### Phase 2 — Make execution predictable

1. Introduce internal tool execution IDs.
2. Validate stream completion.
3. Define the generation lifecycle.
4. Persist individual tool transitions and recover uncertain outcomes.
5. Separate title generation from the active reply.
6. Bound tool scheduling and coordinate conflicting operations.

### Phase 3 — Support long-running work

1. Build execution history and diagnostics on the persisted transitions.
2. Detect repeated failures and lack of progress.
3. Add automatic context compaction.
4. Coordinate tasks across chats sharing a workspace.
5. Introduce resumable and background tasks.

The first release gate should be straightforward. A stale preview must never authorize a different change, and a generation reported as stopped must have no outstanding file mutations.

## 7. Status

Added on 2026-12-23, after checking every finding against the code and fixing them. All findings of sections 2 and 3 held. The line numbers above are those of the code before the fixes. How it works now is in [BRIEF.md](BRIEF.md).

### Findings

| Finding | Status | What was done |
|---|---|---|
| P0 Undo deletes later edits | Fixed | The dialog sends back a token for the plan and the files' hashes. It is checked again with all files locked, and a stale one gets 409 and a fresh preview |
| P0 Approval of a different operation | Fixed | The change is worked out again under the file's lock. If its effect isn't the approved one, it asks again. Holds for document and workbook tools too |
| P0 Stop leaves writes running | Fixed | Locks are kept until the worker thread has ended, and the reply is `stopping` until then. Files are replaced in one step (see the exception below) |
| P1 Two generations in one chat | Fixed | Send, regenerate, undo, keep and delete claim the chat first |
| P1 Duplicate tool call IDs | Fixed | Every call has an ID of its own; the provider's is kept for requests |
| P1 Incomplete streams | Fixed | Calls are run only after a finish reason or `[DONE]`. A damaged chunk with calls fails the reply |
| P1 Crash recovery | Fixed | Each changing call is saved before and after it runs. One cut off is `unknown`, and always asks before it is made again |
| P1 All calls at once | Fixed | 8 at once, 50 per round. Python and shell have the folder to themselves |
| P1 Preparation outside the handler | Fixed | One handler from preparing to saved |
| P1 Stop reports success too early | Fixed | `{stopped, stopping}`, shown as "Stopping…" |
| P2 Title blocks the next message | Fixed | The chat is free once the reply is saved |
| P2 Events stay in memory | Fixed | The last 1,000, and a merged version for those further behind |
| P2 Unbounded executions | Fixed | 1,000 calls per reply |
| P2 Repeated failures | Fixed | The model is told after 3; after 4 rounds of nothing else it has to answer |
| P2 Trimming has no fallback | Built | A summary in place of older messages, tied to its branch |
| P2 Diagnostics | Built | `GET /chats/{id}/messages/{message_id}/run`, without content. No view in the app yet |

Exception: on Windows, a file that another program holds open can't be replaced in one step. It is written over in place if the program only reads it, and its old content put back if that fails. A crash during such a write can still damage the file.

### Also found and fixed

- A tool call cut off by the token limit was mended and run, which could write half a file.
- A program that was just starting when Stop came was never killed.
- When one call of a round was cancelled, the others went on without the reply.
- A write that failed left a copy for undo, which could later overwrite the user's own work.

### Phases

Phases 1 and 2 are done. Phase 3 is done except its last step, resumable and background tasks, which needs decisions first ([BACKLOG.md](BACKLOG.md)). The other items of the roadmap in section 4 that no phase names are there too.

The regression tests of section 5 are in `tests/test_reliability.py`, `tests/test_run_command.py` and `tests/test_e2e.py`. Still without one: killing an MCP server or the browser in the middle of a call.
