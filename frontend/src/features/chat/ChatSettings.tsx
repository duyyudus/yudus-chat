import { useId, useState } from "react";
import { XIcon } from "@/components/icons";
import type { Params } from "@/lib/api";
import { useSettings } from "./actions";
import { useThisChat } from "./store";
import { ChatSkills } from "./ChatSkills";
import { FolderField } from "./WorkFolder";

type SamplingKey = Exclude<keyof Params, "think">;

const FIELDS: { key: SamplingKey; label: string; step: string; min?: number; max?: number }[] = [
  { key: "temperature", label: "Temperature", step: "0.05", min: 0, max: 5 },
  { key: "top_p", label: "Top P", step: "0.01", min: 0, max: 1 },
  { key: "top_k", label: "Top K", step: "1", min: 0 },
  { key: "min_p", label: "Min P", step: "0.01", min: 0, max: 1 },
  { key: "max_tokens", label: "Max tokens", step: "1", min: 1 },
  { key: "repeat_penalty", label: "Repeat penalty", step: "0.01", min: 0 },
  { key: "presence_penalty", label: "Presence penalty", step: "0.1", min: -2, max: 2 },
  { key: "seed", label: "Seed", step: "1" },
];

const fieldInput =
  "h-[34px] w-full rounded-lg border border-border bg-bg px-2.5 font-mono text-[13px] text-text outline-none placeholder:text-text-faint focus:border-text-faint";

/** Number inputs for sampling; empty means "not set". Commits on blur. */
interface SamplingProps {
  value: Params;
  placeholders?: Params;
  onChange: (params: Params) => void;
}

export function SamplingFields(props: SamplingProps) {
  // Remount when the saved values change, so the inputs show them.
  return <SamplingInputs key={JSON.stringify(props.value)} {...props} />;
}

function SamplingInputs({ value, placeholders, onChange }: SamplingProps) {
  const [text, setText] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      FIELDS.map((f) => [f.key, value[f.key] == null ? "" : String(value[f.key])]),
    ),
  );

  const commit = (key: SamplingKey) => {
    const raw = (text[key] ?? "").trim();
    const num = raw === "" ? null : Number(raw);
    if (num !== null && !Number.isFinite(num)) return;
    if ((value[key] ?? null) === num) return;
    const next: Params = { ...value };
    if (num === null) delete next[key];
    else next[key] = num;
    onChange(next);
  };

  return (
    <div className="grid grid-cols-2 gap-x-3 gap-y-2.5">
      {FIELDS.map((f) => (
        <label key={f.key} className="flex flex-col gap-1 text-[12.5px] text-text-muted">
          {f.label}
          <input
            type="number"
            inputMode="decimal"
            step={f.step}
            min={f.min}
            max={f.max}
            value={text[f.key] ?? ""}
            placeholder={
              placeholders?.[f.key] != null ? String(placeholders[f.key]) : "server default"
            }
            onChange={(e) => setText((t) => ({ ...t, [f.key]: e.target.value }))}
            onBlur={() => commit(f.key)}
            onKeyDown={(e) => {
              if (e.key === "Enter") e.currentTarget.blur();
            }}
            className={fieldInput}
          />
        </label>
      ))}
    </div>
  );
}

/** A textarea that reports its text on blur, and resets when the saved `value` changes. */
export function CommitTextarea(props: {
  id?: string;
  value: string;
  onCommit: (text: string) => void;
  placeholder?: string;
  className?: string;
}) {
  return <CommitTextareaInner key={props.value} {...props} />;
}

function CommitTextareaInner({
  id,
  value,
  onCommit,
  placeholder,
  className,
}: {
  id?: string;
  value: string;
  onCommit: (text: string) => void;
  placeholder?: string;
  className?: string;
}) {
  const [text, setText] = useState(value);
  return (
    <textarea
      id={id}
      rows={5}
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => text !== value && onCommit(text)}
      placeholder={placeholder}
      className={className}
    />
  );
}

