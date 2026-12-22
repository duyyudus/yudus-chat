import { useQuery } from "@tanstack/react-query";
import { Toggle } from "@/features/settings/controls";
import { getAvailableSkills, type ToolSwitches } from "@/lib/api";

/** The skills this chat can use, each with a switch. Untouched ones follow Settings. */
export function ChatSkills({
  workDir,
  switches,
  toolOff,
  onChange,
}: {
  workDir: string | null;
  switches: ToolSwitches;
  /** The skill tool itself is off, so no skill is used whatever the switches say. */
  toolOff: boolean;
  onChange: (switches: ToolSwitches | null) => void;
}) {
  const { data, error } = useQuery({
    queryKey: ["chat-skills", workDir],
    queryFn: () => getAvailableSkills(workDir),
    // Skills are files: look again each time the panel opens.
    staleTime: 0,
  });
  if (error) return <p className="mt-4 text-[12.5px] text-danger">{error.message}</p>;
  if (!data?.length) return null;
  const changed = data.some((s) => s.name in switches);

  return (
    <section aria-label="Skills in this chat">
      <h3 className="mt-4 mb-1.5 flex items-center justify-between text-[12.5px] text-text-muted">
        Skills
        {changed && (
          <button
            type="button"
            onClick={() => onChange(null)}
            className="text-link hover:underline"
          >
            Use defaults
          </button>
        )}
      </h3>
      {toolOff && (
        <p className="mb-1.5 text-[12.5px] text-text-faint">
          The skill tool is off, so this chat uses no skills. Turn it on under Tools.
        </p>
      )}
      <ul className={`flex flex-col gap-2 ${toolOff ? "opacity-50" : ""}`}>
        {data.map((s) => (
          <li key={s.name} className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="font-mono text-[12.5px] break-words">
                {s.name}
                {s.source === "folder" && (
                  <span className="ml-2 font-sans text-[11.5px] text-text-faint">this folder</span>
                )}
              </div>
              <div title={s.description} className="line-clamp-2 text-[12px] text-text-faint">
                {s.description}
              </div>
            </div>
            <div className="shrink-0">
              <Toggle
                label={`Use ${s.name} in this chat`}
                on={switches[s.name] ?? s.on}
                onChange={(on) => onChange({ ...switches, [s.name]: on })}
              />
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
