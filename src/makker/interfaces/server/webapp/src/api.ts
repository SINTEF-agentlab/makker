// The REST surface of the server (everything except the per-turn WebSocket),
// typed. Mirrors the FastAPI routes in interfaces/server/routes/.

import type { HostContext } from "./hostContext";
import type { ContextReport, ReplayMessage } from "./protocol";
import type { StudyListing } from "./study";
import { withBase } from "./basePath";

export interface ModelInfo {
  id: string;
  label: string;
  provider: string;
  note?: string | null;
  /** Input context in tokens, when the provider data reports it. */
  window?: number | null;
  /** Runs on this machine. */
  local?: boolean;
}

/** The model menu's short list, from `GET /models/menu`. */
export interface ModelMenu {
  sections: { title: string; models: ModelInfo[] }[];
  pinned: string[];
}

/** What a model can be set to, and how it is set, from `GET /models/settings`. */
export interface ModelSettings {
  settings: { effort: string | null; output: number | null; context: number | null };
  /** Absent when the model offers no effort levels. */
  effort: { levels: string[]; default: string | null; current: string | null } | null;
  output: { choices: number[]; default: number } | null;
  /** Each size, with the memory it takes here for a local model (once measured).
   *  For a hosted model a size only caps the window Makker compacts against. */
  context: {
    local: boolean;
    /** `memory` is what the model took when loaded at that size (all of it, the
     *  part on the CPU included); `too_large` when Ollama refused the load. */
    choices: { tokens: number; memory: number | null; on_gpu: boolean | null; too_large?: boolean }[];
    auto: number | null;
    min: number;
    max: number;
    measured: boolean;
  } | null;
}

export type ModelSettingsPatch = Partial<ModelSettings["settings"]>;

/** What the welcome screen says in a project: the titles of the plugins its
 *  list names, and their starter prompts. */
export interface Welcome {
  display_name: string;
  examples: string[];
}

/** What an installed application calls this UI, in place of the project's
 *  plugins on the welcome screen. A field left out falls back to theirs. */
export interface Branding {
  display_name?: string;
  tagline?: string;
  examples?: string[];
}

export interface HistoryEntry {
  id: string;
  title: string;
  started: string;
  last_active: string;
  /** The plugins it started with. */
  plugins: string[];
  /** The session's host is still in memory, so a resume keeps its Julia REPL state.
   * Optional: an older server does not send it, and absent must not read as live. */
  live?: boolean;
  /** A turn runs in it, with a page attached or not. */
  working?: boolean;
  /** Its turn stopped at an approval nobody has answered yet. */
  waiting?: boolean;
  /** The project it belongs to. Set by the page, which asks for each project's chats. */
  project?: string;
  /** It finished a turn after this page left it, and has not been opened since. Set
   *  by the page. */
  unseen?: boolean;
}

/** A folder Makker has sessions in, as the sidebar lists it (`GET /projects`). */
export interface ProjectInfo {
  path: string;
  name: string;
  /** The folder the server was started in. */
  launch: boolean;
}

/** `?workspace=` for a request about a project other than the server's own folder. */
const inProject = (workspace: string | undefined, first = "?") =>
  workspace ? `${first}workspace=${encodeURIComponent(workspace)}` : "";

/** What a project's welcome screen says, from `GET /start`. */
export interface StartResponse {
  welcome?: Welcome | null;
  branding?: Branding | null;
}

/** What the server runs, from `GET /version`. Each part is `null` when unknown. */
export interface VersionInfo {
  makker: string | null;
  /** A newer Makker release, when the update check knows of one. */
  update: string | null;
  /** This folder's Julia environment is behind this version. */
  env_update?: boolean;
  /** Identifies the server process; it changes when the server restarts. */
  boot?: string | null;
}

/** An update started from the browser, as it runs. */
export interface UpdateJob {
  state: "running" | "restarting" | "done" | "failed";
  install: boolean;
  error: string | null;
  /** Output lines after the `since` the request asked for. */
  lines: string[];
  /** Pass as `since` next time to get only newer lines. */
  next: number;
}

