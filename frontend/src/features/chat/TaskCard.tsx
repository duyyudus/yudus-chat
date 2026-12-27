/** A helper agent the model sent to find something out (the task tool): what it did, its report. */

import { useMemo, useState } from "react";
import { ChevronDownIcon, SearchIcon } from "@/components/icons";
import { Markdown } from "@/components/Markdown";
import { collectSources } from "@/lib/citations";
import type { ToolCall } from "./store";
import { arg, card, row, smallLabel } from "./toolCard";
import { ApprovalBar, Status } from "./ToolCards";

interface Step {
  name: string;
  target: string;
  /** Missing while the call runs. */
  ok?: boolean;
  summary?: string;
}

const VERB: Record<string, string> = {
  list_files: "List",
  read_file: "Read",
  search_files: "Search",
  run_command: "Run",
  web_search: "Search the web for",
  fetch_page: "Read",
  calculate: "Calculate",
};

export function TaskCard({ call }: { call: ToolCall }) {
  const [open, setOpen] = useState(false);
  const steps = (call.meta?.steps as Step[] | undefined) ?? [];
  const report = (call.meta?.report as string | undefined) ?? "";
  const prompt = arg(call, "prompt") || arg(call, "task");
  const sources = useMemo(() => collectSources([{ calls: [call] }]), [call]);
  const saveTo = arg(call, "save_to");
  const waiting = call.status === "needs_approval";
  const running = call.status === "running" || call.status === "queued";
  const last = steps[steps.length - 1];
  const about =
    running && last
      ? `${VERB[last.name] ?? last.name} ${last.target}`
      : arg(call, "description") || prompt.split("\n")[0];
  return (
    <div className={`${card} ${waiting ? "border-accent/60" : ""}`}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={`${row} hover:bg-surface/40`}
      >
        <SearchIcon size={16} className="shrink-0 text-accent" />
        <span className="shrink-0">
          {waiting ? "Wants to send a helper" : running ? "A helper is looking" : "Sent a helper"}
        </span>
        <span className="min-w-0 truncate text-text-muted">{about}</span>
        <Status call={call} />
        <ChevronDownIcon
          size={12}
          strokeWidth={2.4}
          className={`shrink-0 text-text-muted ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <div className="flex flex-col gap-3 px-3.5 pb-3">
          <div>
            <div className={smallLabel}>Asked to</div>
            <p className="max-h-60 overflow-auto break-words whitespace-pre-wrap text-text-soft">
              {prompt}
            </p>
          </div>
          {steps.length > 0 && (
            <div>
              <div className={smallLabel}>Steps</div>
              <ol className="max-h-60 overflow-auto text-[12.5px] text-text-soft">
                {steps.map((s, i) => (
                  <li key={i} className="flex items-baseline gap-2 py-0.5">
                    <span className="shrink-0">{VERB[s.name] ?? s.name}</span>
                    <span className="min-w-0 truncate font-mono text-text-muted">{s.target}</span>
                    <span
                      className={`ml-auto shrink-0 pl-2 text-xs ${s.ok === false ? "text-danger" : "text-text-faint"}`}
                    >
                      {s.summary ?? "…"}
                    </span>
                  </li>
                ))}
              </ol>
            </div>
          )}
          {report && (
            <div>
              <div className={smallLabel}>Report</div>
              <div className="reply max-h-96 overflow-auto text-[13.5px]">
                <Markdown sources={sources}>{report}</Markdown>
              </div>
            </div>
          )}
        </div>
      )}
      <ApprovalBar
        call={call}
        what="a helper"
        question={
          saveTo
            ? `Send a helper and save its report as ${saveTo}?${call.meta?.replaces ? " This replaces the file that is there." : ""}`
            : undefined
        }
      />
    </div>
  );
}
