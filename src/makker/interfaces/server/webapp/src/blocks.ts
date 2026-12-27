// A long reply in parts that render by themselves. While a reply streams in, only
// its last part changes: the ones before it are parsed once instead of on every
// frame. The parts together render as the whole text does, so a cut is made only
// where a new block starts whatever comes before it: after a blank line, at text
// that is not indented and is no list item.

import { fenceEnd, lineEnd, prefixEnd } from "./math";

// A part this long is worth rendering by itself.
const ENOUGH = 500;
const LIST_ITEM = /^(?:[-*+]|\d{1,9}[.)])(?:\s|$)/;
// What reaches past a blank line: the address or note a `[name]: …` line gives a
// reference anywhere in the text, and raw HTML.
const REACHES_ON = /^[ \t>*+\-\d.)]*(?:\[[^\]\n]+\]:|<(?:script|pre|style|textarea|[!?]))/im;

export function splitBlocks(md: string, enough = ENOUGH): string[] {
  if (md.length < enough || REACHES_ON.test(md)) return [md];
  const parts: string[] = [];
  let start = 0;
  let afterBlank = false;
  for (let at = 0; at < md.length; ) {
    const line = md.slice(at, lineEnd(md, at));
    if (afterBlank && at - start >= enough && /^\S/.test(line) && !LIST_ITEM.test(line)) {
      parts.push(md.slice(start, at));
      start = at;
    }
    const fence = fenceEnd(md, prefixEnd(md, at));
    afterBlank = line.trim() === "";
    at = (fence === -1 ? at + line.length : fence) + 1;
  }
  parts.push(md.slice(start));
  return parts;
}
