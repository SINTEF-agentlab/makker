// Finding Makker on this computer, installing it, and running it as a server that
// lives as long as this app does. No Electron in here, so plain Node can test it.

import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { EventEmitter } from "node:events";
import { accessSync, constants } from "node:fs";
import { createServer } from "node:net";
import { homedir, userInfo } from "node:os";
import { delimiter, dirname, join, resolve } from "node:path";
import { stripVTControlCharacters } from "node:util";

const WINDOWS = process.platform === "win32";
// Not `makker`'s own 8742, which a terminal may be serving on. The same one each time:
// the page's settings (theme, layout) belong to its address.
const PORT = 8743;
// How Makker exits when an update is done and it is to be started again
// (RESTART_EXIT in interfaces/cli/web.py).
const RESTART_EXIT = 75;
const SHELL_WAIT_MS = 10_000;
// The longest Makker gets to close its sessions when the app quits.
const STOP_WAIT_MS = 10_000;
const LOG_LINES = 1000;

/** This process's environment, without the folders an AppImage puts in front of the
 *  system's for itself. */
function ownEnv() {
  const { APPDIR, ...env } = process.env;
  if (!APPDIR) return env;
  const system = (value) => value.split(":").filter((part) => !part.startsWith(APPDIR));
  return Object.fromEntries(Object.entries(env).map(([key, value]) => [key, system(value).join(":")]));
}

/** The environment a terminal has. An app started from the desktop gets a bare
 *  one: no Julia or simulator on its PATH, none of the user's API keys. */
export async function terminalEnv(shell = process.env.SHELL || userInfo().shell) {
  const own = ownEnv();
  if (WINDOWS) return own;
  const mark = `env-${randomBytes(8).toString("hex")}`;
  // Oh My Zsh would ask about its update, or start tmux, and wait.
  const env = { ...own, DISABLE_AUTO_UPDATE: "true", ZSH_TMUX_AUTOSTART: "false" };
  // The end has a mark of its own: a shell may have the start's in its variable `_`.
  const child = spawn(shell, ["-ilc", `echo ${mark}; /usr/bin/env -0; echo /${mark}`], {
    env,
    stdio: ["ignore", "pipe", "ignore"],
    detached: true, // an interactive shell takes the terminal this may be run from
  });
  let out = "";
  await new Promise((done) => {
    setTimeout(done, SHELL_WAIT_MS).unref();
    child.on("close", done).on("error", done);
    // Not until the shell has ended: something its settings started may hold it.
    child.stdout.setEncoding("utf8").on("data", (text) => {
      out += text;
      if (out.includes(`/${mark}`)) done();
    });
  });
  child.stdout.destroy();
  child.unref();
  const said = new RegExp(`${mark}\\s+(.*)/${mark}`, "s").exec(out)?.[1];
  if (!said) return own;
  const pairs = said.split("\0").filter((line) => line.includes("="));
  return Object.fromEntries(pairs.map((line) => line.split(/=(.*)/s).slice(0, 2)));
}

/** The name PATH has in `env`: Windows also spells it Path. */
const pathKey = (env) => Object.keys(env).find((key) => key.toUpperCase() === "PATH") ?? "PATH";

/** Every `makker` here: the one a terminal runs first, then those uv installed. */
export function findMakkers(env) {
  if (env.MAKKER_COMMAND) return [resolve(env.MAKKER_COMMAND)];
  const folders = [
    ...(env[pathKey(env)] ?? "").split(delimiter),
    // Where uv puts it, on PATH or not.
    env.UV_TOOL_BIN_DIR,
    env.XDG_BIN_HOME,
    env.XDG_DATA_HOME && join(env.XDG_DATA_HOME, "..", "bin"),
    join(homedir(), ".local", "bin"),
  ];
  const files = folders.filter(Boolean).map((folder) => join(folder, WINDOWS ? "makker.exe" : "makker"));
  return [...new Set(files)].filter((file) => {
    try {
      accessSync(file, constants.X_OK);
      return true;
    } catch {
      return false;
    }
  });
}

/** `preferred` where it is free, else any free port of this computer. */
export async function freePort(preferred) {
  for (const port of [preferred, 0]) {
    const probe = createServer();
    const found = await new Promise((done) => {
      probe.once("error", () => done(null));
      probe.listen(port, "127.0.0.1", () => done(probe.address().port));
    });
    if (found === null) continue;
    await new Promise((done) => probe.close(done));
    return found;
  }
  throw new Error("This computer has no free port on 127.0.0.1.");
}

/** Makker on this computer, as this app sees it. `state` is one of:
 *
 *  - `starting`, `ready` (serving at `url`), `restarting` (after an update; the
 *    page waits for it by itself)
 *  - `missing`, `outdated`: there is none here, or only ones older than this app needs
 *  - `installing`, `failed` (the install)
 *  - `broken` (it ends before it serves; to install it again may help), `stopped`
 *
 *  Emits `state` when that changes, `log` for each line said, and `busy` when an
 *  agent, a job, an update or an install starts or stops working. */
export class Makker extends EventEmitter {
  state = "starting";
  busy = false;
  log = [];
  _env = process.env;
  #commands = [];
  _token = randomBytes(24).toString("base64url");
  _child = null;
  _port = PORT;
  _poll = null;

  /** `installer`: the folder with the install scripts, as `scripts`, and as `version` the
   *  oldest Makker they may install: this app's own, or none for an app never released. */
  constructor(installer) {
    super();
    this.installer = installer;
    this.machine = null; // this one (see remote.js)
  }

  get origin() {
    return `http://127.0.0.1:${this._port}`;
  }

