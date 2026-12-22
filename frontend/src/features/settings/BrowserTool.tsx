import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { GlobeIcon } from "@/components/icons";
import { apiDelete, apiGet, type Settings, type ToolInfo } from "@/lib/api";
import { Toggle } from "./controls";

interface BrowserInfo {
  /** The program used, or null if there is none. */
  found: string | null;
  has_data: boolean;
}

/** The browser tools, as one card: on or off, asking, and deleting what the browser keeps. */
export function BrowserToolsCard({
  tools,
  settings,
  save,
}: {
  tools: ToolInfo[];
  settings: Settings;
  save: (patch: Partial<Settings>) => void;
}) {
  const client = useQueryClient();
  const { data: info } = useQuery({
    queryKey: ["browser"],
    queryFn: () => apiGet<BrowserInfo>("/browser"),
    staleTime: 0,
  });
  const [note, setNote] = useState<string | null>(null);
  if (tools.length === 0) return null;
  const on = tools.some((t) => t.available);
  const asks = (settings.tool_approval.browser_act ?? "ask") === "ask";
  const clear = async () => {
    try {
      await apiDelete("/browser/data");
      setNote("Deleted.");
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    }
    void client.invalidateQueries({ queryKey: ["browser"] });
  };
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border bg-card px-4 py-3.5">
      <div className="flex items-start gap-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-[9px] bg-surface">
          <GlobeIcon size={17} className="text-accent" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[14.5px] font-semibold">Browser</div>
          <div className="mt-0.5 text-[13px] leading-normal text-text-muted">
            {tools.map((t) => t.name).join(", ")}: the model opens web pages, clicks and fills in
            forms in a browser you see beside the chat and can use too. It runs your installed
            Chrome or Edge with a profile of its own, apart from your own browser. Blocks private
            and loopback addresses, and saves no downloads.
          </div>
          {info && !info.found && (
            <div className="mt-1 text-[13px] text-danger">
              No Chrome or Edge was found on this computer, so the model isn&apos;t given these
              tools.
            </div>
          )}
        </div>
        <Toggle
          label="Enable the browser tools"
          on={on}
          onChange={(v) =>
            save({
              tools_enabled: {
                ...settings.tools_enabled,
                ...Object.fromEntries(tools.map((t) => [t.name, v])),
              },
            })
          }
        />
      </div>
      {on && (
        <>
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <div className="text-[13.5px]">Ask before clicking and typing</div>
              <div className="text-[12.5px] text-text-faint">
                Opening pages, following links and scrolling never ask. Passwords, card numbers and
                codes are never typed by the model: you do that in the pane.
              </div>
            </div>
            <div className="shrink-0">
              <Toggle
                label="Ask before clicking and typing"
                on={asks}
                onChange={(v) =>
                  save({
                    tool_approval: { ...settings.tool_approval, browser_act: v ? "ask" : "auto" },
                  })
                }
              />
            </div>
          </div>
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <div className="text-[13.5px]">Sign-ins and cookies</div>
              <div className="text-[12.5px] text-text-faint">
                Kept for all chats, except temporary ones. Deleting them closes the browser and
                signs it out everywhere.{note && ` ${note}`}
              </div>
            </div>
            <button
              type="button"
              disabled={!info?.has_data}
              onClick={() => void clear()}
              className="h-8 shrink-0 rounded-lg border border-border px-3 text-[13px] text-text-soft hover:bg-surface-2 disabled:opacity-50"
            >
              Delete
            </button>
          </div>
        </>
      )}
    </div>
  );
}
