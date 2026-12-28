// The session store: one place that turns wire messages into the render model.
// It is a plain Zustand store with no React or DOM dependency, so every state
// transition (streaming text, tool lifecycle, canvas views, approvals) is unit
// tested directly. The transport calls `handle`; React reads slices of the state.

import { createStore } from "zustand/vanilla";

import type {
  Branding,
  CredentialInfo,
  HistoryEntry,
  ProjectInfo,
  ModelInfo,
  ModelSettings,
  Welcome,
  SkillsListing,
  McpListing,
  JobsListing,
  PluginsListing,
  SettingsListing,
  UpdateStatus,
  VersionInfo,
} from "./api";
import { asking, withSaid, type Asking } from "./ask";
import { withBase } from "./basePath";
import { framePool } from "./canvas/framePool";
import { siteOf } from "./desktop";
import type {
  ContextMeter,
  ContextReport,
  InterruptAction,
  QueuedItem,
  ReplayMessage,
  ReplSetupMessage,
  ServerMessage,
} from "./protocol";
import { answersAside, HISTORY_CHANGED, SIDE_OUTPUT_TYPES, STUDY_LINK } from "./protocol";
import { isNarrow, isOverlaid } from "./screen";
import { taskTitle } from "./steps";
import type { StudyListing } from "./study";
import { toolNote } from "./toolPolicy";

// The built-in kinds; any other names a panel a plugin registered
// (`registerPanel` in canvas/registry.tsx).
export type ViewKind = "plot" | "report" | "page" | "site" | "image" | "file" | "files" | "subagent" | "repl" | "study" | (string & {});

export const KIND_LABEL: Record<string, string> = {
  plot: "Interactive plot",
  report: "Report",
  page: "Page",
  site: "Browser",
  image: "Image",
  file: "File",
  files: "Files",
  subagent: "Subagent",
  repl: "REPL",
  study: "Study",
};

/** How a live figure sits in the panel. "scale": rendered at its own design
 *  size and scaled down to fit, so a wide dashboard's layout and text are never
 *  crushed (the default when the figure's size is known). "fill": the figure
 *  reflows to the panel's own shape and uses all of it. */
export type ViewMode = "scale" | "fill";

export interface View {
  id: string;
  url: string;
  title: string;
  kind: ViewKind;
  poster?: string | null;
  /** Bumped when a same-slot view is refreshed, to force its frame to reload. */
  nonce: number;
  /** Served by the session's live figure server. A live figure supports exactly
   *  one frame — a second view (or a reload after the first closed) corrupts and
   *  then kills it — so live frames stay mounted while live, and popout serves
   *  an independent replayed figure instead of this URL. */
  live?: boolean;
  /** A live view whose figure was released (closed, capped, or the page was
   *  reloaded). Its URL is dead; the panel shows the poster or an explanation,
   *  and `record` is how it comes back. */
  expired?: boolean;
  /** The plot's trace record when its source code was recorded: what regenerate
   *  and popout send back in a `replot` request. */
  record?: string | null;
  /** The figure's own pixel size (the scale stage's geometry). */
  width?: number | null;
  height?: number | null;
  /** The size its code made it at: "fill" squeezes it no further than half of it. */
  authored?: [number, number] | null;
  mode?: ViewMode;
  /** Tab closed, record kept: the thread's chip reopens it (a closed live view
   *  comes back as its poster plus the regenerate button). */
  closed?: boolean;
  /** The file a page was copied from, in full: a link to it opens this view. */
  file?: string | null;
  /** Where a website is now; `url` is what was asked for. */
  at?: string;
  /** The `task` call whose subagent the view follows, or whose REPL it shows. */
  task?: string;
  /** The REPL it shows, by name. */
  repl?: string;
}

/** A picture of the chat: an image a tool call made, or a plot's still. The
 *  step of its call shows it small, and the viewer steps through them all. */
export interface Picture {
  url: string;
  title: string;
  toolCallId: string | null;
  /** The `task` call of the subagent whose call it was, if a subagent's. */
  task?: string | null;
  /** The canvas view it is the still of, for a plot. */
  viewId?: string;
}

// "stopped": the turn was stopped while the tool ran, so it never finished.
// "rejected": the user declined the call at its approval, so it never ran.
export type ToolStatus = "running" | "done" | "error" | "stopped" | "rejected";

export type ThreadItem =
  // `sent` is the id a prompt of this page was sent with.
  | { kind: "user"; id: string; text: string; sent?: string | null }
  | { kind: "assistant"; id: string; text: string }
  | { kind: "reasoning"; id: string; text: string; live: boolean }
  | {
      kind: "tool";
      id: string;
      toolCallId: string;
      /** The `task` call of the subagent that made this one, if a subagent did.
       *  Two subagents can both have a call with the same id. */
      task?: string;
      name: string | null;
      label?: string;
      args?: Record<string, unknown> | null;
      status: ToolStatus;
      output: string;
      note?: string;
      // When the call started and ended: how long a running step has been going,
      // and how long a finished one took. Live, the page's own clock as events
      // arrive; replayed, the times the record carries.
      startedAt?: number;
      endedAt?: number;
    }
  | { kind: "viz-chip"; id: string; viewId: string; title: string; viewKind: ViewKind }
  | { kind: "artifact-image"; id: string; url: string; title: string; source?: string | null }
  | { kind: "artifact-video"; id: string; url: string; title: string }
  | { kind: "artifact-file"; id: string; url: string; caption: string }
  | { kind: "sys-note"; id: string; text: string; level?: "warn"; ask?: string }
  // Not shown in the thread: where a REPL (or with no name every one) began anew.
  | { kind: "repl-start"; id: string; name: string | null; at: number }
  | { kind: "ui-note"; id: string; action: string; payload: Record<string, unknown> }
  // `retry` is the prompt of the turn that failed, when it can be sent again.
  | { kind: "error"; id: string; message: string; retry: string | null }
  | { kind: "help"; id: string };

type ToolItem = Extract<ThreadItem, { kind: "tool" }>;
type ToolMessage = Extract<ServerMessage, { type: "tool" }>;

// How the result of a call the user stopped begins (`agent/call_controls.py`).
const USER_STOPPED = "The user stopped this call";

/** The items after a tool event: a call not seen before is added, and a known
 *  one brought up to date. `task` is the subagent's whose call it is. */
