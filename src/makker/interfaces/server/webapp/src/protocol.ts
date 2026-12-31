// The wire protocol, typed. This is the TypeScript mirror of the server's
// `interfaces/server/protocol.py` (+ the side-channel events app.py emits). Both
// ends now code against one explicit contract, so a renamed or reshaped field is
// a compile error here instead of a silent runtime bug.

import type { Question } from "./ask";

/** A pending approval's individual action (one tool call awaiting a decision). */
export interface InterruptAction {
  name: string;
  label?: string;
  args?: Record<string, unknown>;
  description?: string | null;
  /** Markdown detail for the action: the command, a content preview, or the
   *  on-disk diff. The same card body the TUI shows. */
  body?: string | null;
}

/** How full the context is (`context_panel.context_meter` on the server). `used`
 *  is null before the first model call; `estimated` when something changed since
 *  the last call measured it (a compaction, a model switch). */
export interface ContextMeter {
  model?: string | null;
  window?: number | null;
  window_source?: "provider" | "ollama" | "assumed" | null;
  compact_at?: number | null;
  offload_at?: number | null;
  used?: number | null;
  estimated?: boolean;
}

/** The context view (`GET /sessions/{id}/context`): the meter, what fills the
 *  context (sums to `used`), the largest tool results, and how much was moved out. */
export interface ContextReport {
  meter: ContextMeter | null;
  breakdown: { key: string; label: string; tokens: number }[];
  largest: { label: string; tokens: number }[];
  /** Tool results moved to files, and compactions, so far. */
  moved: { results: number; compactions: number };
  /** The setting for where compaction runs, in percent of the window. */
  compact_percent?: number;
}

/** A message or command that waits for the agent. */
export interface QueuedItem {
  id: string;
  text: string;
  /** Waits for the turn to end, rather than for the agent's next step. */
  after: boolean;
  /** A command (a model switch, a compaction): it always waits for the end. */
  command?: boolean;
  /** The command is being carried out. */
  running?: boolean;
}

