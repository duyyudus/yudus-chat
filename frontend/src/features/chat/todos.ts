/** The model's task list (the todo_write tool), as the replies on a path keep it. */

import { isPending, type Msg, type ToolCall } from "./store";

export type TodoStatus = "pending" | "in_progress" | "completed" | "cancelled";
export interface Todo {
  content: string;
  status: TodoStatus;
}

/** The list a call sent, or null if it isn't a todo_write call that worked. */
function todosOf(call: ToolCall): Todo[] | null {
  const todos = call.meta?.todos;
  return call.name === "todo_write" && call.ok !== false && Array.isArray(todos)
    ? (todos as Todo[])
    : null;
}

/** The list the model last sent on this path, or null if it never sent one. */
export function latestTodos(path: Msg[]): Todo[] | null {
  for (let i = path.length - 1; i >= 0; i--) {
    const rounds = path[i]!.rounds;
    for (let r = rounds.length - 1; r >= 0; r--) {
      const calls = rounds[r]!.calls;
      for (let c = calls.length - 1; c >= 0; c--) {
        const todos = todosOf(calls[c]!);
        if (todos) return todos;
      }
    }
  }
  return null;
}

/**
 * The lists of a reply, each as its last update left it. An update takes the place of the list
 * before it, unless that one was finished and they share no items: then it's a new list.
 * Clearing a list after the work keeps it.
 */
export function replyTodos(m: Msg): Todo[][] {
  const out: Todo[][] = [];
  for (const todos of m.rounds.flatMap((r) => r.calls).map(todosOf)) {
    if (!todos || todos.length === 0) continue;
    const last = out.at(-1);
    const items = new Set(last?.map((t) => t.content));
    if (last && !(finished(last) && !todos.some((t) => items.has(t.content)))) out.pop();
    out.push(todos);
  }
  return out;
}

/**
 * Whether a call has no card among the tool calls: the reply shows its list once, after them.
 * One that failed, was cut off or asks has a card like any other.
 */
export const inTaskList = (call: ToolCall) =>
  call.name === "todo_write" &&
  (isPending(call) ? call.status !== "needs_approval" : todosOf(call) !== null);

export const doneCount = (todos: Todo[]) => todos.filter((t) => t.status === "completed").length;

/** Whether every item is completed or cancelled. */
export const finished = (todos: Todo[]) =>
  todos.every((t) => t.status === "completed" || t.status === "cancelled");