/** What an update would do here, from `GET /update`. */
export interface UpdateStatus {
  current: string | null;
  latest: string | null;
  /** Served on this computer, so the browser may update it. */
  local: boolean;
  /** Makker can upgrade itself from here; otherwise `install_note` says how. */
  can_install: boolean;
  install_note: string | null;
  /** Upgrading Makker continues in a separate window, which it then runs in. */
  separate_window: boolean;
  /** This folder's Julia environment, or what it is made from, is behind this version. */
  env: { behind: boolean; sysimage: boolean } | null;
  job: UpdateJob | null;
}

export type SysimageChoice = "rebuild" | "off";

export interface ModelsResponse {
  default: string | null;
  providers: string[];
  models: ModelInfo[];
}

/** A model an OpenAI-compatible endpoint serves, with its limits under LiteLLM's names. */
export interface EndpointModel {
  id: string;
  max_input_tokens?: number | null;
  max_output_tokens?: number | null;
  supports_vision?: boolean | null;
}

/** An OpenAI-compatible endpoint from `providers.toml` (`GET /providers`). */
export interface EndpointInfo {
  name: string;
  label: string;
  base_url: string;
  env_var: string;
  key_set: boolean;
  models: EndpointModel[];
}

/** One provider's API-key state, from `GET /credentials`. */
export interface CredentialInfo {
  provider: string;
  label: string;
  env_var: string;
  is_set: boolean;
  masked: string | null;
  source: "file" | "environment" | "none";
  shadowed: boolean;
}

/** One setting (`GET /settings`): what is saved (null for nothing), what counts
 *  without it, and the flag or variable that fixes it for this launch, if one does;
 *  `value` is then what that says. */
export interface Setting<T> {
  value: T | null;
  default: T;
  set_by: string | null;
}

export interface UserSettings {
  model: Setting<string>;
  approval_mode: Setting<string>;
  compact_at: Setting<number>;
  /** A count, or "auto" for every core. */
  julia_threads: Setting<number | string>;
  job_cores: Setting<number>;
  max_live_sessions: Setting<number>;
  update_check: Setting<boolean>;
  next_steps: Setting<boolean>;
  /** Null where the computer Makker runs on has no desktop. */
  computer_use: Setting<boolean> | null;
}

export interface ProjectSettings {
  model: Setting<string>;
  python: Setting<boolean>;
  sysimage: Setting<boolean>;
}

/** Ollama (`GET /ollama`): where it is looked for, the address the user saved or a
 *  variable fixes, and whether it answers there. */
export interface OllamaInfo {
  address: string;
  default: string;
  saved: string | null;
  set_by: string | null;
  running: boolean;
  models: number;
}

/** A program that plugins use: where it is on this machine (null when it was not
 *  found), and the path the user or the project's config names. */
export interface ProgramInfo {
  name: string;
  used_by: string[];
  path: string | null;
  saved: string | null;
  project: string | null;
}

export interface SettingsListing {
  file: string;
  cores: number;
  user: UserSettings;
  programs: ProgramInfo[];
  /** The open project's own; null when none is open. */
  project:
    | (Omit<ProjectSettings, "sysimage"> & {
        folder: string;
        /** Its config file, where they are kept. */
        file: string;
        /** Null where the project has no image and says nothing of one. */
        sysimage: Setting<boolean> | null;
        /** The plugins that need the Python REPL. */
        python_for: string[];
        /** The model a new chat starts on, all told. */
        start_model: string;
      })
    | null;
}

/** The settings to change, each to a value or back to its default (null). */
export type Changes<S> = { [K in keyof S]?: NonNullable<S[K]> extends Setting<infer T> ? T | null : never };

/** An HTTP error that carries the server's parsed `detail`, so callers can act on a
 *  structured error (e.g. a `credential_required` create-session refusal). */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
}

/** Where a skill's folder is: this folder's, the user's own, shared with other
 *  agents, or one that ships with Makker or a plugin. */
export type SkillScope = "project" | "user" | "agents" | "bundled";

