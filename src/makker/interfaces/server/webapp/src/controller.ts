// The application controller: the imperative glue between the store, the REST API,
// and the WebSocket transport. Components call these high-level commands; the
// controller decides what to send, what to fetch, and how to update the store.
// Kept out of React so the flow is one readable unit (and the store stays pure).
// This file has the conversation: its session and connection, the model it runs on,
// and the chat list. What stands beside it is in parts of its own (`plots`, `setup`,
// `overview`, `updates`).

import type { StoreApi } from "zustand/vanilla";

import {
  ApiError,
  api,
  type HistoryEntry,
  type ModelMenu,
  type ModelSettings,
  type ModelSettingsPatch,
  type Changes,
  type ProjectSettings,
  type Setting,
  type SettingsListing,
  type UserSettings,
} from "./api";
import { answersOf, unanswered, withAnswer, withNoMore, type Asking } from "./ask";
import { framePool } from "./canvas/framePool";
import { Pages } from "./canvas/pages";
import { copyText } from "./clipboard";
import { desktop } from "./desktop";
import { draftOf, messageOf, tooLarge, withoutPastes, type Draft } from "./draft";
import { hostApiUrl, hostContext } from "./hostContext";
import { Overview } from "./overview";
import { Plots } from "./plots";
import { type ClientMessage, HISTORY_CHANGED, type ServerMessage } from "./protocol";
import { credentialRequiredOf, failureMessage, sleep } from "./requests";
import { Setup, type Refusal } from "./setup";
import { SLASH_COMMANDS, callableSkills, isCommand } from "./slash";
import { readStored, writeStored } from "./storage";
import { StudyKeeper } from "./study";
import {
  chatStarted,
  replyDecision,
  type CredentialPrompt,
  type SessionStore,
  type SettingsView,
} from "./store";
import { Transport } from "./transport";
import { Updates } from "./updates";

const APPROVAL_MODES = ["ask", "workspace", "auto"];

const RESTARTED_NOTE =
  "Resumed this session. The chat is restored, but variables and loaded packages " +
  "from earlier turns are gone. Files and artifacts are intact.";

// A call that may start a REPL or install a package a plugin needs.
const SETUP_CALL = /^((run|reset)_(julia|python)|plot_julia|recapture_(julia_)?plot|execute)$/;

// How often the chat list is read again while a chat the page has left works.
const OTHERS_POLL_MS = 4000;

// The project used last, which a server started outside a project opens.
const PROJECT_KEY = "makker.project";
// "off" when a finished chat is not to be notified of.
const NOTIFY_KEY = "makker.notify";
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

type Prompt = Extract<ClientMessage, { type: "prompt" }> & { id: string };
type Command = Extract<ClientMessage, { type: "command" }>["command"];
/** A command that waits for a connection, under its id in the queue. */
type HeldCommand = { id: string; run: () => void };

export class Controller {
  readonly transport: Transport;
  readonly plots: Plots;
  readonly setup: Setup;
  readonly overview: Overview;
  readonly study: StudyKeeper;
  readonly updates: Updates;
  private readonly pages: Pages;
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
  /** What the agent waits for, that the user has been told of. */
  private announced = new Set<string>();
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

