import { useEffect, useId, useRef, useState } from "react";
import { CheckIcon, ChevronDownIcon, XIcon } from "@/components/icons";
import type { ModelInfo } from "@/lib/api";
import { formatTokens } from "@/lib/models";
import { input } from "./controls";

/** Names of models: typed, or picked from the ones the server lists. None: all of them. */
export function ModelField({
  value,
  onChange,
  onOpen,
  models,
  message,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  onOpen?: () => void;
  models: ModelInfo[];
  /** Shown in place of an empty list. */
  message: string;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  // The text found a model that was then picked, so it isn't a name still to be added.
  const [used, setUsed] = useState(false);
  // -1: none, so Enter adds the name that was typed.
  const [active, setActive] = useState(-1);
  const inputRef = useRef<HTMLInputElement>(null);
  const activeRef = useRef<HTMLLIElement>(null);
  useEffect(() => {
    // In braces: newer browsers return a promise, which React would take for a cleanup.
    activeRef.current?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const typed = text.trim();
  const pending = typed !== "" && !used;
  // A form with it isn't sent without the name that is still in the field.
  useEffect(() => {
    inputRef.current?.setCustomValidity(
      pending ? "Press Enter to add this model, or clear the field." : "",
    );
  }, [pending]);

  const shown = open ? models.filter((m) => m.id.toLowerCase().includes(typed.toLowerCase())) : [];

  const show = () => {
    if (!open) onOpen?.();
    setOpen(true);
    setActive(-1);
  };
  const close = (clear: boolean) => {
    setOpen(false);
    if (clear) {
      setText("");
      setUsed(false);
    }
  };
  const toggle = (name: string) => {
    onChange(value.includes(name) ? value.filter((v) => v !== name) : [...value, name]);
    setUsed(true);
  };
  const addTyped = () => {
    if (!value.includes(typed)) onChange([...value, typed]);
    close(true);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) return show();
      const next = active + (e.key === "ArrowDown" ? 1 : -1);
      setActive(Math.max(-1, Math.min(shown.length - 1, next)));
    } else if (e.key === "Enter") {
      const at = shown[active];
      if (!at && !typed) return close(true); // sends the form, if it is in one
      e.preventDefault();
      if (at) toggle(at.id);
      else if (pending) addTyped();
      else close(true);
    } else if (e.key === "Escape" && open) {
      e.stopPropagation();
      close(used);
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-1.5 sm:col-span-2">
      <label htmlFor={id} className="text-xs text-text-muted">
        Models (optional)
      </label>
      <div className="relative">
        <input
          id={id}
          ref={inputRef}
          role="combobox"
          aria-expanded={open}
          aria-controls={`${id}-list`}
          aria-autocomplete="list"
          aria-activedescendant={open && active >= 0 ? `${id}-${active}` : undefined}
          autoComplete="off"
          spellCheck={false}
          className={`${input} pr-9`}
          value={text}
          maxLength={300}
          placeholder={
            value.length > 0 ? "Add a model" : "All models. Type a name or pick from the list."
          }
          onChange={(e) => {
            setText(e.target.value);
            setUsed(false);
            show();
          }}
          onKeyDown={onKeyDown}
          onBlur={() => {
            // A whole name is meant to be added; part of one may only have been a search.
            if (pending && models.some((m) => m.id === typed)) addTyped();
            else close(used);
          }}
        />
        <button
          type="button"
          tabIndex={-1}
          aria-label="Show the server's models"
          // The field keeps the focus: leaving it closes the list.
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            inputRef.current?.focus();
            if (open) close(used);
            else show();
          }}
          className="absolute inset-y-0 right-0 flex w-9 items-center justify-center text-text-muted hover:text-text"
        >
          <ChevronDownIcon size={14} />
        </button>
        {open && (
          <ul
            id={`${id}-list`}
            role="listbox"
            aria-label="The server's models"
            aria-multiselectable="true"
            onMouseDown={(e) => e.preventDefault()}
            className="absolute top-[42px] right-0 left-0 z-20 max-h-[280px] overflow-y-auto rounded-xl border border-border bg-surface p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.45)]"
          >
            {shown.map((m, i) => (
              <li
                key={m.id}
                id={`${id}-${i}`}
                ref={i === active ? activeRef : undefined}
                role="option"
                aria-selected={value.includes(m.id)}
                onClick={() => toggle(m.id)}
                className={`flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-1.5 text-[13px] hover:bg-surface-2 ${i === active ? "bg-surface-2" : ""}`}
              >
                <span className="flex w-3.5 shrink-0 text-accent">
                  {value.includes(m.id) && <CheckIcon size={14} />}
                </span>
                <span className="min-w-0 flex-1 break-words">{m.id}</span>
                {m.context_len && (
                  <span className="shrink-0 text-[11.5px] text-text-muted">
                    {formatTokens(m.context_len)}
                  </span>
                )}
              </li>
            ))}
            {shown.length === 0 && (
              <li role="presentation" className="px-2.5 py-2 text-[13px] text-text-faint">
                {models.length > 0 ? "No models match." : message}
                {typed && " Press Enter to add the name as typed."}
              </li>
            )}
          </ul>
        )}
      </div>
      {pending && !open && (
        <p className="text-[12px] text-warn">Not added yet: press Enter in the field to add it.</p>
      )}
      {value.length > 0 && (
        <ul aria-label="Chosen models" className="flex flex-wrap gap-1.5">
          {value.map((name) => (
            <li
              key={name}
              className="flex max-w-full items-center gap-1 rounded-md bg-surface py-1 pr-1 pl-2 font-mono text-[11.5px] text-text-muted"
            >
              <span className="min-w-0 break-words">{name}</span>
              <button
                type="button"
                aria-label={`Remove ${name}`}
                onClick={() => onChange(value.filter((v) => v !== name))}
                className="flex size-4 shrink-0 items-center justify-center rounded text-text-faint hover:bg-surface-2 hover:text-text"
              >
                <XIcon size={11} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
