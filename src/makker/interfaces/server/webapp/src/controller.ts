// The application controller: the imperative glue between the store, the REST API,
// and the WebSocket transport. Components call these high-level commands; the
// controller decides what to send, what to fetch, and how to update the store.
// Kept out of React so the flow is one readable unit (and the store stays pure).

import type { StoreApi } from "zustand/vanilla";

import {
  ApiError,
  api,
  type ModelMenu,
  type ModelSettings,
  type ModelSettingsPatch,
  type SkillInfo,
  type SkillsListing,
  type McpListing,
  type SysimageChoice,
  type UpdateStatus,
} from "./api";
import { stageSize } from "./canvas/stageSize";
import { hostApiUrl, hostContext } from "./hostContext";
import { HISTORY_CHANGED, type ServerMessage } from "./protocol";
import { readStored, writeStored } from "./storage";
import { replyDecision, type CredentialPrompt, type SessionStore } from "./store";
import { Transport } from "./transport";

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
  { name: "/mcp", desc: "add MCP servers, or turn them on and off" },
  { name: "/compact", desc: "summarize older turns to free context" },
  { name: "/add-dir", hint: "<path>", desc: "give the agent another folder" },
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

const APPROVAL_MODES = ["ask", "workspace", "auto"];

const REATTACHED_NOTE = "Reconnected to this session. Its Julia REPL and live state are intact.";
const RESTARTED_NOTE =
  "Resumed this session. The chat is restored, but the Julia REPL restarted. " +
  "Earlier files and artifacts are intact; re-run setup to rebuild in-memory state.";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Remembers across the reload into an updated server that the page asked for it.
const UPDATED_KEY = "ja_updated";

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
  if (e instanceof ApiError && typeof e.detail === "string" && e.detail.trim()) {
    return e.detail;
  }
  if (e instanceof Error && e.message.trim()) return e.message;
  return fallback;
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

