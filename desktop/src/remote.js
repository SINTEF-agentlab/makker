// Makker on another computer, reached with the system's own `ssh`: the names, keys and
// jumps of the user's SSH settings hold here as in a terminal. Makker runs on there by
// itself (`makker web --background`), so a closed laptop or a lost connection ends
// nothing; what ends with this app is only the way to it.

import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createReadStream, readFileSync } from "node:fs";
import { homedir, userInfo } from "node:os";
import { join } from "node:path";

import { freePort, Makker, terminalEnv } from "./makker.js";

const OPTIONS = [
  "-T",
  // There is no terminal to ask for a password in. A key, or a connection that a
  // terminal shares (ControlMaster), needs none.
  ...["-o", "BatchMode=yes"],
  ...["-o", "ExitOnForwardFailure=yes"],
  ...["-o", "ConnectTimeout=20"],
  // A connection that was cut off is noticed within a minute.
  ...["-o", "ServerAliveInterval=15"],
];
const RETRY_MS = [1000, 2000, 5000, 10_000, 30_000];

const quoted = (text) => `'${text.replaceAll("'", `'\\''`)}'`;

/** `script`, for the other computer's shell, as a terminal there would run it. */
const inTerminal = (script) => {
  const command = `PATH="$PATH:$HOME/.local/bin"; ${script}`;
  // Oh My Zsh would ask about its update, or start tmux, and wait.
  const env = "env DISABLE_AUTO_UPDATE=true ZSH_TMUX_AUTOSTART=false";
  return `exec ${env} "$SHELL" -ilc ${quoted(`exec sh -c ${quoted(command)}`)}`;
};

/** The machines named in the user's SSH settings. */
export function knownMachines(file = join(homedir(), ".ssh", "config")) {
  let text = "";
  try {
    text = readFileSync(file, "utf8");
  } catch {
    // none
  }
  const names = [...text.matchAll(/^\s*Host\s+(.+)$/gim)].flatMap(([, line]) => line.split(/\s+/));
  return [...new Set(names)].filter((name) => name && !/[*?!]/.test(name));
}

/** What a user may mean as a machine: no option of `ssh`. */
export const isMachine = (name) => /^[^\s-]\S*$/.test(name);

/** Makker on `machine`. Its states are Makker's, and `unreachable`: ssh does not get there. */
export class RemoteMakker extends Makker {
  #retry = null;
  #ended = false;
  #there; // the port Makker has there
  #proxy; // a port here, for a browser to go through the other computer

  constructor(installer, machine) {
    super(installer);
    this.machine = machine;
    // The same each time, so that one connection does, and the page's settings, which
    // belong to its address, are found again.
    const name = createHash("sha256").update(`${userInfo().username} ${machine}`).digest();
    this.#there = this._port = 20_000 + (name.readUInt32BE() % 30_000);
  }

  /** Where a browser has to go through for `localhost` to be the other computer. */
  get proxy() {
    return `socks5://127.0.0.1:${this.#proxy}`;
  }

  async start() {
    this._set("starting");
    this._env = await terminalEnv();
    this._port = await freePort(this._port);
    this.#proxy = await freePort(this._port + 1);
    this.#connect();
  }

  async install() {
    this._set("installing");
    const { scripts, version } = this.installer;
    const wanted = version ? `MAKKER_PACKAGE='makker>=${version}' ` : "";
    const child = this.#ssh([], `${wanted}sh -s -- --yes --no-compile`);
    if (!child) return this._set("failed");
    createReadStream(join(scripts, "install.sh")).pipe(child.stdin);
    child.stdin.on("error", () => {}); // it ended before it had read all of it
    const code = await new Promise((done) => child.on("close", done).on("error", done));
    if (code !== 0) return this._set("failed");
    await this.start();
  }

  /** Let go of the other computer; Makker runs on there. */
  async stop() {
    this.#ended = true;
    clearTimeout(this.#retry);
    clearInterval(this._poll);
    const child = this._child;
    this._child = null;
    child?.kill();
    await this.#closeWay();
  }

  /** Where a terminal shares its connection, the ports asked for stay open with that. */
  async #closeWay() {
    const args = ["-O", "cancel", ...this.#way(), "--", this.machine];
    const child = spawn("ssh", args, { env: this._env, stdio: "ignore", windowsHide: true, timeout: 2000 });
    await new Promise((done) => child.on("close", done).on("error", done));
  }

  /** The connection may be gone without a word, as after a sleep: make it anew. */
  reconnect() {
    if (this.state !== "ready") return;
    if (this._child) return void this._child.kill();
    clearTimeout(this.#retry);
    this.#connect(0);
  }

  _say(line) {
    // The token is no one's to read, and that a shell has no terminal is no news.
    if (!/^\{"port"|terminal process group|no job control/.test(line)) super._say(line);
  }

  #ssh(options, command) {
    const args = [...OPTIONS, ...options, "--", this.machine, command];
    return this._run("ssh", args, ["pipe", "pipe", "pipe"]);
  }

  /** What leads there: to Makker's port, and for a browser anywhere. */
  #way() {
    const page = `127.0.0.1:${this._port}:127.0.0.1:${this.#there}`;
    return ["-L", page, "-D", `127.0.0.1:${this.#proxy}`];
  }

  /** Connect, and have Makker run there. `tries` counts from when the connection was lost. */
  #connect(tries = null) {
    if (this.#ended) return;
    // It ends with the connection, which `cat` holds open.
    const script = `makker web --background --port ${this.#there} && exec cat >/dev/null`;
    const child = this.#ssh(this.#way(), inTerminal(script));
    if (!child) return this._set("unreachable");
    this._child = child;
    let answered = false;
    let out = "";
    let said = "";
    child.stderr.on("data", (text) => (said += text));
    child.stdout.on("data", (text) => {
      if (answered || this._child !== child) return;
      const answer = /^\{"port".*\}$/m.exec((out += text))?.[0];
      if (!answer) return;
      answered = true;
      const { port, token } = JSON.parse(answer);
      const same = token === this._token;
      this._token = token;
      if (port === this.#there) return void this._untilServing(child, tries !== null && same);
      // It runs on another port than asked for: the way has to lead there.
      this._child = null;
      child.kill();
      void this.#closeWay().then(() => {
        this.#there = port;
        this.#connect(tries);
      });
    });
    child.on("error", () => {});
    child.on("close", (code) => {
      if (this._child !== child) return;
      this._child = null;
      clearInterval(this._poll);
      // ssh's own trouble, killed, or not there to start.
      const lost = code === 255 || code === null || code < 0;
      if (this.state === "ready" && (answered || lost)) {
        // The page goes on once it is reached again.
        const next = answered ? 0 : tries + 1;
        this.#retry = setTimeout(() => this.#connect(next), RETRY_MS[Math.min(next, RETRY_MS.length - 1)]);
      } else if (lost) this._set("unreachable");
      else if (said.includes("unrecognized arguments")) this._set("outdated");
      else if (code === 127) this._set("missing");
      else this._set("stopped");
    });
  }
}