function withTool(items: ThreadItem[], msg: ToolMessage, nextId: () => string, task?: string): ThreadItem[] {
  const cid = msg.tool_call_id;
  if (!cid) return items;
  const at = msg.at ?? Date.now();
  const known = items.find((it): it is ToolItem => it.kind === "tool" && it.toolCallId === cid);
  const all: ThreadItem[] = known
    ? items
    : [
        ...items,
        {
          kind: "tool",
          id: nextId(),
          toolCallId: cid,
          ...(task ? { task } : {}),
          name: msg.name,
          label: msg.label,
          args: msg.args ?? null,
          status: "running",
          output: "",
          startedAt: at,
        },
      ];
  const update = (patch: Partial<ToolItem>) =>
    all.map((it) => (it.kind === "tool" && it.toolCallId === cid ? { ...it, ...patch } : it));

  if (msg.event === "delta") return msg.content != null ? update({ output: msg.content }) : all;
  if (msg.event === "stopped") return update({ status: "stopped" });
  if (msg.event === "finished" || msg.event === "error") {
    const failed = msg.event === "error";
    const status = !failed ? "done" : msg.content?.startsWith(USER_STOPPED) ? "stopped" : "error";
    const patch: Partial<ToolItem> = { status, endedAt: at };
    if (msg.content) patch.output = msg.content;
    if (!failed) patch.note = toolNote(msg.name, known?.args ?? msg.args, msg.content ?? "");
    return update(patch);
  }
  if (!known) return all;
  // The step was first seen while the model was still writing the call:
  // its arguments arrive when it is whole, and its clock starts when it runs.
  const patch: Partial<ToolItem> = msg.event === "started" ? { startedAt: at } : {};
  if (msg.args) patch.args = msg.args;
  return update(patch);
}

/** The items once nothing of them runs any more: a call that never heard its
 *  end gets `status`. */
const settled = (items: ThreadItem[], status: ToolStatus): ThreadItem[] =>
  items.some((it) => it.kind === "tool" && it.status === "running")
    ? items.map((it) => (it.kind === "tool" && it.status === "running" ? { ...it, status } : it))
    : items;

/** What a paused turn waits for: the agent's questions, then the approvals. One
 *  decision, with the answers, goes to the server for all of it. */
export interface PendingInterrupt {
  ids: string[];
  asking: Asking | null;
  actions: InterruptAction[];
  allowed: string[];
  allowlist: string[];
}

/** The decision a typed reply sends: it declines the card with the text as the
 *  reason, as the TUI does. `respond` (a synthetic success) only where reject
 *  isn't allowed; null when the card takes no reply. */
export function replyDecision(allowed: string[]): string | null {
  if (allowed.includes("reject")) return "reject";
  return allowed.includes("respond") ? "respond" : null;
}

// The server answers every pending interrupt with one decision, so the card shows
// all their actions and offers only what each of them allows. `before` is what waited when
// the connection broke: what the user had said to its questions is still said.
function addInterrupt(
  pending: PendingInterrupt | null,
  msg: Extract<ServerMessage, { type: "interrupt" }>,
  before: Asking | undefined,
): PendingInterrupt {
  if (pending?.ids.includes(msg.interrupt_id)) return pending;
  const questions = [...(pending?.asking?.questions ?? []), ...(msg.questions ?? [])];
  const card = {
    ids: [msg.interrupt_id],
    asking: questions.length ? asking(questions, before?.questions) : null,
    actions: msg.actions,
    allowed: msg.allowed_decisions,
    allowlist: msg.allowlist,
  };
  if (!pending) return card;
  const both = (a: string[], b: string[]) => a.filter((x) => b.includes(x));
  return {
    ids: [...pending.ids, ...card.ids],
    asking: card.asking,
    actions: [...pending.actions, ...card.actions],
    allowed: both(pending.allowed, card.allowed),
    allowlist: both(pending.allowlist, card.allowlist),
  };
}

/** A provider whose key the server is waiting on (a blocking key prompt). */
export interface CredentialPrompt {
  provider: string;
  label: string;
  env_var: string;
}

/** The update dialog: what an update would do, then its output as it runs. */
export interface UpdateDialog {
  open: boolean;
  status: UpdateStatus | null;
  phase: "idle" | "starting" | "running" | "restarting" | "done" | "failed";
  lines: string[];
  error: string | null;
}

/** Where the Settings dialog is: its page, and on that page the program to show
 *  open, or the provider's form ("" for a new one). */
export interface SettingsView {
  page: "general" | "models" | "compute" | "project";
  program?: string;
  provider?: string;
}

/** The API-keys modal, open while a provider's key is needed before the session or
 *  the model switch can go on. */
export interface ApiKeysModal {
  open: boolean;
  required: CredentialPrompt | null;
}

/** One time a REPL got ready, or one that does now: the agent's, or with `task` the one
 *  of the subagent that works for that call. */
export interface ReplSetup extends Omit<ReplSetupMessage, "type" | "ran"> {
  /** On this page's clock, as a call's are. */
  startedAt: number;
  endedAt?: number;
}

/** `setups` with what a message says of one. It began at `startedAt`, or as long ago
 *  as it has run. */
function withSetup(setups: ReplSetup[], msg: ReplSetupMessage, startedAt = Date.now() - msg.ran): ReplSetup[] {
  const { type: _, ran, ...said } = msg;
  const known = setups.find((s) => s.at === msg.at && s.name === msg.name && s.task === msg.task);
  const began = known?.startedAt ?? startedAt;
  const setup: ReplSetup = {
    ...said,
    log: (known?.log ?? "") + msg.log,
    startedAt: began,
    endedAt: msg.status === "running" ? undefined : began + ran,
  };
  return known ? setups.map((s) => (s === known ? setup : s)) : [...setups, setup];
}

/** The study the open chat is, and what of it is shown. */
export interface StudyState extends StudyListing {
  tab: "investigation" | "assumptions";
}

