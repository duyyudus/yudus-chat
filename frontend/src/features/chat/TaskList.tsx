/** The model's task list (the todo_write tool): its items, its card in a reply, and the
 * panel above the message box. */

import { useState } from "react";
import { ChecklistIcon, ChevronDownIcon } from "@/components/icons";
import type { Msg } from "./store";
import { doneCount, finished, latestTodos, type Todo, type TodoStatus } from "./todos";
import { card, row } from "./toolCard";

const MARK: Record<TodoStatus, string> = {
  completed: "✓",
  in_progress: "●",
  pending: "○",
  cancelled: "✕",
};

export function TodoItems({ todos }: { todos: Todo[] }) {
  return (
    <ul className="flex flex-col gap-1 text-[13px]">
      {todos.map((t, i) => (
        <li key={i} className="flex items-baseline gap-2.5">
          <span
            aria-label={t.status.replace("_", " ")}
            className={`w-3 shrink-0 text-center text-[11px] ${
              t.status === "completed"
                ? "text-online"
                : t.status === "in_progress"
                  ? "text-accent"
                  : "text-text-faint"
            }`}
          >
            {MARK[t.status]}
          </span>
          <span
            className={
              t.status === "in_progress"
                ? "font-medium text-text"
                : t.status === "pending"
                  ? "text-text-soft"
                  : "text-text-faint line-through"
            }
          >
            {t.content}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** A reply's task list as its last update left it, once, between the tool calls and the answer. */
export function TodoCard({ todos }: { todos: Todo[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={card}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <ChecklistIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">Task list</span>
        <span className="min-w-0 truncate text-text-muted">
          {doneCount(todos)} of {todos.length} done
        </span>
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`ml-auto shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div className="px-3.5 pb-3">
          <TodoItems todos={todos} />
        </div>
      )}
    </div>
  );
}

/**
 * The latest task list on the path, pinned above the message box while any of it is left to
 * do. One line (the step in progress) until opened.
 */
export function TaskPanel({ path }: { path: Msg[] }) {
  const [open, setOpen] = useState(false);
  const todos = latestTodos(path);
  if (!todos || todos.length === 0 || finished(todos)) return null;
  const current = todos.find((t) => t.status === "in_progress");
  return (
    <div className="pointer-events-auto mx-auto mb-2 max-w-(--chat-width) overflow-hidden rounded-xl border border-border bg-surface text-[13px] shadow-[0_8px_24px_rgba(0,0,0,0.25)]">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex w-full items-center gap-2.5 px-3.5 py-2 text-left hover:bg-surface-2/50"
      >
        <ChecklistIcon size={15} className="shrink-0 text-accent" />
        <span className="shrink-0 text-text-soft">Tasks</span>
        <span className="shrink-0 text-text-faint">
          {doneCount(todos)} of {todos.length} done
        </span>
        {!open && current && (
          <span className="min-w-0 truncate text-text-muted">· {current.content}</span>
        )}
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`ml-auto shrink-0 text-text-muted ${open ? "" : "rotate-180"}`}
        />
      </button>
      {open && (
        <div className="max-h-56 overflow-auto px-3.5 pb-2.5">
          <TodoItems todos={todos} />
        </div>
      )}
    </div>
  );
}
