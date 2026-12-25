// The application controller: the imperative glue between the store, the REST API,
// and the WebSocket transport. Components call these high-level commands; the
// controller decides what to send, what to fetch, and how to update the store.
// Kept out of React so the flow is one readable unit (and the store stays pure).

import type { StoreApi } from "zustand/vanilla";

import {
  ApiError,
  api,
  type HistoryEntry,
  type ModelMenu,
  type ModelSettings,
  type ModelSettingsPatch,
  type Changes,
  type PluginsListing,
  type ProjectSettings,
  type Setting,
  type SettingsListing,
  type SkillInfo,
  type SkillsListing,
  type McpListing,
  type SysimageChoice,
  type UpdateStatus,
  type UserSettings,
} from "./api";
import { framePool } from "./canvas/framePool";
import { stageSize } from "./canvas/stageSize";
import { copyText } from "./clipboard";
import { draftOf, messageOf, tooLarge, withoutPastes, type Draft } from "./draft";
import { capitalize } from "./format";
import { hostApiUrl, hostContext } from "./hostContext";
import { type ClientMessage, HISTORY_CHANGED, type ServerMessage } from "./protocol";
import { readStored, writeStored } from "./storage";
import {
  chatStarted,
  replyDecision,
  type CredentialPrompt,
  type SessionStore,
  type SettingsView,
} from "./store";
import { Transport } from "./transport";

/** Why a plugin change was refused; `ask` is what to ask the agent, when it can
 *  do what the user was refused. */
export interface Refusal {
  text: string;
  ask?: string;
  /** The folder named is not there, and can be made. */
  missing?: boolean;
}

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

const APPROVAL_MODES = ["ask", "workspace", "auto"];

const RESTARTED_NOTE =
  "Resumed this session. The chat is restored, but variables and loaded packages " +
  "from earlier turns are gone. Files and artifacts are intact.";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Status readings in a row an update may leave unanswered before the page takes
// it as restarting.
const UPDATE_UNANSWERED = 5;

// After this long, a plugin change says what it waits for.
const SLOW_CHANGE_MS = 5000;
// How often a plugin change the page has no request for is read again.
const PLUGINS_POLL_MS = 3000;

// A call that may start a REPL or install a package a plugin needs.
const SETUP_CALL = /^((run|reset)_(julia|python)|plot_julia|recapture_(julia_)?plot|execute)$/;

// How often the chat list is read again while a chat the page has left works.
const OTHERS_POLL_MS = 4000;

// Remembers across the reload into an updated server that the page asked for it.
const UPDATED_KEY = "ja_updated";
// The project used last, which a server started outside a project opens.
const PROJECT_KEY = "makker.project";
// "off" when a finished chat is not to be notified of.
const NOTIFY_KEY = "makker.notify";
// Whether the session panel is shown: "open" or "closed".
const PANEL_KEY = "makker.panel";
// What this tab had open (`TabPlace`), so a reload of it comes back to that chat.
const TAB_KEY = "makker.tab";

/** Where a tab was, and the server folder it was there under. */
interface TabPlace {
  launch: string | null;
  project: string | null;
  session: string | null;
}

function readTab(): TabPlace | null {
  try {
    const place = JSON.parse(readStored("session", TAB_KEY) ?? "null");
    return place && typeof place === "object" ? (place as TabPlace) : null;
  } catch {
    return null;
  }
}

/** The credential prompt carried by a `credential_required` API error, or null. */
function credentialRequiredOf(e: unknown): CredentialPrompt | null {
  if (!(e instanceof ApiError) || !e.detail || typeof e.detail !== "object") return null;
  const d = e.detail as Record<string, unknown>;
  if (d.error !== "credential_required") return null;
  return {
    provider: String(d.provider ?? ""),
    label: String(d.label ?? ""),
    env_var: String(d.env_var ?? ""),
  };
}

/** A useful server-provided refusal when one exists, with a stable fallback for
 * transport errors and non-string structured responses. */
function failureMessage(e: unknown, fallback: string): string {
  // The server words a refusal to follow on from "could not": shown on its own, a
  // sentence. A structured refusal carries its sentence as `message`.
  const detail = e instanceof ApiError ? e.detail : null;
  const said = typeof detail === "string" ? detail : (detail as { message?: unknown } | null)?.message;
  if (typeof said === "string" && said.trim()) return capitalize(said);
  if (e instanceof Error && e.message.trim()) return e.message;
  return fallback;
}

/** Settings with changes in them, as the page shows them until the server answers. */
function changed<S extends object>(settings: S, changes: object): S {
  const next = { ...settings } as Record<string, unknown>;
  for (const [name, value] of Object.entries(changes)) {
    next[name] = { ...(next[name] as Setting<unknown>), value };
  }
  return next as S;
}

