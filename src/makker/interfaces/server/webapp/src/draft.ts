// What the message box holds: the text typed in it, and the long texts pasted into
// it. A long paste is kept beside the text, so the box stays readable, and joins the
// message when it is sent.

import { readStored, writeStored } from "./storage";

export interface Draft {
  text: string;
  pastes: string[];
}

export const NO_DRAFT: Draft = { text: "", pastes: [] };

const lines = (text: string) => text.split("\n").length;

/** Whether pasted text is kept beside the message instead of in it. */
export const isLongPaste = (text: string) => lines(text) > 30 || text.length > 4000;

/** Whether a sent message shows folded in the chat. */
export const isLongMessage = (text: string) => lines(text) > 16 || text.length > 1400;

/** How long a text is, in the unit that says more. */
export function sizeOf(text: string): string {
  const n = lines(text);
  return n > 1 ? `${n.toLocaleString("en")} lines` : `${text.length.toLocaleString("en")} characters`;
}

/** Pasted text as it goes into a message: without the blank lines around it, but
 *  with the first line's indent. */
export const cleanPaste = (text: string) =>
  text.replace(/\r\n?/g, "\n").replace(/^(?:[^\S\n]*\n)+/, "").trimEnd();

/** The message a draft is sent as: what was typed, then what was pasted. */
export const messageOf = ({ text, pastes }: Draft) => [text.trim(), ...pastes].filter(Boolean).join("\n\n");

/** A sent message as a draft again: those of `pastes` it holds beside the rest. */
export function draftOf(message: string, pastes: string[]): Draft {
  let text = message;
  const own: string[] = [];
  // The longest first: a log pasted twice as it grew holds the shorter one.
  for (const paste of [...new Set(pastes)].sort((a, b) => b.length - a.length)) {
    const at = text.indexOf(paste);
    if (at < 0) continue;
    own.push(paste);
    text = [text.slice(0, at).trimEnd(), text.slice(at + paste.length).trimStart()].filter(Boolean).join("\n\n");
  }
  return { text, pastes: own.sort((a, b) => message.indexOf(a) - message.indexOf(b)) };
}

// What the server takes in one message: uvicorn's limit, less the message's envelope.
const MOST_BYTES = 16 * 1024 * 1024 - 1024;

/** The size in MB of a text too large to send, which would close the connection. */
export function tooLarge(text: string): number | null {
  const bytes = new Blob([JSON.stringify(text)]).size;
  return bytes > MOST_BYTES ? Math.ceil(bytes / (1024 * 1024)) : null;
}

/** `pastes` without those of `others`, each taken out once. */
export function withoutPastes(pastes: string[], others: string[]): string[] {
  const left = [...pastes];
  for (const paste of others) {
    const at = left.indexOf(paste);
    if (at >= 0) left.splice(at, 1);
  }
  return left;
}

// The draft outlives a reload of the page (an update makes one).
const KEY = "makker.draft";

export function readDraft(): Draft {
  try {
    const { text, pastes } = JSON.parse(readStored("session", KEY) ?? "");
    if (typeof text === "string" && Array.isArray(pastes)) return { text, pastes };
  } catch {
    // None, or not one this version wrote.
  }
  return NO_DRAFT;
}

export function writeDraft(draft: Draft): void {
  writeStored("session", KEY, messageOf(draft) ? JSON.stringify(draft) : null);
}