/** Per-chat system prompt and sampling. Before the chat exists, edits the draft. */
export function ChatSettingsPanel({ onClose }: { onClose: () => void }) {
  const chat = useThisChat((s) => s.chat);
  const draft = useThisChat((s) => s.draft);
  const update = useThisChat((s) => s.update);
  const maybeAllowed = useThisChat((s) => s.maybeAllowed);
  const { data: settings } = useSettings();
  const system = chat ? chat.system_prompt : draft.system_prompt;
  const params = chat ? chat.params : draft.params;
  const [err, setErr] = useState<string | null>(null);
  const promptId = useId();
  const allowed = chat?.allow_tools ?? [];
  const unsure = maybeAllowed.filter((t) => !allowed.includes(t));

  const save = async (patch: Parameters<typeof update>[0]) => {
    setErr(null);
    try {
      await update(patch);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const commitPrompt = (prompt: string) => {
    if (prompt === (system ?? "")) return;
    // Empty means "use the default"; a chat that wants no system prompt can't be told apart
    // from one that wants the default, so an empty box always inherits.
    void save({ system_prompt: prompt.trim() ? prompt : null });
  };

  return (
    // Same top-right corner as the "Chat options" menu (ChatView).
    <aside
      aria-label="Chat settings"
      className="absolute top-12.5 right-4 z-20 flex max-h-[calc(100%-72px)] w-[360px] max-w-[calc(100%-32px)] flex-col overflow-y-auto rounded-xl border border-border bg-surface p-4 shadow-[0_16px_48px_rgba(0,0,0,0.5)]"
    >
      <div className="flex items-center justify-between">
        <h2 className="text-[15px] font-semibold">Chat settings</h2>
        <button
          type="button"
          aria-label="Close chat settings"
          onClick={onClose}
          className="flex size-8 items-center justify-center rounded-lg text-text-muted hover:bg-surface-2"
        >
          <XIcon size={16} />
        </button>
      </div>
      <p className="mt-0.5 text-[12.5px] text-text-faint">
        For this chat only. Empty fields use the defaults from Settings.
      </p>

      <FolderField />

      <div className="mt-4 flex flex-col gap-1.5 text-[12.5px] text-text-muted">
        <span className="flex items-center justify-between">
          {/* Not around the button: a click on the words would press it. */}
          <label htmlFor={promptId}>System prompt</label>
          {system !== null && (
            <button
              type="button"
              onClick={() => void save({ system_prompt: null })}
              className="text-link hover:underline"
            >
              Use default
            </button>
          )}
        </span>
        <CommitTextarea
          id={promptId}
          value={system ?? ""}
          onCommit={commitPrompt}
          placeholder={settings?.system_prompt || "None. {date} becomes today's date."}
          className="resize-y rounded-lg border border-border bg-bg px-2.5 py-2 text-[13.5px] leading-relaxed text-text outline-none placeholder:text-text-faint focus:border-text-faint"
        />
      </div>

      <ChatSkills
        workDir={(chat ? chat.work_dir : draft.work_dir) ?? null}
        switches={(chat ? chat.skills : draft.skills) ?? {}}
        toolOff={
          settings?.tools_enabled.skill === false ||
          (chat ? chat.tools : draft.tools)?.skill === false
        }
        onChange={(skills) => void save({ skills })}
      />

      <h3 className="mt-4 mb-2 text-[12.5px] text-text-muted">Sampling</h3>
      <SamplingFields
        value={params}
        placeholders={settings?.params}
        onChange={(p) => void save({ params: p })}
      />
      {allowed.length + unsure.length > 0 && (
        <>
          <h3 className="mt-4 mb-1 flex items-center justify-between text-[12.5px] text-text-muted">
            Runs without asking in this chat
            <button
              type="button"
              onClick={() => void save({ allow_tools: null })}
              className="text-link hover:underline"
            >
              Ask again for all
            </button>
          </h3>
          <ul className="flex flex-wrap gap-1.5">
            {[...allowed, ...unsure].map((name) => (
              <li
                key={name}
                className="flex items-center gap-1 rounded-md border border-border py-0.5 pr-1 pl-2 font-mono text-[12px] text-text-soft"
              >
                {name}
                {unsure.includes(name) && (
                  <span
                    className="font-sans text-text-faint"
                    data-tip="The answer to “Always allow” was lost. Known once the call is over."
                  >
                    maybe
                  </span>
                )}
                <button
                  type="button"
                  aria-label={`Ask before running ${name}`}
                  data-tip="Ask before each run again"
                  onClick={() => void save({ ask_tools: [name] })}
                  className="flex size-5 items-center justify-center rounded text-text-faint hover:bg-surface-2 hover:text-text"
                >
                  <XIcon size={11} />
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      {err && <p className="mt-3 text-[12.5px] text-danger">{err}</p>}
    </aside>
  );
}
