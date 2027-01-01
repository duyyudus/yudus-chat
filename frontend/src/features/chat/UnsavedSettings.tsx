import { useThisChat } from "./store";

/** Settings that couldn't be saved. They are shown as chosen. */
export function UnsavedSettings({ className = "" }: { className?: string }) {
  return (
    <>
      <UnsavedPermission className={className} />
      <Unsaved className={className} />
    </>
  );
}

function UnsavedPermission({ className }: { className: string }) {
  const error = useThisChat((s) => s.permissionErr);
  const drop = useThisChat((s) => s.dropPermissionErr);
  if (!error) return null;
  return (
    <p role="alert" className={`flex gap-3 text-[12.5px] text-danger ${className}`}>
      <span>{error} Check it in the Tools menu.</span>
      <button type="button" onClick={drop} className="text-link hover:underline">
        Dismiss
      </button>
    </p>
  );
}

function Unsaved({ className }: { className: string }) {
  const unsaved = useThisChat((s) => s.unsaved);
  const retry = useThisChat((s) => s.retrySettings);
  if (!unsaved?.error) return null;
  const link = "text-link hover:underline disabled:opacity-40";
  return (
    <p role="alert" className={`flex gap-3 text-[12.5px] text-danger ${className}`}>
      <span>Chat settings not saved: {unsaved.error}. Messages are sent once they are.</span>
      <button type="button" disabled={unsaved.saving} onClick={() => retry()} className={link}>
        Retry
      </button>
      <button type="button" disabled={unsaved.saving} onClick={() => retry(true)} className={link}>
        Discard
      </button>
    </p>
  );
}
