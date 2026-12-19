import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { getSearchKeys, putSearchKeys, type SearchKeys } from "@/lib/api";
import { btn, field, input } from "./controls";

const SERVICES: [keyof SearchKeys, string][] = [
  ["exa", "Exa"],
  ["tavily", "Tavily"],
];
const searchKeysKey = ["search-keys"] as const;

/** Keys for the paid search services. The backend only says which are set, never the keys. */
export function SearchKeyFields() {
  const client = useQueryClient();
  const { data, error } = useQuery({
    queryKey: searchKeysKey,
    queryFn: getSearchKeys,
    staleTime: Infinity,
  });
  const [err, setErr] = useState<string | null>(null);

  const save = async (patch: Partial<Record<keyof SearchKeys, string>>) => {
    setErr(null);
    try {
      client.setQueryData(searchKeysKey, await putSearchKeys(patch));
      return true;
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      return false;
    }
  };

  return (
    <>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {SERVICES.map(([id, name]) => (
          <KeyField
            key={id}
            label={`${name} API key (optional)`}
            isSet={data?.[id] ?? false}
            onSave={(key) => save({ [id]: key })}
          />
        ))}
      </div>
      {(err ?? error) && <p className="text-sm text-danger">{err ?? error?.message}</p>}
    </>
  );
}

function KeyField({
  label,
  isSet,
  onSave,
}: {
  label: string;
  isSet: boolean;
  onSave: (key: string) => Promise<boolean>;
}) {
  const [text, setText] = useState("");
  const commit = async () => {
    if (text.trim() && (await onSave(text.trim()))) setText("");
  };
  return (
    <div className={field}>
      {label}
      <div className="flex items-center gap-2">
        <input
          aria-label={label}
          className={input}
          type="password"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onBlur={() => void commit()}
          onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          placeholder={isSet ? "•••••••• saved" : "none"}
          autoComplete="off"
        />
        {isSet && (
          <button type="button" className={btn} onClick={() => void onSave("")}>
            Clear
          </button>
        )}
      </div>
    </div>
  );
}