  constructor(private store: StoreApi<SessionStore>) {
    this.transport = new Transport(
      store,
      (msg) => this.effects(msg),
      () => void this.reconnect(),
      () => this.sendHeld(),
    );
    this.plots = new Plots(store, this.transport, () => this.connected());
    this.pages = new Pages(store, (msg) => this.transport.send(msg));
    this.setup = new Setup(store, (text) => this.composerSink?.(text));
    this.overview = new Overview(store, this.setup);
    this.study = new StudyKeeper(store, () => this.transport.isOpen());
    this.updates = new Updates(store, {
      leaveSession: () => {
        this.returnHeld();
        this.transport.close();
        this.store.setState({ busy: false, working: false });
      },
      returnToSession: () => void (this.s.sessionId ? this.reconnect() : this.startSession()),
      noteOnArrival: (note) => {
        // The chat the page comes back to replaces the thread when it arrives.
        if (this.s.sessionId && !this.transport.isOpen()) {
          this.arrivalNote = this.arrivalNote ? `${this.arrivalNote} ${note}` : note;
        } else {
          this.s.addSysNote(note);
        }
      },
      refreshVersions: () => this.refreshVersions(),
    });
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
    this.store.setState({
      panelOpen: this.overview.opensWithPage(),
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
    } else if (this.s.sessionId) {
      // A message sent while the page started up has opened its chat already.
      this.rememberPlace();
    } else if (!needsFolder) {
      // Without a folder there is nowhere to start: the sidebar asks for one.
      await this.startSession();
    }
    await this.updates.noteFinished();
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

  // --- the session's messages -----------------------------------------------

  // Deliver what was held while no socket was open (see `held`), now that the
  // session's snapshot has replaced the thread, which prompts are shown in again. The
  // canvas hint rides ahead of them, as in `deliver`: the first plot of a new
  // session should be shaped for the panel too.
  private sendHeld(): void {
    const held = this.held;
    this.held = [];
    if (held.length) this.plots.sendCanvasHint();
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
      this.pages.announce();
      if (this.arrivalNote) this.s.addSysNote(this.arrivalNote);
      this.arrivalNote = null;
      for (const missed of msg.missed ?? []) this.effects(missed);
      void this.setup.refreshSkills();
      void this.overview.refreshJobs();
      void this.setup.refreshPlugins();
      if (this.s.panelOpen) void this.setup.refreshMcp();
    } else if (msg.type === "notice" || (msg.type === "repl_setup" && msg.status !== "running")) {
      void this.setup.refreshPlugins(); // a REPL was restarted, or runs now
    } else if (msg.type === "plugins_changed") {
      // A change that waited for the turn: the plugins bring skills and servers.
      void this.setup.refreshPlugins();
      void this.setup.refreshSkills();
      if (this.s.mcp) void this.setup.refreshMcp();
    } else if (msg.type === "model" && msg.model) {
      // The model control shows the switch; no note, so a new chat keeps its examples.
      // Another one than before is saved as the project's.
      if (msg.model !== this.s.model) this.startModel = msg.model;
      this.s.setModel(msg.model);
    } else if (msg.type === "page") {
      void this.pages.answer(msg);
    } else if (msg.type === "page_stop") {
      this.pages.stop();
    } else if (msg.type === "turn_end") {
      this.pages.stop();
      this.refreshHistory();
      // The agent may have written a skill this turn, started a job, or a REPL.
      void this.setup.refreshSkills();
      void this.overview.refreshJobs();
      void this.setup.refreshPlugins();
      // Not while more waits: the agent goes straight on with it.
      const waits = this.s.queue.some((item) => !item.command);
      if (!msg.cancelled && !waits) this.notifyDone("The agent finished your turn.");
    } else if (msg.type === "interrupt") {
      // It comes again with every new connection.
      if (!this.announced.has(msg.interrupt_id)) this.notifyDone("The agent waits for your answer.");
      this.announced.add(msg.interrupt_id);
    } else if (msg.type === "returned") {
      this.giveBack(msg.text);
    } else if (msg.type === "tool" && (msg.event === "finished" || msg.event === "error")) {
      void this.overview.refreshJobs(); // the call may have started one
      // The agent changed its own plugins, and with them the servers they start.
      if (msg.name === "add_plugin" || msg.name === "remove_plugin") {
        void this.setup.refreshPlugins();
        if (this.s.mcp) void this.setup.refreshMcp();
      }
      // Or started a REPL, perhaps again on another environment, or installed
      // a package a plugin needs (in a REPL or the shell): the overview shows
      // both as they happen.
      if (msg.name && SETUP_CALL.test(msg.name)) void this.setup.refreshPlugins();
    } else if (msg.type === "ui" && msg.action === HISTORY_CHANGED) {
      this.refreshHistory();
    } else if (msg.type === "popout_ready") {
      this.plots.resolvePopout(msg.record, msg.url, msg.error ?? null);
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

  // --- composing / sending --------------------------------------------------

  /** Tell the server a message is being written: a chat opened again starts its
   *  Julia now, so that it is ready when the message arrives. */
  startedTyping(): void {
    this.transport.send({ type: "typing" });
  }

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
    return this.say(typed, pastes, after);
  }

  /** Send a message, whatever it begins with. */
  private say(text: string, pastes: string[], after: boolean): boolean {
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
    // Questions are answered on their card. A message sent instead goes to the agent, which
    // waits for no answer then: it reads the message at its next step.
    const asking = after ? null : unanswered(this.s.pending?.asking);
    if (asking && !this.connected()) return false;
    if (this.s.pending && !asking && !after) {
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
    this.pushPrompt({ text, pastes });
    void this.requestNotifyPermission();
    this.prompt(trimmed, after);
    if (asking) this.settleQuestions(withNoMore(asking));
    return true;
  }

  /** Send what a card or the side panel offers, with the chat there to see what comes of it.
   *  A model wrote it, so it is a message and never a command. While a turn runs, or waits
   *  for the user, it is for when that has ended. */
  ask(text: string): void {
    this.s.showChat();
    this.say(text.trim(), [], true);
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
      this.plots.sendCanvasHint();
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

  changeCall(id: string, action: "stop" | "background"): void {
    this.transport.send({ type: "call", id, action });
  }

  /** Answer the question the card shows, or skip it (null). After the last one the
   *  answers go to the server, with the decision on what else waits. */
  answer(answer: string | null): void {
    const asking = this.s.pending?.asking;
    if (asking && this.connected()) this.settleQuestions(withAnswer(asking, answer));
  }

  private settleQuestions(asking: Asking): void {
    this.keepQuestion(asking);
    // In auto, which the user may have switched to meanwhile, nothing else waits for them.
    const more = this.s.pending?.actions.length && this.s.approvalMode !== "auto";
    if (!unanswered(asking) && !more) this.sendDecision("approve");
  }

  /** Keep the card as the user has it now: at another question, or with something ticked
   *  or written on it. */
  keepQuestion(asking: Asking): void {
    const pending = this.s.pending;
    if (pending?.asking) this.store.setState({ pending: { ...pending, asking } });
  }

  sendDecision(decision: string, message?: string): void {
    const pending = this.s.pending;
    if (!pending || !this.connected()) return;
    this.transport.send({
      type: "decision",
      decision,
      ...(message ? { message } : {}),
      ...(pending.asking ? { answers: answersOf(pending.asking) } : {}),
    });
    if (decision === "reject") this.s.markRejected(pending.actions);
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
        return this.store.setState({ items: [], pictures: [], viewing: null, next: null });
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
        return this.setup.openSkills();
      case "/plugins":
        return this.setup.openPlugins();
      case "/mcp":
        return this.setup.openMcp();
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
    if (!sessionId) return this.s.addSysNote("Open a folder or a chat first.");
    download(api.transcriptUrl(sessionId, fmt), `transcript.${fmt}`);
    this.s.addSysNote(`Downloading the transcript (${fmt}) to share.`);
  }

  /** The open chat as one zip, as the chat's Download in the sidebar gives it:
   *  its transcript as a page and as Markdown, and what it made. */
  downloadChat(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("Open a folder or a chat first.");
    download(api.sessionArchiveUrl(sessionId));
  }

  /** The open chat's study as one HTML file, named after its `question`. */
  downloadStudy(question: string): void {
    const name = question.replace(/[\s\\/:*?"<>|]+/g, " ").trim();
    download(api.studyPageUrl(this.s.sessionId!), `${name || "Study"}.html`);
  }

  /** The transcript as it stands, to read in the canvas. */
  openTranscript(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("Open a folder or a chat first.");
    this.s.pinDoc(api.transcriptViewUrl(sessionId), "Transcript", "transcript", false);
  }

  memory(): void {
    const { sessionId } = this.s;
    if (!sessionId) return this.s.addSysNote("Open a folder or a chat first.");
    this.s.pinDoc(api.memoryUrl(sessionId), "Workspace memory", "memory", false);
  }

  // --- context --------------------------------------------------------------

  /** Open the context view; it loads its report (`refreshContext`) while open. */
  openContext(): void {
    if (!this.s.sessionId) return this.s.addSysNote("Open a folder or a chat first.");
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

  /** Put `text` in the message box, for the user to go on from and send. */
  write(text: string): void {
    this.s.showChat();
    // Once the box shows: one that is hidden behind the side panel takes no keys.
    queueMicrotask(() => this.composerSink?.(text));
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
      this.s.addSysNote(failureMessage(e, "Could not upload the file."), "warn");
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
    if (!id || this.recovering || this.updates.running) return;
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
          ? `"${chat.title}" waits for your answer.`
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
        const app = desktop();
        new Notification("Makker", { body }).onclick = () => (app ? app.reveal() : window.focus());
      } catch {
        /* best-effort */
      }
    }
  }
}
