/**
 * Focus the message box from anywhere (Shift+Esc, after closing a dialog…): the chat's, or the
 * side chat's when `from` is inside its popup.
 */
export function focusComposer(from?: Element) {
  const root = from?.closest("[data-side]") ?? document;
  root.querySelector<HTMLTextAreaElement>("textarea[data-composer]")?.focus();
}

/** Focus the chat's message box with the caret after its text, in view. */
export function focusComposerEnd() {
  focusComposer();
  const box = document.activeElement;
  if (!(box instanceof HTMLTextAreaElement)) return;
  box.setSelectionRange(box.value.length, box.value.length);
  box.scrollTop = box.scrollHeight;
}
