import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useUi } from "@/app/ui";
import { PencilIcon, TrashIcon } from "@/components/icons";
import { deleteSkill, getSkills, type Settings } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { btn, Toggle } from "./controls";
import { SkillEditor } from "./SkillEditor";
import { SkillInstaller } from "./SkillInstaller";
import { refreshSkills } from "./skills";

const iconBtn =
  "flex size-7 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 hover:text-text";

function EditDelete({ name, dir, onEdit }: { name: string; dir: string; onEdit: () => void }) {
  const askConfirm = useUi((s) => s.askConfirm);
  return (
    <>
      <button
        type="button"
        aria-label={`Edit ${name}`}
        data-tip="Edit"
        className={iconBtn}
        onClick={onEdit}
      >
        <PencilIcon size={14} />
      </button>
      <button
        type="button"
        aria-label={`Delete ${name}`}
        data-tip="Delete"
        className={iconBtn}
        onClick={() =>
          askConfirm({
            title: `Delete the skill ${name}?`,
            body: `Its folder (${dir}) is deleted with every file in it. This can't be undone.`,
            confirmLabel: "Delete",
            danger: true,
            onConfirm: () => deleteSkill(dir).then(refreshSkills),
          })
        }
      >
        <TrashIcon size={14} />
      </button>
    </>
  );
}

/** The app's skills: each with a switch, to edit, delete, make and install; and the folders
 * that couldn't be used. */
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
  // The folder of the skill being edited; null in the editor makes a new one.
  const [editing, setEditing] = useState<{ dir: string | null } | null>(null);
  const [installing, setInstalling] = useState(false);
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
        and description and loads a skill when a request fits it; you can also pick one by typing{" "}
        <span className="font-mono">/</span> in the message box. The skills here are for every chat
        and live in the folder below. The switches here are the default; a chat can change them in
        its settings. A chat with a folder also uses that folder&apos;s skills, in{" "}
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
      {data && (
        <div className="flex gap-2">
          <button type="button" className={btn} onClick={() => setEditing({ dir: null })}>
            New skill
          </button>
          <button type="button" className={btn} onClick={() => setInstalling(true)}>
            Install…
          </button>
        </div>
      )}
      {error && <p className="text-[12.5px] text-danger">{error.message}</p>}
      {data && data.skills.length === 0 && (
        <p className="text-[12.5px] text-text-faint">No skills in this folder yet.</p>
      )}
      {data?.skills.map((s) => (
        <div key={s.dir} className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="font-mono text-[13px]">{s.name}</div>
            <div className="text-[12.5px] leading-normal text-text-faint">{s.description}</div>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <EditDelete name={s.name} dir={s.dir} onEdit={() => setEditing({ dir: s.dir })} />
            <Toggle
              label={`Use the skill ${s.name}`}
              on={!off.has(s.name)}
              onChange={(v) => setOn(s.name, v)}
            />
          </div>
        </div>
      ))}
      {data?.problems.map((p) => {
        const dir = p.folder.split(/[\\/]/).pop()!;
        return (
          <div key={p.folder} className="flex items-start justify-between gap-4">
            <div className="min-w-0 text-[12.5px] leading-normal">
              <span className="font-mono text-text-soft">{dir}</span>{" "}
              <span className="text-danger">{p.message}</span>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <EditDelete name={dir} dir={dir} onEdit={() => setEditing({ dir })} />
            </div>
          </div>
        );
      })}
      {editing && <SkillEditor dir={editing.dir} onClose={() => setEditing(null)} />}
      {installing && <SkillInstaller onClose={() => setInstalling(false)} />}
    </div>
  );
}
