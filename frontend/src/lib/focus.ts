/**
 * Focus the message box from anywhere (Shift+Esc, after closing a dialog…): the chat's, or the
 * side chat's when `from` is inside its popup.
 */
export function focusComposer(from?: Element) {
  const root = from?.closest("[data-side]") ?? document;
  root.querySelector<HTMLTextAreaElement>("textarea[data-composer]")?.focus();
}
