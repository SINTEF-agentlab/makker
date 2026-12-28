// What a session works with, as the page shows and changes it: its plugins, its MCP
// servers and its skills.

import type { StoreApi } from "zustand/vanilla";

import {
  ApiError,
  api,
  type McpListing,
  type PluginsListing,
  type SkillInfo,
  type SkillsListing,
} from "./api";
import { failureMessage } from "./requests";
import type { SessionStore } from "./store";

// After this long, a plugin change says what it waits for.
const SLOW_CHANGE_MS = 5000;
// How often a plugin change the page has no request for is read again.
const PLUGINS_POLL_MS = 3000;

/** Why a plugin change was refused; `ask` is what to ask the agent, when it can
 *  do what the user was refused. */
export interface Refusal {
  text: string;
  ask?: string;
  /** The folder named is not there, and can be made. */
  missing?: boolean;
}

export class Setup {
  // The sessions this page has asked to change the plugins of, until answered.
  private pluginRequests = new Set<string>();
  // The next reading of a change under way that no request here waits for.
  private pluginsPoll: ReturnType<typeof setTimeout> | undefined;

  constructor(
    private store: StoreApi<SessionStore>,
    // Puts text in the message box.
    private write: (text: string) => void,
  ) {}

  private get s() {
    return this.store.getState();
  }

  // --- plugins --------------------------------------------------------------

  /** The dialog reads the list as it opens (`refreshPlugins`). */
  openPlugins(): void {
    if (!this.s.sessionId) return this.s.addSysNote("Open a folder or a chat first.");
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
    if (!sessionId) return this.refuse({ text: "Open a folder or a chat first." }, shown);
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
    if (!this.s.sessionId) return this.s.addSysNote("Open a folder or a chat first.");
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
    if (!sessionId) return "Open a folder or a chat first.";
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
    if (!this.s.sessionId) return this.s.addSysNote("Open a folder or a chat first.");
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
    if (!sessionId) return "Open a folder or a chat first.";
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
    this.write(
      scope === "project"
        ? "Turn what we did in this chat into a skill for this folder."
        : "Turn what we did in this chat into a skill I can reuse.",
    );
  }
}
