import { useEffect, useState } from "react";
import { Modal, buttonDanger, buttonSecondary } from "@/components/Dialog";
import { ApiError, getUndoPlan, type UndoPlan } from "@/lib/api";
import { useChatStore } from "./store";

const ACTION = {
  restore: "Put back",
  delete: "Delete: the reply made it",
  unchanged: "As it was already",
} as const;

/**
 * Asks before undoing a reply's file changes. Shows the later replies that are undone with it
 * (they changed the same files) and what happens to each file. If a file changes while this is
 * open, nothing is undone: it shows the new state and asks again.
 */
export function UndoDialog({
  chatId,
  messageId,
  onClose,
}: {
  chatId: string;
  messageId: string;
  onClose: () => void;
}) {
  const { undo } = useChatStore().getState();
  const [plan, setPlan] = useState<UndoPlan | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [changed, setChanged] = useState(false);
  const [keep, setKeep] = useState(true);

  useEffect(() => {
    let live = true;
    getUndoPlan(chatId, messageId).then(
      (p) => live && setPlan(p),
      (e: unknown) => live && setErr(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
  }, [chatId, messageId]);

  const loses = !!plan?.files.some((f) => f.keeps > 0);

  const confirm = async () => {
    if (!plan) return;
    setBusy(true);
    setErr(null);
    try {
      await undo(messageId, plan.token, keep && loses);
      onClose();
    } catch (e) {
      const why = e instanceof Error ? e.message : String(e);
      const conflict = e instanceof ApiError && e.status === 409;
      setChanged(false);
      try {
        // Also after other errors: some of the files may be back.
        const next = await getUndoPlan(chatId, messageId);
        const other = next.token !== plan.token;
        setChanged(conflict && other);
        setPlan(next);
        // The same plan still holds, so it was something else (a reply being written).
        if (!conflict || !other) setErr(why);
      } catch (again) {
        if (again instanceof ApiError) setPlan(null);
        // After another error, "nothing to undo" only means that the files are back.
        setErr(again instanceof ApiError && conflict ? again.message : why);
      }
      setBusy(false);
    }
  };

  const later = plan ? plan.replies.slice(1) : [];
  return (
    <Modal onClose={() => !busy && onClose()} labelledBy="undo-title" width={520}>
      <h2 id="undo-title" className="text-[17px] font-semibold">
        {!plan && err
          ? "Can't undo"
          : later.length > 0
            ? `Undo the file changes of ${later.length + 1} replies?`
            : "Undo this reply's file changes?"}
      </h2>
      {!plan && !err && <p className="mt-3 text-[13.5px] text-text-muted">Looking…</p>}
      {plan && (
        <div className="mt-3 flex flex-col gap-4 text-[13.5px]">
          {later.length > 0 && (
            <div>
              <p className="text-text-muted">
                Later replies changed the same files, so they are undone too:
              </p>
              <ul className="mt-1.5 flex flex-col gap-1">
                {plan.replies.map((r, i) => (
                  <li key={r.id} className="truncate text-text-soft">
                    {i === 0 ? "This reply" : "Then"}
                    {r.prompt ? <span className="text-text-muted">, to “{r.prompt}”</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <ul className="flex max-h-64 flex-col gap-1.5 overflow-auto rounded-lg bg-sidebar px-3 py-2.5">
            {plan.files.map((f) => (
              <li key={f.path}>
                <div className="flex items-baseline gap-3">
                  <span className="min-w-0 truncate font-mono text-[12.5px]">{f.path}</span>
                  <span className="ml-auto shrink-0 text-[12.5px] text-text-muted">
                    {ACTION[f.action]}
                  </span>
                </div>
                {(f.keeps > 0 || (f.changed_since && f.action !== "unchanged")) && (
                  <div className="text-[12.5px] text-danger">
                    {f.action === "unchanged"
                      ? "Also changed outside this chat in between. That version will be lost."
                      : "Also changed outside this chat. That change will be undone too."}
                  </div>
                )}
              </li>
            ))}
          </ul>
          {loses && (
            <label className="flex items-start gap-2 text-text-soft">
              <input
                type="checkbox"
                checked={keep}
                onChange={(e) => setKeep(e.target.checked)}
                className="mt-1"
              />
              Keep a copy of each version changed outside this chat, with “(before undo)” in the
              name
            </label>
          )}
          <p className="text-[12.5px] text-text-faint">
            Only changes made with the file tools are undone, not what Python snippets changed. Undo
            itself can't be undone.
          </p>
        </div>
      )}
      {changed && plan && (
        <p role="alert" className="mt-3 text-[13px] text-danger">
          A file changed while this was open, so nothing was undone. This is how it is now.
        </p>
      )}
      {err && <p className="mt-3 text-[13px] text-danger">{err}</p>}
      <div className="mt-6 flex justify-end gap-2">
        <button type="button" className={buttonSecondary} onClick={onClose} disabled={busy}>
          Cancel
        </button>
        <button
          type="button"
          className={buttonDanger}
          onClick={() => void confirm()}
          disabled={busy || !plan}
        >
          Undo
        </button>
      </div>
    </Modal>
  );
}
