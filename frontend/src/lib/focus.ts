/** Focus the message box from anywhere (Shift+Esc, after closing a dialog…). */
export function focusComposer() {
  document.querySelector<HTMLTextAreaElement>("textarea[data-composer]")?.focus();
}
