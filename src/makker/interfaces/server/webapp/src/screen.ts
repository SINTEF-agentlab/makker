// What the page is shown on: a narrow window, a touch screen, and the height an
// on-screen keyboard leaves of it.

import { useSyncExternalStore } from "react";

const query = (media: string) => window.matchMedia?.(media);

/** Whether a finger is the pointer, and so keys most likely an on-screen keyboard's. */
export const isTouch = () => query("(hover: none) and (pointer: coarse)")?.matches ?? false;

/** What the keyboard here calls the key that goes with Enter. */
export const modKey = () => (/mac|iphone|ipad/i.test(navigator.platform) ? "⌘" : "Ctrl");

// Mirrors mobile.css: a window too narrow for a panel beside the chat, or a phone on
// its side. The panels lie over the chat there. A phone is told by its screen's short
// side, which iOS always calls the width: a keyboard makes a tablet's window as low.
export const NARROW =
  "(max-width: 760px), (pointer: coarse) and (max-device-width: 500px), (pointer: coarse) and (max-device-height: 500px)";

export const isNarrow = () => query(NARROW)?.matches ?? false;

/** Whether the side panel lies over the chat, and not beside it (layout.css). */
export const isOverlaid = () => isNarrow() || (query("(max-width: 1024px)")?.matches ?? false);

export const useNarrow = () =>
  useSyncExternalStore(
    (changed) => {
      const media = query(NARROW);
      media?.addEventListener("change", changed);
      return () => media?.removeEventListener("change", changed);
    },
    isNarrow,
  );

/** Keep the app within what an on-screen keyboard leaves of the window. Most
 *  browsers make the page shorter for it, which the app's height follows by itself;
 *  others lay the keyboard over the page. iOS also scrolls the page to the field,
 *  which leaves a gap above the keyboard: the app is no higher than the window.
 *  A phone on its side has a line or two left, which `data-low` (mobile.css) keeps
 *  for the field. */
export function fitToKeyboard(): () => void {
  const seen = window.visualViewport;
  if (!seen) return () => {};
  const root = document.documentElement;
  const fit = () => {
    // Zoomed in, the window shows a part of the page, and is moved over it.
    const zoomed = seen.scale > 1.01;
    if (!zoomed && window.scrollY > 0) window.scrollTo(0, 0);
    // Not `innerHeight`, which on iOS is what the keyboard leaves.
    if (!zoomed && root.clientHeight - seen.height > 100)
      root.style.setProperty("--app-h", `${seen.height}px`);
    else root.style.removeProperty("--app-h");
    root.toggleAttribute("data-low", !zoomed && seen.height < 200);
  };
  seen.addEventListener("resize", fit);
  seen.addEventListener("scroll", fit);
  window.addEventListener("scroll", fit);
  return () => {
    seen.removeEventListener("resize", fit);
    seen.removeEventListener("scroll", fit);
    window.removeEventListener("scroll", fit);
    root.style.removeProperty("--app-h");
    root.removeAttribute("data-low");
  };
}