export interface SessionState {
  // identity / config
  sessionId: string | null;
  // What the project's plugins put on the welcome screen.
  welcome: Welcome | null;
  // Set when an installed application names the UI in their place.
  branding: Branding | null;
  // What the server runs, for the version line in the sidebar.
  versions: VersionInfo | null;
  model: string | null;
  // what the agent may do without asking (ask, workspace or auto), once the session says
  approvalMode: string | null;
  models: ModelInfo[];
  // the model menu under the message box, or the full list it opens
  modelMenu: "closed" | "menu" | "more";
  /** The current model's settings, for the footer and the settings page. */
  modelSettings: { model: string; data: ModelSettings } | null;
  pinned: string[];
  meta: string;
  // status
  busy: boolean;
  working: boolean;
  // when the running turn started, for the clock on the status line
  turnStartedAt: number | null;
  // when the user asked the running turn to stop, which a tool can hold up
  stoppingSince: number | null;
  // the socket dropped and we are re-establishing it (shows the reconnecting bar)
  reconnecting: boolean;
  // thread
  items: ThreadItem[];
  /** What each subagent said and did, by the id of the `task` call it works for. */
  subagents: Record<string, ThreadItem[]>;
  // each time a REPL got ready, or does now
  setups: ReplSetup[];
  liveAssistantId: string | null;
  liveReasoningId: string | null;
  // bumped to force the conversation to scroll to the bottom (e.g. on a sent message)
  bottomPin: number;
  // canvas
  views: Record<string, View>;
  viewOrder: string[];
  activeView: string | null;
  canvasOpen: boolean;
  /** The panel has the window to itself. */
  canvasFull: boolean;
  // approval
  pending: PendingInterrupt | null;
  // what the user sent while a turn runs, until the agent gets it
  queue: QueuedItem[];
  /** Where the work stands after the last turn, and what could follow. */
  next: { stands: string; requests: string[] } | null;
  // how full the context is, and the context view when it is open
  context: ContextMeter | null;
  contextView: { open: boolean; report: ContextReport | null };
  // history + retry
  history: HistoryEntry[];
  /** The folders with chats, the server's own first; empty until they are read. */
  projects: ProjectInfo[];
  /** The open project's folder: its chats are listed, and a new chat starts there. */
  project: string | null;
  /** No project is open and the server has none of its own: a folder is asked for. */
  needsFolder: boolean;
  lastPrompt: string;
  // provider API keys (status + the key-prompt modal)
  credentials: CredentialInfo[];
  apiKeys: ApiKeysModal;
  update: UpdateDialog;
  // the session's skills (the slash menu and the Skills dialog), and the dialog
  skills: SkillsListing | null;
  skillsOpen: boolean;
  // the session's MCP servers, and their dialog
  mcp: McpListing | null;
  mcpOpen: boolean;
  // what the session works with, and its dialog
  plugins: PluginsListing | null;
  pluginsOpen: boolean;
  /** The plugin being turned on or off, until the server has answered. */
  pluginChanging: string | null;
  /** Whether that change turns it on: the list may show it on before it ends. */
  pluginChangeOn: boolean;
  /** The change has taken long enough to say what it waits for. */
  pluginChangeSlow: boolean;
  // the session's jobs, as the overview shows them
  jobs: JobsListing | null;
  study: StudyState;
  /** The overview, beside the chat, is shown. */
  panelOpen: boolean;
  /** It was turned on where the chat has no room beside it: it lies over the chat. */
  panelOver: boolean;
  // the chat's pictures in order, and the one the viewer shows (its URL)
  pictures: Picture[];
  viewing: string | null;
  // the Settings dialog, and the settings as last read
  settingsView: SettingsView | null;
  settings: SettingsListing | null;
}

/** Whether the open chat has a message: a new one keeps its welcome until then. */
export const chatStarted = (s: SessionState): boolean => s.items.some((item) => item.kind === "user");

export interface SessionActions {
  handle: (msg: ServerMessage) => void;
  replay: (messages: ReplayMessage[]) => void;
  // lifecycle / config
  setConfig: (patch: Partial<SessionState>) => void;
  setSession: (id: string, meta: string) => void;
  setModel: (model: string) => void;
  setModelMenu: (state: SessionState["modelMenu"]) => void;
  setContextView: (patch: Partial<SessionState["contextView"]>) => void;
  setHistory: (history: HistoryEntry[]) => void;
  setCredentials: (credentials: CredentialInfo[]) => void;
  openApiKeys: (required: CredentialPrompt) => void;
  closeApiKeys: () => void;
  setUpdate: (patch: Partial<UpdateDialog>) => void;
  reset: () => void;
  // composer-driven
  addUser: (text: string) => void;
  startTurn: (text: string, sent?: string | null) => void;
  /** Show a message as waiting, until the server says what waits. */
  enqueue: (item: QueuedItem) => void;
  beginWorking: () => void;
  markStopping: () => void;
  pinBottom: () => void;
  clearInterrupt: () => void;
  markRejected: (actions: InterruptAction[]) => void;
  /** A note in the conversation; `ask` adds a button that sends it to the agent. */
  addSysNote: (text: string, level?: "warn", ask?: string) => void;
  addHelp: () => void;
  // canvas
  /** Front a view in the side panel. `arrived` where it came by itself, not by a click. */
  openView: (id: string, arrived?: boolean) => void;
  openImage: (url: string, title: string) => void;
  /** Open what a reply names in the side panel: a picture, a file's text, or the study. */
  openFile: (url: string, title: string) => void;
  /** Open the project folder's file tree in the side panel. */
  openFiles: () => void;
  /** Have a website in the side panel, in the tab that has the site already if one
   *  does, and give the view. Without an address: the browser, for the user's own. */
  openSite: (url?: string) => string;
  /** A website's tab went somewhere. */
  siteAt: (id: string, at: string, title: string) => void;
  /** Open what a subagent does in the side panel, by the id of its `task` call. */
  openSubagent: (task: string) => void;
  /** Open what ran in a REPL in the side panel: "Julia" or "Python", the agent's or
   *  that of the subagent that works for the call `task`. */
  openRepl: (name: string, task?: string) => void;
  /** Open the study the chat is in the side panel: what was tried, or its assumptions. */
  openStudy: (tab: StudyState["tab"]) => void;
  setStudy: (patch: Partial<StudyState>) => void;
  /** Show a picture in the viewer, or close it with null. */
  view: (url: string | null) => void;
  /** Move a picture from the viewer to the side panel: a plot's own view while
   *  the panel still has it, else the picture as an image tab. */
  openPicture: (picture: Picture) => void;
  closeCanvas: () => void;
  /** Give the side panel the window to itself, or put it back beside the chat. */
  setCanvasFull: (full: boolean) => void;
  /** Have the chat show where the side panel covers it. */
  showChat: () => void;
  removeView: (id: string) => void;
  /** Show a page in the side panel; `chip` also puts its card in the conversation. */
  pinDoc: (url: string, title: string, slot: string, chip?: boolean) => void;
  setViewMode: (id: string, mode: ViewMode) => void;
  /** Record a live figure's new served size (a kernel-side re-fit landed). */
  setViewSize: (id: string, width: number, height: number) => void;
  downgradeView: (id: string) => void;
}

export type SessionStore = SessionState & SessionActions;

/** Whether a turn is under way, one that waits for the user and one that the page has lost
 *  the connection to included. */
export const atWork = (s: SessionState): boolean => s.busy || s.pending !== null || s.reconnecting;