/** Download what an address serves, under `name` or the name the server gives it. */
function download(href: string, name = ""): void {
  const a = document.createElement("a");
  a.href = href;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** Fill the synchronous placeholder shown while a live plot is replayed.
 *
 * Plot titles can originate in model-produced artifact metadata. Keep them in
 * DOM text properties rather than interpolating them into HTML, so a title is
 * always a title and can never become markup in the app's origin. */
export function preparePopoutDocument(doc: Document, title: string): void {
  doc.title = title;
  doc.body.style.cssText =
    "margin:0;display:grid;place-items:center;height:100vh;font:14px system-ui;color:#556";
  doc.body.textContent = "Preparing an independent view…";
}

type Prompt = Extract<ClientMessage, { type: "prompt" }> & { id: string };
type Command = Extract<ClientMessage, { type: "command" }>["command"];
/** A command that waits for a connection, under its id in the queue. */
type HeldCommand = { id: string; run: () => void };

export class Controller {
  readonly transport: Transport;
  private notifyAsked = false;
  private promptHistory: Draft[] = [];
  private historyPos = -1;
  private historyDraft = "";
  // The composer registers a sink so an uploaded file's path can be appended to the
  // message box, whether the upload came from the attach button or a drag-drop.
  private composerSink: ((text: string) => void) | null = null;
  // And one for messages that waited and come back unsent, ahead of the draft.
  private returnSink: ((draft: Draft) => void) | null = null;
  // The prompts and commands the user sent while no socket was ready (before the first
  // session is ready, or during a reconnect); delivered in order once the session's
  // snapshot arrives.
  private held: (Prompt | HeldCommand)[] = [];
  private sent = 0;
  // Said in the thread once the session's snapshot has replaced it.
  private arrivalNote: string | null = null;
  // The chats the page has left that were working at the last look, and the
  // timer for the next look (`followOthers`).
  private othersWorking = new Set<string>();
  private othersPoll: ReturnType<typeof setTimeout> | undefined;
  // Chats that finished a turn after the page left them, until they are opened.
  private unseen = new Set<string>();
  // True while a reconnect is in flight, so a second trigger does not start another.
  private recovering = false;
  // The chat whose connection could not be got back.
  private lost: string | null = null;
  // Set while a past chat is opened in place of the one shown (`resume`): a chat that
  // still starts, or whose connection broke, gives way to it.
  private opening: object | null = null;
  // Bumped per reenter so a superseding one (e.g. a sidebar switch during a reconnect)
  // makes the older flow bail instead of the two clobbering each other's socket.
  private reenterSeq = 0;
  // Session setup may spend minutes reconciling and precompiling its Julia env.
  // A prompt sent during that window is queued for the same request, not allowed
  // to start a second environment preparation concurrently. The start in flight
  // is held by its `reenterSeq` and the folder it is for: one for another folder
  // supersedes it.
  private starting: { seq: number; workspace: string | undefined } | null = null;
  // True until the loaded page has its chat, a new one or the one it showed before
  // a reload: a prompt sent meanwhile waits for it rather than start another
  // (`deliver`).
  private arriving = false;
  // True from starting an update until it ends or the page reloads into the new
  // server. The server closes every session for it, so nothing reconnects meanwhile.
  private updating = false;
  // What to do once a missing API key is saved: re-run the action the key blocked
  // (start the session, reopen a chat, or apply the model switch), on another model
  // when one was chosen instead. Cleared when the modal closes.
  private keyRetry: ((model?: string) => void) | null = null;
  // What the model menu chooses for, when that is not the open chat: an action a
  // missing key blocked. Cleared when the menu closes.
  private choosingFor: ((model?: string) => void) | null = null;
  // The model new chats in the open project start on; the open one can run another.
  private startModel: string | null = null;
  private settingsSeq = 0;
  private settingsQueue: Promise<unknown> = Promise.resolve();
  // As the server last listed them; the page can show a change ahead of its answer.
  private settingsRead: SettingsListing | null = null;
  /** Memory measurements under way, by model (`measureModel`). */
  private measuring = new Map<string, Promise<void>>();
  // Popup windows waiting for their `popout_ready` answer, per plot record (a
  // popup must be opened synchronously in the click to beat popup blockers, so
  // it exists before the server has replayed the figure).
  private pendingPopouts = new Map<string, Window[]>();

  constructor(private store: StoreApi<SessionStore>) {
    this.transport = new Transport(
      store,
      (msg) => this.effects(msg),
      () => void this.reconnect(),
      () => this.sendHeld(),
    );
    // Re-read the session list when the tab comes back to the front: a host can
    // be evicted while the tab is in the background, which clears a live marker
    // this client is never told about.
    //
    // A phone cuts a hidden page's connection, and may have used up the tries to
    // get it back before the page is looked at again.
    const again = () => {
      if (this.lost && this.lost === this.s.sessionId) void this.reconnect();
    };
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") return;
      void this.refreshHistory();
      again();
    });
    window.addEventListener("online", again);
    // Keep the server's canvas-size hint fresh across window resizes, so a plot
    // made mid-turn is shaped for the panel as it is now, not as it was when
    // the turn started. Debounced: only the settled size matters.
    //
    // The listeners live as long as the page does, so none is torn down.
    let resizeTimer: ReturnType<typeof setTimeout> | undefined;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => this.sendCanvasHint(), 400);
    });
  }

  private get s() {
    return this.store.getState();
  }

  // --- startup --------------------------------------------------------------

  async init(): Promise<void> {
    this.arriving = true;
    try {
      await this.arrive();
    } finally {
      this.arriving = false;
      // The load failed before it had a chat: a prompt sent meanwhile starts one.
      // One that waits for an API key goes out once that is there.
      const waits = this.s.sessionId || this.starting || this.keyRetry;
      if (this.held.length && !waits) void this.startSession();
    }
  }

  private async arrive(): Promise<void> {
    const [listing, credentials, versions] = await Promise.all([
      api.projects(),
      api.credentials(),
      api.version(),
    ]);
    const projects = listing.projects;
    const listed = (path: string | null | undefined) =>
      path ? projects.find((p) => p.path === path) : undefined;
    const launch = projects.find((p) => p.launch);
    // A reload goes back to where this tab was, unless the server now runs from
    // another folder. Otherwise a server started in a project opens that project,
    // and one started outside a project opens the one used last.
    const tab = readTab();
    const back = tab && tab.launch === (launch?.path ?? null) ? tab : null;
    const open =
      listed(back?.project) ??
      launch ??
      listed(readStored("local", PROJECT_KEY)) ??
      (listing.needs_folder ? projects[0] : undefined);
    const needsFolder = Boolean(listing.needs_folder) && !open;
    // The overview as it was left: off until it is turned on, and aside where
    // the chat has no room beside it.
    const panel = readStored("local", PANEL_KEY) === "open";
    this.panelAside = panel && !this.panelFits;
    this.store.setState({
      panelOpen: panel && this.panelFits,
      projects,
      project: open?.path ?? null,
      needsFolder,
      versions,
      credentials,
    });
    await this.readProject();
    void this.refreshAvailableModels();
    this.refreshHistory();
    this.watchHostContext();
    if (back?.session && open && open.path === back.project) {
      await this.comeBack(back.session, open.path);
    } else if (!needsFolder) {
      // Without a folder there is nowhere to start: the sidebar asks for one.
      await this.startSession();
    }
    await this.noteFinishedUpdate();
  }

  /** Reopen the chat this tab showed before a reload, or start one when it is
   *  gone. Retried briefly: the server may not have let go of the old page's
   *  socket yet. */
  private async comeBack(id: string, project: string, model?: string): Promise<void> {
    this.opening = {};
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        await this.reenter(id, project, model);
        return;
      } catch (e) {
        if (this.askForKey(e, (other) => void this.comeBack(id, project, other))) return;
        if (!(e instanceof ApiError) || e.status !== 409) break;
        await sleep(500 * 2 ** attempt);
      }
    }
    this.store.setState({ meta: "" });
    await this.startSession();
  }

  /** Remember where the page is: for a reload of this tab, and the project for a
   *  server started outside one. */
  private rememberPlace(session = this.s.sessionId): void {
    const { project } = this.s;
    if (session) this.unseen.delete(session); // seen now
    if (project) writeStored("local", PROJECT_KEY, project);
    const launch = this.s.projects.find((p) => p.launch)?.path ?? null;
    const place: TabPlace = { launch, project, session };
    writeStored("session", TAB_KEY, JSON.stringify(place));
  }

  /** Forward later changes to the host application's selection to the session.
   *
   *  The launch value rides in on create and resume; this covers the host
   *  changing it while a conversation is open. A send that finds no socket is
   *  dropped on purpose: every path that opens one (create, resume, reconnect)
   *  carries the current selection in its request, so the session cannot be left
   *  behind by a change it missed.
   *
   *  Never torn down, because it lives as long as the page does: `init` runs
   *  once, and a reload replaces the whole controller along with the listener. */
  private watchHostContext(): void {
    hostContext.listen();
    hostContext.subscribe((context) => {
      this.transport.send({ type: "host_context", context });
    });
  }

  /** A project's folder for a request: none for the server's own. */
  private workspaceOf(path: string | null): string | undefined {
    const project = this.s.projects.find((p) => p.path === path);
    return project && !project.launch ? project.path : undefined;
  }

  /** The folder of the project the open chat is in. */
  private get workspace(): string | undefined {
    return this.workspaceOf(this.s.project);
  }

  /** What a project's welcome says, and the model it is set to. */
  private async projectStart(path: string | null) {
    const workspace = this.workspaceOf(path);
    const [start, models] = await Promise.all([api.start(workspace), api.models(workspace)]);
    return {
      welcome: start.welcome || null,
      branding: start.branding || null,
      model: models.default ?? null,
      // The catalog is the same in every project, and may hold more by now.
      ...(this.s.models.length ? {} : { models: models.models || [] }),
    };
  }

  /** Show what the open project's sessions start with, unless the page has
   *  moved to another project by the time it is read. */
  private async readProject(): Promise<void> {
    const path = this.s.project;
    const start = await this.projectStart(path);
    if (this.s.project !== path) return;
    this.startModel = start.model;
    this.store.setState(start);
  }

  /** The page moves to a project: what its sessions start with, its files. */
  private async enterProject(path: string): Promise<void> {
    if (path === this.s.project) return;
    this.store.setState({ project: path, needsFolder: false });
    this.rememberPlace(null); // the chat open now is in the project left
    await this.readProject();
  }

  /** Start a new chat in one of the listed projects. */
  async newChatIn(path: string): Promise<void> {
    await this.enterProject(path);
    // Another project was chosen meanwhile: its own chat is the one to start.
    if (this.s.project === path) await this.newChat();
  }

  /** Put a folder on the list and open it, made first when `create` says so.
   *  The server's refusal, or `null`. */
  async addProject(path: string, create = false): Promise<Refusal | null> {
    try {
      const added = await api.openProject(path, create);
      this.store.setState({ projects: (await api.projects()).projects });
      // Not waited for: its first session can take minutes, and says in the
      // thread how it goes.
      void this.newChatIn(added.path);
      return null;
    } catch (e) {
      const missing = e instanceof ApiError && e.status === 404;
      return { text: failureMessage(e, "Could not open that folder."), missing };
    }
  }

  /** Take a project off the list. The open one gives way to the server's own. */
  async closeProject(path: string): Promise<void> {
    try {
      await api.closeProject(path);
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not remove the project."), "warn");
      return;
    }
    const { projects, needs_folder } = await api.projects();
    this.store.setState({ projects });
    const open = path === this.s.project;
    // The server's own folder, or failing that the project used last.
    const next = projects.find((p) => p.launch) ?? projects[0];
    if (open && next) return this.newChatIn(next.path);
    // None is left: a server started outside a project asks for a folder, as at first.
    if (open) this.store.setState({ project: null, needsFolder: Boolean(needs_folder) });
    await this.refreshHistory();
  }

  async refreshCredentials(): Promise<void> {
    this.s.setCredentials(await api.credentials());
  }

  async refreshAvailableModels(): Promise<void> {
    const available = await api.liveModels();
    if (available.models.length) this.store.setState({ models: available.models });
  }

  async startSession(): Promise<void> {
    const workspace = this.workspace;
    if (this.starting && this.starting.workspace === workspace) return;
    // Supersede any in-flight reenter: starting fresh (init or /new) must win over a
    // reconnect that is still trying to get back to the old session. A reenter
    // started after this one supersedes it in turn (a past chat clicked meanwhile),
    // and so does a start in another project.
    const seq = ++this.reenterSeq;
    const stale = () => seq !== this.reenterSeq;
    this.opening = null;
    this.starting = { seq, workspace };
    const label = this.s.branding?.display_name || "the session";
    this.store.setState({ meta: `starting ${label}…` });
    try {
      const { session_id } = await api.createSession({
        // The model the control shows, so a new chat runs what the page says.
        model: this.s.model ?? undefined,
        workspace,
        host_context: hostContext.current() ?? undefined,
        host_api: hostApiUrl ?? undefined,
      });
      if (stale()) {
        // Nobody will use it: let go of its kernel.
        void api.stopSession(session_id).catch(() => undefined);
        return;
      }
      this.s.setSession(session_id, "");
      this.store.setState({ meta: "" });
      this.rememberPlace();
      this.transport.open(session_id);
    } catch (e) {
      // Superseded: only the start the page waits for says how it went.
      if (stale()) return;
      const again = (other?: string) =>
        void (other ? this.chooseBeforeSession(other) : this.startSession());
      if (this.askForKey(e, again)) return;
      const message = failureMessage(e, "Could not start a session.");
      this.returnHeld();
      const meta = "could not start a session";
      this.store.setState({ meta, busy: false, working: false, reconnecting: false });
      this.s.addSysNote(message, "warn");
    } finally {
      if (this.starting?.seq === seq) this.starting = null;
      // Starting a session can make the Julia environment, which can update it.
      this.refreshVersions();
    }
  }

  /** Re-read what the server runs, after anything that may have changed it. */
  private refreshVersions(): void {
    void api.version().then((versions) => this.store.setState({ versions }));
  }

  // --- updates --------------------------------------------------------------

  /** Open the update dialog, showing what an update would do here. */
  async openUpdate(): Promise<void> {
    const setUpdate = this.s.setUpdate;
    setUpdate({ open: true, status: null, phase: "idle", lines: [], error: null });
    const status = await api.updateStatus();
    setUpdate({ status });
    // Another tab may have started one: follow it rather than offer a second.
    const job = status?.job;
    if (job && (job.state === "running" || job.state === "restarting")) {
      this.updating = true;
      this.transport.close();
      setUpdate({ phase: job.state, lines: job.lines });
      void this.followUpdate(status);
    }
  }

  /** Close the dialog. Not while an update runs: the page has to follow it. */
  closeUpdate(): void {
    const { phase } = this.s.update;
    if (phase === "starting" || phase === "running" || phase === "restarting") return;
    this.s.setUpdate({ open: false });
    // The update closed the sessions; pick the conversation back up.
    if (phase === "done" || phase === "failed") {
      this.s.setUpdate({ phase: "idle", lines: [], error: null });
      if (this.s.sessionId) void this.reconnect();
      else void this.startSession();
    }
  }

  /** Start updating: Makker itself first if `install`, then the environment. */
  async startUpdate(install: boolean, sysimage: SysimageChoice | null): Promise<void> {
    const setUpdate = this.s.setUpdate;
    setUpdate({ phase: "starting", error: null });
    // Set before asking: the server closes this page's session as it accepts, and
    // that must not set off a reconnect.
    this.updating = true;
    let status: UpdateStatus;
    try {
      status = await api.startUpdate({ install, sysimage });
    } catch (e) {
      // Refused before anything ran (a turn is still going, say): the session is
      // untouched, so say why and let the user try again.
      this.updating = false;
      setUpdate({ phase: "idle", error: failureMessage(e, "Could not start the update.") });
      return;
    }
    this.returnHeld();
    this.transport.close();
    this.store.setState({ busy: false, working: false });
    setUpdate({ phase: "running", lines: [] });
    await this.followUpdate(status);
  }

  /** Show the update's output until it ends, or until the server restarts. */
  private async followUpdate(status: UpdateStatus | null): Promise<void> {
    const setUpdate = this.s.setUpdate;
    const boot = this.s.versions?.boot ?? null;
    let next = status?.job?.next ?? 0;
    let unanswered = 0;
    for (;;) {
      await sleep(1000);
      const now = await api.updateStatus(next);
      // No answer: the server has gone to restart, or one request failed. An
      // update that does not restart (the environment alone) goes on answering,
      // so a few in a row are needed before it counts as gone, unless it said
      // it restarts.
      if (now === null && this.s.update.phase !== "restarting") {
        if (++unanswered < UPDATE_UNANSWERED) continue;
      }
      unanswered = 0;
      // Gone, or a new server without the job: the restart is under way.
      if (!now?.job) break;
      const job = now.job;
      next = job.next;
      setUpdate({ lines: [...this.s.update.lines, ...job.lines], error: job.error });
      if (job.state === "done" || job.state === "failed") {
        this.updating = false;
        setUpdate({ phase: job.state });
        if (job.state === "done" && !job.install) {
          // Earlier notes in the thread said it was out of date.
          this.s.addSysNote("Updated this folder's Julia environment.");
        }
        this.refreshVersions();
        return;
      }
      if (job.state === "restarting") setUpdate({ phase: "restarting" });
    }
    await this.waitForRestart(boot);
  }

  /** Reload into the new server once it answers; the page it serves may be new too. */
  private async waitForRestart(boot: string | null): Promise<void> {
    this.s.setUpdate({ phase: "restarting" });
    // Starting can include preparing the Julia environment. In a separate window the
    // whole update runs first, maybe rebuilding a system image.
    const separateWindow = this.s.update.status?.separate_window ?? false;
    const deadline = Date.now() + (separateWindow ? 60 : 10) * 60_000;
    while (Date.now() < deadline) {
      await sleep(1500);
      const versions = await api.version();
      if (versions.boot && versions.boot !== boot) {
        writeStored("session", UPDATED_KEY, versions.makker ?? "");
        window.location.reload();
        return;
      }
    }
    this.updating = false;
    this.s.setUpdate({
      phase: "failed",
      error: separateWindow
        ? "Makker hasn't come back after updating. Check the window it updates in."
        : "Makker hasn't come back after updating. Check the terminal it runs in.",
    });
  }

  /** After the reload into an updated server, say once how the update went. */
  private async noteFinishedUpdate(): Promise<void> {
    const version = readStored("session", UPDATED_KEY);
    writeStored("session", UPDATED_KEY, null);
    if (version === null) return;
    // The new server keeps the outcome: this page may not have seen the update run.
    const status = await api.updateStatus();
    const job = status?.job;
    if (job?.state === "failed") {
      this.s.setUpdate({ open: true, status, phase: "failed", lines: job.lines, error: job.error });
      return;
    }
    const note = version ? `Updated to Makker ${version}.` : "Makker was updated.";
    // The chat the page comes back to replaces the thread when it arrives.
    if (this.s.sessionId && !this.transport.isOpen()) {
      this.arrivalNote = this.arrivalNote ? `${this.arrivalNote} ${note}` : note;
    } else {
      this.s.addSysNote(note);
    }
  }

  // Deliver what was held while no socket was open (see `held`), now that the
  // session's snapshot has replaced the thread, which prompts are shown in again. The
  // canvas hint rides ahead of them, as in `deliver`: the first plot of a new
  // session should be shaped for the panel too.
  private sendHeld(): void {
    const held = this.held;
    this.held = [];
    if (held.length) this.sendCanvasHint();
    for (const item of held) {
      if ("run" in item) {
        item.run();
        continue;
      }
      this.show(item);
      this.transport.send(item);
    }
  }

  // Put the held prompts back in the message box: there is no session to send them to.
  // The commands wait on for one, unless the chat they were meant for is `left`.
  private returnHeld(left = false): void {
    const prompts = this.held.filter((item) => "text" in item);
    this.unshow(left ? this.held : prompts);
    this.held = left ? [] : this.held.filter((item) => "run" in item);
    if (prompts.length) this.giveBack(prompts.map(({ text }) => text).join("\n\n"));
  }

  // Put what was not sent in the message box, with the long texts pasted into it
  // beside it again.
  private giveBack(text: string): void {
    this.returnSink?.(draftOf(text, this.promptHistory.flatMap(({ pastes }) => pastes)));
  }

  private effects(sent: ServerMessage): void {
    // A subagent's call starts a job or a REPL as the agent's own does.
    const msg = sent.type === "subagent" ? sent.message : sent;
    if (msg.type === "snapshot") {
      // The session's own model, which a reattach keeps whatever this page last chose.
      if (msg.model && msg.model !== this.s.model) this.s.setModel(msg.model);
      if (this.arrivalNote) this.s.addSysNote(this.arrivalNote);
      this.arrivalNote = null;
      for (const missed of msg.missed ?? []) this.effects(missed);
      void this.refreshSkills();
      void this.refreshJobs();
      void this.refreshPlugins();
      if (this.s.panelOpen) void this.refreshMcp();
    } else if (msg.type === "warm" || msg.type === "notice") {
      void this.refreshPlugins(); // Julia runs now, or a REPL was restarted
    } else if (msg.type === "plugins_changed") {
      // A change that waited for the turn: the plugins bring skills and servers.
      void this.refreshPlugins();
      void this.refreshSkills();
      if (this.s.mcp) void this.refreshMcp();
    } else if (msg.type === "model" && msg.model) {
      // The model control shows the switch; no note, so a new chat keeps its examples.
      // Another one than before is saved as the project's.
      if (msg.model !== this.s.model) this.startModel = msg.model;
      this.s.setModel(msg.model);
    } else if (msg.type === "turn_end") {
      this.refreshHistory();
      // The agent may have written a skill this turn, started a job, or a REPL.
      void this.refreshSkills();
      void this.refreshJobs();
      void this.refreshPlugins();
      // Not while more waits: the agent goes straight on with it.
      const waits = this.s.queue.some((item) => !item.command);
      if (!msg.cancelled && !waits) this.notifyDone("The agent finished your turn.");
    } else if (msg.type === "returned") {
      this.giveBack(msg.text);
    } else if (msg.type === "tool" && (msg.event === "finished" || msg.event === "error")) {
      void this.refreshJobs(); // the call may have started one
      // The agent changed its own plugins, and with them the servers they start.
      if (msg.name === "add_plugin" || msg.name === "remove_plugin") {
        void this.refreshPlugins();
        if (this.s.mcp) void this.refreshMcp();
      }
      // Or started a REPL, perhaps again on another environment, or installed
      // a package a plugin needs (in a REPL or the shell): the overview shows
      // both as they happen.
      if (msg.name && SETUP_CALL.test(msg.name)) void this.refreshPlugins();
    } else if (msg.type === "ui" && msg.action === HISTORY_CHANGED) {
      this.refreshHistory();
    } else if (msg.type === "popout_ready") {
      this.resolvePopout(msg.record, msg.url, msg.error ?? null);
    } else if (msg.type === "refit_done") {
      // Stage what the figure actually became; the squash floor may have held
      // the width, so the echo is the truth, never the size we asked for.
      const view = Object.values(this.s.views).find((v) => v.record === msg.record);
      if (view) this.s.setViewSize(view.id, msg.width, msg.height);
    } else if (msg.type === "credential_required") {
      // The server refused a model switch for want of a key (the UI usually catches
      // this before sending; this covers any path that slips through). Prompt for it.
      this.s.openApiKeys({ provider: msg.provider, label: msg.label, env_var: msg.env_var });
    }
  }

  // --- canvas: popout + regenerate -------------------------------------------

  /** Pop a view into its own window. A live plot with recorded code gets an
   *  independent replayed figure (a live figure supports exactly one frame, so
   *  the popup must never load the inline view's own route); anything else
   *  opens its URL directly. */
  popout(viewId: string): void {
    const view = this.s.views[viewId];
    if (!view) return;
    if (!(view.kind === "plot" && view.live && view.record) || !this.transport.isOpen()) {
      window.open(view.url, "_blank", "noopener");
      return;
    }
    // Size the window for the figure's own shape, capped to the screen.
    const w = Math.min(view.width || 1200, (window.screen?.availWidth ?? 1600) - 60);
    const h = Math.min((view.height || 800) + 30, (window.screen?.availHeight ?? 1000) - 60);
    const popup = window.open("about:blank", "_blank", `width=${w},height=${h}`);
    if (!popup) {
      this.s.addSysNote("The popout window was blocked; allow popups for this site.", "warn");
      return;
    }
    preparePopoutDocument(popup.document, view.title);
    const queue = this.pendingPopouts.get(view.record) ?? [];
    queue.push(popup);
    this.pendingPopouts.set(view.record, queue);
    // The replay re-fits the figure to the window the browser actually gave us
    // (the requested size is a wish; the measured viewport is the fact).
    const inner = popup.innerWidth >= 100 && popup.innerHeight >= 100;
    this.transport.send({
      type: "replot",
      record: view.record,
      target: "popout",
      width: inner ? popup.innerWidth : w,
      height: inner ? popup.innerHeight : h,
    });
  }

  /** The server's answer to a popout replay: navigate the waiting popup to its
   *  independent live view (and release the figure when the window closes), or
   *  say why there is none. */
  private resolvePopout(record: string, url: string | null, error: string | null): void {
    const queue = this.pendingPopouts.get(record);
    const popup = queue?.shift();
    if (queue && queue.length === 0) this.pendingPopouts.delete(record);
    if (!popup || popup.closed) return;
    if (!url) {
      popup.document.body.textContent = error || "The plot could not be replayed.";
      return;
    }
    popup.location.href = url;
    // The popup carries no script of ours (it hosts the served figure page), so
    // the opener polls for its close and tells the server to release the route.
    const timer = setInterval(() => {
      if (!popup.closed) return;
      clearInterval(timer);
      this.transport.send({ type: "popout_closed", url });
    }, 1000);
  }

  /** Re-run a dead view's recorded code so it comes back live, in place, and
   *  re-fitted: a fresh panel-size hint rides ahead on the same socket, and the
   *  server fits the replay to it exactly as it fits a new plot (full-size text
   *  at the panel's size, width floored against squashing a wide layout).
   *  Whether it began: a note in the chat says why it did not. */
  regenerate(viewId: string): boolean {
    const view = this.s.views[viewId];
    if (!view?.record) return false;
    if (this.s.busy) {
      this.s.addSysNote("Finish the current turn before regenerating a plot.", "warn");
      return false;
    }
    if (!this.connected()) return false;
    this.sendCanvasHint();
    this.transport.send({ type: "replot", record: view.record });
    this.s.beginWorking(); // the refreshed viz + turn_end (or an error) clears it
    return true;
  }

  // The last stage size each view asked a refit for, so a request whose answer
  // could not match it exactly (the squash floor held the width) is not re-sent
  // forever for the same stage. A new stage size makes a new key.
  private sentRefits = new Map<string, string>();

  /** A live view's stage and figure disagree on size: the panel grew, shrank,
   *  or changed shape: have the kernel re-fit the figure, in place. The
   *  reliable direction, since a kernel-side resize pushes the new layout through
   *  Bonito to the frame, while the served page noticing its own frame change
   *  is not dependable. The answer (`refit_done`) carries the real size to
   *  stage. Sent even mid-turn: the server queues the resize behind the
   *  kernel's current eval and it lands the moment the kernel frees. */
  refitView(viewId: string, width: number, height: number): void {
    const view = this.s.views[viewId];
    if (!view?.record || !view.live) return;
    const key = `${width}x${height}`;
    if (this.sentRefits.get(viewId) === key) return;
    if (!this.transport.send({ type: "refit", record: view.record, width, height })) return;
    this.sentRefits.set(viewId, key);
  }

  /** Tell the server how big the plot stage is (or will be), so a new figure
   *  is shaped for the panel it lands in. Sent with every prompt and after a
   *  window resize settles. Cheap, and only ever a hint. */
  sendCanvasHint(): void {
    const { width, height } = stageSize();
    if (width < 100 || height < 100) return;
    // `send` buffers while the socket is still connecting and answers false
    // with no socket at all; either way a missed hint is only a hint.
    this.transport.send({
      type: "ui_event",
      payload: { kind: "canvas_size", width, height },
    });
  }

  // --- composing / sending --------------------------------------------------

  /** Send what the user typed, with what they pasted beside it. While a turn runs it
   *  waits for the agent's next step, or with `after` for the turn to end. False when
   *  it was not taken (there is no such command, or it is too large), so the composer
   *  keeps the draft instead of discarding it. */
  send(text: string, pastes: string[] = [], after = false): boolean {
    const typed = text.trim();
    // `/name` that names a skill is a message that calls it up. A command takes
    // none of the pasted text.
    if (isCommand(typed, callableSkills(this.s.skills))) {
      this.runSlash(typed);
      return SLASH_COMMANDS.some((c) => c.name === typed.split(/\s+/)[0]);
    }
    const trimmed = messageOf({ text, pastes });
    if (!trimmed) return false;
    const size = tooLarge(trimmed);
    if (size) {
      this.s.addSysNote(
        `This message is too large to send (${size} MB, and 16 is the most). Attach the text as a file instead.`,
        "warn",
      );
      return false;
    }
    if (this.s.pending && !after) {
      const decision = replyDecision(this.s.pending.allowed);
      if (!decision) {
        this.s.addSysNote("This request can't take a reply. Choose an option above.");
        return false;
      }
      if (!this.connected()) return false;
      this.s.addUser(trimmed);
      this.s.pinBottom();
      this.sendDecision(decision, trimmed);
      return true;
    }
    this.pushPrompt({ text: typed, pastes });
    void this.requestNotifyPermission();
    this.prompt(trimmed, after);
    return true;
  }

  retry(text: string): void {
    this.prompt(text);
  }

  private prompt(text: string, after = false): void {
    const prompt: Prompt = { type: "prompt", text, id: this.newId(), ...(after ? { after } : {}) };
    this.show(prompt);
    this.deliver(prompt);
  }

  private newId(): string {
    return `${Date.now().toString(36)}-${++this.sent}`;
  }

  /** Show a prompt as this page takes it to go: it begins a turn, or waits while
   *  one runs. The server says so where it went otherwise. */
  private show({ text, id, after = false }: Prompt): void {
    if (this.s.busy || this.s.pending) return this.s.enqueue({ id, text, after });
    this.s.startTurn(text, id);
    this.s.pinBottom();
  }

  /** Take what was not sent off the page again. */
  private unshow(held: { id: string }[]): void {
    const ids = new Set(held.map(({ id }) => id));
    this.store.setState({
      queue: this.s.queue.filter((item) => !ids.has(item.id)),
      items: this.s.items.filter((it) => !(it.kind === "user" && it.sent && ids.has(it.sent))),
    });
  }

  /** Take a message that waits back into the message box, drop it, or send it now. */
  changeQueued(id: string, action: "edit" | "remove" | "now"): void {
    const item = this.held.find((held) => held.id === id);
    if (!item) return void this.transport.send({ type: "queued", id, action });
    // It has not been sent yet, for want of a connection: changed here.
    if (action === "now" && "text" in item) {
      item.after = false;
      const queue = this.s.queue.map((item) => (item.id === id ? { ...item, after: false } : item));
      return this.store.setState({ queue });
    }
    this.held = this.held.filter((held) => held !== item);
    this.unshow([item]);
    if (action === "edit" && "text" in item) this.giveBack(item.text);
  }

  /** Take the newest message that waits back into the message box, if there is one. */
  editLastQueued(): boolean {
    const last = this.s.queue.filter((item) => !item.command).at(-1);
    if (last) this.changeQueued(last.id, "edit");
    return !!last;
  }

  // Send a prompt, or hold it until the session is there (`sendHeld`): one that is
  // still connecting, a new one, or the one whose socket is gone.
  private deliver(msg: Prompt): void {
    if (this.transport.isOpen()) {
      // The hint rides ahead of the prompt on the same ordered socket, so any
      // plot this turn makes is shaped for the panel as it is right now.
      this.sendCanvasHint();
      this.transport.send(msg);
      return;
    }
    this.hold(msg);
  }

  // Carry out a command, or hold it like a prompt, in the queue as `text`.
  private whenConnected(text: string, run: () => void): void {
    if (this.transport.isOpen()) return run();
    const id = this.newId();
    this.s.enqueue({ id, text, after: false, command: true });
    this.hold({ id, run });
  }

  private hold(item: Prompt | HeldCommand): void {
    this.held.push(item);
    if (this.transport.hasSocket() || this.opening) return;
    if (this.s.sessionId) void this.reconnect();
    else if (!this.starting && !this.arriving) void this.startSession();
  }

  stop(): void {
    if (this.transport.send({ type: "cancel" }) && this.s.busy) this.s.markStopping();
  }

  sendDecision(decision: string, message?: string): void {
    if (!this.s.pending || !this.connected()) return;
    this.transport.send({ type: "decision", decision, ...(message ? { message } : {}) });
    if (decision === "reject") this.s.markRejected(this.s.pending.actions);
    this.s.clearInterrupt();
    this.s.beginWorking();
  }

  // --- slash commands -------------------------------------------------------

  runSlash(text: string): void {
    const name = text.split(/\s+/)[0];
    const arg = text.slice(name.length).trim();
    switch (name) {
      case "/help":
        return this.s.addHelp();
      case "/clear":
        return this.store.setState({ items: [], pictures: [], viewing: null });
      case "/new":
        void this.newChat();
        return;
      case "/copy":
        return this.copyLast();
      case "/context":
        return this.openContext();
      case "/model":
        return arg ? this.setModel(arg) : this.openModelMenu();
      case "/approval-mode":
        return this.setApproval(arg, true);
      case "/transcript":
        return this.transcript(arg === "md" || arg === "markdown" ? "md" : "html");
      case "/memory":
        return this.memory();
      case "/skills":
        return this.openSkills();
      case "/plugins":
        return this.openPlugins();
      case "/mcp":
        return this.openMcp();
      case "/compact":
        return this.compact();
      case "/add-dir":
        return this.addDir(arg);
      case "/settings":
        return this.openSettings();
      default:
        return this.s.addSysNote(`Unknown command ${name}. Type /help for the list.`, "warn");
    }
  }

  openModelMenu(): void {
    this.s.setModelMenu("menu");
  }

  openMoreModels(): void {
    this.s.setModelMenu("more");
    void this.refreshAvailableModels();
  }

  closeModelMenu(): void {
    this.choosingFor = null;
    this.s.setModelMenu("closed");
  }

  /** Read what `model` can be set to, for the footer and the model menu. */
  async loadModelSettings(model: string | null): Promise<void> {
    const data = model ? await api.modelSettings(model) : null;
    if (model === this.s.model) {
      this.store.setState({ modelSettings: model && data ? { model, data } : null });
    }
  }

  /** Save a change to the current model's settings, and apply it to the session. */
  async saveModelSettings(patch: ModelSettingsPatch): Promise<void> {
    const current = this.s.modelSettings;
    if (!current || current.model !== this.s.model) return;
    let data: ModelSettings;
    try {
      data = await api.saveModelSettings(current.model, { ...current.data.settings, ...patch });
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not save the setting."), "warn");
      return;
    }
    this.store.setState({ modelSettings: { model: current.model, data } });
    this.rebuild();
  }

  /** Save where compaction runs, for every session, from the context view. */
  async setCompactPercent(percent: number): Promise<void> {
    const problem = await this.saveSettings({ compact_at: percent });
    if (problem) this.s.addSysNote(problem, "warn");
  }

  /** Apply saved settings to this session, which rebuilds its agent to pick them up,
   *  on the model it has by then: a switch to another can be waiting. A session
   *  started later reads them itself. */
  private rebuild(): void {
    if (this.hasChat()) this.sendCommand("set_model", "", "New settings");
  }

  /** Measure the current local model's memory at each context size; one
   *  measurement per model at a time, however often its sizes are shown. */
  measureModel(): Promise<void> {
    const model = this.s.model;
    if (!model) return Promise.resolve();
    let running = this.measuring.get(model);
    if (!running) {
      running = api
        .measureModel(model)
        .then((data) => {
          if (model === this.s.model) this.store.setState({ modelSettings: { model, data } });
        })
        .catch((e) => this.s.addSysNote(failureMessage(e, "Could not measure the model's memory."), "warn"))
        .finally(() => this.measuring.delete(model));
      this.measuring.set(model, running);
    }
    return running;
  }

  /** The menu's short list; it depends on the current model, recents and pins. */
  async modelMenu(): Promise<ModelMenu> {
    const menu = await api.modelMenu(this.s.model);
    this.store.setState({ pinned: menu.pinned });
    return menu;
  }

  async pinModel(id: string, pinned: boolean): Promise<void> {
    try {
      this.store.setState({ pinned: (await api.pinModel(id, pinned)).pinned });
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not save the pin."), "warn");
    }
  }

  setModel(id: string): void {
    const blocked = this.choosingFor;
    this.closeModelMenu();
    if (!id) return;
    // Prompt for a missing key before switching, so the switch doesn't bounce off
    // the server's guard. After the key is saved, retry this same switch.
    const required = this.credentialMissingFor(id);
    if (required) {
      this.keyRetry = (other = id) => {
        this.choosingFor = blocked;
        this.setModel(other);
      };
      this.s.openApiKeys(required);
      return;
    }
    if (blocked) return blocked(id);
    // No session yet (the first one waits on a key it lacks): choose the model it
    // starts on instead, and start it.
    if (!this.hasChat()) {
      void this.chooseBeforeSession(id);
      return;
    }
    // Shown once the server confirms it (a `model` message); a refusal arrives as
    // an error and leaves the model as it was.
    this.sendCommand("set_model", id, `/model ${id}`);
  }

  /** The page has a chat, or one is on its way. */
  private hasChat(): boolean {
    return Boolean(this.s.sessionId || this.starting || this.arriving || this.opening);
  }

  private async chooseBeforeSession(id: string): Promise<void> {
    try {
      await api.chooseModel(id, this.workspace);
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not choose the model."), "warn");
      return;
    }
    this.startModel = id;
    this.s.setModel(id);
    await this.startSession();
  }

  // --- API keys -------------------------------------------------------------

  /** The provider whose key is missing for `id`, or null if the model needs none
   *  (a local model, or an unknown provider the server guard will handle). */
  private credentialMissingFor(id: string): CredentialPrompt | null {
    const provider = this.s.models.find((m) => m.id === id)?.provider ?? id.split(":")[0];
    const cred = this.s.credentials.find((c) => c.provider === provider);
    if (!cred || cred.is_set) return null;
    return { provider: cred.provider, label: cred.label, env_var: cred.env_var };
  }

  /** Ask for the API key a refused request lacked, and make the request again once
   *  it is saved, or on another model. False when it was refused for something else.
   *  A prompt that waits is kept, and goes out once the session is there. */
  private askForKey(e: unknown, retry: (model?: string) => void): boolean {
    const required = credentialRequiredOf(e);
    if (!required) return false;
    this.opening = null;
    if (this.transport.isOpen()) {
      this.store.setState({ meta: "" }); // another chat asked: this one goes on
    } else {
      const meta = "waiting for an API key";
      this.store.setState({ meta, busy: false, working: false, reconnecting: false });
    }
    this.keyRetry = retry;
    this.s.openApiKeys(required);
    return true;
  }

  /** Leave a key prompt for the model menu, to run another model instead. */
  useAnotherModel(): void {
    const blocked = this.keyRetry;
    this.closeKeys(false);
    this.closeSettings(); // the prompt can lie over it, and the menu is under it
    this.openModelMenu();
    this.choosingFor = blocked;
  }

  /** Save a provider's key, or forget the saved one (null). Returns an error
   *  message on failure, else null. */
  async submitCredential(provider: string, value: string | null): Promise<string | null> {
    try {
      await (value === null ? api.removeCredential(provider) : api.setCredential(provider, value));
    } catch (e) {
      return failureMessage(e, "Could not change the key.");
    }
    await this.refreshCredentials();
    void this.refreshAvailableModels();
    return null;
  }

  // --- settings ---------------------------------------------------------------

  openSettings(view: SettingsView = { page: "general" }): void {
    this.closeModelMenu();
    this.store.setState({ settingsView: view });
  }

  closeSettings(): void {
    this.store.setState({ settingsView: null });
  }

  /** Read the settings, those of the open project among them. Resolves to why
   *  they could not be read, else null. */
  refreshSettings(): Promise<string | null> {
    return this.changeSettings((workspace) => api.settings(workspace));
  }

  /** Save the user's own settings. Resolves to why they were not, else null. */
  async saveSettings(changes: Changes<UserSettings>): Promise<string | null> {
    const problem = await this.changeSettings(
      (workspace) => api.saveSettings(changes, workspace),
      (s) => ({ ...s, user: changed(s.user, changes) }),
    );
    if (problem || !("compact_at" in changes)) return problem;
    const { compact_at } = this.settingsRead!.user; // the page can show a later change
    const report = this.s.contextView.report;
    if (report) {
      const compact_percent = compact_at.value ?? compact_at.default;
      this.s.setContextView({ report: { ...report, compact_percent } });
    }
    this.rebuild();
    return null;
  }

  saveProjectSettings(changes: Changes<ProjectSettings>): Promise<string | null> {
    return this.changeSettings(
      (workspace) => api.saveProjectSettings(changes, workspace),
      (s) => ({ ...s, project: s.project && changed(s.project, changes) }),
    );
  }

  /** Say where a program is, or forget it (null). The server has the sessions
   *  that use it look again, and tells the page when they have. */
  saveProgram(name: string, path: string | null): Promise<string | null> {
    return this.changeSettings((workspace) => api.saveProgram(name, path, workspace));
  }

  /** Run a request that answers with the settings, and show them: at once as
   *  `expected` has them, and as they were if it is refused. */
  private async changeSettings(
    request: (workspace?: string) => Promise<SettingsListing>,
    expected?: (settings: SettingsListing) => SettingsListing,
  ): Promise<string | null> {
    const workspace = this.workspace;
    const seq = ++this.settingsSeq; // the page goes on showing a later change
    const show = (settings: SettingsListing | null) =>
      seq === this.settingsSeq && this.store.setState({ settings });
    const shown = this.s.settings;
    if (shown && expected) show(expected(shown));
    // One at a time, so an answer has every change made before it.
    const answer = this.settingsQueue.then(() => request(workspace));
    this.settingsQueue = answer.catch(() => null);
    try {
      const settings = await answer;
      const before = this.settingsRead;
      this.settingsRead = settings;
      show(settings);
      if (before) this.followSettings(before, settings);
      return null;
    } catch (e) {
      show(this.settingsRead);
      return failureMessage(e, "Could not save the setting.");
    }
  }

  /** What new chats start with has changed: a chat with no message yet takes it
   *  up, and otherwise the next one starts with it. */
  private followSettings(before: SettingsListing, now: SettingsListing): void {
    const fresh = !chatStarted(this.s) && !this.s.busy;
    const [was, project] = [before.project, now.project];
    if (project && project.folder === was?.folder && project.start_model !== was.start_model) {
      this.startModel = project.start_model;
      if (fresh) this.setModel(project.start_model);
    }
    const mode = (s: SettingsListing) => s.user.approval_mode.value ?? s.user.approval_mode.default;
    if (fresh && this.hasChat() && mode(now) !== mode(before)) this.setApproval(mode(now));
  }

  /** Take an endpoint out, with its models. Resolves to why it was not, else null. */
  async removeProvider(name: string): Promise<string | null> {
    try {
      await api.deleteProvider(name);
    } catch (e) {
      return failureMessage(e, "Could not remove the provider.");
    }
    await this.providersChanged();
    return null;
  }

  /** Say where Ollama answers, or go back to this machine's own (null). Resolves
   *  to why it was not saved, else null. */
  async saveOllama(address: string | null): Promise<string | null> {
    try {
      await api.saveOllama(address);
    } catch (e) {
      return failureMessage(e, "Could not save the address.");
    }
    await this.providersChanged();
    return null;
  }

  /** After an endpoint was added, changed or removed: its key and its models. */
  async providersChanged(): Promise<void> {
    await this.refreshCredentials();
    await this.refreshAvailableModels();
  }

  /** Close the keys modal. With `retry`, re-run the action the key was blocking. */
  closeKeys(retry: boolean): void {
    const resume = this.keyRetry;
    this.keyRetry = null;
    this.s.closeApiKeys();
    if (retry) resume?.();
  }

  /** Change the approval mode. The control under the message box shows it once
   *  the session has it; `note` says so in the thread as well. It is read at
   *  each tool call, so a running turn goes on in the new mode. */
  setApproval(mode: string, note = false): void {
    if (!APPROVAL_MODES.includes(mode)) {
      this.s.addSysNote(`Usage: /approval-mode ${APPROVAL_MODES.join(" | ")}.`);
      return;
    }
    this.sendCommand("set_approval", mode, `/approval-mode ${mode}`, () => {
      if (note) this.s.addSysNote(`Approval policy set to ${mode}.`);
    });
  }

  /** Whether the session can be told something now. If not, the thread says so,
   *  and the page goes back to the session. */
  private connected(): boolean {
    if (this.transport.isOpen()) return true;
    this.s.addSysNote("Not connected to the session. Try again in a moment.", "warn");
    if (!this.transport.hasSocket()) void this.reconnect();
    return false;
  }

  /** Send a command, shown as `text` while it waits for a connection; `then` once it
   *  is sent. All but the approval mode are applied between turns: the server has
   *  one sent while a turn runs wait for it to end. */
  private sendCommand(command: Command, arg: string, text: string, then?: () => void): void {
    this.whenConnected(text, () => {
      if (this.transport.send({ type: "command", command, arg })) then?.();
    });
  }

  compact(): void {
    // Begin the working state only once the command is actually sent, or nothing
    // would end it. The server's notice (or an error) clears it.
    this.sendCommand("compact", "", "/compact", () => this.s.beginWorking());
  }

  /** Start a REPL afresh between turns. The server says how it went, and tells
   *  the agent at its next turn. Busy until it has: a message sent meanwhile
   *  would wait behind it, and its answer would end that turn on the page. */
  restartRepl(name: string): void {
    this.sendCommand("restart_repl", name.toLowerCase(), `Restart ${name}`, () =>
      this.s.beginWorking(),
    );
  }

  addDir(path: string): void {
    if (!path) {
      this.s.addSysNote("Usage: /add-dir <path>.");
      return;
    }
    this.sendCommand("add_dir", path, `/add-dir ${path}`);
  }

  transcript(fmt: "html" | "md"): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("No active session.");
    download(api.transcriptUrl(sessionId, fmt), `transcript.${fmt}`);
    this.s.addSysNote(`Downloading the transcript (${fmt}) to share.`);
  }

  /** The open chat as one zip, as the chat's Download in the sidebar gives it:
   *  its transcript as a page and as Markdown, and what it made. */
  downloadChat(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("No active session.");
    download(api.sessionArchiveUrl(sessionId));
  }

  /** The transcript as it stands, to read in the canvas. */
  openTranscript(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("No active session.");
    this.s.pinDoc(api.transcriptViewUrl(sessionId), "Transcript", "transcript", false);
  }

  memory(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("No active session.");
    this.s.pinDoc(api.memoryUrl(sessionId), "Workspace memory", "memory", false);
  }

  // --- jobs -----------------------------------------------------------------

  private jobsTimer: ReturnType<typeof setTimeout> | undefined;
  // Readings of the jobs that failed one after the other.
  private jobsMissed = 0;

  // Whether the chat has room beside the overview, as last measured, and
  // whether the overview stepped aside for want of it.
  private panelFits = true;
  private panelAside = false;

  /** Show or hide the overview, which reads what only it shows. Turned on
   *  where the chat has no room beside it, it lies over the chat. */
  setPanel(open: boolean): void {
    writeStored("local", PANEL_KEY, open ? "open" : "closed");
    this.panelAside = false;
    this.showPanel(open, open && !this.panelFits);
  }

  /** The room beside the chat changed. Where it runs out, the overview steps
   *  aside rather than lie over the chat, and comes back once there is room. */
  fitPanel(fits: boolean): void {
    if (fits === this.panelFits) return;
    this.panelFits = fits;
    if (!fits && this.s.panelOpen && !this.s.panelOver) {
      this.panelAside = true;
      this.store.setState({ panelOpen: false });
    } else if (fits && this.panelAside) {
      this.panelAside = false;
      this.showPanel(true, false);
    } else if (fits && this.s.panelOver) {
      this.store.setState({ panelOver: false });
    }
  }

  private showPanel(open: boolean, over: boolean): void {
    this.store.setState({ panelOpen: open, panelOver: over });
    if (open) {
      void this.refreshMcp();
      void this.refreshJobs();
    }
  }

  /** Read the session's jobs, and again in a while as long as one is going:
   *  the panel and the top bar's count hold without a standing poll. */
  async refreshJobs(): Promise<void> {
    const { sessionId } = this.s;
    if (!sessionId) return;
    const read = await api.jobs(sessionId);
    if (this.s.sessionId !== sessionId) return;
    // A reading that fails leaves the list as it is: a job goes on while the
    // server is busy. A few in a row, and the session is gone.
    this.jobsMissed = read ? 0 : this.jobsMissed + 1;
    const jobs = read ?? (this.jobsMissed <= 3 ? this.s.jobs : null);
    this.store.setState({ jobs });
    clearTimeout(this.jobsTimer);
    const going = jobs?.jobs.some((job) => job.state === "running" || job.state === "queued");
    if (jobs?.enabled && going) {
      this.jobsTimer = setTimeout(() => void this.refreshJobs(), this.s.panelOpen ? 2000 : 5000);
    }
  }

  /** Stop a job. Resolves to the server's reason when it could not, else null. */
  async stopJob(jobId: string): Promise<string | null> {
    const { sessionId } = this.s;
    if (!sessionId) return null;
    try {
      await api.stopJob(sessionId, jobId);
      return null;
    } catch (e) {
      return failureMessage(e, "Could not stop the job.");
    } finally {
      void this.refreshJobs();
    }
  }

  // --- plugins --------------------------------------------------------------

  // The sessions this page has asked to change the plugins of, until answered.
  private pluginRequests = new Set<string>();
  // The next reading of a change under way that no request here waits for.
  private pluginsPoll: ReturnType<typeof setTimeout> | undefined;

  /** The dialog reads the list as it opens (`refreshPlugins`). */
  openPlugins(): void {
    if (!this.s.sessionId) return this.s.addSysNote("No active session.");
    this.store.setState({ pluginsOpen: true });
  }

  closePlugins(): void {
    this.store.setState({ pluginsOpen: false });
  }

  /** Read the session's plugins. False when the session did not answer. */
  async refreshPlugins(): Promise<boolean> {
    const { sessionId } = this.s;
    if (!sessionId) return false;
    const plugins = await api.plugins(sessionId);
    if (plugins) this.showPlugins(sessionId, plugins);
    return plugins !== null;
  }

  /** Show a session's plugins, and the change its server says is under way: one
   *  this page asked for before a reconnect or a look at another chat, or the
   *  agent's own. Read again until it ends, unless this page's own request is
   *  there to say so. */
  private showPlugins(sessionId: string, plugins: PluginsListing): void {
    if (this.s.sessionId !== sessionId) return;
    this.store.setState({ plugins });
    if (plugins.changing === undefined) return; // an older server does not say
    const mine = this.pluginRequests.has(sessionId);
    // This page's own request may be read before the server has taken it up.
    const changing = plugins.changing?.name ?? (mine ? this.s.pluginChanging : null);
    const on = plugins.changing?.on ?? this.s.pluginChangeOn;
    if (changing !== this.s.pluginChanging) {
      this.store.setState({ pluginChanging: changing, pluginChangeOn: on, pluginChangeSlow: changing !== null });
    } else if (on !== this.s.pluginChangeOn) {
      this.store.setState({ pluginChangeOn: on });
    }
    clearTimeout(this.pluginsPoll);
    if (changing && !mine) {
      this.pluginsPoll = setTimeout(() => void this.refreshPlugins(), PLUGINS_POLL_MS);
    }
  }

  /** Turn a plugin on or off for this session. Resolves to the server's reason
   *  when the change was refused, else null. One at a time: each rebuilds the
   *  session's agent, and one that brings packages can take minutes, while the
   *  conversation goes on. A refusal is said in the conversation too, unless
   *  the Plugins dialog asked (`shown`) and is there to show it; and not at all
   *  once the page is on another chat. */
  async changePlugin(name: string, on: boolean, shown = false): Promise<Refusal | null> {
    const { sessionId } = this.s;
    if (!sessionId) return this.refuse({ text: "No active session." }, shown);
    if (this.s.pluginChanging) return this.refuse({ text: "Another plugin change is still under way." }, shown);
    const label = this.s.plugins?.plugins.find((p) => p.name === name)?.label ?? name;
    this.store.setState({ pluginChanging: name, pluginChangeOn: on });
    this.pluginRequests.add(sessionId);
    // Adding one whose packages are not prepared yet compiles them: minutes.
    const slow = setTimeout(() => {
      if (this.s.pluginChanging === name) this.store.setState({ pluginChangeSlow: true });
    }, SLOW_CHANGE_MS);
    try {
      const plugins = await api.changePlugin(sessionId, name, on);
      this.pluginRequests.delete(sessionId);
      this.showPlugins(sessionId, plugins);
      // A plugin brings skills and may start MCP servers: both lists moved.
      void this.refreshSkills();
      if (this.s.mcp) void this.refreshMcp();
      return null;
    } catch (e) {
      this.pluginRequests.delete(sessionId);
      if (this.s.sessionId !== sessionId) return null; // that chat's, not this one's
      void this.refreshPlugins();
      // The agent can do what the user was refused, and the page offers to ask it.
      const agent = e instanceof ApiError && (e.detail as { agent?: unknown } | null)?.agent === true;
      return this.refuse(
        { text: failureMessage(e, "Could not change the plugins."), ask: agent ? `Add the ${label} plugin.` : undefined },
        shown,
        this.s.pluginChangeSlow,
      );
    } finally {
      clearTimeout(slow);
      // Another session opened meanwhile has its own.
      if (this.s.sessionId === sessionId && this.s.pluginChanging === name) {
        this.store.setState({ pluginChanging: null, pluginChangeSlow: false });
      }
    }
  }

  private refuse(refusal: Refusal, shown = false, late = false): Refusal {
    if (late || !shown || !this.s.pluginsOpen) {
      this.s.addSysNote(refusal.text, "warn", refusal.ask);
      this.s.pinBottom();
    }
    return refusal;
  }

  // --- MCP servers ----------------------------------------------------------

  openMcp(): void {
    if (!this.s.sessionId) return this.s.addSysNote("No active session.");
    this.store.setState({ mcpOpen: true });
    void this.refreshMcp();
  }

  closeMcp(): void {
    this.store.setState({ mcpOpen: false });
  }

  async refreshMcp(): Promise<void> {
    const { sessionId } = this.s;
    if (!sessionId) return;
    const mcp = await api.mcp(sessionId);
    if (mcp && this.s.sessionId === sessionId) this.store.setState({ mcp });
  }

  /** Run a change to the MCP servers and show the list it answers with. Resolves
   *  to the server's reason when the change was refused, else null. */
  async changeMcp(change: (id: string) => Promise<McpListing>): Promise<string | null> {
    const { sessionId } = this.s;
    if (!sessionId) return "No active session.";
    try {
      const mcp = await change(sessionId);
      if (this.s.sessionId === sessionId) this.store.setState({ mcp });
      return null;
    } catch (e) {
      void this.refreshMcp(); // what the refusal was about may have changed
      return failureMessage(e, "Could not change the MCP servers.");
    }
  }

  // --- skills ---------------------------------------------------------------

  openSkills(): void {
    if (!this.s.sessionId) return this.s.addSysNote("No active session.");
    this.store.setState({ skillsOpen: true });
    void this.refreshSkills();
  }

  closeSkills(): void {
    this.store.setState({ skillsOpen: false });
  }

  /** Load the session's skills. A stale answer (another session by then) is dropped. */
  async refreshSkills(): Promise<void> {
    const { sessionId } = this.s;
    if (!sessionId) return;
    const skills = await api.skills(sessionId);
    if (skills && this.s.sessionId === sessionId) this.store.setState({ skills });
  }

  /** Run a change to the skills and show the list it answers with. Resolves to the
   *  server's reason when the change was refused, else null. */
  async changeSkills(change: (id: string) => Promise<SkillsListing>): Promise<string | null> {
    const { sessionId } = this.s;
    if (!sessionId) return "No active session.";
    try {
      const skills = await change(sessionId);
      if (this.s.sessionId === sessionId) this.store.setState({ skills });
      return null;
    } catch (e) {
      return failureMessage(e, "Could not change the skills.");
    }
  }

  /** Show a skill's SKILL.md in the side panel. */
  viewSkill(skill: SkillInfo): void {
    const { sessionId } = this.s;
    if (!sessionId) return;
    this.closeSkills();
    // A look at a skill, not part of the conversation: no card in the thread.
    const url = api.skillPageUrl(sessionId, skill.name, skill.source);
    this.s.pinDoc(url, skill.name, "skill", false);
  }

  /** Each listed skill as `source/name`, to tell what a change added. */
  skillKeys(): string[] {
    return (this.s.skills?.skills ?? []).map((s) => `${s.source}/${s.name}`);
  }

  /** Put a request to write a skill from this chat in the message box. */
  askForSkill(scope: "user" | "project" = "user"): void {
    this.closeSkills();
    this.composerSink?.(
      scope === "project"
        ? "Turn what we did in this chat into a skill for this folder."
        : "Turn what we did in this chat into a skill I can reuse.",
    );
  }

  /** Open the context view; it loads its report (`refreshContext`) while open. */
  openContext(): void {
    if (!this.s.sessionId) return this.s.addSysNote("No active session.");
    this.s.setContextView({ open: true });
  }

  closeContext(): void {
    this.s.setContextView({ open: false });
  }

  /** Load the context report for the open view. A stale answer (another session by
   *  then) is dropped. `quiet` for the overview, which reads it at every model
   *  call without being asked: a failed reading is not said in the chat. */
  async refreshContext(quiet = false): Promise<void> {
    const { sessionId } = this.s;
    if (!sessionId) return;
    const report = await api.context(sessionId);
    if (this.s.sessionId !== sessionId) return;
    if (!report) return quiet ? undefined : this.s.addSysNote("Could not read the context usage.", "warn");
    this.s.setContextView({ report });
  }

  private copyLast(): void {
    const last = [...this.s.items].reverse().find((it) => it.kind === "assistant");
    if (!last || last.kind !== "assistant") return this.s.addSysNote("No assistant message to copy yet.");
    copyText(last.text).then(
      () => this.s.addSysNote("Copied the last reply to the clipboard."),
      () => this.s.addSysNote("Could not copy the last reply.", "warn"),
    );
  }

  // --- files ----------------------------------------------------------------

  setComposerSink(
    sink: ((text: string) => void) | null,
    returned: ((draft: Draft) => void) | null = null,
  ): void {
    this.composerSink = sink;
    this.returnSink = returned;
  }

  async upload(file: File): Promise<string | null> {
    const { sessionId } = this.s;
    if (!sessionId) {
      this.s.addSysNote("Start a session before uploading.", "warn");
      return null;
    }
    try {
      const { path } = await api.uploadFile(sessionId, file);
      this.s.addSysNote(`Uploaded ${path}. It is referenced below; ask the agent to use it.`);
      this.composerSink?.(path);
      return path;
    } catch (e) {
      this.s.addSysNote(`Upload failed: ${e}`, "warn");
      return null;
    }
  }

  // --- session lifecycle ----------------------------------------------------

  /** Reopen a chat. One in another project takes the page to that project. */
  async resume(id: string, project?: string, model?: string): Promise<void> {
    if (id === this.s.sessionId) return;
    const mine = (this.opening = {});
    try {
      if (await this.reenter(id, project, model)) this.returnHeld(true);
    } catch (e) {
      if (this.opening !== mine) return; // the page has gone on to another chat
      this.opening = null;
      // The page is still on the session it showed, socket and all.
      if (this.askForKey(e, (other) => void this.resume(id, project, other))) return;
      this.store.setState({ meta: "" });
      this.s.addSysNote(failureMessage(e, "Could not resume that session."), "warn");
      // Unless its connection broke meanwhile, or it was still starting.
      if (this.transport.hasSocket()) return;
      if (this.s.sessionId) void this.reconnect();
      else void this.startSession();
    }
  }

  // Reopen a session: reattach to it if the server kept it live (its Julia REPL
  // survives), otherwise resume it from disk (a fresh kernel). The new socket's
  // first message is the session as the server has it, a turn still running
  // included, and it replaces the page. Until the resume answers, the page stays
  // on the session it shows, in the project it is in, so a refused switch (the
  // session is open in another tab) leaves that one working, on its own model.
  // Throws on failure; callers decide how to report it. False when a newer one
  // superseded it.
  private async reenter(id: string, project?: string, model?: string): Promise<boolean> {
    const seq = ++this.reenterSeq;
    const stale = () => seq !== this.reenterSeq; // a newer reenter superseded this one
    const resuming = "resuming…";
    this.store.setState({ meta: resuming });
    // A reattach answers at once, but a resume from disk prepares the Julia
    // environment first, which can take minutes after an update. Say so rather
    // than leave a bare "resuming…" that looks stuck.
    const slow = setTimeout(() => {
      if (!stale()) {
        this.store.setState({
          meta: `${resuming} (preparing its environment, this can take a few minutes)`,
        });
      }
    }, 3000);
    let body: { session_id: string; kernel_restarted: boolean };
    try {
      body = await api.resumeSession(id, {
        // None as a rule: a session resumes on the one it last ran.
        model,
        // An older session reopened from the sidebar is brought up to date with
        // what the application has selected now, and pointed at where it listens
        // now, rather than what it had when the conversation was last touched.
        host_context: hostContext.current() ?? undefined,
        host_api: hostApiUrl ?? undefined,
      });
    } finally {
      clearTimeout(slow);
      this.refreshVersions();
    }
    // A chat in another project takes the page there with it: that project is
    // read first, so the page moves at once.
    const there =
      project && project !== this.s.project ? await this.projectStart(project) : null;
    if (stale()) return false;
    this.opening = null;
    void this.refreshHistory(); // liveness is decided by now
    this.transport.close();
    if (project && there) {
      this.startModel = there.model;
      this.store.setState({ project, needsFolder: false, ...there });
    }
    this.s.setSession(body.session_id, "");
    this.store.setState({ meta: "" });
    this.rememberPlace();
    // A chat that was still live comes back as it was, a running turn included:
    // nothing to say. One resumed from disk has lost its variables.
    this.arrivalNote = body.kernel_restarted === false ? null : RESTARTED_NOTE;
    this.lost = null;
    this.transport.open(body.session_id);
    return true;
  }

  // Recover after the socket dropped (a network blip, sleep/wake, or a proxy idle
  // timeout). Reattaches to the still-live session (keeping its REPL), or resumes it
  // from disk if the server let it go. Retried with backoff against the brief window
  // where the server has not yet released the old connection. A server that stays
  // away is tried again when the machine is back online, the tab is looked at, or
  // the user sends something, which waits until then.
  private async reconnect(model?: string): Promise<void> {
    const id = this.s.sessionId;
    if (!id || this.recovering || this.updating) return;
    this.recovering = true;
    try {
      for (let attempt = 0; attempt < 4; attempt++) {
        if (attempt) await sleep(500 * 2 ** (attempt - 1));
        if (this.s.sessionId !== id) return; // the page has gone to another chat
        this.store.setState({ reconnecting: !this.opening });
        if (this.opening) return; // or is about to: it comes back here if refused
        try {
          await this.reenter(id, undefined, model); // the new socket clears `reconnecting`
          return;
        } catch (e) {
          if (this.askForKey(e, (other) => void this.reconnect(other))) {
            this.transport.close(); // not asked again each time the tab is looked at
            return;
          }
        }
      }
      if (this.s.sessionId !== id) return;
      this.returnHeld();
      this.store.setState({ reconnecting: false, busy: false, working: false, meta: "" });
      if (this.lost === id) return;
      this.lost = id;
      this.s.addSysNote("Connection lost. Send a message to try again.", "warn");
    } finally {
      this.recovering = false;
    }
  }

  async newChat(): Promise<void> {
    // Detach only — the previous session's host (its kernel, its live figures)
    // stays alive on the server, so switching back through the sidebar finds
    // the session as it was left, live plots included. Sessions are released
    // when the server shuts down.
    this.transport.close();
    this.returnHeld(true);
    this.s.reset();
    this.store.setState({ sessionId: null, model: this.startModel ?? this.s.model });
    await this.startSession();
    // The session just left keeps its place in the list but not its old ordering
    // or its live marker, and its title may only have landed as it was left.
    // Nothing else refreshes on this path, so without this the sidebar sat stale
    // until the next turn ended.
    this.refreshHistory();
  }

  /** Every listed project's chats, each marked with its project. */
  async refreshHistory(): Promise<void> {
    const projects = this.s.projects;
    let chats: HistoryEntry[];
    if (!projects.length) {
      chats = await api.history(40);
    } else {
      const lists = await Promise.all(
        projects.map(async (p) =>
          (await api.history(40, this.workspaceOf(p.path))).map((h) => ({ ...h, project: p.path })),
        ),
      );
      // The list of projects changed meanwhile: what changed it asks again.
      if (projects !== this.s.projects) return;
      chats = lists.flat();
    }
    this.followOthers(chats);
    for (const chat of chats) if (chat.live === false) this.dropLiveFrames(chat.id);
    this.s.setHistory(chats.map((c) => (this.unseen.has(c.id) ? { ...c, unseen: true } : c)));
  }

  /** A session the server has closed takes its figures with it, and a frame left
   *  mounted on one would try to reconnect for as long as the page is open. The
   *  open chat's views fall back to their posters; another chat's find no frame
   *  when it is opened again, which does the same. */
  private dropLiveFrames(sessionId: string): void {
    for (const viewId of framePool.viewsOf(sessionId)) {
      if (sessionId === this.s.sessionId) this.s.downgradeView(viewId);
      else framePool.release(sessionId, viewId);
    }
  }

  /** Follow the chats the page has left while they work: mark one that finishes
   *  or stops at an approval, say so when the page is hidden, and look again in a
   *  while as long as one still works. */
  private followOthers(chats: HistoryEntry[]): void {
    const others = chats.filter((c) => c.id !== this.s.sessionId);
    for (const chat of others) {
      if (!this.othersWorking.has(chat.id) || chat.working) continue;
      this.unseen.add(chat.id);
      this.notifyDone(
        chat.waiting
          ? `"${chat.title}" waits for your approval.`
          : `The agent finished in "${chat.title}".`,
      );
    }
    this.othersWorking = new Set(others.filter((c) => c.working).map((c) => c.id));
    clearTimeout(this.othersPoll);
    if (this.othersWorking.size) {
      this.othersPoll = setTimeout(() => void this.refreshHistory(), OTHERS_POLL_MS);
    }
  }

  // --- the chat list's own actions ---------------------------------------------

  async renameSession(id: string, title: string): Promise<void> {
    // Shown at once, so the row does not fall back to the old title meanwhile.
    this.s.setHistory(this.s.history.map((h) => (h.id === id ? { ...h, title } : h)));
    try {
      await api.renameSession(id, title);
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not rename the chat."), "warn");
    }
    await this.refreshHistory();
  }

  /** Close a chat's session on the server. The chat stays: the open one stays on
   *  the page too, and its next message resumes it. */
  async stopSession(id: string): Promise<void> {
    if (!(await this.letGo(id, () => api.stopSession(id), "Could not stop the session."))) return;
    if (id === this.s.sessionId) {
      // What the record holds, without a turn that was cut short or a request
      // that waited for an answer.
      const { messages } = await api.sessionMessages(id);
      this.s.handle({ type: "snapshot", messages, turn: [], busy: false, model: this.s.model });
      this.s.addSysNote("Session stopped. Send a message to resume it.");
    }
    await this.refreshHistory();
  }

  /** Delete a chat for good. The open one gives way to a new chat. */
  async deleteSession(id: string): Promise<void> {
    if (!(await this.letGo(id, () => api.deleteSession(id), "Could not delete the chat."))) return;
    this.s.setHistory(this.s.history.filter((h) => h.id !== id));
    if (id === this.s.sessionId) await this.newChat();
    else await this.refreshHistory();
  }

  // The server only closes a session no connection holds, so the open chat's
  // socket goes first, and comes back if the server refuses. A session that is
  // already gone counts as done.
  private async letGo(id: string, act: () => Promise<unknown>, failed: string): Promise<boolean> {
    const open = id === this.s.sessionId;
    if (open) this.transport.close();
    try {
      await act();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return true;
      this.s.addSysNote(failureMessage(e, failed), "warn");
      if (open) void this.reconnect();
      return false;
    }
    return true;
  }

  // --- prompt history (↑/↓) -------------------------------------------------

  private pushPrompt(draft: Draft): void {
    const last = this.promptHistory.at(-1);
    if (!last || messageOf(last) !== messageOf(draft)) this.promptHistory.push(draft);
    this.historyPos = -1;
  }

  /** An earlier prompt in place of the draft, or the draft again past the newest
   *  one. What was pasted for the message to come stays with either. */
  recall(dir: -1 | 1, draft: Draft): Draft | null {
    if (!this.promptHistory.length) return null;
    let waiting = draft.pastes;
    if (this.historyPos === -1) {
      if (dir > 0) return null;
      this.historyDraft = draft.text;
      this.historyPos = this.promptHistory.length - 1;
    } else {
      waiting = withoutPastes(draft.pastes, this.promptHistory[this.historyPos].pastes);
      this.historyPos += dir;
    }
    if (this.historyPos < 0) this.historyPos = 0;
    if (this.historyPos >= this.promptHistory.length) {
      this.historyPos = -1;
      return { text: this.historyDraft, pastes: waiting };
    }
    const { text, pastes } = this.promptHistory[this.historyPos];
    return { text, pastes: [...pastes, ...waiting] };
  }

  // --- notifications --------------------------------------------------------

  /** Whether this browser is told of a finished chat: null where it cannot be, or
   *  its settings refuse this page. */
  notifies(): boolean | null {
    if (!("Notification" in window) || Notification.permission === "denied") return null;
    return readStored("local", NOTIFY_KEY) !== "off";
  }

  async setNotifies(on: boolean): Promise<void> {
    writeStored("local", NOTIFY_KEY, on ? null : "off");
    this.notifyAsked = false;
    await this.requestNotifyPermission();
  }

  private async requestNotifyPermission(): Promise<void> {
    if (this.notifyAsked || !this.notifies() || Notification.permission !== "default") return;
    this.notifyAsked = true;
    await Notification.requestPermission().catch(() => {});
  }

  private notifyDone(body: string): void {
    if (document.hidden && this.notifies() && Notification.permission === "granted") {
      try {
        new Notification("Makker", { body });
      } catch {
        /* best-effort */
      }
    }
  }
}
