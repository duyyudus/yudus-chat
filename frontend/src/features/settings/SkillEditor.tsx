import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Modal, buttonDanger, buttonPrimary, buttonSecondary } from "@/components/Dialog";
import { createSkill, getSkill, saveSkill, type SkillFields } from "@/lib/api";
import { field, fieldInput } from "./controls";
import { refreshSkills } from "./skills";

const area =
  "w-full resize-none rounded-lg border border-border bg-bg px-3 py-2 text-text outline-none placeholder:text-text-faint focus:border-text-faint";

/** Make a skill, or edit one of the app's (`dir`, its folder's name). */
export function SkillEditor({ dir, onClose }: { dir: string | null; onClose: () => void }) {
  const { data, error } = useQuery({
    queryKey: ["skill", dir],
    queryFn: () => getSkill(dir!),
    enabled: dir !== null,
    // The file may have been changed outside the app: always start from what it says now.
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  if (dir === null) return <Form onClose={onClose} />;
  if (data) return <Form from={data} onClose={onClose} />;
  return (
    <Modal onClose={onClose} labelledBy="skill-title">
      <h2 id="skill-title" className="text-[17px] font-semibold">
        Edit skill
      </h2>
      <p className={`mt-3 text-[13.5px] ${error ? "text-danger" : "text-text-muted"}`}>
        {error ? error.message : "Loading…"}
      </p>
    </Modal>
  );
}

function Form({ from, onClose }: { from?: SkillFields; onClose: () => void }) {
  const start = {
    name: from?.name ?? "",
    description: from?.description ?? "",
    instructions: from?.instructions ?? "",
  };
  const [first] = useState(start);
  const [v, setV] = useState(start);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  const changed =
    v.name !== first.name ||
    v.description !== first.description ||
    v.instructions !== first.instructions;

  const close = () => {
    if (busy) return;
    if (changed && !leaving) setLeaving(true);
    else onClose();
  };
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      if (from) await saveSkill(from.dir, { ...v, version: from.version });
      else await createSkill(v);
      refreshSkills();
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <Modal onClose={close} labelledBy="skill-title" width={720}>
      <form
        className="flex max-h-[calc(100vh-5rem)] flex-col gap-3.5 overflow-y-auto"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <h2 id="skill-title" className="text-[17px] font-semibold">
          {from ? "Edit skill" : "New skill"}
        </h2>
        {from?.problem && <p className="text-[12.5px] text-warn">{from.problem}</p>}
        <label className={field}>
          Name
          <input
            autoFocus={!from}
            value={v.name}
            onChange={(e) => setV({ ...v, name: e.target.value })}
            placeholder="release-notes"
            spellCheck={false}
            className={`${fieldInput} font-mono placeholder:text-text-faint`}
          />
        </label>
        <label className={field}>
          Description: what it does and when to use it. The model chooses skills by this.
          <textarea
            rows={2}
            value={v.description}
            maxLength={1024}
            onChange={(e) => setV({ ...v, description: e.target.value })}
            placeholder="Writes release notes from a list of changes. Use when asked for release notes or a changelog."
            className={`${area} text-[13.5px]`}
          />
        </label>
        <label className={field}>
          Instructions
          <textarea
            value={v.instructions}
            onChange={(e) => setV({ ...v, instructions: e.target.value })}
            placeholder={
              "# Release notes\n\n1. Group the changes into New, Improved and Fixed.\n2. …"
            }
            className={`${area} h-[38vh] min-h-[120px] font-mono text-[13px] leading-normal`}
          />
        </label>
        {err && (
          <p role="alert" className="text-[13px] text-danger">
            {err}
          </p>
        )}
        <div className="flex items-center justify-end gap-2">
          {leaving ? (
            <>
              <span role="alert" className="mr-auto text-[13px] text-text-soft">
                Close without saving your changes?
              </span>
              <button type="button" className={buttonSecondary} onClick={() => setLeaving(false)}>
                Keep editing
              </button>
              <button type="button" className={buttonDanger} onClick={onClose}>
                Don&apos;t save
              </button>
            </>
          ) : (
            <>
              <button type="button" className={buttonSecondary} onClick={close} disabled={busy}>
                Cancel
              </button>
              <button
                type="submit"
                className={buttonPrimary}
                disabled={busy || !v.name.trim() || !v.description.trim()}
              >
                {from ? "Save" : "Create"}
              </button>
            </>
          )}
        </div>
      </form>
    </Modal>
  );
}