/** Messages the server streams to the client over the WebSocket. */
export type ServerMessage =
  | { type: "text"; text: string }
  | { type: "reasoning"; text: string }
  | {
      type: "tool";
      /** `composing`: the model has begun writing the call; its arguments come
       *  with `requested`. `stopped`, on replay only: its turn was stopped. */
      event: "composing" | "requested" | "started" | "delta" | "finished" | "error" | "stopped";
      name: string | null;
      label?: string;
      tool_call_id: string | null;
      args?: Record<string, unknown> | null;
      content?: string | null;
      /** A delta carries the full terminal-rendered output so far: replace, not append. */
      replace?: boolean;
      /** When a replayed event happened (epoch ms); a live one is timed as it arrives. */
      at?: number;
    }
  /** What a subagent said or did, live and on replay: `task` is the
   *  `tool_call_id` of the `task` call it works for, whose own `tool` events say
   *  when it began and ended and carry its report. */
  | {
      type: "subagent";
      task: string;
      message:
        | { type: "assistant"; text: string }
        | { type: "reasoning"; text: string }
        | Extract<ServerMessage, { type: "tool" | "repl_start" }>;
    }
  | {
      type: "interrupt";
      interrupt_id: string;
      actions: InterruptAction[];
      /** What the agent asks the user, answered with the decision. */
      questions?: Question[];
      allowed_decisions: string[];
      allowlist: string[];
    }
  /** The pending approval was resolved without a decision from this page (a
   *  change of mode now allows it): the card goes and the turn runs on. */
  | { type: "interrupt_resolved" }
  /** The context meter, after every model call, a turn's end, a compaction and a
   *  model switch. */
  | ({ type: "context" } & ContextMeter)
  /** A prompt has begun a turn, at once or after it waited. `id` is the one it
   *  was sent with. */
  | { type: "turn_start"; text: string; id?: string | null }
  /** A message that waited has joined the running turn: the agent sees it now. */
  | { type: "user"; text: string; id?: string | null }
  /** All that waits for the agent, whenever it changes. */
  | { type: "queue"; items: QueuedItem[] }
  /** Messages taken out of the queue unsent, for the message box. */
  | { type: "returned"; text: string }
  | { type: "turn_end"; text: string; cancelled?: boolean }
  | {
      type: "artifact";
      url: string;
      mime?: string | null;
      /** "step": a picture that stays small on the step of its call. */
      kind?: string | null;
      /** The file a shown picture is a copy of. */
      source?: string | null;
      caption?: string | null;
      slot?: string | null;
      format?: string | null;
      /** The tool call that made it: that call's step shows a picture small. */
      tool_call_id?: string | null;
      /** The `task` call of the subagent whose call it was, if a subagent's. */
      task?: string | null;
    }
  | {
      type: "viz";
      url: string;
      title?: string | null;
      kind: string;
      poster?: string | null;
      slot?: string | null;
      /** Served by the session's live figure server (widgets work; the view is
       *  stateful and supports exactly one frame). */
      live?: boolean;
      /** The plot's trace record when its source code was recorded, which a
       *  `replot` request sends back (regenerate a dead view, or a popout). */
      record?: string | null;
      /** The figure's own pixel size, so the canvas can present it at its
       *  designed shape (the scale stage) instead of crushing it. */
      width?: number | null;
      height?: number | null;
      /** The size its code made it at, before it was fitted to a panel. */
      authored?: [number, number] | null;
      tool_call_id?: string | null;
      task?: string | null;
      /** The file a page was copied from: a reply that links it opens the view. */
      file?: string | null;
    }
  | { type: "popout_ready"; record: string; url: string | null; error?: string | null }
  /** A `refit` landed: the figure's real size now (the squash floor may have
   *  held the width, so this is the echo to stage, not the client's request). */
  | { type: "refit_done"; record: string; width: number; height: number }
  /** What came of a command. `command` names it, here and in an `error`. */
  | { type: "notice"; text: string; command?: string }
  /** A line about the turn (it ended with no reply), live and on replay. Unlike
   *  `notice` it is not a command's result. */
  | { type: "note"; text: string }
  /** A REPL began anew here, live and on replay: the variables of the calls before it
   *  are gone. No name: every one, in a session opened again from disk. `at` as a
   *  tool's. */
  | { type: "repl_start"; name: string | null; at?: number }
  /** A REPL gets ready: its packages are installed and compiled, it starts and loads
   *  them. Or how that went. */
  | ReplSetupMessage
  /** The conversation was compacted, automatically or by `/compact`. `text` is the
   *  note to show; the rest are the trace event's fields. Unlike `notice` it can
   *  arrive mid-turn and does not end the busy state. */
  | {
      type: "compaction";
      text: string;
      summarized: number | null;
      kept: number | null;
      offloaded: boolean;
      manual: boolean;
    }
  | { type: "ui"; action: string; payload: Record<string, unknown> }
  /** Use a page in the side panel: the `file` of one it shows, or the `url` of a
   *  website to open. Answered by `page_answer` with the same `id`. */
  | { type: "page"; id: number; file?: string; url?: string; script: string }
  /** The answer is not waited for any longer: end what the script still does. */
  | { type: "page_stop" }
  | { type: "credential_required"; provider: string; label: string; env_var: string }
  | { type: "error"; message: string; command?: string }
  /** The first message on every connection: the session as it stands. `messages`
   *  replays the record; while `busy`, a turn is running and `turn` holds what it
   *  has sent so far, applied as if this page had been connected all along. */
  | {
      type: "snapshot";
      messages: ReplayMessage[];
      turn: ServerMessage[];
      busy: boolean;
      /** The model the session runs; null for the server's default. */
      model: string | null;
      /** Its approval mode: `ask`, `workspace` or `auto`. */
      approval_mode?: string | null;
      /** Its context meter; null before an agent was built. */
      context?: ContextMeter | null;
      /** While busy: when the turn began, and when this was sent (epoch ms, the
       *  server's clock, as a turn message's `at` is). */
      started_at?: number;
      now?: number;
      /** Each time a REPL got ready, and those that do now, with all of their log. */
      setups?: ReplSetupMessage[];
      /** What waits for the agent. */
      queue?: QueuedItem[];
      /** How a command that waited went, while no page was there to be told. */
      missed?: ServerMessage[];
    }
  /** A plugin change that waited for a turn was applied: read the plugins again. */
  | { type: "plugins_changed" }
  /** A model switch took effect: the session now runs `model`. */
  | { type: "model"; model: string | null }
  /** The session's approval mode changed; a turn that runs goes on in it. */
  | { type: "approval_mode"; mode: string }
  /** After a turn: where the work stands, and requests that could follow. Shown until
   *  the user goes on; on replay, only when nobody has. */
  | { type: "next_steps"; stands: string; requests: string[] };

export interface ReplSetupMessage {
  type: "repl_setup";
  name: string;
  /** The call its subagent works for, if it is a subagent's. */
  task: string | null;
  /** When it began (epoch ms, the server's clock), which tells it from the REPL's
   *  other times, and how long it has taken (ms). */
  at: number;
  ran: number;
  status: "running" | "done" | "error" | "stopped";
  step: string;
  /** What the step has come through, 0 of 0 where nothing is counted. */
  done: number;
  total: number;
  /** The lines since the last message of it. */
  log: string;
}

export type ServerMessageType = ServerMessage["type"];

