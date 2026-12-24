# Agent reliability review 24

Reviewed the working tree based on `30ba5ac`, including [review 23’s Status](AGENT_RELIABILITY_REVIEW_23.md#status), [the implementation log](LOG.md#L7) and [the delivery rules](BRIEF.md#L257).

**Start with folder selection.** A late folder check can reverse Temporary chat or send a task to the previous folder. Both happen before the new settings writer sees the choice. There is also a separate mismatch between the folder a tool uses and the one shown at approval and preview time. I reproduced all three in Edge with isolated test data. The fourth finding concerns attachment order.

## 1. P1 — A late folder check can turn Temporary chat off and save the next message

On the new-chat screen I entered a valid working folder, pressed Tab and held `POST /api/folders/check`. I closed settings, switched on Temporary chat, verified the pressed state and typed a message. When I released the check, the switch turned off without another user action. I pressed Enter. The saved-chat list and a fresh GET showed the message in a chat with `temporary: false`. I reproduced this twice. The mode visibly changes, so the risk is that someone typing misses it.

[The folder check](../frontend/src/features/chat/WorkFolder.tsx#L29) guards against navigation by comparing `place`. [Switching to temporary](../frontend/src/features/chat/store.ts#L1834) clears the folder but leaves that value unchanged. The older callback can therefore [set a folder and turn temporary mode off](../frontend/src/features/chat/store.ts#L2018).

**Fix and verify.** Invalidate pending folder choices when switching mode, clearing the folder or leaving the chat. Check the choice’s identity before applying either success or failure. A completion from before the switch must have no authority to change storage mode. Test the sequence above, including switching off and on again. Check both the pressed state and absence of the message from saved history after leaving.

## 2. P1 — Folder validation can put a turn in the wrong directory

I started with a saved chat in folder A, entered B, pressed Tab and held B’s validation. The field showed B. I closed settings, sent “Write a note” and approved the fake model’s request to write `notes.txt`. The file appeared in A. Releasing validation then changed the saved chat to B. In the control, I let validation and saving finish before sending. Only B received the file.

I also submitted two valid folder paths in order and released the second check first. A GET confirmed the second folder had been saved. When I released the first check, both the field and the server reverted to the first folder. This case needs no model call.

[Validation runs before update](../frontend/src/features/chat/WorkFolder.tsx#L24). [The writer assigns numbers](../frontend/src/features/chat/store.ts#L553) in the order validated changes reach it. Consequently an older user choice can get the higher number. [The wait before sending](../frontend/src/features/chat/store.ts#L594) cannot see a check that has yet to enter the writer. The [backend’s ordering check](../backend/yudus_chat/routes/chats.py#L396) correctly enforces the numbers it receives.

**Fix and verify.** Register the folder choice in the store at commit time, before awaiting validation. Give it a revision then, supersede older checks and bound the wait. Keep the requested path distinct from the confirmed path. Make creation, send, edit and regeneration wait for the current validation and save. On failure preserve the draft and offer correction or explicit reversion. Test both completion orders, clearing during validation, rejection and Stop. Verify which directory actually receives the file.

## 3. P1 — Run and Preview can refer to different files on the same tool card

**Reproduced without delaying any requests.** In folder A, I asked for a note and waited for the approval card. I then changed the chat’s folder to B, which already contained a different `notes.txt`. A GET and the header both confirmed B. The card still asked “Write notes.txt?” without naming A. Clicking Run wrote to A and left B’s file untouched. Clicking Preview on that completed card displayed B’s unrelated text.

[Generation captures its folder at turn start](../backend/yudus_chat/routes/chats.py#L739) and [passes it to the running agent](../backend/yudus_chat/routes/chats.py#L806). That is a sensible way to keep a turn consistent. [The approval question](../frontend/src/features/chat/ToolCards.tsx#L864) shows a relative path and [Preview passes that path](../frontend/src/features/chat/ToolCards.tsx#L913) to a [route that resolves the current chat folder](../backend/yudus_chat/routes/preview.py#L214). Fixing validation order alone will leave this case intact.

**Fix and verify.** Identify the actual target folder on each pending approval. Keep the target associated with the completed tool call. If previewing the original target is no longer authorized or possible, say so and disable that preview. Never silently open a different file. Test a folder change during approval and another after completion, with distinct same-named files. Check both disk contents and the preview text after reopening the chat.

## 4. P2 — Files selected separately can reach the model in reverse order

I selected `first.pdf`, held its extraction and then selected `second.txt` separately. After releasing the PDF, the chips and the persisted user message both listed the text file first. [The backend preserves request order](../backend/yudus_chat/routes/chats.py#L909) when building the message, and [generation walks those parts in order](../backend/yudus_chat/generation.py#L380). This matters for prompts referring to “the first file” or comparing versions in order.

[The loop](../frontend/src/features/composer/attach.ts#L63) preserves order within one selection. Separate calls run independently and [append completed files](../frontend/src/features/composer/attach.ts#L88). [The model sorts the expected list in place](../frontend/src/features/chat/delivery.test.ts#L613) and [takes the expected send order from the composer itself](../frontend/src/features/chat/delivery.test.ts#L530). The backend comparison therefore accepts the reversed order.

**Tested improvement.** In a temporary copy of the delivery test I kept the expected selection order independent. I prepended returned files to match the composer, sorted copies for membership checks, and compared the original order once all reads settled. **181 of 500 default orders failed** that stronger check. Seed **199** failed again in isolation with expected `file1,file2` and actual `file2,file1`. This count describes generated sequences, not a production failure rate.

```ts
// In takeBack, before applying the returned files to the composer
picked.unshift(...back.files.map((f) => f.name));

// In check, preserve the order recorded when each selection was made
if (calm) {
  expect([...inBox].sort()).toEqual([...picked].sort());
  if (!s.typed.reading.length) {
    expect(s.typed.files.map((f) => f.name)).toEqual(picked);
  }
}
```

**Fix and verify.** Reserve each file’s position when picked across all batches. Fill or remove that position on completion, cancellation or failure. Keep reads independent so cancelling one still releases the others. Test two separate selections, a failed read, removal and a returned draft. Check the order in the final message too.

## What the delivery model now verifies

[The simulated backend records the settings it uses](../frontend/src/features/chat/delivery.test.ts#L175), and [the assertion compares them with choices from submission onward](../frontend/src/features/chat/delivery.test.ts#L458). That directly covers the prompt and Web search race from review 23. [The generated changes](../frontend/src/features/chat/delivery.test.ts#L520) enter the store immediately. Folder selection adds a step before that point.

The next useful extension is to track **requested folder, confirmed folder and the folder captured by the running turn** separately. Generate validation start, completion, failure, clearing and mode changes. Assert that late validation cannot change the storage decision and that a turn never starts against a superseded folder. Keep the Run and Preview check in Edge so it also exercises the actual filesystem.

## Verification

- All four review 23 fixes held in their original regression cases. All 51 standard Edge tests passed, including [Web search](../tests/test_e2e.py#L1425), [overlapping prompts](../tests/test_e2e.py#L1499) and [removing a stuck file](../tests/test_e2e.py#L1547).
- The backend recorded 830 passes, 6 skips and 53 deselections. The only warning concerned optional PySocks support.
- TypeScript typechecking and all 248 frontend tests passed, including the [stopped upload collection checks](../frontend/src/features/chat/store.test.ts#L2116) and the default 500 delivery orders. Another 8,000 orders passed with the unmodified model, covering seeds 58,001–66,000.
- The stricter order check was a separate experiment. I removed that temporary test and the temporary Edge probes. No application or permanent test files changed.
- I used the built frontend, Edge, a fake model and isolated temporary folders. I did not repeat the author’s mutation tests or test with a live model, multiple tabs or other operating systems.

## Status

All four held and are fixed. [LOG.md](LOG.md) has the summary, [BRIEF.md](BRIEF.md) the rules (7, 8 and 10).

1. **Temporary chat.** A folder is in the new chat's settings from the moment it is entered. Its check changes only how it is written or the message below it, and only if it is still the one chosen, in the same new chat. Neither it nor any other setting touches the switch. A folder picked in the desktop window's dialog is dropped if the chat was left or made temporary meanwhile.
2. **Folder of a turn.** In a chat there is no check before saving any more: the folder goes to the one writer of settings at once, and the request that saves it checks it. So it has a number and a time limit, and new messages, edits and regenerated replies wait for it. If it is refused, the message is back in the box, with Retry and Discard above it; another folder, or none, also settles it.
3. **Run and Preview.** The folder is fixed when a reply begins, sent with its first event and stored with it. The question names it, and says if the chat works in another one now. Preview, file names in the text and the list of files made use it, and are off if it isn't the chat's folder now. The backend checks that as well, and the address of an open preview stops working when the folder changes.
4. **Order of files.** Each file has its place from when it is picked. It is given up if the file is taken out or can't be read. Files of a message that comes back go first.

The model was extended as advised: folders that can and can't be used, clearing, the switch, and checks that are late, lost or refused. The backend in it notes the folder each reply begins with, which must be the one chosen when the message was sent, or a later one. It also has the stricter check of the order of files, with `takeBack` putting files first. With the check's guard, the order of files or the immediate choice undone, it fails with the default 500 orders. The new Edge tests fail with the code before this round, except two that hold a check that is then refused: that never turned the switch off. They look at which folder has the file on disk, and at the preview's text, also after a reload.
