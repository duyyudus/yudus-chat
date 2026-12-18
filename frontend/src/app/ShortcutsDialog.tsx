import { Modal, buttonSecondary } from "@/components/Dialog";
import { SHORTCUTS } from "./shortcuts";
import { useUi } from "./ui";

export function Keys({ keys }: { keys: string[] }) {
  return (
    <span className="flex shrink-0 items-center gap-1">
      {keys.map((k) => (
        <kbd
          key={k}
          className="min-w-[24px] rounded-md border border-border bg-bg px-1.5 py-0.5 text-center font-sans text-[11.5px] text-text-soft"
        >
          {k}
        </kbd>
      ))}
    </span>
  );
}

export function ShortcutsDialog() {
  const open = useUi((s) => s.shortcutsOpen);
  const setOpen = useUi((s) => s.setShortcutsOpen);
  if (!open) return null;
  return (
    <Modal onClose={() => setOpen(false)} labelledBy="shortcuts-title" width={460}>
      <h2 id="shortcuts-title" className="text-[17px] font-semibold">
        Keyboard shortcuts
      </h2>
      <ul className="mt-4 flex flex-col">
        {SHORTCUTS.map((s) => (
          <li
            key={s.label}
            className="flex items-center justify-between gap-4 border-b border-surface-2 py-2 text-[13.5px] last:border-0"
          >
            <span className="text-text-soft">{s.label}</span>
            <Keys keys={s.keys} />
          </li>
        ))}
      </ul>
      <div className="mt-5 flex justify-end">
        <button type="button" className={buttonSecondary} onClick={() => setOpen(false)}>
          Close
        </button>
      </div>
    </Modal>
  );
}