/** Messages the client sends to the server. */
export type ClientMessage =
  /** While a turn runs, a prompt waits for the agent's next step, or with `after`
   *  for the turn to end. `id` names it in the answers. */
  | { type: "prompt"; text: string; id?: string; after?: boolean }
  /** Change what waits: back into the message box, away, or when it is due. */
  | { type: "queued"; id: string; action: "edit" | "remove" | "now" }
  /** `answers` are those to the questions that waited, by question. */
  | { type: "decision"; decision: string; message?: string; answers?: Record<string, string> }
  | { type: "cancel" }
  /** Stop one call that runs, or have the agent go on while it runs. */
  | { type: "call"; id: string; action: "stop" | "background" }
  /** The first letter of a message: a chat opened again starts its Julia now. */
  | { type: "typing" }
  | {
      type: "command";
      command: "set_model" | "set_approval" | "add_dir" | "compact" | "restart_repl";
      arg: string;
    }
  /** Replay a recorded plot: revive its view in place, or serve an independent
   *  figure for a popout window (answered by `popout_ready`). `width`/`height`
   *  are an optional target the client measured (the stage, the popup window):
   *  the server re-fits the replayed figure to that rectangle. */
  | { type: "replot"; record: string; target?: "revive" | "popout"; width?: number; height?: number }
  /** Resize a live figure to its frame's grown size, in place: the kernel
   *  `resize!`-es the routed figure and Bonito pushes the layout to the frame,
   *  no code re-run, camera and widget state kept. Best-effort (skipped busy). */
  | { type: "refit"; record: string; width: number; height: number }
  /** A popout window this client opened has closed; the server releases its route. */
  | { type: "popout_closed"; url: string }
  | { type: "ui_event"; payload: unknown }
  /** This window answers `page`; without it the server sends none. */
  | { type: "pages" }
  /** What came of a `page`: what its script returned or stopped with, what the page
   *  itself complained of, a picture of it (a PNG as a `data:` address) and, for a
   *  website, where it is now. `refused` says why it could not be used at all. */
  | {
      type: "page_answer";
      id: number;
      value?: string;
      error?: string;
      reported?: string[];
      picture?: string;
      at?: string;
      refused?: string;
    }
  /** The embedding application changed what it has selected. The server rebuilds
   *  the agent's system prompt around the new one (deferred to the end of a turn
   *  if one is running), so the conversation and the Julia session survive it. */
  | { type: "host_context"; context: Record<string, unknown> | null };

/**
 * One recorded item of a `snapshot`, replayed to reconstruct the conversation. A
 * superset of the live stream: it also carries the `user` and `assistant` text the
 * live path delivers as bubbles and `text` deltas.
 */
export type ReplayMessage =
  | { type: "user"; text: string }
  | { type: "assistant"; text: string }
  | { type: "reasoning"; text: string }
  | Extract<
      ServerMessage,
      { type: "tool" | "subagent" | "viz" | "artifact" | "compaction" | "note" | "repl_start" | "next_steps" }
    >;

/** Parse a raw WebSocket text frame, or return null if it is not a typed message. */
export function parseServerMessage(data: string): ServerMessage | null {
  try {
    const msg = JSON.parse(data);
    return msg && typeof msg.type === "string" ? (msg as ServerMessage) : null;
  } catch {
    return null;
  }
}

/** Side outputs (a subagent's step, a plot/report, a context tick, a host-app ui action) can arrive
 *  mid-turn while the agent keeps working, so they must NOT clear the "thinking"
 *  indicator — only the agent's own content (or the turn ending) does. A `notice`
 *  is deliberately excluded: it signals a command finished (e.g. /compact), so its
 *  handler legitimately ends the working/busy state rather than passing through. */
export const SIDE_OUTPUT_TYPES: ReadonlySet<ServerMessageType> = new Set([
  "context",
  "subagent",
  "viz",
  "artifact",
  "ui",
  "page",
  "page_stop",
  "popout_ready",
  "refit_done",
  "approval_mode",
  "queue",
  "returned",
  "user",
  "model",
  "credential_required",
  "repl_start",
  "repl_setup",
  "next_steps",
]);

/** Whether a message answers a command the page did not wait for: it adds a line
 *  to the thread, and a turn that has begun since goes on. The page is busy only
 *  for the two that take a while. */
export function answersAside(msg: ServerMessage): boolean {
  if (msg.type !== "notice" && msg.type !== "error") return false;
  return !!msg.command && msg.command !== "compact" && msg.command !== "restart_repl";
}

/** A `ui` action the client consumes internally (a history-refresh signal) instead
 *  of rendering it as a note in the thread. Named once here so the store (which
 *  suppresses the thread item) and the controller (which runs the refresh) reference
 *  the same action and can't drift apart on a rename. */
export const HISTORY_CHANGED = "history_changed";

/** The address the agent links the chat's study by (`agent/prompts.py`). */
export const STUDY_LINK = "#study";
