import { useEffect, useState } from "react";
import { getHealth, type Health } from "@/lib/api";

type BackendState =
  { kind: "checking" } | { kind: "ok"; health: Health } | { kind: "down"; error: string };

export function App() {
  const [backend, setBackend] = useState<BackendState>({ kind: "checking" });

  useEffect(() => {
    const ctrl = new AbortController();
    getHealth(ctrl.signal)
      .then((health) => setBackend({ kind: "ok", health }))
      .catch((e: unknown) => {
        if (!ctrl.signal.aborted) setBackend({ kind: "down", error: String(e) });
      });
    return () => ctrl.abort();
  }, []);

  return (
    <div className="flex h-full">
      <aside className="hidden w-64 shrink-0 bg-sidebar p-3 md:block">
        <div className="px-2 py-1.5 text-sm font-semibold">Yudus Chat</div>
      </aside>
      <main className="flex flex-1 flex-col items-center justify-center gap-4 px-6">
        <h1 className="font-serif text-3xl">What can I help with?</h1>
        <p className="flex items-center gap-2 text-sm text-text-faint">
          <span
            className={
              "size-2 rounded-full " +
              (backend.kind === "ok"
                ? "bg-emerald-500"
                : backend.kind === "down"
                  ? "bg-red-500"
                  : "bg-text-faint")
            }
          />
          {backend.kind === "ok" && `Backend v${backend.health.version} connected`}
          {backend.kind === "checking" && "Connecting to backend…"}
          {backend.kind === "down" && `Backend unreachable: ${backend.error}`}
        </p>
      </main>
    </div>
  );
}
