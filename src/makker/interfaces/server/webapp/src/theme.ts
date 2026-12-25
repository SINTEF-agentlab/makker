// Light, dark, or as the system is, remembered in this browser. index.html puts the
// choice on the page before the first paint; styles/tokens.css reads it from there.

import { readStored, writeStored } from "./storage";

const KEY = "makker.theme";

/** "light" or "dark"; "" follows the system. */
export const readTheme = (): string => readStored("local", KEY) ?? "";

export function setTheme(theme: string): void {
  writeStored("local", KEY, theme || null);
  if (theme) document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
}
