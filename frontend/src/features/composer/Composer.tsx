import { useEffect, useRef, useState } from "react";
import { ArrowUpIcon, StopIcon } from "@/components/icons";

interface Props {
  placeholder: string;
  streaming: boolean;
  disabled?: boolean;
  disabledReason?: string;
  /** Temporary chat: dashed accent border. */
  temporary?: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  autoFocus?: boolean;
}

const MAX_HEIGHT = 240;

export function Composer({
  placeholder,
  streaming,
  disabled,
  disabledReason,
  temporary,
  onSend,
  onStop,
  autoFocus,
}: Props) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);

  // Grow with the text, up to MAX_HEIGHT, then scroll.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
  }, [text]);

  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus]);

  const canSend = !disabled && !streaming && text.trim().length > 0;

  const submit = () => {
    if (!canSend) return;
    onSend(text);
    setText("");
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className={`mx-auto w-full max-w-[760px] rounded-[20px] border bg-surface pt-3 pr-3 pb-2.5 pl-4 shadow-[0_6px_24px_rgba(0,0,0,0.25)] ${
        temporary ? "border-dashed border-accent/70" : "border-border"
      }`}
    >
      <textarea
        ref={ref}
        rows={2}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          }
        }}
        placeholder={placeholder}
        aria-label="Message"
        className="block w-full resize-none bg-transparent text-[15px] leading-normal text-text outline-none placeholder:text-text-faint"
      />
      <div className="mt-1.5 flex items-center gap-2">
        {disabledReason && <span className="text-xs text-text-faint">{disabledReason}</span>}
        {streaming ? (
          <button
            type="button"
            onClick={onStop}
            aria-label="Stop generating"
            title="Stop"
            className="ml-auto flex size-9 items-center justify-center rounded-[10px] bg-text text-bg hover:opacity-90"
          >
            <StopIcon />
          </button>
        ) : (
          <button
            type="submit"
            disabled={!canSend}
            aria-label="Send"
            title="Send (Enter)"
            className="ml-auto flex size-9 items-center justify-center rounded-[10px] bg-accent text-white hover:brightness-110 disabled:opacity-40"
          >
            <ArrowUpIcon size={16} />
          </button>
        )}
      </div>
    </form>
  );
}
