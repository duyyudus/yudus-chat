import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { getSkills, type Settings } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { btn, Toggle } from "./controls";

/** The app's skills: where they live, each with a switch, and folders that couldn't be used. */
export function SkillsList({
  settings,
  save,
}: {
  settings: Settings;
  save: (patch: Partial<Settings>) => void;
}) {
  const { data, error, refetch, isFetching } = useQuery({
    queryKey: ["skills"],
    queryFn: getSkills,
  });
  const [copied, setCopied] = useState(false);
  const off = new Set(settings.skills_off);

  const setOn = (name: string, on: boolean) => {
    const next = new Set(off);
    if (on) next.delete(name);
    else next.add(name);
    save({ skills_off: [...next].sort() });
  };

  return (
    <div className="flex flex-col gap-3">
      <p className="text-[12.5px] leading-normal text-text-muted">
        A skill is a folder with a <span className="font-mono">SKILL.md</span>: front matter with
        its <span className="font-mono">name</span> and{" "}
        <span className="font-mono">description</span>, then instructions. The model sees each name
        and description and loads a skill when a request fits it. Put skills for every chat in the
        folder below. The switches here are the default; a chat can change them in its settings. A
        chat with a folder also uses that folder&apos;s skills, in{" "}
        <span className="font-mono">.agents/skills</span>,{" "}
        <span className="font-mono">.claude/skills</span> or{" "}
        <span className="font-mono">.opencode/skills</span>.
      </p>
      {data && (
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0 font-mono text-[12px] break-all text-text-soft select-text">
            {data.folder}
          </div>
          <div className="flex shrink-0 gap-2">
            <button
              type="button"
              className={btn}
              onClick={() =>
                void copyText(data.folder).then(() => {
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                })
              }
            >
              {copied ? "Copied" : "Copy path"}
            </button>
            <button
              type="button"
              className={btn}
              disabled={isFetching}
              onClick={() => void refetch()}
            >
              {isFetching ? "Looking…" : "Look again"}
            </button>
          </div>
        </div>
      )}
      {error && <p className="text-[12.5px] text-danger">{error.message}</p>}
      {data && data.skills.length === 0 && (
        <p className="text-[12.5px] text-text-faint">No skills in this folder yet.</p>
      )}
      {data?.skills.map((s) => (
        <div key={s.name} className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="font-mono text-[13px]">{s.name}</div>
            <div className="text-[12.5px] leading-normal text-text-faint">{s.description}</div>
          </div>
          <div className="shrink-0">
            <Toggle
              label={`Use the skill ${s.name}`}
              on={!off.has(s.name)}
              onChange={(v) => setOn(s.name, v)}
            />
          </div>
        </div>
      ))}
      {data?.problems.map((p) => (
        <div key={p.folder} className="text-[12.5px] leading-normal">
          <span className="font-mono text-text-soft">{p.folder.split(/[\\/]/).pop()}</span>{" "}
          <span className="text-danger">{p.message}</span>
        </div>
      ))}
    </div>
  );
}
