// How the app finds, starts, updates and ends Makker, against a stand-in for it.
// The stand-in is a script, which Windows cannot start as a program: there the
// app's own test (app.test.js) runs the real one.

import assert from "node:assert/strict";
import { once } from "node:events";
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { delimiter, join, relative } from "node:path";
import { after, afterEach, beforeEach, describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import { findMakkers, Makker, terminalEnv } from "../src/makker.js";

const FAKE = fileURLToPath(new URL("fake/makker", import.meta.url));
const skip = process.platform === "win32" && "needs a script that runs as a program";
const folder = realpathSync(mkdtempSync(join(tmpdir(), "makker-app-")));
after(() => rmSync(folder, { recursive: true }));

function script(name, text) {
  const file = join(folder, name);
  mkdirSync(join(file, ".."), { recursive: true });
  writeFileSync(file, `#!/bin/sh\n${text}\n`);
  chmodSync(file, 0o755);
  return file;
}

/** Resolves when `makker` is in `state`. */
async function reaches(makker, state) {
  while (makker.state !== state) await once(makker, "state");
}

describe("the terminal's environment", { skip }, () => {
  test("is what the login shell ends up with", async () => {
    // Its settings may print, values may span lines, and `/bin/sh` of Debian and Ubuntu
    // has the last word it was given in a variable.
    const shell = script(
      "shell",
      `echo Welcome!; word=\${2#echo }; export LAST="\${word%%;*}" KEY='a=b\nc' PATH="/opt/julia:$PATH"; eval "$2"`,
    );
    const env = await terminalEnv(shell);
    assert.match(env.LAST, /^env-/);
    assert.equal(env.KEY, "a=b\nc");
    assert.match(env.PATH, /^\/opt\/julia:/);
    assert.equal(env.HOME, process.env.HOME);
  });

  test("is this process's where the shell does not say", async () => {
    assert.deepEqual(await terminalEnv(script("silent", "exit 1")), { ...process.env });
    assert.deepEqual(await terminalEnv(join(folder, "none")), { ...process.env });
  });

  test("has nothing of the AppImage the app may be in", async () => {
    const before = process.env.PATH;
    Object.assign(process.env, { APPDIR: "/tmp/.mount_x", PATH: `/tmp/.mount_x/usr/sbin:${before}` });
    const env = await terminalEnv(script("appimage", 'eval "$2"'));
    process.env.PATH = before;
    delete process.env.APPDIR;
    assert.equal(env.PATH, before);
    assert.equal(env.APPDIR, undefined);
  });

  test("does not wait for what the shell's settings left running", async () => {
    const env = await terminalEnv(script("leaves", `sleep 5 & eval "$2"`));
    assert.ok(env.PATH);
  });
});

describe("the makker command", { skip }, () => {
  test("is the one on the path, before uv's own folders", () => {
    const onPath = script("path/makker", "");
    const fromUv = script("uv/makker", "");
    const env = { PATH: ["/nowhere", join(folder, "path")].join(delimiter), UV_TOOL_BIN_DIR: join(folder, "uv") };
    assert.deepEqual(findMakkers(env).slice(0, 2), [onPath, fromUv]);
    assert.equal(findMakkers({ ...env, PATH: "/nowhere" })[0], fromUv);
    const named = relative(process.cwd(), onPath); // Makker itself starts elsewhere
    assert.deepEqual(findMakkers({ ...env, MAKKER_COMMAND: named }), [onPath]);
  });
});

describe("Makker", { skip }, () => {
  let makker;
  const asBefore = { ...process.env };
  beforeEach(() => {
    process.env.SHELL = script("plain", 'eval "$2"');
    process.env.MAKKER_COMMAND = FAKE;
    makker = new Makker({ scripts: folder, version: "0.9.0-rc1" });
  });
  afterEach(() => {
    makker.stop();
    delete process.env.FAKE_MAKKER;
    Object.assign(process.env, asBefore);
  });
  const ask = async (path) => (await fetch(makker.origin + path)).json();

  test("is served to this app alone, from the home folder, and ends with it", async () => {
    await makker.start();
    await reaches(makker, "ready");
    assert.match(makker.url, /^http:\/\/127\.0\.0\.1:\d+\/\?token=.{32}$/);
    const { cwd, pid } = await ask("/");
    assert.equal(cwd, realpathSync(homedir()));
    await makker.stop();
    assert.throws(() => process.kill(pid, 0));
  });

  test("says when it works", async () => {
    process.env.FAKE_MAKKER = "busy";
    await makker.start();
    assert.deepEqual(await once(makker, "busy"), [true]);
    fetch(`${makker.origin}/end`).catch(() => {});
    assert.deepEqual(await once(makker, "busy"), [false]);
    assert.equal(makker.state, "stopped");
  });

  test("starts again at the same address after an update", async () => {
    await makker.start();
    await reaches(makker, "ready");
    const { url } = makker;
    fetch(`${makker.origin}/update`).catch(() => {});
    await reaches(makker, "restarting");
    assert.ok(makker.busy); // so that quitting meanwhile asks
    assert.deepEqual(await once(makker, "state"), ["ready", true]);
    assert.equal(makker.url, url);
    assert.ok(!makker.busy);
    assert.equal((await ask("/")).as, "updated");
  });

  test("is out of date where it does not know the app", async () => {
    process.env.HOME = folder;
    delete process.env.MAKKER_COMMAND;
    const old = script("old/makker", "echo 'error: unrecognized arguments: --x' >&2; exit 2");
    process.env.PATH = [join(old, ".."), "/usr/bin", "/bin"].join(delimiter);
    await makker.start();
    await reaches(makker, "outdated");

    // One further down the path will do.
    script("new/makker", `exec "${process.execPath}" "${FAKE}" "$@"`);
    process.env.PATH += delimiter + join(folder, "new");
    await makker.start();
    await reaches(makker, "ready");
  });

  test("is broken where it ends before it serves", async () => {
    process.env.HOME = folder;
    delete process.env.MAKKER_COMMAND;
    process.env.PATH = [join(script("new/makker", "echo No module. >&2; exit 1"), ".."), "/usr/bin", "/bin"].join(delimiter);
    await makker.start();
    await reaches(makker, "broken");
    if (!makker.log.length) await once(makker, "log"); // what it said may be yet to come
    assert.deepEqual(makker.log, ["No module."]);
  });

  test("is the user's to update where they named it", async () => {
    process.env.FAKE_MAKKER = "old";
    await makker.start();
    await reaches(makker, "stopped");
    assert.match(makker.log[0], /unrecognized arguments/);
  });

  test("tells why it could not start", async () => {
    process.env.FAKE_MAKKER = "broken";
    await makker.start();
    await reaches(makker, "stopped");
    assert.deepEqual(makker.log, ["Something is wrong."]);

    process.env.MAKKER_COMMAND = "/x".repeat(4000); // the system does not take it
    await makker.start();
    assert.equal(makker.state, "stopped");
    assert.match(makker.log[0], /ENAMETOOLONG/);
  });

  test("is installed where there is none, then started", async () => {
    process.env.HOME = join(folder, "home");
    mkdirSync(join(folder, "home/.local/bin"), { recursive: true });
    process.env.PATH = "/usr/bin:/bin";
    delete process.env.MAKKER_COMMAND;
    const red = "\x1b[31m%s\x1b[0m\\n"; // what is meant for a terminal
    script("install.sh", `printf '${red}' "No network for $MAKKER_PACKAGE."; exit 1`);
    await makker.start();
    assert.equal(makker.state, "missing");
    const busy = [];
    makker.on("busy", (now) => busy.push(now)); // so that quitting meanwhile asks
    await makker.install();
    assert.equal(makker.state, "failed");
    assert.deepEqual(busy, [true, false]);
    // At least the Makker this app belongs to, which PyPI may hold as a pre-release.
    assert.deepEqual(makker.log, ["No network for makker>=0.9.0-rc1."]);

    script("install.sh", `[ "$1" = --yes ] && ln -s "${FAKE}" "$HOME/.local/bin/makker"`);
    process.env.PATH += delimiter + join(process.execPath, "..");
    await makker.install();
    await reaches(makker, "ready");
  });
});