const initialState: SessionState = {
  sessionId: null,
  welcome: null,
  branding: null,
  versions: null,
  model: null,
  approvalMode: null,
  models: [],
  modelMenu: "closed",
  modelSettings: null,
  pinned: [],
  meta: "",
  busy: false,
  working: false,
  turnStartedAt: null,
  stoppingSince: null,
  reconnecting: false,
  items: [],
  subagents: {},
  setups: [],
  liveAssistantId: null,
  liveReasoningId: null,
  views: {},
  viewOrder: [],
  activeView: null,
  canvasOpen: false,
  canvasFull: false,
  pending: null,
  queue: [],
  next: null,
  context: null,
  contextView: { open: false, report: null },
  history: [],
  projects: [],
  project: null,
  needsFolder: false,
  lastPrompt: "",
  bottomPin: 0,
  credentials: [],
  apiKeys: { open: false, required: null },
  update: { open: false, status: null, phase: "idle", lines: [], error: null },
  skills: null,
  skillsOpen: false,
  mcp: null,
  mcpOpen: false,
  plugins: null,
  pluginsOpen: false,
  pluginChanging: null,
  pluginChangeOn: false,
  pluginChangeSlow: false,
  jobs: null,
  // `behind` until the server has said what there is.
  study: { study: null, behind: true, writing: false, problem: null, local: false, tab: "investigation" },
  panelOpen: false,
  panelOver: false,
  pictures: [],
  viewing: null,
  settingsView: null,
  settings: null,
};

/** The side panel as the user had it before the chat's connection broke, with its views
 *  as the server has them now. What came meanwhile waits behind its tab. */
function panelAsBefore(before: SessionState, now: SessionState): Partial<SessionState> {
  const { viewOrder, activeView, canvasOpen, canvasFull, study } = before;
  const views = { ...now.views };
  for (const view of Object.values(before.views)) {
    const again = views[view.id];
    views[view.id] = again && !view.closed ? { ...again, mode: view.mode } : view;
  }
  const more = now.viewOrder.filter((id) => !before.views[id]);
  return { views, viewOrder: [...viewOrder, ...more], activeView, canvasOpen, canvasFull, study };
}

/** A page shown again takes the place of what was shown of it before. */
function viewIdOf(msg: { slot?: string | null; file?: string | null; url: string }): string {
  if (msg.slot) return `slot:${msg.slot}`;
  return msg.file ? `file:${msg.file}` : `url:${msg.url}`;
}


/** The view of this session that shows the file a link names: a plot by its
 *  still, a page by itself or by the file it was copied from. A file of
 *  the session's own is named as its tools name it (`artifacts/<name>`) or in
 *  its output folder; a page's file as the agent names files, in full or under
 *  the project (not a file of the same name further down in it). */
