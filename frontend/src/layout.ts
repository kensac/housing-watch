// Page layout shared by pages that fill the viewport instead of scrolling as a whole.

// From sm up, a list page (or the tracker's board) fills the viewport and its table scrolls inside it, so the header row stays in view;
// on a phone the page scrolls as a whole.
export const FILL = { base: 'auto', sm: 'calc(100dvh - var(--app-shell-header-offset, 0rem) - 2 * var(--app-shell-padding))' }