/** One skill as the Skills dialog lists it (`GET /sessions/{id}/skills`). */
export interface SkillInfo {
  name: string;
  description: string;
  /** The label of its folder ("Project", "User", "Agents", "Built-in", a plugin's). */
  source: string;
  scope: SkillScope;
  path: string;
  enabled: boolean;
  /** Why it doesn't load, or null when it does. */
  error: string | null;
  /** What the skill format faults in it; it loads all the same. */
  problems: string[];
  /** The folder whose skill of the same name is used instead of this one. */
  replaced_by: string | null;
  /** The folders whose skills of the same name this one hides. */
  replaces: string[];
  /** False for a skill only `/name` calls up; the agent isn't offered it. */
  model_invocable: boolean;
}

export interface SkillsListing {
  folders: { label: string; path: string; scope: SkillScope }[];
  skills: SkillInfo[];
}

/** One MCP server as the MCP dialog lists it (`GET /sessions/{id}/mcp`). */
export interface McpServerInfo {
  name: string;
  /** Where its entry is: "user", "project" (this folder's .mcp.json) or "launch". */
  origin: string;
  transport: string;
  /** The command and its arguments, or the URL. */
  target: string;
  enabled: boolean;
  /** False for one this folder's .mcp.json brings that the user has not agreed to. */
  trusted: boolean;
  /** Its tools run without asking. */
  allowed: boolean;
  /** Its entry, as the file has it, and that entry's digest (what Trust agrees to). */
  config: Record<string, unknown>;
  digest: string;
  /** How it fared in this session: "connected", "failed", "not configured", "off",
   *  "not trusted", or "" when its entry changed since. */
  state: string;
  detail: string;
  tools: string[];
}

/** One plugin as the Plugins dialog lists it (`GET /sessions/{id}/plugins`). */
export interface PluginInfo {
  /** What the session's list calls it: a name, or a folder's path. */
  name: string;
  label: string;
  description: string;
  /** Where its folder is from: "bundled", "installed", "user", "project" or "path". */
  origin: string;
  on: boolean;
  /** When its switch and the running session differ: from when it counts. */
  note: string;
  /** What it needs, whether that is here, and where it is or how to get it;
   *  `kind` is "program", "package", or "" for anything else. */
  needs: { what: string; ready: boolean; optional: boolean; detail: string; kind?: string }[];
  /** The MCP servers it starts. */
  servers: string[];
}

/** One job as the overview lists it (`GET /sessions/{id}/jobs`). */
export interface JobInfo {
  id: string;
  /** A command on its own ("process"), or a call in the session that outlived its wait ("eval"). */
  kind: "process" | "eval";
  title: string;
  command: string | null;
  /** queued, running, done, failed, stopped, timed_out or lost. */
  state: string;
  /** How long it has run, as text; empty for one that waits. */
  elapsed: string;
  cores: number;
  /** The agent's REPL it is a call in; null for a command, or a call in a subagent's. */
  repl: string | null;
}

export interface JobsListing {
  /** False where the session keeps no jobs. */
  enabled: boolean;
  jobs: JobInfo[];
}

export interface PluginsListing {
  plugins: PluginInfo[];
  /** Entries of the session's list that name nothing. */
  problems: string[];
  repls?: ReplInfo[];
  /** The change under way, the user's or the agent's: the plugin by the name it
   *  was asked with, and whether it is turned on; null when none is. */
  changing?: { name: string; on: boolean } | null;
}

/** One of the session's REPLs, and the environment it is on. */
export interface ReplInfo {
  name: string;
  /** The one the agent chose (a name or a folder); `null` for the project's. */
  environment: string | null;
  running: boolean;
}

export interface McpListing {
  servers: McpServerInfo[];
  /** The session started without MCP servers: changes count from the next one. */
  off: boolean;
  /** Why a config file could not be read, if one could not. */
  problem: string | null;
  files: { user: string; project: string };
}

// Endpoints use unprefixed paths; apply the deployment prefix only at this boundary.
function request(path: string, init?: RequestInit): Promise<Response> {
  return fetch(withBase(path), init);
}

async function getJSON<T>(url: string, fallback: T): Promise<T> {
  try {
    const resp = await request(url);
    if (!resp.ok) return fallback;
    return (await resp.json()) as T;
  } catch {
    return fallback;
  }
}

async function postJSON<T>(url: string, body: unknown): Promise<T> {
  return sendJSON<T>("POST", url, body);
}

