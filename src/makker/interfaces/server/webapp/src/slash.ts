// The commands typed into the message box, and the skills a message calls up there.

import type { SkillInfo, SkillsListing } from "./api";

export interface SlashCommand {
  name: string;
  hint?: string;
  desc: string;
}

export const SLASH_COMMANDS: SlashCommand[] = [
  { name: "/help", desc: "show available commands" },
  { name: "/clear", desc: "clear the visible conversation" },
  { name: "/new", desc: "start a new chat" },
  { name: "/copy", desc: "copy the last assistant message" },
  { name: "/context", desc: "show what fills the context and how close compaction is" },
  { name: "/model", hint: "[provider:model]", desc: "switch the model (keeps the session)" },
  { name: "/approval-mode", hint: "[ask|workspace|auto]", desc: "set the approval policy" },
  { name: "/transcript", hint: "[md]", desc: "download the conversation to share" },
  { name: "/memory", desc: "view the workspace memory" },
  { name: "/skills", desc: "add skills, or turn them on and off" },
  { name: "/plugins", desc: "choose what this session works with" },
  { name: "/mcp", desc: "add MCP servers, or turn them on and off" },
  { name: "/compact", desc: "summarize older turns to free context" },
  { name: "/add-dir", hint: "<path>", desc: "give the agent another folder" },
  { name: "/settings", desc: "change Makker's settings" },
];

/** The skills a message can call up with `/name`: those that load, are on, and
 *  are the one in use for their name. A command of the same name wins. */
export function callableSkills(listing: SkillsListing | null): SkillInfo[] {
  if (!listing) return [];
  // This folder's and the user's own first, as the Skills dialog lists them.
  const rank = new Map(listing.folders.map((f, i) => [f.label, -i]));
  return listing.skills
    .filter(
      (s) =>
        !s.error &&
        s.enabled &&
        !s.replaced_by &&
        !SLASH_COMMANDS.some((c) => c.name === `/${s.name}`),
    )
    .sort((a, b) => (rank.get(a.source) ?? 0) - (rank.get(b.source) ?? 0));
}

/** The leading `/name` words of `text` that call up one of `skills`. */
export function skillCalls(text: string, skills: SkillInfo[]): string[] {
  const names = new Set(skills.map((s) => s.name));
  const calls: string[] = [];
  for (const word of text.trim().split(/\s+/)) {
    if (!word.startsWith("/") || !names.has(word.slice(1))) break;
    calls.push(word.slice(1));
  }
  return calls;
}

/** Whether typed text is a command: one plain word after the slash, naming no
 *  skill. A message may well start with a path. */
export function isCommand(text: string, skills: SkillInfo[]): boolean {
  return /^\s*\/[\w-]*(\s|$)/.test(text) && !skillCalls(text, skills).length;
}
