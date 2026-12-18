import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { getPythonEnv, setupPythonEnv, type Settings } from "@/lib/api";
import { btn, CommitNumber, field, fieldInput, Toggle } from "./controls";

const envKey = ["python-env"] as const;

/** run_python's options: asking, time limit, and its own venv with extra packages. */
export function PythonToolOptions({
  settings,
  save,
}: {
  settings: Settings;
  save: (patch: Partial<Settings>) => void;
}) {
  const qc = useQueryClient();
  const { data: env } = useQuery({ queryKey: envKey, queryFn: getPythonEnv });
  const [packages, setPackages] = useState(settings.run_python.packages);
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<{ ok: boolean; text: string } | null>(null);
  const asks = (settings.tool_approval.run_python ?? "ask") === "ask";

  const setup = async () => {
    setBusy(true);
    setLog(null);
    try {
      const res = await setupPythonEnv(packages);
      qc.setQueryData(envKey, res);
      setLog({ ok: res.ok ?? true, text: res.log || "Done." });
    } catch (e) {
      setLog({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <p className="rounded-lg border border-[#B4552F]/50 bg-[#B4552F]/10 px-3 py-2 text-[12.5px] leading-normal text-text-soft">
        Not a sandbox: code runs on this computer with your user&apos;s rights, in its own Python
        environment and a temporary folder, without the app&apos;s environment variables. Keep
        &ldquo;Ask before each run&rdquo; on unless you trust every model you use.
      </p>
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <div className="text-[13.5px]">Ask before each run</div>
          <div className="text-[12.5px] text-text-faint">
            Shows the code with Run / Skip. A chat can allow it with &ldquo;Always allow in this
            chat&rdquo;.
          </div>
        </div>
        <Toggle
          label="Ask before each run of run_python"
          on={asks}
          onChange={(v) =>
            save({ tool_approval: { ...settings.tool_approval, run_python: v ? "ask" : "auto" } })
          }
        />
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[160px_1fr]">
        <label className={field}>
          Time limit (seconds)
          <CommitNumber
            label="Time limit (seconds)"
            value={settings.run_python.timeout}
            min={1}
            max={600}
            onCommit={(v) => save({ run_python: { ...settings.run_python, timeout: v } })}
          />
        </label>
        <label className={field}>
          Extra packages (standard library only if empty)
          <div className="flex gap-2">
            <input
              value={packages}
              onChange={(e) => setPackages(e.target.value)}
              placeholder="numpy pandas sympy"
              spellCheck={false}
              className={`${fieldInput} font-mono`}
            />
            <button
              type="button"
              onClick={() => void setup()}
              disabled={busy}
              className={`${btn} h-[38px] shrink-0`}
            >
              {busy ? "Installing…" : env?.exists ? "Install" : "Set up"}
            </button>
          </div>
        </label>
      </div>
      <div className="text-[12px] break-all text-text-faint">
        {env?.exists
          ? `Environment: Python ${env.version ?? "?"} in ${env.path}`
          : "The environment is created on first use (or with Set up)."}
      </div>
      {log && (
        <pre
          className={`max-h-48 overflow-auto rounded-lg bg-sidebar p-3 font-mono text-[11.5px] whitespace-pre-wrap ${
            log.ok ? "text-text-soft" : "text-danger"
          }`}
        >
          {log.text}
        </pre>
      )}
    </div>
  );
}