async function sendJSON<T>(method: string, url: string, body?: unknown): Promise<T> {
  const resp = await request(url, {
    method,
    ...(body === undefined
      ? {}
      : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  return parseJSON<T>(resp);
}

async function parseJSON<T>(resp: Response): Promise<T> {
  if (!resp.ok) {
    // FastAPI wraps an error in {detail: ...}; surface the detail so a structured
    // error (a dict) stays usable instead of collapsing to a string.
    const text = await resp.text().catch(() => resp.statusText);
    let detail: unknown = text;
    try {
      const parsed = JSON.parse(text);
      detail = "detail" in parsed ? parsed.detail : parsed;
    } catch {
      /* not JSON; keep the text */
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  start: (workspace?: string) =>
    getJSON<StartResponse>(`/start${inProject(workspace)}`, {}),

  version: () => getJSON<VersionInfo>("/version", { makker: null, update: null }),

  /** `null` when the server can't be reached, as while it restarts. */
  updateStatus: async (since = 0): Promise<UpdateStatus | null> => {
    try {
      const resp = await request(`/update?since=${since}`);
      return resp.ok ? ((await resp.json()) as UpdateStatus) : null;
    } catch {
      return null;
    }
  },

  startUpdate: (body: { install: boolean; sysimage: SysimageChoice | null }) =>
    postJSON<UpdateStatus>("/update", body),

  models: (workspace?: string) =>
    getJSON<ModelsResponse>(`/models${inProject(workspace)}`, {
      default: null,
      providers: [],
      models: [],
    }),

  liveModels: () => getJSON<{ models: ModelInfo[] }>("/models/live", { models: [] }),

  modelMenu: (current: string | null) =>
    getJSON<ModelMenu>(
      current ? `/models/menu?current=${encodeURIComponent(current)}` : "/models/menu",
      { sections: [], pinned: [] },
    ),

  /** Choose the model new sessions in this folder start on (no session running). */
  chooseModel: (model: string, workspace?: string) =>
    postJSON<{ model: string }>("/models/current", { model, workspace }),

  pinModel: (model: string, pinned: boolean) =>
    postJSON<{ pinned: string[] }>("/models/pinned", { model, pinned }),

  modelSettings: (model: string) =>
    getJSON<ModelSettings | null>(`/models/settings?model=${encodeURIComponent(model)}`, null),

  saveModelSettings: (model: string, settings: ModelSettings["settings"]) =>
    postJSON<ModelSettings>("/models/settings", { model, ...settings }),

  measureModel: (model: string) => postJSON<ModelSettings>("/models/measure", { model }),

  settings: (workspace?: string) =>
    sendJSON<SettingsListing>("GET", `/settings${inProject(workspace)}`),

  saveSettings: (changes: Changes<UserSettings>, workspace?: string) =>
    postJSON<SettingsListing>(`/settings${inProject(workspace)}`, changes),

  saveProjectSettings: (changes: Changes<ProjectSettings>, workspace?: string) =>
    postJSON<SettingsListing>(`/settings/project${inProject(workspace)}`, changes),

  /** Say where a program is, or forget it (null). */
  saveProgram: (name: string, path: string | null, workspace?: string) =>
    postJSON<SettingsListing>(`/settings/programs${inProject(workspace)}`, { name, path }),

  credentials: async (): Promise<CredentialInfo[]> => {
    const data = await getJSON<{ path: string; providers: CredentialInfo[] }>(
      "/credentials",
      {
        path: "",
        providers: [],
      },
    );
    return data.providers;
  },

  setCredential: (provider: string, value: string) =>
    postJSON<{ provider: string; env_var: string; path: string }>("/credentials", {
      provider,
      value,
    }),

  removeCredential: (provider: string) =>
    sendJSON<{ provider: string }>("DELETE", `/credentials/${encodeURIComponent(provider)}`),

  providers: async (): Promise<EndpointInfo[]> => {
    const data = await getJSON<{ providers: EndpointInfo[] }>("/providers", { providers: [] });
    return data.providers;
  },

  probeProvider: (base_url: string, key: string) =>
    postJSON<{ models: EndpointModel[] }>("/providers/models", { base_url, key }),

  saveProvider: (provider: {
    name: string;
    base_url: string;
    label?: string;
    key: string;
    models: EndpointModel[];
  }) => postJSON<{ name: string; env_var: string }>("/providers", provider),

  deleteProvider: (name: string) =>
    sendJSON<{ name: string }>("DELETE", `/providers/${encodeURIComponent(name)}`),

  ollama: () => getJSON<OllamaInfo | null>("/ollama", null),

  /** Say where Ollama answers, or go back to this machine's own (null). */
  saveOllama: (address: string | null) => postJSON<OllamaInfo>("/ollama", { address }),

  history: async (limit = 40, workspace?: string): Promise<HistoryEntry[]> => {
    const data = await getJSON<{ sessions: HistoryEntry[] }>(
      `/sessions/history?limit=${limit}${inProject(workspace, "&")}`,
      { sessions: [] },
    );
    return data.sessions;
  },

  /** `needs_folder`: the server was started outside a project, so a chat
   *  starts only in one of these, or in a folder that is opened. */
  projects: () =>
    getJSON<{ projects: ProjectInfo[]; needs_folder?: boolean }>("/projects", { projects: [] }),

  /** Put a folder on the list of projects; `create` makes it first when it is not there. */
  openProject: (path: string, create = false) =>
    postJSON<ProjectInfo>("/projects", { path, create }),

  /** Take a folder off the list. Its chats stay on disk. */
  closeProject: (path: string) =>
    sendJSON<{ ok: boolean }>("DELETE", `/projects?path=${encodeURIComponent(path)}`),

  /** A project's files as one zip. */
  projectArchiveUrl: (path: string) =>
    withBase(`/projects/archive?path=${encodeURIComponent(path)}`),

  /** The folders a path typed so far can go on to. */
  folders: (prefix: string) =>
    getJSON<{ folders: string[]; more?: number; home: string }>(
      `/folders?prefix=${encodeURIComponent(prefix)}`,
      { folders: [], home: "" },
    ),

  // `host_context` is the embedding application's current selection and
  // `host_api` is where its own API listens. Both are sent on resume as well as
  // create because they describe the application now, not the stored session:
  // omitting the selection (a UI opened outside the host) leaves the session's
  // stored one alone, while omitting the URL drops the host's tools, which is
  // right, because the port it was on is gone.
  createSession: (body: {
    /** Plugins to put on the project's list before the session starts. */
    plugins?: string[];
    model?: string;
    /** The project it starts in; the server's own folder when left out. */
    workspace?: string;
    host_context?: HostContext;
    host_api?: string;
  }) => postJSON<{ session_id: string }>("/sessions", body),

  resumeSession: (
    id: string,
    body: { model?: string; host_context?: HostContext; host_api?: string },
  ) =>
    postJSON<{ session_id: string; kernel_restarted: boolean }>(
      `/sessions/${id}/resume`,
      body,
    ),

  /** The recorded conversation, as a connection's first message replays it. */
  sessionMessages: (id: string) =>
    getJSON<{ messages: ReplayMessage[] }>(`/sessions/${id}/messages`, { messages: [] }),

  renameSession: (id: string, title: string) =>
    sendJSON<{ title: string }>("PATCH", `/sessions/history/${id}`, { title }),

  /** Close a live session, cancelling a turn it still runs. The chat stays. */
  stopSession: (id: string) => sendJSON<{ ok: boolean }>("DELETE", `/sessions/${id}?force=true`),

  /** Delete a chat's record, closing its session first. */
  deleteSession: (id: string) => sendJSON<{ ok: boolean }>("DELETE", `/sessions/history/${id}`),

  context: (id: string) => getJSON<ContextReport | null>(`/sessions/${id}/context`, null),

  uploadFile: async (id: string, file: File): Promise<{ path: string }> => {
    const fd = new FormData();
    fd.append("file", file);
    return parseJSON(await request(`/sessions/${id}/upload`, { method: "POST", body: fd }));
  },

  /** A file of the session as it is, by the path the agent names it. */
  downloadUrl: (id: string, path: string) => withBase(`/sessions/${id}/download?path=${encodeURIComponent(path)}`),
  /** Where that file is on the server's machine. */
  where: (id: string, path: string) =>
    getJSON<{ path: string } | null>(`/sessions/${id}/where?path=${encodeURIComponent(path)}`, null),
  transcriptUrl: (id: string, fmt: "html" | "md") =>
    withBase(`/sessions/${id}/transcript?format=${fmt}`),
  /** The transcript as a page to read in the canvas, as it stands now. */
  transcriptViewUrl: (id: string) =>
    withBase(`/sessions/${id}/transcript?view=1&at=${Date.now()}`),

  /** A chat as one zip: its transcript and what it made. */
  sessionArchiveUrl: (id: string) => withBase(`/sessions/${id}/archive`),

  memoryUrl: (id: string) => withBase(`/sessions/${id}/memory`),

  skills: (id: string) => getJSON<SkillsListing | null>(`/sessions/${id}/skills`, null),

  skillPageUrl: (id: string, name: string, source?: string) =>
    withBase(
      `/sessions/${id}/skills/${encodeURIComponent(name)}/page` +
        (source ? `?source=${encodeURIComponent(source)}` : ""),
    ),

  createSkill: (
    id: string,
    skill: { name: string; description: string; body: string; scope: "user" | "project" },
  ) => postJSON<SkillsListing>(`/sessions/${id}/skills`, skill),

  uploadSkill: async (id: string, file: File, scope: "user" | "project") => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("scope", scope);
    const resp = await request(`/sessions/${id}/skills/upload`, { method: "POST", body: fd });
    return parseJSON<SkillsListing>(resp);
  },

  plugins: (id: string) => getJSON<PluginsListing | null>(`/sessions/${id}/plugins`, null),

  changePlugin: (id: string, name: string, on: boolean) =>
    postJSON<PluginsListing>(`/sessions/${id}/plugins`, { name, on }),

  jobs: (id: string) => getJSON<JobsListing | null>(`/sessions/${id}/jobs`, null),

  studyPageUrl: (id: string) => withBase(`/sessions/${id}/study/page`),
  /** The study a chat is, as it was last written. */
  study: (id: string) => sendJSON<StudyListing>("GET", `/sessions/${id}/study`),

  /** Bring it up to date with the chat, or write it again from the start. */
  writeStudy: (id: string, anew: boolean) =>
    postJSON<StudyListing>(`/sessions/${id}/study${anew ? "?anew=true" : ""}`, {}),

  /** One job with the end of its output. */
  job: (id: string, jobId: string) =>
    getJSON<(JobInfo & { output: string }) | null>(`/sessions/${id}/jobs/${jobId}`, null),

  stopJob: (id: string, jobId: string) =>
    postJSON<JobInfo>(`/sessions/${id}/jobs/${jobId}/stop`, {}),

  mcp: (id: string) => getJSON<McpListing | null>(`/sessions/${id}/mcp`, null),

  addMcpServer: (
    id: string,
    server: { name: string; config: Record<string, unknown>; scope: "user" | "project" },
  ) => postJSON<McpListing>(`/sessions/${id}/mcp`, server),

  changeMcpServer: (
    id: string,
    name: string,
    change: { enabled?: boolean; allowed?: boolean; trusted?: boolean; digest?: string },
  ) => sendJSON<McpListing>("PATCH", `/sessions/${id}/mcp/${encodeURIComponent(name)}`, change),

  removeMcpServer: (id: string, name: string, scope: "user" | "project") =>
    sendJSON<McpListing>(
      "DELETE",
      `/sessions/${id}/mcp/${encodeURIComponent(name)}?scope=${scope}`,
    ),

  restartMcp: (id: string) => postJSON<McpListing>(`/sessions/${id}/mcp/restart`, {}),

  setSkillEnabled: (id: string, name: string, enabled: boolean) =>
    sendJSON<SkillsListing>("PATCH", `/sessions/${id}/skills/${encodeURIComponent(name)}`, {
      enabled,
    }),

  removeSkill: (id: string, name: string, scope: "user" | "project") =>
    sendJSON<SkillsListing>(
      "DELETE",
      `/sessions/${id}/skills/${encodeURIComponent(name)}?scope=${scope}`,
    ),
};
