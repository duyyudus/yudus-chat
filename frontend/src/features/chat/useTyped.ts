import { useState } from "react";

/** What is typed into a field, until it is committed on blur. A saved `value` that comes meanwhile
 *  doesn't replace it. */
export function useTyped(value: string, commit: (text: string) => void) {
  const [now, setNow] = useState({ text: value, value, dirty: false });
  if (now.value !== value) setNow({ ...now, value, text: now.dirty ? now.text : value });
  /** Back to the saved value. */
  const reset = () => setNow({ text: value, value, dirty: false });
  const props = {
    value: now.text,
    onChange: (e: { target: { value: string } }) =>
      setNow((n) => ({ ...n, text: e.target.value, dirty: true })),
    onBlur: () => {
      if (!now.dirty) return;
      setNow((n) => ({ ...n, dirty: false }));
      commit(now.text);
    },
  };
  return { props, reset };
}