function viewOfFile(
  views: Record<string, View>,
  sessionId: string | null,
  project: string | null,
  url: string,
): string | undefined {
  let path = "";
  try {
    path = decodeURIComponent(/[?&]path=([^&]*)/.exec(url)?.[1] ?? "");
  } catch {
    // Not an address this page wrote: it names no view.
  }
  const slashed = (p: string) => p.replace(/\\/g, "/").replace(/^file:\/\//i, "");
  const named = slashed(path).replace(/^\.\//, "");
  const under = project ? `${slashed(project).replace(/\/$/, "")}/${named}` : named;
  const page = Object.values(views).find(
    (v) => !!v.file && !!named && [named, under].includes(slashed(v.file)),
  );
  if (page) return page.id;
  const [, folder, name] = /^(?:artifacts|(?:.*\/)?sessions\/([^/]+)\/artifacts)\/(.+)$/.exec(path) ?? [];
  if (!sessionId || !name || (folder !== undefined && !folder.startsWith(sessionId))) return undefined;
  const shows = (address?: string | null) => !!address && address.split("?")[0].endsWith(`/artifacts/${name}`);
  return Object.values(views).find((v) => shows(v.poster) || shows(v.url))?.id;
}

export function createSessionStore() {
  let seq = 0;
  const nextId = () => `i${++seq}`;
  // What the user had said to a chat's questions when the page let go of it, or lost it, or
  // sent the answers, which the server can refuse: by the interrupt that asked.
  const said = new Map<string, Asking>();
  // The chat the thread and the side panel are of. `sessionId` is ahead of it while the page
  // goes to another.
  let shown: string | null = null;

  return createStore<SessionStore>()((set, get) => {
    const keepSaid = (asking = get().pending?.asking) => {
      if (asking) for (const id of get().pending?.ids ?? []) said.set(id, asking);
    };

    // --- internal item helpers (return new arrays; unchanged items keep refs) ---

    const finalizeReasoning = (items: ThreadItem[], liveId: string | null): ThreadItem[] =>
      liveId
        ? items.map((it) =>
            it.id === liveId && it.kind === "reasoning" ? { ...it, live: false } : it,
          )
        : items;

    const onText = (delta: string) => {
      if (!delta) return;
      set((s) => {
        if (s.liveAssistantId) {
          const id = s.liveAssistantId;
          return {
            working: false,
            items: s.items.map((it) =>
              it.id === id && it.kind === "assistant" ? { ...it, text: it.text + delta } : it,
            ),
          };
        }
        const items = finalizeReasoning(s.items, s.liveReasoningId);
        const id = nextId();
        return {
          working: false,
          liveReasoningId: null,
          liveAssistantId: id,
          items: [...items, { kind: "assistant", id, text: delta }],
        };
      });
    };

    const finalizeAssistant = () => set({ liveAssistantId: null });

    const onReasoning = (delta: string) => {
      if (!delta) return;
      set((s) => {
        if (s.liveReasoningId) {
          const id = s.liveReasoningId;
          return {
            working: false,
            items: s.items.map((it) =>
              it.id === id && it.kind === "reasoning" ? { ...it, text: it.text + delta } : it,
            ),
          };
        }
        const id = nextId();
        return {
          working: false,
          // A reasoning block ends the current assistant segment, so later text starts
          // a fresh bubble after it (not appended back into the pre-reasoning one).
          liveAssistantId: null,
          liveReasoningId: id,
          items: [...s.items, { kind: "reasoning", id, text: delta, live: true }],
        };
      });
    };

    const onTool = (msg: ToolMessage) => {
      if (!msg.tool_call_id) return;
      const ended = ["finished", "error", "stopped"].includes(msg.event) ? msg.tool_call_id : null;
      // While the model is still writing the call, what it thinks or says before
      // the call may still be arriving: that stays open, where it started. Any
      // later event means the message is whole, and closes it.
      const writing = msg.event === "composing";
      set((s) => {
        if (writing) return { working: false, items: withTool(s.items, msg, nextId) };
        const did = ended ? s.subagents[ended] : undefined;
        return {
          working: false,
          liveAssistantId: null,
          liveReasoningId: null,
          items: withTool(finalizeReasoning(s.items, s.liveReasoningId), msg, nextId),
          // A subagent that has ended runs nothing any more.
          ...(ended && did ? { subagents: { ...s.subagents, [ended]: settled(did, "stopped") } } : {}),
        };
      });
    };

    const replStart = ({ name, at }: Extract<ServerMessage, { type: "repl_start" }>): ThreadItem => ({
      kind: "repl-start",
      id: nextId(),
      name,
      at: at ?? Date.now(),
    });

    const onSubagent = ({ task, message }: Extract<ServerMessage, { type: "subagent" }>) =>
      set((s) => {
        const did = s.subagents[task] ?? [];
        const items: ThreadItem[] =
          message.type === "tool"
            ? withTool(did, message, nextId, task)
            : message.type === "repl_start"
              ? [...did, replStart(message)]
              : message.type === "reasoning"
                ? [...did, { kind: "reasoning", id: nextId(), text: message.text, live: false }]
                : [...did, { kind: "assistant", id: nextId(), text: message.text }];
        return { subagents: { ...s.subagents, [task]: items } };
      });

    const upsertView = (view: View, replace: boolean) =>
      set((s) => {
        const existing = s.views[view.id];
        // A fresh viz for a closed view re-pins its tab (a re-plot or a
        // regenerate on a slot the user had closed).
        const next: View = existing
          ? { ...existing, ...view, closed: false, nonce: replace ? existing.nonce + 1 : existing.nonce }
          : view;
        return {
          views: { ...s.views, [view.id]: next },
          viewOrder: s.viewOrder.includes(view.id) ? s.viewOrder : [...s.viewOrder, view.id],
        };
      });

    const addPicture = (picture: Picture) =>
      set((s) =>
        s.pictures.some((p) => p.url === picture.url) ? {} : { pictures: [...s.pictures, picture] },
      );

    const onViz = (msg: Extract<ServerMessage, { type: "viz" }>, replayed = false, chip = true) => {
      if (chip) finalizeAssistant();
      const id = viewIdOf(msg);
      const kind: ViewKind = msg.kind || "plot";
      const title = msg.title || msg.file?.split(/[\\/]/).pop() || (KIND_LABEL[kind] ?? "View");
      if (msg.poster && msg.tool_call_id) {
        addPicture({ url: msg.poster, title, toolCallId: msg.tool_call_id, task: msg.task, viewId: id });
      }
      const live = !!msg.live;
      let nonce = 0;
      if (replayed) {
        // The server marks a replayed view live only while it still serves the
        // figure. When this page still holds the view's frame (an in-page session
        // switch), adopt it so the figure stays exactly as it was. Otherwise (after
        // a reload) a fresh frame opens a new view, which takes the figure over.
        const sid = get().sessionId ?? "";
        const pooled = live ? framePool.nonceOf(sid, id, msg.url) : null;
        if (pooled !== null) nonce = pooled;
        // A non-live replay whose view still has a pooled frame: that frame
        // belongs to a figure the server no longer serves (the kernel
        // restarted); release it rather than adopt it later.
        if (!live) framePool.release(sid, id);
      }
      upsertView(
        {
          id,
          url: msg.url,
          title,
          kind,
          poster: msg.poster ?? null,
          nonce,
          live,
          // A refresh replaces the view wholesale: a re-plot or a regenerate
          // revives an expired view with a fresh figure.
          expired: false,
          record: msg.record ?? null,
          width: msg.width ?? null,
          height: msg.height ?? null,
          authored: msg.authored ?? null,
          file: msg.file ?? null,
          // The upsert spreads the patch over the old view, so carry the mode the
          // user chose for this slot across the refresh explicitly.
          mode: get().views[id]?.mode,
        },
        true,
      );
      if (chip) {
        set((s) => ({
          items: [...s.items, { kind: "viz-chip", id: nextId(), viewId: id, title, viewKind: kind }],
        }));
      }
      // On a phone the panel would cover the chat, and what is being typed there:
      // the view waits behind its card and the Views button.
      if (isNarrow() && !get().canvasOpen) set({ activeView: id });
      else get().openView(id, true);
    };

    const onArtifact = (msg: Extract<ServerMessage, { type: "artifact" }>) => {
      const image = !!msg.mime && msg.mime.startsWith("image/");
      if (image && msg.kind === "step" && msg.tool_call_id) {
        // A picture a call made on the way: small on its step. The agent shows
        // large what it chooses, in its reply or with `show`.
        addPicture({ url: msg.url, title: msg.caption || "Image", toolCallId: msg.tool_call_id, task: msg.task });
        return;
      }
      finalizeAssistant();
      if (image) {
        // No view yet: its card shows the image in full, so a canvas tab up front
        // is one per image nobody asked for. `openImage` registers one on demand.
        const title = msg.caption || "Image";
        const card = { kind: "artifact-image", id: nextId(), url: msg.url, title, source: msg.source } as const;
        set((s) => ({ items: [...s.items, card] }));
        addPicture({ url: msg.url, title, toolCallId: msg.tool_call_id ?? null, task: msg.task });
      } else if (msg.mime && msg.mime.startsWith("video/")) {
        const title = msg.caption || "Film";
        set((s) => ({
          items: [...s.items, { kind: "artifact-video", id: nextId(), url: msg.url, title }],
        }));
      } else {
        set((s) => ({
          items: [
            ...s.items,
            { kind: "artifact-file", id: nextId(), url: msg.url, caption: msg.caption || "Artifact" },
          ],
        }));
      }
    };

    const onUi = (msg: Extract<ServerMessage, { type: "ui" }>) => {
      // history_changed is an internal refresh signal, handled by the controller.
      if (msg.action === HISTORY_CHANGED) return;
      finalizeAssistant();
      set((s) => ({
        items: [...s.items, { kind: "ui-note", id: nextId(), action: msg.action, payload: msg.payload }],
      }));
    };

    const onInterrupt = (msg: Extract<ServerMessage, { type: "interrupt" }>) => {
      finalizeAssistant();
      set((s) => ({
        working: false,
        busy: false, // the turn is paused on the user; free the composer
        pending: addInterrupt(s.pending, msg, said.get(msg.interrupt_id)),
      }));
      get().showChat(); // the user is asked there
    };

    const onContext = (msg: Extract<ServerMessage, { type: "context" }>) => {
      const { type: _type, ...meter } = msg;
      set({ context: meter });
    };

    const onTurnEnd = (cancelled: boolean) => {
      const end = cancelled ? "stopped" : "done";
      set((s) => ({
        busy: false,
        working: false,
        pending: null,
        turnStartedAt: null,
        stoppingSince: null,
        liveAssistantId: null,
        // close the live reasoning once the turn is done, and settle a tool
        // step that never heard its end (the record replays those as done)
        items: settled(finalizeReasoning(s.items, s.liveReasoningId), end),
        subagents: Object.fromEntries(
          Object.entries(s.subagents).map(([task, did]) => [task, settled(did, end)]),
        ),
        liveReasoningId: null,
      }));
    };

    const addError = (message: string, retry: string | null) =>
      set((s) => ({ items: [...s.items, { kind: "error", id: nextId(), message, retry }] }));

    const onError = (message: string, command?: string) => {
      finalizeAssistant();
      set({ busy: false, working: false, turnStartedAt: null, stoppingSince: null });
      addError(message, command || get().pending ? null : get().lastPrompt || null);
    };

    // The server has the last word on what waits. A prompt this page sent as a turn's
    // first, while one was under way after all, waits too: it leaves the thread.
    const onQueue = (queue: QueuedItem[]) => {
      set((s) => {
        const waits = new Set(queue.map((item) => item.id));
        const running = queue.some((item) => item.running);
        const ran = s.queue.some((item) => item.running);
        return {
          queue,
          items: s.items.filter((it) => !(it.kind === "user" && it.sent && waits.has(it.sent))),
          // A command that waited is carried out between turns: busy meanwhile.
          ...(running && !ran ? { busy: true, working: true, turnStartedAt: Date.now() } : {}),
          ...(ran && !running ? { busy: false, working: false, turnStartedAt: null } : {}),
        };
      });
    };

    // The user's message goes under what the agent has done and said so far.
    const onJoined = (text: string) =>
      set((s) => ({
        liveAssistantId: null,
        liveReasoningId: null,
        items: [
          ...finalizeReasoning(s.items, s.liveReasoningId),
          { kind: "user", id: nextId(), text },
        ],
      }));

    const onTurnStart = (msg: Extract<ServerMessage, { type: "turn_start" }>) => {
      const shown = get().items.some((it) => it.kind === "user" && !!it.sent && it.sent === msg.id);
      if (!shown) get().startTurn(msg.text, msg.id);
      set((s) => ({ queue: s.queue.filter((item) => item.id !== msg.id) }));
    };

    // A compaction or a note about the turn: one line in the thread. A compaction can
    // arrive mid-turn, so it closes any open assistant/reasoning segment like a new
    // tool step does and leaves busy alone.
    const onNote = (text: string) => {
      set((s) => ({
        liveAssistantId: null,
        liveReasoningId: null,
        items: [
          ...finalizeReasoning(s.items, s.liveReasoningId),
          { kind: "sys-note", id: nextId(), text },
        ],
      }));
    };

    const onReplStart = (msg: Extract<ServerMessage, { type: "repl_start" }>) =>
      set((s) => ({ items: [...s.items, replStart(msg)] }));

    const onReplSetup = (msg: ReplSetupMessage) =>
      set((s) => {
        const setups = withSetup(s.setups, msg);
        // It runs now, which the list says once it is read again. Where packages were only
        // prepared, as for a plugin, it was not started.
        const started = /^Starting /m.test(setups.find((it) => it.at === msg.at && it.name === msg.name)?.log ?? "");
        const runs = msg.status === "done" && !msg.task && started;
        if (!runs || !s.plugins) return { setups };
        const repls = s.plugins.repls?.map((r) => (r.name === msg.name ? { ...r, running: true } : r));
        return { setups, plugins: { ...s.plugins, repls } };
      });

    // One that arrives when the user has sent the next message is out of date. One that
    // arrives while a command runs (/compact) shows when that is done.
    const onNextSteps = ({ stands, requests }: Extract<ServerMessage, { type: "next_steps" }>) => {
      const said = get().items.filter((it) => it.kind === "user" || it.kind === "assistant");
      if (!get().busy || said.at(-1)?.kind !== "user") set({ next: { stands, requests } });
    };

    const onNotice = (text: string) => {
      // A command the page waited for (/compact, a REPL's restart) has finished.
      set((s) => ({
        busy: false,
        working: false,
        turnStartedAt: null,
        items: [...s.items, { kind: "sys-note", id: nextId(), text }],
      }));
    };

    // The session as the server has it, the first message on every connection. It
    // replaces what the page showed (a reconnect or a switch rebuilds from it).
    const onSnapshot = (msg: Extract<ServerMessage, { type: "snapshot" }>) => {
      const before = get();
      const again = before.sessionId === shown;
      before.reset();
      shown = before.sessionId;
      rebuild(msg, before);
      if (again) set((s) => panelAsBefore(before, s));
    };

    // A running turn carries on from where it has got to.
    const rebuild = (msg: Extract<ServerMessage, { type: "snapshot" }>, { sessionId, meta }: SessionState) => {
      set({
        sessionId,
        meta,
        // Those that ended go by the server's clock, as the calls of the record do.
        setups: (msg.setups ?? []).reduce<ReplSetup[]>(
          (all, m) => withSetup(all, m, m.status === "running" ? undefined : m.at),
          [],
        ),
        context: msg.context ?? null,
        approvalMode: msg.approval_mode ?? null,
        queue: msg.queue ?? [],
      });
      get().replay(msg.messages);
      for (const missed of msg.missed ?? []) get().handle(missed);
      if (!msg.busy) return;
      get().beginWorking();
      // The turn's times are the server's clock: moved onto this page's, so its
      // clock and its steps' durations carry on from where they were.
      const skew = msg.now != null ? Date.now() - msg.now : 0;
      if (msg.started_at != null) set({ turnStartedAt: msg.started_at + skew });
      const moved = <M extends { at?: number }>(m: M): M => (m.at != null ? { ...m, at: m.at + skew } : m);
      for (const m of msg.turn) {
        if (m.type === "tool" || m.type === "repl_start") get().handle(moved(m));
        else if (m.type === "subagent" && (m.message.type === "tool" || m.message.type === "repl_start")) {
          get().handle({ ...m, message: moved(m.message) });
        } else get().handle(m);
      }
    };

    return {
      ...initialState,

      handle(msg) {
        if (msg.type === "snapshot") return onSnapshot(msg);
        // Anything but a side output means the agent produced content, so the
        // "thinking" indicator clears. Side outputs (a plot, a context tick) arrive
        // mid-turn while the agent keeps working, so they must not clear it. Nor must
        // the answer to a command the page did not wait for: a turn may run by then.
        const aside = answersAside(msg);
        if (!SIDE_OUTPUT_TYPES.has(msg.type) && !aside) set({ working: false });
        switch (msg.type) {
          case "text":
            return onText(msg.text);
          case "reasoning":
            return onReasoning(msg.text);
          case "tool":
            return onTool(msg);
          case "subagent":
            return onSubagent(msg);
          case "viz":
            return onViz(msg);
          case "artifact":
            return onArtifact(msg);
          case "interrupt":
            return onInterrupt(msg);
          case "interrupt_resolved":
            // As after a decision of our own: the card goes, the turn is running.
            return set({ pending: null, busy: true, working: true });
          case "context":
            return onContext(msg);
          case "approval_mode":
            return set({ approvalMode: msg.mode });
          case "turn_start":
            return onTurnStart(msg);
          case "user":
            return onJoined(msg.text);
          case "queue":
            return onQueue(msg.items);
          case "returned":
            return; // the controller puts it in the message box
          case "turn_end":
            return onTurnEnd(!!msg.cancelled);
          case "ui":
            return onUi(msg);
          case "popout_ready":
            return; // the controller navigates the waiting popup window
          case "notice":
            return aside ? get().addSysNote(msg.text) : onNotice(msg.text);
          case "compaction":
          case "note":
            return onNote(msg.text);
          case "repl_start":
            return onReplStart(msg);
          case "repl_setup":
            return onReplSetup(msg);
          case "next_steps":
            return onNextSteps(msg);
          case "error":
            return aside ? addError(msg.message, null) : onError(msg.message, msg.command);
        }
      },

      replay(messages) {
        for (const m of messages) {
          switch (m.type) {
            case "user":
              get().addUser(m.text);
              break;
            case "assistant":
              if (m.text)
                set((s) => ({
                  liveAssistantId: null,
                  items: [...s.items, { kind: "assistant", id: nextId(), text: m.text }],
                }));
              break;
            case "reasoning":
              if (m.text)
                set((s) => ({
                  items: [...s.items, { kind: "reasoning", id: nextId(), text: m.text, live: false }],
                }));
              break;
            case "tool":
              onTool(m);
              break;
            case "subagent":
              onSubagent(m);
              break;
            case "viz":
              onViz(m, true);
              break;
            case "artifact":
              onArtifact(m);
              break;
            case "compaction":
            case "note":
              onNote(m.text);
              break;
            case "repl_start":
              onReplStart(m);
              break;
            case "next_steps":
              onNextSteps(m);
              break;
          }
        }
        set({ liveAssistantId: null, liveReasoningId: null });
      },

      setConfig: (patch) => set(patch),
      // Another session's MCP servers, plugins and jobs are not this one's: their
      // dialogs start over.
      setSession: (id, meta) =>
        set((s) =>
          s.sessionId === id
            ? { sessionId: id, meta }
            : {
                sessionId: id,
                meta,
                mcp: null,
                mcpOpen: false,
                plugins: null,
                pluginsOpen: false,
                pluginChanging: null,
                pluginChangeOn: false,
                pluginChangeSlow: false,
                jobs: null,
              },
        ),
      setModel: (model) => set({ model }),
      setModelMenu: (modelMenu) => set({ modelMenu }),
      setContextView: (patch) => set((s) => ({ contextView: { ...s.contextView, ...patch } })),
      setHistory: (history) => set({ history }),
      setCredentials: (credentials) => set({ credentials }),
      openApiKeys: (required) => set({ apiKeys: { open: true, required } }),
      closeApiKeys: () => set({ apiKeys: { open: false, required: null } }),
      setUpdate: (patch) => set((s) => ({ update: { ...s.update, ...patch } })),

      reset: () => {
        keepSaid();
        shown = null;
        set((s) => ({
          ...initialState,
          // keep the connection-independent config
          welcome: s.welcome,
          branding: s.branding,
          versions: s.versions,
          model: s.model,
          models: s.models,
          pinned: s.pinned,
          modelSettings: s.modelSettings,
          history: s.history,
          projects: s.projects,
          project: s.project,
          needsFolder: s.needsFolder,
          panelOpen: s.panelOpen,
          panelOver: s.panelOver,
          // key status is account-wide, not per-session; keep it across a reset
          credentials: s.credentials,
          // an update outlives the session it was started from
          update: s.update,
          settingsView: s.settingsView,
          settings: s.settings,
          // skills belong to the folder, not the chat: keep them for the slash menu
          skills: s.skills,
          // a reconnect resets the thread mid-recovery; keep the bar until the socket
          // reopens (the new socket's onopen clears it)
          reconnecting: s.reconnecting,
        }));
      },

      addUser: (text) =>
        set((s) => ({
          liveAssistantId: null,
          items: [...s.items, { kind: "user", id: nextId(), text }],
        })),

      startTurn: (text, sent) =>
        set((s) => ({
          busy: true,
          working: true,
          turnStartedAt: Date.now(),
          lastPrompt: text,
          next: null,
          liveAssistantId: null,
          items: [...s.items, { kind: "user", id: nextId(), text, sent }],
        })),

      enqueue: (item) => set((s) => ({ queue: [...s.queue, item] })),

      beginWorking: () =>
        set((s) => ({
          busy: true,
          working: true,
          turnStartedAt: (s.busy && s.turnStartedAt) || Date.now(),
        })),

      // A command that waited runs to its end: a stop ends only a turn.
      markStopping: () =>
        set((s) =>
          s.queue.some((item) => item.running) ? {} : { stoppingSince: s.stoppingSince ?? Date.now() },
        ),

      pinBottom: () => set((s) => ({ bottomPin: s.bottomPin + 1 })),

      clearInterrupt: () => {
        // Should it come back, the server did not take the answers: the last is open again.
        const asking = get().pending?.asking;
        if (asking) keepSaid(withSaid(asking, { answer: undefined }));
        set({ pending: null });
      },
      // A declined call never runs, so no tool event ends its card. The approval
      // names calls by tool and arguments, which is how the card is found.
      markRejected: (actions) =>
        set((s) => {
          const call = (name: string | null, args: unknown) => `${name} ${JSON.stringify(args ?? {})}`;
          const declined = new Set(actions.map((a) => call(a.name, a.args)));
          return {
            items: s.items.map((it) =>
              it.kind === "tool" && it.status === "running" && declined.has(call(it.name, it.args))
                ? { ...it, status: "rejected" as const }
                : it,
            ),
          };
        }),

      addSysNote: (text, level, ask) =>
        set((s) => ({ items: [...s.items, { kind: "sys-note", id: nextId(), text, level, ask }] })),

      addHelp: () => set((s) => ({ items: [...s.items, { kind: "help", id: nextId() }] })),

      openView: (id, arrived) =>
        set((s) => {
          const v = s.views[id];
          if (!v) return {};
          // The thread's chip is the way back after a tab was closed: reopening
          // re-pins it (downgraded already if it was live; regenerate revives it).
          const views = v.closed ? { ...s.views, [id]: { ...v, closed: false } } : s.views;
          const viewOrder = s.viewOrder.includes(id) ? s.viewOrder : [...s.viewOrder, id];
          // An overview that lies over the page would cover what was opened from it.
          const aside = s.panelOver && !arrived ? { panelOpen: false, panelOver: false } : {};
          return { views, viewOrder, activeView: id, canvasOpen: true, ...aside };
        }),

      openImage: (url, title) => {
        const id = viewIdOf({ url });
        upsertView({ id, url, title, kind: "image", poster: url, nonce: 0 }, false);
        get().openView(id);
      },

      openFile: (url, title) => {
        if (url === STUDY_LINK) return get().openStudy("investigation");
        // A link to a plot's still, or to a page, opens the view that shows it.
        const shown = viewOfFile(get().views, get().sessionId, get().project, url);
        if (shown) return get().openView(shown);
        if (/\/picture\?path=/.test(url)) return get().openImage(url, title);
        const id = viewIdOf({ url });
        upsertView({ id, url, title, kind: "file", nonce: 0 }, false);
        get().openView(id);
      },

      openFiles: () => {
        const sid = get().sessionId;
        if (!sid) return;
        const url = withBase(`/sessions/${sid}/files`);
        upsertView({ id: "files", url, title: "Files", kind: "files", nonce: 0 }, false);
        get().openView("files");
      },

      openSite: (url = "") => {
        const tabs = get().viewOrder.map((id) => get().views[id]).filter((v) => v.kind === "site");
        const tab = url ? tabs.find((v) => siteOf(v.at || v.url) === siteOf(url)) : tabs.at(-1);
        const id = tab?.id ?? `site:${nextId()}`;
        if (!tab) upsertView({ id, url, title: KIND_LABEL.site, kind: "site", nonce: 0 }, false);
        else if (url) upsertView({ ...tab, url }, false);
        get().openView(id, !!url);
        return id;
      },

      siteAt: (id, at, title) => {
        const view = get().views[id];
        if (view) upsertView({ ...view, at, title: title || KIND_LABEL.site }, false);
      },

      openSubagent: (task) => {
        const step = get().items.find((it): it is ToolItem => it.kind === "tool" && it.toolCallId === task);
        if (!step) return;
        const id = `subagent:${task}`;
        upsertView({ id, url: "", title: taskTitle(step), kind: "subagent", nonce: 0, task }, false);
        get().openView(id);
      },

      openRepl: (name, task) => {
        const step = task && get().items.find((it): it is ToolItem => it.kind === "tool" && it.toolCallId === task);
        const id = `repl:${name}${step ? `:${task}` : ""}`;
        const title = step ? `${name}: ${taskTitle(step)}` : name;
        upsertView({ id, url: "", title, kind: "repl", nonce: 0, repl: name, task: step ? task : undefined }, false);
        get().openView(id);
      },

      openStudy: (tab) => {
        get().setStudy({ tab });
        upsertView({ id: "study", url: "", title: KIND_LABEL.study, kind: "study", nonce: 0 }, false);
        get().openView("study");
      },

      setStudy: (patch) => set((s) => ({ study: { ...s.study, ...patch } })),

      view: (viewing) => set({ viewing }),

      openPicture: (picture) => {
        set({ viewing: null });
        if (picture.viewId && get().views[picture.viewId]) get().openView(picture.viewId);
        else get().openImage(picture.url, picture.title);
      },

      closeCanvas: () => set({ canvasOpen: false, canvasFull: false }),

      setCanvasFull: (canvasFull) => set({ canvasFull }),

      showChat: () => (isOverlaid() ? get().closeCanvas() : set({ canvasFull: false })),

      removeView: (id) => {
        // Removing the tab releases its live frame too; the figure's recorded
        // code (the regenerate button on a re-pinned view) is how it comes back.
        const sid = get().sessionId;
        if (sid) framePool.release(sid, id);
        set((s) => {
          const v = s.views[id];
          if (!v) return {};
          // Keep the record, marked closed, so the thread's chip can reopen it.
          // A live view downgrades on close: its frame is gone, and a fresh one
          // on the same figure would come up corrupt, so the reopened tab shows
          // the poster (or an expired note) and regenerate brings it back live.
          const downgraded: View = !v.live
            ? v
            : v.poster
              ? { ...v, live: false, url: v.poster }
              : { ...v, live: false, expired: true };
          const views = { ...s.views, [id]: { ...downgraded, closed: true } };
          const viewOrder = s.viewOrder.filter((x) => x !== id);
          let { activeView, canvasOpen, canvasFull } = s;
          if (activeView === id) {
            activeView = viewOrder[viewOrder.length - 1] ?? null;
            // Fall back to another view if the canvas was open; never re-open one the
            // user had closed.
            canvasOpen = canvasOpen && activeView !== null;
            canvasFull = canvasFull && canvasOpen;
          }
          return { views, viewOrder, activeView, canvasOpen, canvasFull };
        });
      },

      pinDoc: (url, title, slot, chip = true) => {
        const msg = { type: "viz", url, title, kind: "report", slot, poster: null } as const;
        onViz(msg, false, chip);
        get().openView(viewIdOf(msg)); // asked for, so it opens on a phone too
      },

      setViewMode: (id, mode) =>
        set((s) =>
          s.views[id] ? { views: { ...s.views, [id]: { ...s.views[id], mode } } } : {},
        ),

      setViewSize: (id, width, height) =>
        set((s) =>
          s.views[id] ? { views: { ...s.views, [id]: { ...s.views[id], width, height } } } : {},
        ),

      downgradeView: (id) => {
        // The view's frame is gone (released past the pool cap, or explicitly):
        // fall back to the poster, or mark it expired when there is none. The
        // regenerate button (its `record`) is the way back to a live figure.
        const sid = get().sessionId;
        if (sid) framePool.release(sid, id);
        set((s) => {
          const v = s.views[id];
          if (!v) return {};
          const next: View = v.poster
            ? { ...v, live: false, url: v.poster }
            : { ...v, live: false, expired: true };
          return { views: { ...s.views, [id]: next } };
        });
      },
    };
  });
}
