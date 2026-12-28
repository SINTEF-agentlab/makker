// How the thread condenses the agent's work. Everything the agent does between two
// things it says or shows (its tool calls and its reasoning) is one group: a single
// line once it is done, with the steps one click away. Pure functions, unit-tested.

import { askedOf } from "./ask";
import { decoded } from "./format";
import type { Picture, SessionState, ThreadItem } from "./store";
import { argPreview } from "./toolPolicy";

export type ToolStep = Extract<ThreadItem, { kind: "tool" }>;
export type Step = ToolStep | Extract<ThreadItem, { kind: "reasoning" }>;

export type Block =
  | { kind: "group"; id: string; steps: Step[] }
  | { kind: "item"; item: Exclude<ThreadItem, { kind: "reasoning" | "repl-start" }> };

const isStep = (item: ThreadItem): item is Step => item.kind === "tool" || item.kind === "reasoning";
const isPlan = (item: ThreadItem): boolean => item.kind === "tool" && item.name === "write_todos";

// A picture in Markdown, as the server reads it: `![caption](file)`, the file
// perhaps in `<>` or followed by a title.
const LINKED = /!\[[^\]]*\]\(\s*<?([^)\s>]+)>?[^)]*\)/g;

const asPath = (name: string): string =>
  decoded(name.replace(/^file:\/\//i, "").replaceAll("\\", "/")).replace(/^\.\//, "");

/** The picture cards whose file a reply of the same turn links. The reply shows
 *  that picture where it discusses it, so the card steps back: the picture
 *  stays small on the step of its call, and is large once. */
function linkedCards(items: ThreadItem[]): Set<string> {
  const folded = new Set<string>();
  let cards: { id: string; source: string }[] = [];
  let said: string[] = [];
  const settle = () => {
    // The replies are read only in a turn that has a card to step back.
    const links = cards.length
      ? said.flatMap((text) => [...String(text).matchAll(LINKED)].map((match) => asPath(match[1])))
      : [];
    for (const card of cards) {
      if (links.some((link) => card.source === link || card.source.endsWith(`/${link}`))) {
        folded.add(card.id);
      }
    }
    cards = [];
    said = [];
  };
  for (const item of items) {
    if (item.kind === "user") settle();
    else if (item.kind === "assistant") said.push(item.text);
    else if (item.kind === "artifact-image" && item.source) {
      cards.push({ id: item.id, source: asPath(item.source) });
    }
  }
  settle();
  return folded;
}

/** The thread as blocks: each run of consecutive steps is one group. An update
 *  to the plan is not a step: the plan shows it (see `currentPlan`). A picture
 *  card a reply took over is not a block (see `linkedCards`). */
export function groupSteps(items: ThreadItem[]): Block[] {
  const blocks: Block[] = [];
  const folded = linkedCards(items);
  for (const item of items) {
    if (item.kind === "repl-start" || isPlan(item) || folded.has(item.id)) continue;
    const last = blocks[blocks.length - 1];
    // A question the user has dealt with stays to be read.
    const asked = item.kind === "tool" && item.name === "ask_user" && askedOf(item).length > 0;
    if (asked || !isStep(item)) blocks.push({ kind: "item", item });
    else if (last?.kind === "group") last.steps.push(item);
    else blocks.push({ kind: "group", id: item.id, steps: [item] });
  }
  return blocks;
}

/** The group a running turn still adds to: the last one, even with notes after
 *  it (a compaction, a warning), since a note does not end the steps under way.
 *  Nor does what a subagent shows, which comes while its own step still runs. */
export function openGroup(blocks: Block[]): Extract<Block, { kind: "group" }> | undefined {
  let shown = false;
  for (let i = blocks.length - 1; i >= 0; i--) {
    const block = blocks[i];
    if (block.kind === "group") return !shown || block.steps.some(isRunning) ? block : undefined;
    if (block.item.kind === "user" || block.item.kind === "tool") return undefined;
    if (block.item.kind !== "sys-note") shown = true;
  }
  return undefined;
}

/** The calls that gave a subagent its task, in the order they were made. */
export const subagentTasks = (items: ThreadItem[]): ToolStep[] =>
  items.filter((item): item is ToolStep => item.kind === "tool" && item.name === "task");

/** A subagent's name: the first line of its task, which says what it is. */
export const taskTitle = (step: ToolStep): string =>
  snippet(String(step.args?.description ?? "")) || "Subagent";

/** Its whole task, as Markdown: the title keeps a line of its own. */
export const taskText = (step: ToolStep): string =>
  String(step.args?.description ?? "").replace("\n", "\n\n");

/** What a subagent is doing now, in a line. */
export function subagentNow(items: ThreadItem[] | undefined): { label: string; what: string } {
  return liveActivity((items ?? []).filter(isStep));
}

/** The thread's items with each subagent's calls after the call it works for:
 *  all that was done in the chat, whoever did it. */
export function withSubagents(items: ThreadItem[], subagents: SessionState["subagents"]): ThreadItem[] {
  return items.flatMap((item) => {
    const did = item.kind === "tool" ? subagents[item.toolCallId] : undefined;
    return did ? [item, ...did.filter((step) => step.kind === "tool")] : [item];
  });
}

/** Whether a step is the call that made a picture, or that of the subagent that did. */
export const madePicture = (step: ThreadItem, picture: Picture): boolean =>
  step.kind === "tool" &&
  (step.toolCallId === picture.toolCallId
    ? (step.task ?? null) === (picture.task ?? null)
    : !step.task && !!picture.task && step.toolCallId === picture.task);

// What a tool did, for one call and for several. A tool not listed here reads
// "Used <label>", so a tool a plugin adds needs no entry.
const DID: Record<string, [one: string, many: string]> = {
  read_file: ["Read a file", "Read {n} files"],
  grep: ["Searched", "Searched {n} times"],
  glob: ["Looked for files", "Looked for files {n} times"],
  ls: ["Listed a folder", "Listed {n} folders"],
  run_julia: ["Ran Julia", "Ran Julia {n} times"],
  run_python: ["Ran Python", "Ran Python {n} times"],
  plot_julia: ["Made a plot", "Made {n} plots"],
  recapture_julia_plot: ["Captured a plot", "Captured {n} plots"],
  close_julia_plots: ["Closed plots", "Closed plots {n} times"],
  // Their names before 0.7.0, for sessions recorded then.
  recapture_plot: ["Captured a plot", "Captured {n} plots"],
  close_plots: ["Closed plots", "Closed plots {n} times"],
  show: ["Showed a file", "Showed {n} files"],
  use_page: ["Used a page", "Used a page {n} times"],
  execute: ["Ran a command", "Ran {n} commands"],
  write_file: ["Wrote a file", "Wrote {n} files"],
  edit_file: ["Edited a file", "Made {n} edits"],
  delete: ["Deleted a file", "Deleted {n} files"],
  task: ["Ran a subagent", "Ran {n} subagents"],
  history: ["Looked back", "Looked back {n} times"],
  ask_user: ["Asked you", "Asked you {n} times"],
  reset_julia: ["Restarted Julia", "Restarted Julia {n} times"],
  reset_python: ["Restarted Python", "Restarted Python {n} times"],
  remember: ["Saved a note", "Saved {n} notes"],
  start_job: ["Started a job", "Started {n} jobs"],
  list_jobs: ["Checked the jobs", "Checked the jobs {n} times"],
  wait_job: ["Waited for a job", "Waited for jobs {n} times"],
  stop_job: ["Stopped a job", "Stopped {n} jobs"],
  add_plugin: ["Added a plugin", "Added {n} plugins"],
  remove_plugin: ["Removed a plugin", "Removed {n} plugins"],
};

/** The MCP server a tool belongs to: `mcp__<server>__<tool>` (see `mcp_servers.py`). */
export function mcpServer(name: string | null | undefined): string | null {
  const match = name?.match(/^mcp__(.+?)__(.+)$/);
  return match ? match[1] : null;
}

/** A group's one-line summary: "Read 4 files, searched 2 times, ran Julia". It
 *  counts the calls that ran: one the user declined or stopped did not happen.
 *  An MCP server's tools count together, under the server's name. */
export function groupSummary(steps: Step[]): string {
  const counts = new Map<string, { n: number; label: string }>();
  for (const step of steps) {
    if (step.kind !== "tool" || step.status === "rejected") continue;
    if (step.status === "stopped" && step.name !== "task") continue; // a subagent had begun its work
    const server = mcpServer(step.name);
    const key = server ? `mcp:${server}` : (step.name ?? "tool");
    const seen = counts.get(key);
    if (seen) seen.n += 1;
    else counts.set(key, { n: 1, label: server ?? (step.label || key) });
  }
  const phrases = [...counts].map(([name, { n, label }]) => {
    const [one, many] = DID[name] ?? [`Used ${label}`, `Used ${label} {n} times`];
    return n === 1 ? one : many.replace("{n}", String(n));
  });
  if (!phrases.length) return steps.some((s) => s.kind === "tool") ? "Nothing ran" : "Thought";
  return phrases.map((p, i) => (i ? p[0].toLowerCase() + p.slice(1) : p)).join(", ");
}

export const failedCount = (steps: Step[]): number =>
  steps.filter((s) => s.kind === "tool" && s.status === "error").length;

/** How long a group took, first step's start to last step's end, when known. */
export function groupDuration(steps: Step[]): number | null {
  const tools = steps.filter((s): s is ToolStep => s.kind === "tool");
  const start = tools.find((s) => s.startedAt != null)?.startedAt;
  const end = Math.max(...tools.map((s) => s.endedAt ?? 0));
  return start != null && end > start ? end - start : null;
}

// The marks of a heading, a quote or a list, which a space follows (so not the
// minus of a number), and those of emphasis around words. As `task_title` in
// preview.py.
const LINE_MARK = /^(?:(?:#{1,6}|>|[-*+])\s+)+/;
const EMPHASIS = /(^|\W)(\*{1,3})(\S(?:[^*]*[^\s*])?)\2(?=\W|$)/g;
const LINK = /!?\[([^\]]+)\]\([^)]*\)/g;

/** The first line of some text that has words, without markdown marks, cut at a
 *  word. An underscore stays: it is far more often part of a name than emphasis. */
export function snippet(text: string, max = 90): string {
  const plain = (line: string) => line.replace(EMPHASIS, "$1$3");
  const clean =
    text
      .split("\n")
      .filter((l) => !l.trim().startsWith("```"))
      // Twice, as one emphasis can stand in another.
      .map((l) => plain(plain(l.trim().replace(LINE_MARK, "").replace(LINK, "$1"))).replaceAll("`", ""))
      .find((l) => /[\p{L}\p{N}]/u.test(l)) ?? "";
  return clean.length > max ? clean.slice(0, max).replace(/\s+\S*$/, "") + "…" : clean;
}

/** A step still under way: a call that has not ended, a thought still growing. */
export const isRunning = (step: Step): boolean =>
  step.kind === "tool" ? step.status === "running" : step.live;

/** What the agent is doing now, for the status line: the step under way, else
 *  just that it is working (the model does not say when it is writing a call). The calls
 *  of a message run in its order, so that is the first that has not ended; one without
 *  arguments is still being written. */
export function liveActivity(steps: Step[]): { label: string; what: string; step?: ToolStep } {
  const going = steps.filter(isRunning);
  const running = going.find((s) => s.kind === "tool" && s.args) ?? going[going.length - 1];
  if (running?.kind === "tool") {
    return {
      label: running.label || running.name || "Tool",
      what: argPreview(running.args),
      step: running,
    };
  }
  if (running) {
    // The thought as it grows: its newest line says more than its first.
    const lines = running.text.split("\n").filter((l) => l.trim());
    return { label: "Thinking", what: snippet(lines[lines.length - 1] ?? "") };
  }
  return { label: "Working", what: "" };
}

/** When the agent last finished a call this turn, or null before its first. */
export function lastDone(items: ThreadItem[]): number | null {
  let latest: number | null = null;
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i];
    if (item.kind === "user") break;
    if (item.kind === "tool" && item.endedAt != null) latest = Math.max(latest ?? 0, item.endedAt);
  }
  return latest;
}

export interface Todo {
  content?: string;
  activeForm?: string;
  status?: string;
}

/** The agent's plan as it stands: the newest plan update since the user last
 *  spoke. Null when this turn has not planned, or has nothing left on its plan. */
export function currentPlan(items: ThreadItem[]): Todo[] | null {
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i];
    if (item.kind === "user") return null;
    if (isPlan(item) && item.kind === "tool" && Array.isArray(item.args?.todos)) {
      const todos = (item.args.todos as unknown[]).filter((t): t is Todo => !!t && typeof t === "object");
      return todos.some((t) => t.status !== "completed") ? todos : null;
    }
  }
  return null;
}