export class Controller {
  readonly transport: Transport;
  private notifyAsked = false;
  private promptHistory: string[] = [];
  private historyPos = -1;
  private historyDraft = "";
  // The composer registers a sink so an uploaded file's path can be appended to the
  // message box, whether the upload came from the attach button or a drag-drop.
  private composerSink: ((text: string) => void) | null = null;
  // A prompt the user sent while no socket was ready (before the first session is
  // ready, or during a reconnect); delivered once the session's snapshot arrives.
  private queuedPrompt: string | null = null;
  // Said in the thread once the session's snapshot has replaced it.
  private arrivalNote: string | null = null;
  // True while a reconnect is in flight, so a second trigger does not start another.
  private recovering = false;
  // Bumped per reenter so a superseding one (e.g. a sidebar switch during a reconnect)
  // makes the older flow bail instead of the two clobbering each other's socket.
  private reenterSeq = 0;
  // Session setup may spend minutes reconciling and precompiling its Julia env.
  // A prompt sent during that window is queued for the same request, not allowed
  // to start a second environment preparation concurrently.
  private starting = false;
  // True from starting an update until it ends or the page reloads into the new
  // server. The server closes every session for it, so nothing reconnects meanwhile.
  private updating = false;
  // What to do once a missing API key is saved: re-run the action the key blocked
  // (start the session, or apply the model switch). Cleared when the modal closes.
  private keyRetry: (() => void) | null = null;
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
      () => {
        // The snapshot replaced the thread, so show the prompt that has just
        // gone out after it again.
        if (this.queuedPrompt) this.s.startTurn(this.queuedPrompt);
        this.queuedPrompt = null;
      },
    );
    // Re-read the session list when the tab comes back to the front: a host can
    // be evicted while the tab is in the background, which clears a live marker
    // this client is never told about.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") void this.refreshHistory();
    });
    // Keep the server's canvas-size hint fresh across window resizes, so a plot
    // made mid-turn is shaped for the panel as it is now, not as it was when
    // the turn started. Debounced: only the settled size matters.
    //
    // Both listeners live as long as the page does, so neither is torn down.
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
    const [sims, models, credentials, versions] = await Promise.all([
      api.simulators(),
      api.models(),
      api.credentials(),
      api.version(),
    ]);
    const names = sims.simulators || [];
    this.store.setState({
      sim: sims.no_simulator ? null : sims.default || names[0] || "jutuldarcy",
      simDetails: sims.details || {},
      branding: sims.branding || null,
      versions,
      model: models.default ?? null,
      models: models.models || [],
      credentials,
    });
    void this.refreshAvailableModels();
    this.refreshHistory();
    this.watchHostContext();
    await this.startSession();
    await this.noteFinishedUpdate();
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

  async refreshCredentials(): Promise<void> {
    this.s.setCredentials(await api.credentials());
  }

  async refreshAvailableModels(): Promise<void> {
    const available = await api.liveModels();
    if (available.models.length) this.store.setState({ models: available.models });
  }

  async startSession(): Promise<void> {
    if (this.starting) return;
    this.starting = true;
    // Supersede any in-flight reenter: starting fresh (init or /new) must win over a
    // reconnect that is still trying to get back to the old session. A reenter
    // started after this one supersedes it in turn (a past chat clicked meanwhile).
    const seq = ++this.reenterSeq;
    const { sim, branding } = this.s;
    const label = branding?.display_name || sim;
    // Only a simulator has a Julia environment to build.
    const firstRun = sim ? " (first run builds its environment, this can take a few minutes)" : "";
    this.store.setState({ meta: `starting ${label ?? "the session"}…${firstRun}` });
    try {
      const { session_id } = await api.createSession({
        sim: sim || undefined,
        // The model the control shows, so a new chat runs what the page says.
        model: this.s.model ?? undefined,
        host_context: hostContext.current() ?? undefined,
        host_api: hostApiUrl ?? undefined,
      });
      if (seq !== this.reenterSeq) return;
      this.s.setSession(session_id, "");
      this.store.setState({ meta: "" });
      this.transport.open(session_id);
      this.flushQueuedPrompt();
    } catch (e) {
      const required = credentialRequiredOf(e);
      if (required) {
        // The model has no API key yet: prompt for it, then start the session. Any
        // queued prompt is kept so it sends once the key lands and the socket opens.
        this.store.setState({ meta: "waiting for an API key", busy: false, working: false });
        this.keyRetry = () => void this.startSession();
        this.s.openApiKeys(required);
        return;
      }
      const message = failureMessage(e, "Could not start a session.");
      this.queuedPrompt = null;
      this.store.setState({ meta: "could not start a session", busy: false, working: false });
      this.s.addSysNote(message, "warn");
    } finally {
      this.starting = false;
      // Starting a session prepares the Julia environment, which can update it.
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
    this.queuedPrompt = null;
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
    for (;;) {
      await sleep(1000);
      const now = await api.updateStatus(next);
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
    this.s.addSysNote(version ? `Updated to Makker ${version}.` : "Makker was updated.");
  }

  // Deliver a prompt held while no socket was open (see `queuedPrompt`). The socket
  // buffers it if it is still connecting. The canvas hint rides ahead of it: a
  // fresh chat's first prompt takes this path, before any socket existed to
  // carry the hint `deliver` normally sends, so without this the first plot of a
  // new session is the one plot not shaped for the panel.
  private flushQueuedPrompt(): void {
    if (!this.queuedPrompt) return;
    this.sendCanvasHint();
    this.transport.send({ type: "prompt", text: this.queuedPrompt });
    // Buffered until the snapshot arrives: the copy stays until then (see `onOpen`).
    if (this.transport.isOpen()) this.queuedPrompt = null;
  }

  private effects(msg: ServerMessage): void {
    if (msg.type === "snapshot") {
      // The session's own model, which a reattach keeps whatever this page last chose.
      if (msg.model && msg.model !== this.s.model) this.s.setModel(msg.model);
      if (this.arrivalNote) this.s.addSysNote(this.arrivalNote);
      this.arrivalNote = null;
      void this.refreshSkills();
    } else if (msg.type === "model" && msg.model) {
      // The model control shows the switch; no note, so a new chat keeps its examples.
      this.s.setModel(msg.model);
    } else if (msg.type === "turn_end") {
      this.refreshHistory();
      // The agent may have written a skill this turn.
      void this.refreshSkills();
      if (!msg.cancelled) this.notifyDone("The agent finished your turn.");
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
   *  at the panel's size, width floored against squashing a wide layout). */
  regenerate(viewId: string): void {
    const view = this.s.views[viewId];
    if (!view?.record) return;
    if (this.s.busy) {
      this.s.addSysNote("Finish the current turn before regenerating a plot.", "warn");
      return;
    }
    if (!this.transport.isOpen()) {
      this.s.addSysNote("Not connected; reload the page and try again.", "warn");
      return;
    }
    this.sendCanvasHint();
    this.transport.send({ type: "replot", record: view.record });
    this.s.beginWorking(); // the refreshed viz + turn_end (or an error) clears it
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

  /** Send what the user typed. False when it was not taken (a turn is running),
   *  so the composer keeps the draft instead of discarding it. */
  send(text: string): boolean {
    const trimmed = text.trim();
    if (!trimmed) return false;
    // `/name` that names a skill is a message that calls it up; anything else
    // starting with a slash is a command.
    if (trimmed.startsWith("/") && !skillCalls(trimmed, callableSkills(this.s.skills)).length) {
      this.runSlash(trimmed);
      return true;
    }
    if (this.s.busy) return false;
    if (this.s.pending) {
      const decision = replyDecision(this.s.pending.allowed);
      if (!decision) {
        this.s.addSysNote("This request can't take a reply. Choose an option above.");
        return false;
      }
      this.s.addUser(trimmed);
      this.s.pinBottom();
      this.sendDecision(decision, trimmed);
      return true;
    }
    this.s.startTurn(trimmed);
    this.s.pinBottom();
    this.pushPrompt(trimmed);
    this.requestNotifyPermission();
    this.deliver({ type: "prompt", text: trimmed });
    return true;
  }

  retry(text: string): void {
    this.s.startTurn(text);
    this.s.pinBottom();
    this.deliver({ type: "prompt", text });
  }

  // Send a prompt, or hold it and reconnect if the socket is gone. `send` buffers
  // while connecting; a false means no socket, so keep the text and re-establish the
  // session (a fresh start flushes it, a reconnect replays then flushes it).
  private deliver(msg: { type: "prompt"; text: string }): void {
    // The hint rides ahead of the prompt on the same ordered socket, so any
    // plot this turn makes is shaped for the panel as it is right now.
    this.sendCanvasHint();
    if (this.transport.send(msg)) {
      // Buffered into a still-connecting socket: keep a durable copy too, since a
      // reconnect would clear the transport's buffer. The socket's onOpen drops this
      // copy once the buffer is actually flushed, so it is never sent twice.
      if (!this.transport.isOpen()) this.queuedPrompt = msg.text;
      return;
    }
    this.queuedPrompt = msg.text;
    if (this.s.sessionId) void this.reconnect();
    else if (!this.starting) void this.startSession();
  }

  stop(): void {
    this.transport.send({ type: "cancel" });
  }

  sendDecision(decision: string, message?: string): void {
    if (!this.s.pending) return;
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
        return this.store.setState({ items: [] });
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
        return this.setApproval(arg);
      case "/transcript":
        return this.transcript(arg === "md" || arg === "markdown" ? "md" : "html");
      case "/memory":
        return this.memory();
      case "/skills":
        return this.openSkills();
      case "/mcp":
        return this.openMcp();
      case "/compact":
        return this.compact();
      case "/add-dir":
        return this.addDir(arg);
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
    this.s.setModelMenu("closed");
  }

  /** Read what `model` can be set to, for the footer and the model menu. */
  async loadModelSettings(model: string | null): Promise<void> {
    const data = model ? await api.modelSettings(model) : null;
    if (model === this.s.model) {
      this.store.setState({ modelSettings: model && data ? { model, data } : null });
    }
  }

  /** Save a change to the current model's settings and apply it to the running
   *  session, which rebuilds its agent on the same model to pick it up. */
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
    this.sendCommand("set_model", current.model);
  }

  /** Save where compaction runs, for every session, and apply it to this one,
   *  which rebuilds its agent on the same model to pick it up. */
  async setCompactPercent(percent: number): Promise<void> {
    let saved: { compact_percent: number };
    try {
      saved = await api.saveContextSettings({ compact_percent: percent });
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not save the setting."), "warn");
      return;
    }
    const report = this.s.contextView.report;
    if (report) this.s.setContextView({ report: { ...report, compact_percent: saved.compact_percent } });
    if (this.s.model) this.sendCommand("set_model", this.s.model);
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
    this.closeModelMenu();
    if (!id) return;
    if (this.s.busy) {
      this.s.addSysNote("Finish the current turn before changing the model.", "warn");
      return;
    }
    // Prompt for a missing key before switching, so the switch doesn't bounce off
    // the server's guard. After the key is saved, retry this same switch.
    const required = this.credentialMissingFor(id);
    if (required) {
      this.keyRetry = () => this.setModel(id);
      this.s.openApiKeys(required);
      return;
    }
    // No session yet (the first one waits on a key it lacks): choose the model it
    // starts on instead, and start it.
    if (!this.s.sessionId) {
      void this.chooseBeforeSession(id);
      return;
    }
    // Shown once the server confirms it (a `model` message); a refusal arrives as
    // an error and leaves the model as it was.
    this.sendCommand("set_model", id);
  }

  private async chooseBeforeSession(id: string): Promise<void> {
    if (this.starting) {
      this.s.addSysNote("Change the model once the session has started.", "warn");
      return;
    }
    try {
      await api.chooseModel(id);
    } catch (e) {
      this.s.addSysNote(failureMessage(e, "Could not choose the model."), "warn");
      return;
    }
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

  /** Leave a key prompt for the model menu, to run another model instead. */
  useAnotherModel(): void {
    this.closeKeys(false);
    this.openModelMenu();
  }

  /** Open the keys modal in "manage" mode (change a key at any time). */
  openKeys(): void {
    this.closeModelMenu();
    this.s.openApiKeys(null);
  }

  /** Save a provider's key. Returns an error message on failure, else null. */
  async submitCredential(provider: string, value: string): Promise<string | null> {
    try {
      await api.setCredential(provider, value);
    } catch (e) {
      return e instanceof Error ? e.message : String(e);
    }
    await this.refreshCredentials();
    void this.refreshAvailableModels();
    return null;
  }

  // --- providers (OpenAI-compatible endpoints) --------------------------------

  openProviders(): void {
    this.closeModelMenu();
    this.store.setState({ providersOpen: true });
  }

  closeProviders(): void {
    this.store.setState({ providersOpen: false });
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

  setApproval(mode: string): void {
    if (!APPROVAL_MODES.includes(mode)) {
      this.s.addSysNote(`Usage: /approval-mode ${APPROVAL_MODES.join(" | ")}.`);
      return;
    }
    if (this.sendCommand("set_approval", mode)) this.s.addSysNote(`Approval policy set to ${mode}.`);
  }

  private sendCommand(command: "set_model" | "set_approval" | "add_dir" | "compact", arg: string): boolean {
    if (!this.transport.isOpen()) return false;
    // The server applies these between turns and rejects them mid-turn, so don't
    // send (or print an optimistic note) while a turn is running.
    if (this.s.busy) {
      this.s.addSysNote("Finish the current turn before changing settings.", "warn");
      return false;
    }
    return this.transport.send({ type: "command", command, arg });
  }

  compact(): void {
    if (this.s.busy) {
      this.s.addSysNote("Finish the current turn before compacting.", "warn");
      return;
    }
    // Begin the working state only once the command is actually sent: doing it first
    // would trip sendCommand's own busy guard and strand the spinner with no turn to
    // end it. The server's notice (or an error) clears it.
    if (this.sendCommand("compact", "")) {
      this.s.beginWorking();
    }
  }

  addDir(path: string): void {
    if (!path) {
      this.s.addSysNote("Usage: /add-dir <path>.");
      return;
    }
    this.sendCommand("add_dir", path);
  }

  transcript(fmt: "html" | "md"): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("No active session.");
    const a = document.createElement("a");
    a.href = api.transcriptUrl(sessionId, fmt);
    a.download = `transcript.${fmt}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    this.s.addSysNote(`Downloading the transcript (${fmt}) to share.`);
  }

  memory(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("No active session.");
    this.s.pinDoc(api.memoryUrl(sessionId), "Workspace memory", "memory");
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
   *  then) is dropped. */
  async refreshContext(): Promise<void> {
    const { sessionId } = this.s;
    if (!sessionId) return;
    const report = await api.context(sessionId);
    if (this.s.sessionId !== sessionId) return;
    if (!report) return this.s.addSysNote("Could not read the context usage.", "warn");
    this.s.setContextView({ report });
  }

  private copyLast(): void {
    const last = [...this.s.items].reverse().find((it) => it.kind === "assistant");
    if (!last || last.kind !== "assistant") return this.s.addSysNote("No assistant message to copy yet.");
    navigator.clipboard.writeText(last.text).then(
      () => this.s.addSysNote("Copied the last reply to the clipboard."),
      () => this.s.addSysNote("Could not access the clipboard.", "warn"),
    );
  }

  // --- files ----------------------------------------------------------------

  setComposerSink(sink: ((text: string) => void) | null): void {
    this.composerSink = sink;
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

  async resume(id: string, sim?: string): Promise<void> {
    if (id === this.s.sessionId) return;
    if (sim) this.store.setState({ sim });
    try {
      await this.reenter(id);
    } catch (e) {
      // The page is still on the session it showed, socket and all.
      this.store.setState({ meta: "" });
      this.s.addSysNote(failureMessage(e, "Could not resume that session."), "warn");
    }
  }

  // Reopen a session: reattach to it if the server kept it live (its Julia REPL
  // survives), otherwise resume it from disk (a fresh kernel). The new socket's
  // first message is the session as the server has it, a turn still running
  // included, and it replaces the page. Until the resume answers, the page stays
  // on the session it shows, so a refused switch (the session is open in another
  // tab) leaves that one working. Throws on failure; callers decide how to report it.
  private async reenter(id: string): Promise<void> {
    const seq = ++this.reenterSeq;
    const stale = () => seq !== this.reenterSeq; // a newer reenter superseded this one
    const resuming = `resuming ${this.s.sim ?? ""}…`;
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
        sim: this.s.sim || undefined,
        // No model: a session resumes on the one it last ran.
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
    if (stale()) return;
    void this.refreshHistory(); // liveness is decided by now
    this.transport.close();
    this.s.setSession(body.session_id, "");
    this.store.setState({ meta: "" });
    this.arrivalNote = body.kernel_restarted === false ? REATTACHED_NOTE : RESTARTED_NOTE;
    this.transport.open(body.session_id);
    this.flushQueuedPrompt();
  }

  // Recover after the socket dropped (a network blip, sleep/wake, or a proxy idle
  // timeout). Reattaches to the still-live session (keeping its REPL), or resumes it
  // from disk if the server let it go. Retried with backoff against the brief window
  // where the server has not yet released the old connection.
  private async reconnect(): Promise<void> {
    const id = this.s.sessionId;
    if (!id || this.recovering || this.updating) return;
    this.recovering = true;
    this.store.setState({ reconnecting: true });
    try {
      for (let attempt = 0; ; attempt++) {
        try {
          await this.reenter(id); // the new socket clears `reconnecting` on open
          return;
        } catch {
          if (attempt >= 3) throw new Error("unreachable");
          await sleep(Math.min(500 * 2 ** attempt, 4000));
        }
      }
    } catch {
      this.queuedPrompt = null;
      this.store.setState({ reconnecting: false, busy: false, working: false });
      this.s.addSysNote("Connection lost. Reload the page to continue.", "warn");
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
    this.s.reset();
    this.store.setState({ sessionId: null });
    await this.startSession();
    // The session just left keeps its place in the list but not its old ordering
    // or its live marker, and its title may only have landed as it was left.
    // Nothing else refreshes on this path, so without this the sidebar sat stale
    // until the next turn ended.
    this.refreshHistory();
  }

  async refreshHistory(): Promise<void> {
    this.s.setHistory(await api.history());
  }

  // --- prompt history (↑/↓) -------------------------------------------------

  private pushPrompt(text: string): void {
    if (this.promptHistory.at(-1) !== text) this.promptHistory.push(text);
    this.historyPos = -1;
  }

  recall(dir: -1 | 1, draft: string): string | null {
    if (!this.promptHistory.length) return null;
    if (this.historyPos === -1) {
      if (dir > 0) return null;
      this.historyDraft = draft;
      this.historyPos = this.promptHistory.length - 1;
    } else {
      this.historyPos += dir;
    }
    if (this.historyPos < 0) this.historyPos = 0;
    if (this.historyPos >= this.promptHistory.length) {
      this.historyPos = -1;
      return this.historyDraft;
    }
    return this.promptHistory[this.historyPos];
  }

  // --- notifications --------------------------------------------------------

  private requestNotifyPermission(): void {
    if (this.notifyAsked || !("Notification" in window) || Notification.permission !== "default") return;
    this.notifyAsked = true;
    Notification.requestPermission().catch(() => {});
  }

  private notifyDone(body: string): void {
    if (document.hidden && "Notification" in window && Notification.permission === "granted") {
      try {
        new Notification("Makker", { body });
      } catch {
        /* best-effort */
      }
    }
  }
}
