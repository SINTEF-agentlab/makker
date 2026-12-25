// Math in model output. Models write $…$, $$…$$, \(…\) and \[…\]; remark-math reads
// only dollars, and markdown escapes eat the backslash forms. `normalizeMath` turns
// all four into the one form remark-math reads with its single-dollar math off,
// $$…$$, so a $ that is not math (a price, a shell or Julia variable) stays text.
// A single-dollar pair counts as math by pandoc's rule: no space just inside either
// dollar and no digit right after the closing one, so "$5 and $10" stays prose.
// Code spans and fenced code are copied untouched. Math alone on its line becomes a
// display block; elsewhere it stays inline.

import katex from "katex";

// What may open a line before its content: indentation, quote marks, list markers.
const PREFIX = /(?:[ \t]*(?:>|[-*+](?=[ \t])|\d{1,9}[.)](?=[ \t])))*[ \t]*/y;
const FENCE = /(`{3,}|~{3,}|\$\$)(.*)/y;
const BLANK_LINE = /\n[ \t]*\n/y;
const NOT_CLOSED = -1;
const OPEN_AT_END = -2;

export function prefixEnd(md: string, at: number): number {
  PREFIX.lastIndex = at;
  PREFIX.exec(md);
  return PREFIX.lastIndex;
}

/** Whether a blank line, which ends a paragraph, starts at the newline at `at`. */
function blankLineAt(md: string, at: number): boolean {
  BLANK_LINE.lastIndex = at;
  return BLANK_LINE.test(md);
}

export function lineEnd(md: string, at: number): number {
  const nl = md.indexOf("\n", at);
  return nl === -1 ? md.length : nl;
}

/** End of a fenced code block or bare $$ block opening at `at`, or -1. */
export function fenceEnd(md: string, at: number): number {
  FENCE.lastIndex = at;
  const m = FENCE.exec(md);
  if (!m) return -1;
  const [, mark, rest] = m;
  if (mark === "$$" ? rest.trim() !== "" : mark[0] === "`" && rest.includes("`")) return -1;
  let line = lineEnd(md, at) + 1;
  while (line <= md.length) {
    const end = lineEnd(md, line);
    const body = md.slice(prefixEnd(md, line), end).trimEnd();
    if (body.length >= mark.length && [...body].every((c) => c === mark[0])) return end;
    line = end + 1;
  }
  return md.length;
}

/** Where `close` ends the math opened before `from`: its index, or NOT_CLOSED when a
 *  blank line (or, for `oneLine`, a line end) comes first, or OPEN_AT_END. */
function findClose(md: string, from: number, close: string, oneLine = false): number {
  for (let j = from; j < md.length; j++) {
    if (md.startsWith(close, j)) return j;
    if (md[j] === "\\") j++;
    else if (md[j] === "\n" && (oneLine || blankLineAt(md, j))) return NOT_CLOSED;
  }
  return OPEN_AT_END;
}

/** End of the code span whose backticks start at `at`; just past them when unclosed. */
function codeSpanEnd(md: string, at: number): number {
  let run = at;
  while (md[run] === "`") run++;
  for (let j = run; j < md.length; ) {
    if (md[j] === "`") {
      const start = j;
      while (md[j] === "`") j++;
      if (j - start === run - at) return j;
    } else if (md[j] === "\n" && blankLineAt(md, j)) {
      break;
    } else {
      j++;
    }
  }
  return run;
}

function inlineMath(tex: string): string {
  return `$$${tex.replace(/\n/g, " ")}$$`;
}

export function normalizeMath(md: string): string {
  if (!/[$\\]/.test(md)) return md;
  const out: string[] = [];
  let copied = 0;
  const emit = (from: number, to: number, text: string) => {
    out.push(md.slice(copied, from), text);
    copied = to;
  };

  // $$…$$ or \[…\] opening at `i`: a block when alone on its line(s), else inline.
  // Unclosed at the end of the text (still streaming), it opens a block to the end.
  const display = (i: number, close: string): number => {
    const begin = md.lastIndexOf("\n", i - 1) + 1;
    const ownLine = prefixEnd(md, begin) === i;
    const end = findClose(md, i + 2, close);
    if (end === NOT_CLOSED || (end === OPEN_AT_END && !ownLine)) {
      if (close === "$$") emit(i, i + 2, "\\$\\$");
      return i + 2;
    }
    const tex = md.slice(i + 2, end === OPEN_AT_END ? md.length : end);
    const after = end === OPEN_AT_END ? md.length : end + close.length;
    if (!ownLine || md.slice(after, lineEnd(md, after)).trim()) {
      emit(i, after, inlineMath(tex));
      return after;
    }
    const indent = md.slice(begin, i).replace(/[-*+]|\d+[.)]/g, (m) => " ".repeat(m.length));
    const closing = end === OPEN_AT_END ? "" : `\n${indent}$$`;
    emit(i, after, `$$\n${indent}${tex.trim()}${closing}`);
    return after;
  };

  let i = 0;
  while (i < md.length) {
    if (i === 0 || md[i - 1] === "\n") {
      const end = fenceEnd(md, prefixEnd(md, i));
      if (end !== -1) {
        i = end;
        continue;
      }
    }
    const c = md[i];
    if (c === "`") {
      i = codeSpanEnd(md, i);
    } else if (c === "\\") {
      const next = md[i + 1];
      if (next === "[") {
        i = display(i, "\\]");
      } else if (next === "(") {
        const end = findClose(md, i + 2, "\\)");
        if (end >= 0) emit(i, end + 2, inlineMath(md.slice(i + 2, end)));
        i = end >= 0 ? end + 2 : i + 2;
      } else {
        i += 2;
      }
    } else if (c === "$" && md[i + 1] === "$") {
      i = display(i, "$$");
    } else if (c === "$") {
      const end = /\S/.test(md[i + 1] ?? "") ? findClose(md, i + 1, "$", true) : NOT_CLOSED;
      const ok = end > i + 1 && /\S/.test(md[end - 1]) && !/[\d$]/.test(md[end + 1] ?? "");
      if (ok) emit(i, end + 1, inlineMath(md.slice(i + 1, end)));
      i = ok ? end + 1 : i + 1;
    } else {
      i++;
    }
  }
  out.push(md.slice(copied));
  return out.join("");
}

// KaTeX output by source, so a formula renders once however often the thread does
// while a reply streams in. `ok` is false when the source does not parse; `html`
// then shows it with what failed greyed out.
const cache = new Map<string, { html: string; ok: boolean }>();

export function renderTex(tex: string, display: boolean): { html: string; ok: boolean } {
  const key = (display ? "D" : "I") + tex;
  let hit = cache.get(key);
  if (!hit) {
    const options = { displayMode: display, strict: false, maxSize: 20, errorColor: "var(--muted)" };
    try {
      hit = { html: katex.renderToString(tex, { ...options, throwOnError: true }), ok: true };
    } catch {
      hit = { html: katex.renderToString(tex, { ...options, throwOnError: false }), ok: false };
    }
    if (cache.size > 500) cache.clear();
    cache.set(key, hit);
  }
  return hit;
}
