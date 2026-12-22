/**
 * What is open over the page. Only while it is open: one that is closing, because what was chosen in
 * it brought the page, has given the focus up.
 */
const OPEN_OVER_THE_PAGE = ["dialog", "alertdialog", "menu", "listbox"].map((role) => `[role="${role}"][data-open]`).join(", ");

/**
 * Moves focus to the page's h1 after a navigation, so a screen reader announces the new page
 * and the next Tab starts from its top. Left alone when focus sits in a `data-keep-focus`
 * region (a tab bar the operator is moving along), and in what was opened over the page while it
 * was loading: taken from there, a menu shuts by itself and the palette is deaf to its own Enter.
 */
export function focusPageTitle(): void {
  const active = document.activeElement;
  if (active instanceof HTMLElement && active !== document.body && active.closest(`[data-keep-focus], ${OPEN_OVER_THE_PAGE}`)) return;
  document.querySelector<HTMLElement>("main [data-page-title]")?.focus({ preventScroll: true });
}
