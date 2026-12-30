/** A question the model asks in the middle of its work (the question tool), and its answer. */

import { useState } from "react";
import { ChatBubbleIcon } from "@/components/icons";
import { useThisChat, type ToolCall } from "./store";
import { arg, card, row } from "./toolCard";
import { AnswerSent, Status } from "./ToolCards";
import { answerText, type QuestionOption } from "./question";

export function QuestionCard({ call }: { call: ToolCall }) {
  const waiting = call.status === "needs_approval";
  const question = (call.meta?.question as string | undefined) ?? arg(call, "question");
  const answer = call.meta?.answer as string | undefined;
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <div className={row}>
        <ChatBubbleIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">{waiting ? "Has a question" : "Asked you"}</span>
        {call.status !== "done" && <Status call={call} />}
      </div>
      <div className="flex flex-col gap-2.5 px-3.5 pb-3">
        <p className="break-words whitespace-pre-wrap">{question}</p>
        {answer && (
          <p className="border-l-2 border-accent/60 pl-3 break-words whitespace-pre-wrap text-text-soft">
            {answer}
          </p>
        )}
        {waiting && <AnswerForm call={call} />}
      </div>
    </div>
  );
}

/** Buttons for the options (one click answers, unless several may be chosen), a box for an answer
 * of the user's own, and Skip. */
function AnswerForm({ call }: { call: ToolCall }) {
  const send = useThisChat((s) => s.answerQuestion);
  const sent = useThisChat((s) => s.answers[call.approvalId ?? ""]);
  const options = (call.meta?.options as QuestionOption[] | undefined) ?? [];
  const multiple = call.meta?.multiple === true;
  const [picked, setPicked] = useState<string[]>([]);
  const [own, setOwn] = useState("");
  // The card changes when the reply's events confirm the answer.
  const onItsWay = sent && sent.state !== "open" ? sent : undefined;
  const busy = !!onItsWay || !call.approvalId;
  const text = answerText(options, picked, own);

  const answer = (value: string | null) => {
    if (!busy) void send(call.id, value);
  };
  const btn = "h-8 shrink-0 rounded-lg px-3 text-[13px] disabled:opacity-50";
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (text) answer(text);
      }}
    >
      {options.map((o) => {
        const on = picked.includes(o.label);
        return (
          <button
            key={o.label}
            type="button"
            disabled={busy}
            aria-pressed={multiple ? on : undefined}
            onClick={() =>
              multiple
                ? setPicked(on ? picked.filter((p) => p !== o.label) : [...picked, o.label])
                : answer(o.label)
            }
            className={`rounded-lg border px-3 py-2 text-left hover:bg-surface-2 disabled:opacity-50 ${
              on ? "border-accent bg-accent/10" : "border-border"
            }`}
          >
            <span className="text-text">{o.label}</span>
            {o.description && (
              <span className="block text-[12.5px] text-text-muted">{o.description}</span>
            )}
          </button>
        );
      })}
      <div className="flex items-center gap-2">
        <input
          type="text"
          value={own}
          disabled={busy}
          onChange={(e) => setOwn(e.target.value)}
          aria-label="Your answer"
          placeholder={options.length ? "Or type your own answer" : "Type your answer"}
          className="h-8 min-w-0 flex-1 rounded-lg border border-border bg-transparent px-3 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-text-faint"
        />
        <button
          type="button"
          disabled={busy}
          onClick={() => answer(null)}
          data-tip="The model goes on without an answer"
          className={`${btn} border border-border text-text-soft hover:bg-surface-2`}
        >
          Skip
        </button>
        <button
          type="submit"
          disabled={busy || !text}
          className={`${btn} bg-accent text-on-accent hover:brightness-110`}
        >
          Answer
        </button>
      </div>
      {onItsWay && <AnswerSent answer={onItsWay} />}
      {sent?.state === "open" && (
        <p role="alert" className="text-[12.5px] text-danger">
          {sent.error}
        </p>
      )}
    </form>
  );
}