  get url() {
    return `${this.origin}/?token=${this._token}`;
  }

  async start() {
    this._set("starting");
    try {
      this._env = await terminalEnv();
      this.#commands = findMakkers(this._env);
      if (!this.#commands.length) return this._set("missing");
      this._port = await freePort(this._port);
    } catch (error) {
      this._say(error.message);
      return this._set("stopped");
    }
    this.#serve();
  }

  /** Install Makker, or bring it up to date, as its install line does, then start it.
   *  Makker compiles Julia's packages itself then, behind the window. */
  async install() {
    this._set("installing");
    this._setBusy(true);
    const script = join(this.installer.scripts, WINDOWS ? "install.ps1" : "install.sh");
    const [shell, ...args] = WINDOWS
      ? ["powershell", "-NoProfile", "-ExecutionPolicy", "ByPass", "-File", script]
      : ["sh", script];
    const { version } = this.installer;
    const child = this._run(
      shell,
      [...args, "--yes", "--no-compile"],
      ["ignore", "pipe", "pipe"],
      version && !this._env.MAKKER_PACKAGE ? { MAKKER_PACKAGE: `makker>=${version}` } : {},
    );
    const code = child && (await new Promise((done) => child.on("close", done).on("error", done)));
    this._setBusy(false);
    if (code !== 0) return this._set("failed");
    await this.start();
  }

  /** End Makker by closing its standard input, as also happens if this app dies.
   *  Resolves once it has closed its sessions: Windows ends it with this app. */
  async stop() {
    clearInterval(this._poll);
    const child = this._child;
    this._child = null;
    if (!child) return;
    const ended = new Promise((done) => child.on("exit", done));
    child.stdin.end();
    await Promise.race([ended, new Promise((done) => setTimeout(done, STOP_WAIT_MS).unref())]);
  }

  #serve(restarted = false) {
    const [command] = this.#commands;
    const child = this._run(
      command,
      ["web", "--port", String(this._port), "--until-stdin-closes"],
      // Its standard output is the log of requests.
      ["pipe", "ignore", "pipe"],
      {
        // uv, which updates Makker, is beside it.
        [pathKey(this._env)]: [this._env[pathKey(this._env)], dirname(command)].join(delimiter),
        MAKKER_SERVER_TOKEN: this._token,
        ...(restarted && { MAKKER_RESTARTED_AFTER_UPDATE: "1" }),
      },
    );
    if (!child) return this._set("stopped");
    this._child = child;
    const ended = (code) => {
      if (this._child !== child) return; // stopped from here
      this._child = null;
      clearInterval(this._poll);
      this._setBusy(code === RESTART_EXIT); // the update may still be at work
      if (code === RESTART_EXIT) return this._set("restarting");
      // An older Makker refuses the option it does not know. There may be a newer one
      // behind it; one that was asked for by name is the user's to update.
      const old = this.log.some((line) => line.includes("unrecognized arguments"));
      if (this._env.MAKKER_COMMAND) return this._set("stopped");
      if (!old) return this._set(this.state === "ready" ? "stopped" : "broken");
      this.#commands.shift();
      if (!this.#commands.length) return this._set("outdated");
      this.log = [];
      this.#serve();
    };
    child.on("error", ended).on("exit", (code) => {
      // Refused arguments: what it said about them may be yet to come.
      if (code === 2) child.on("close", ended);
      else ended(code);
    });
    // Standard error closes when the update is over, on Windows after Makker has ended.
    child.on("close", (code) => {
      if (code === RESTART_EXIT && this.state === "restarting") this.#serve(true);
    });
    void this._untilServing(child, restarted);
  }

  async _untilServing(child, restarted) {
    const look = async () => {
      const answer = await this.ask("/sessions");
      if (answer && this._child === child) this._setBusy(answer.busy);
      return answer;
    };
    while (this._child === child && !(await look())) {
      await new Promise((done) => setTimeout(done, 100));
    }
    if (this._child !== child) return;
    this._set("ready", restarted);
    this._poll = setInterval(look, 2000);
  }

  /** What Makker answers to a GET of `path`, or null. */
  async ask(path) {
    try {
      const answer = await fetch(this.origin + path, {
        headers: { authorization: `Bearer ${this._token}` },
        signal: AbortSignal.timeout(5000),
      });
      return answer.ok ? await answer.json() : null;
    } catch {
      return null;
    }
  }

  /** The started process, or null where the system refuses to start it. */
  _run(command, args, stdio, env = {}) {
    let child;
    try {
      child = spawn(command, args, {
        cwd: homedir(), // no project of its own: the window lists them
        env: { ...this._env, ...env },
        stdio,
        windowsHide: true,
      });
    } catch (error) {
      this._say(error.message);
      return null;
    }
    child.on("error", (error) => this._say(error.message));
    for (const stream of [child.stdout, child.stderr]) {
      let rest = "";
      stream?.setEncoding("utf8").on("data", (text) => {
        const lines = (rest + text).split(/\r?\n/);
        rest = lines.pop();
        lines.forEach((line) => this._say(line));
      });
      stream?.on("end", () => rest && this._say(rest));
    }
    return child;
  }

  _say(said) {
    const line = stripVTControlCharacters(said); // its colours are for a terminal
    this.log.push(line);
    if (this.log.length > LOG_LINES) this.log.shift();
    this.emit("log", line);
  }

  _set(state, restarted = false) {
    if (state === "starting" || state === "installing") this.log = [];
    this.state = state;
    this.emit("state", state, restarted);
  }

  _setBusy(busy) {
    if (busy === this.busy) return;
    this.busy = busy;
    this.emit("busy", busy);
  }
}
