/** The model's task list (the todo_write tool), as the replies on a path keep it. */

import type { Msg } from "./store";

export type TodoStatus = "pending" | "in_progress" | "completed" | "cancelled";
export interface Todo {
  content: string;
  status: TodoStatus;
}

/** The list the model last sent on this path, or null if it never sent one. */
export function latestTodos(path: Msg[]): Todo[] | null {
  for (let i = path.length - 1; i >= 0; i--) {
    const rounds = path[i]!.rounds;
    for (let r = rounds.length - 1; r >= 0; r--) {
      const calls = rounds[r]!.calls;
      for (let c = calls.length - 1; c >= 0; c--) {
        const call = calls[c]!;
        const todos = call.meta?.todos;
        if (call.name === "todo_write" && call.ok !== false && Array.isArray(todos)) {
          return todos as Todo[];
        }
      }
    }
  }
  return null;
}

export const doneCount = (todos: Todo[]) => todos.filter((t) => t.status === "completed").length;

/** Whether every item is completed or cancelled. */
export const finished = (todos: Todo[]) =>
  todos.every((t) => t.status === "completed" || t.status === "cancelled");
