/**
 * Install skills from a Git repository or a zip. The backend downloads it and adds nothing; here
 * every file can be read, and only the chosen skills are added, exactly as they were shown.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Modal, buttonPrimary, buttonSecondary } from "@/components/Dialog";
import { UploadIcon } from "@/components/icons";
import {
  forgetSkills,
  getFoundFile,
  installSkills,
  lookForSkills,
  lookInZip,
  type FoundSkill,
  type FoundSkills,
} from "@/lib/api";
import { formatBytes } from "@/lib/files";
import { field, input } from "./controls";
import { refreshSkills } from "./skills";

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function SkillInstaller({ onClose }: { onClose: () => void }) {
  const [found, setFound] = useState<FoundSkills | null>(null);
  const close = () => {
    if (found) void forgetSkills(found.id).catch(() => {});
    onClose();
  };
  return (
    <Modal onClose={close} labelledBy="install-title" width={found ? 900 : 520}>
      {found ? (
        <Review key={found.id} found={found} onBack={() => setFound(null)} onClose={close} />
      ) : (
        <Look onFound={setFound} onClose={close} />
      )}
    </Modal>
  );
}

function Look({
  onFound,
  onClose,
}: {
  onFound: (found: FoundSkills) => void;
  onClose: () => void;
}) {
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const pick = useRef<HTMLInputElement>(null);
  // Closed while it was downloading: the answer is dropped.
  const gone = useRef(false);
  useEffect(() => {
    gone.current = false;
    return () => {
      gone.current = true;
    };
  }, []);

  const run = async (look: () => Promise<FoundSkills>) => {
    setBusy(true);
    setErr(null);
    try {
      const found = await look();
      if (gone.current) void forgetSkills(found.id).catch(() => {});
      else onFound(found);
    } catch (e) {
      setErr(message(e));
      setBusy(false);
    }
  };

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (address.trim() && !busy) void run(() => lookForSkills(address.trim()));
      }}
    >
      <h2 id="install-title" className="text-[17px] font-semibold">
        Install skills
      </h2>
      <label className={field}>
        Address of a repository, a folder in one, or a zip
        <input
          autoFocus
          value={address}
          onChange={(e) => setAddress(e.target.value)}
          placeholder="https://github.com/owner/name"
          spellCheck={false}
          className={input}
        />
      </label>
      <p className="text-[12.5px] leading-normal text-text-faint">
        GitHub, GitLab and Codeberg, public repositories only. You can read every file before
        anything is added.
      </p>
      {err && (
        <p role="alert" className="text-[13px] text-danger">
          {err}
        </p>
      )}
      <div className="flex items-center justify-end gap-2">
        <input
          ref={pick}
          type="file"
          accept=".zip,application/zip"
          hidden
          aria-label="Zip file"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) void run(() => lookInZip(file));
          }}
        />
        <button
          type="button"
          disabled={busy}
          onClick={() => pick.current?.click()}
          className={`${buttonSecondary} mr-auto flex items-center gap-1.5`}
        >
          <UploadIcon size={14} /> Choose a zip…
        </button>
        <button type="button" className={buttonSecondary} onClick={onClose}>
          Cancel
        </button>
        <button type="submit" className={buttonPrimary} disabled={busy || !address.trim()}>
          {busy ? "Looking…" : "Look"}
        </button>
      </div>
    </form>
  );
}

function Review({
  found,
  onBack,
  onClose,
}: {
  found: FoundSkills;
  onBack: () => void;
  onClose: () => void;
}) {
  const many = found.skills.length > 1;
  const [current, setCurrent] = useState(found.skills[0]!);
  const [chosen, setChosen] = useState<Set<string>>(
    () => new Set(many ? [] : found.skills.filter((s) => !s.problem).map((s) => s.path)),
  );
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const replaced = found.skills.filter((s) => chosen.has(s.path) && s.replaces).map((s) => s.name);

  const add = async () => {
    setBusy(true);
    setErr(null);
    try {
      await installSkills(found.id, [...chosen]);
      refreshSkills();
      onClose();
    } catch (e) {
      setErr(message(e));
      setBusy(false);
    }
  };

  return (
    <div className="flex max-h-[calc(100vh-5rem)] flex-col gap-3">
      <h2 id="install-title" className="text-[17px] font-semibold">
        {many ? `${found.skills.length} skills found` : "Skill found"}
      </h2>
      <p className="text-[12.5px] leading-normal text-text-muted">
        The model follows what a skill says and may run its scripts, so read a skill before you add
        it.
      </p>
      <div className="flex min-h-0 gap-4">
        {many && (
          <ul
            aria-label="Skills found"
            className="flex w-[230px] shrink-0 flex-col gap-0.5 overflow-y-auto"
          >
            {found.skills.map((s) => (
              <li
                key={s.path}
                className={`flex items-center gap-2 rounded-lg px-2 ${s === current ? "bg-surface-2" : ""}`}
              >
                <input
                  type="checkbox"
                  aria-label={`Add ${s.name}`}
                  disabled={!!s.problem}
                  checked={chosen.has(s.path)}
                  onChange={(e) => {
                    const next = new Set(chosen);
                    if (e.target.checked) next.add(s.path);
                    else next.delete(s.path);
                    setChosen(next);
                    setCurrent(s);
                  }}
                  className="size-4 shrink-0 accent-accent"
                />
                <button
                  type="button"
                  aria-current={s === current}
                  onClick={() => setCurrent(s)}
                  className={`min-w-0 flex-1 truncate py-1.5 text-left font-mono text-[12.5px] ${s.problem ? "text-text-faint" : ""}`}
                >
                  {s.name}
                </button>
              </li>
            ))}
          </ul>
        )}
        <FoundDetails key={current.path} id={found.id} skill={current} />
      </div>
      {replaced.length > 0 && (
        <p className="text-[12.5px] text-warn">
          You already have {replaced.join(", ")}. Adding replaces{" "}
          {replaced.length > 1 ? "them" : "it"}, with any changes you made.
        </p>
      )}
      {err && (
        <p role="alert" className="text-[13px] text-danger">
          {err}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <button type="button" className={`${buttonSecondary} mr-auto`} onClick={onBack}>
          Back
        </button>
        <button type="button" className={buttonSecondary} onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          className={buttonPrimary}
          disabled={busy || chosen.size === 0}
          onClick={() => void add()}
        >
          {chosen.size > 1 ? `Add ${chosen.size} skills` : "Add skill"}
        </button>
      </div>
    </div>
  );
}

function FoundDetails({ id, skill }: { id: string; skill: FoundSkill }) {
  const [file, setFile] = useState(
    () => (skill.files.find((f) => f.path === "SKILL.md") ?? skill.files[0])?.path ?? null,
  );
  const { data, error } = useQuery({
    queryKey: ["found-file", id, skill.path, file],
    queryFn: () => getFoundFile(id, skill.path, file!),
    enabled: file !== null,
    staleTime: Infinity,
    retry: false,
  });
  return (
    <section aria-label={skill.name} className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
      <div>
        <span className="font-mono text-[13px]">{skill.name}</span>
        <p className="mt-0.5 line-clamp-3 text-[12.5px] leading-normal text-text-muted">
          {skill.description}
        </p>
      </div>
      {skill.problem && <p className="text-[12.5px] text-danger">{skill.problem}</p>}
      {skill.notes.map((n) => (
        <p key={n} className="text-[12.5px] text-warn">
          {n}
        </p>
      ))}
      {file !== null && (
        <>
          <label className="flex items-center gap-2 text-[12.5px] text-text-muted">
            <span className="shrink-0">
              {skill.files.length === 1 ? "1 file" : `${skill.files.length} files`}
            </span>
            <select
              aria-label="File"
              value={file}
              onChange={(e) => setFile(e.target.value)}
              className="h-8 min-w-0 flex-1 rounded-lg border border-border bg-bg px-2 font-mono text-[12.5px] text-text outline-none"
            >
              {skill.files.map((f) => (
                <option key={f.path} value={f.path}>
                  {f.path} ({formatBytes(f.size)})
                </option>
              ))}
            </select>
          </label>
          <pre
            tabIndex={0}
            className="h-[44vh] overflow-auto rounded-lg border border-border bg-bg p-3 font-mono text-[12px] leading-normal break-words whitespace-pre-wrap text-text-soft select-text"
          >
            {error ? error.message : data ? (data.text ?? data.note) : "Loading…"}
          </pre>
        </>
      )}
    </section>
  );
}
