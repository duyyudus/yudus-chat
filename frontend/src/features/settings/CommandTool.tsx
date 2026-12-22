import { useQuery } from "@tanstack/react-query";
import { getCommandShells, type Settings } from "@/lib/api";
import { CommitNumber, field, fieldInput, Toggle } from "./controls";

/** run_command's options: asking, git without asking, the shell, and the time limit. */
export function CommandToolOptions({
  settings,
  save,
}: {
  settings: Settings;
  save: (patch: Partial<Settings>) => void;
}) {
  // Finding the shells runs them once, so it's only asked for here.
  const { data: shells } = useQuery({
    queryKey: ["command-shells"],
    queryFn: getCommandShells,
    staleTime: Infinity,
  });
  const opts = settings.run_command;
  const asks = (settings.tool_approval.run_command ?? "ask") === "ask";
  const windows = shells?.os.startsWith("Windows") ?? false;

  return (
    <div className="flex flex-col gap-3">
      <p className="rounded-lg border border-[#B4552F]/50 bg-[#B4552F]/10 px-3 py-2 text-[12.5px] leading-normal text-text-soft">
        Not a sandbox: commands run on this computer with your user&apos;s rights, in the
        chat&apos;s folder, with your environment minus the app&apos;s own variables and ones named
        like secrets (…KEY, …TOKEN, …PASSWORD). Undo doesn&apos;t cover what they change. Only chats
        that work in a folder get this tool. Keep &ldquo;Ask before each run&rdquo; on unless you
        trust every model you use.
      </p>
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <div className="text-[13.5px]">Ask before each run</div>
          <div className="text-[12.5px] text-text-faint">
            Shows the command with Run / Skip. A chat can allow it with &ldquo;Always allow in this
            chat&rdquo;.
          </div>
        </div>
        <Toggle
          label="Ask before each run of run_command"
          on={asks}
          onChange={(v) =>
            save({ tool_approval: { ...settings.tool_approval, run_command: v ? "ask" : "auto" } })
          }
        />
      </div>
      {asks && (
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0">
            <div className="text-[13.5px]">Run read-only git commands without asking</div>
            <div className="text-[12.5px] text-text-faint">
              Plain git status, diff, log, show and branch lists, when the repository is in the
              chat&apos;s folder and its settings can&apos;t start other programs. The model can
              read the repository&apos;s history this way. Anything else still asks.
            </div>
          </div>
          <div className="shrink-0">
            <Toggle
              label="Run read-only git commands without asking"
              on={opts.git_unasked ?? true}
              onChange={(v) => save({ run_command: { ...opts, git_unasked: v } })}
            />
          </div>
        </div>
      )}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_160px]">
        <label className={field}>
          Shell
          {windows ? (
            <select
              value={shells?.git_bash ? opts.shell : "auto"}
              onChange={(e) =>
                save({
                  run_command: {
                    ...opts,
                    shell: e.target.value as Settings["run_command"]["shell"],
                  },
                })
              }
              className={fieldInput}
            >
              <option value="auto">{shells?.auto ?? "PowerShell"}</option>
              <option value="git-bash" disabled={!shells?.git_bash}>
                {shells?.git_bash ? "Git Bash" : "Git Bash (not installed)"}
              </option>
            </select>
          ) : (
            <div className={`${fieldInput} flex items-center text-text-soft`}>
              {shells?.auto ?? "…"}
            </div>
          )}
        </label>
        <label className={field}>
          Time limit (seconds)
          <CommitNumber
            label="Time limit (seconds)"
            value={opts.timeout}
            min={1}
            max={600}
            onCommit={(v) => save({ run_command: { ...opts, timeout: v } })}
          />
        </label>
      </div>
      <div className="text-[12.5px] text-text-muted">
        {shells ? (
          <>
            Commands run in <span className="text-text-soft">{runsIn(shells, opts.shell)}</span> on{" "}
            {shells.os}, and the model is told so.{" "}
          </>
        ) : null}
        {windows &&
          "PowerShell 7 is used when it's installed, else Windows PowerShell 5.1. A model may ask for a longer limit for one command, up to 600 seconds."}
        {!windows && "A model may ask for a longer limit for one command, up to 600 seconds."}
      </div>
    </div>
  );
}

function runsIn(shells: { auto: string; git_bash: string | null }, choice: string): string {
  return choice === "git-bash" && shells.git_bash ? shells.git_bash : shells.auto;
}
