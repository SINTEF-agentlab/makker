// Makker on another machine, against stand-ins for ssh and for Makker: the machine is
// this computer.

import assert from "node:assert/strict";
import { once } from "node:events";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import { afterEach, beforeEach, describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import { isMachine, knownMachines, RemoteMakker } from "../src/remote.js";

const fake = (name) => fileURLToPath(new URL(`fake/${name}`, import.meta.url));

/** Resolves when `makker` is in `state`. */
async function reaches(makker, state) {
  while (makker.state !== state) await once(makker, "state");
}

test("the machines of the user's SSH settings are known", () => {
  const folder = mkdtempSync(join(tmpdir(), "makker-ssh-"));
  const file = join(folder, "config");
  writeFileSync(file, "Host work cluster\n  HostName work.example.org\nhost *\n  User me\nHost !no a?b lab\n");
  assert.deepEqual(knownMachines(file), ["work", "cluster", "lab"]);
  assert.deepEqual(knownMachines(join(folder, "none")), []);
  rmSync(folder, { recursive: true });
});

test("a machine is a name, and no option of ssh", () => {
  assert.deepEqual(["me@work", "work", "-oProxyCommand=x", "", "a b"].filter(isMachine), ["me@work", "work"]);
});

describe("Makker on another machine", { skip: process.platform === "win32" && "needs scripts" }, () => {
  const asBefore = { ...process.env };
  let home; // there
  let makker;

  const program = (name, text) => {
    writeFileSync(join(home, "bin", name), `#!/bin/sh\n${text}\n`);
    chmodSync(join(home, "bin", name), 0o755);
  };
  const connectTo = (machine) => {
    void makker?.stop();
    makker = new RemoteMakker({ scripts: home, version: "0.9.0" }, machine);
    return makker.start();
  };
  const ask = async (path) => (await fetch(makker.origin + path)).json();

  beforeEach(() => {
    home = realpathSync(mkdtempSync(join(tmpdir(), "makker-there-")));
    mkdirSync(join(home, "bin"));
    program("ssh", `exec "${process.execPath}" "${fake("ssh")}" "$@"`);
    program("shell", 'eval "$2"');
    process.env.HOME = home;
    process.env.SHELL = join(home, "bin", "shell");
    process.env.PATH = [join(home, "bin"), "/usr/bin", "/bin"].join(delimiter);
    program("makker", `exec "${process.execPath}" "${fake("makker")}" "$@"`);
  });
  afterEach(async () => {
    if (makker.state === "ready") await fetch(`${makker.origin}/end`).catch(() => {});
    await makker.stop();
    Object.assign(process.env, asBefore);
    rmSync(home, { recursive: true });
  });

  test("runs on when the app lets go, and is found again", async () => {
    await connectTo("work");
    await reaches(makker, "ready");
    assert.match(makker.url, /token=lasting$/);
    assert.doesNotMatch(makker.log.join(), /lasting/);
    const { pid } = await ask("/");
    await makker.stop();
    await assert.rejects(fetch(makker.origin));
    // Also where the connection is a terminal's, which goes on.
    const closed = readFileSync(join(home, "closed"), "utf8");
    assert.match(closed, new RegExp(`-O cancel -L 127\\.0\\.0\\.1:${new URL(makker.origin).port}:.* -- work\n$`));

    await connectTo("work");
    await reaches(makker, "ready");
    assert.equal((await ask("/")).pid, pid);
  });

  test("is reached again when the connection was lost, at the same address", async () => {
    await connectTo("work");
    await reaches(makker, "ready");
    const { url } = makker;
    makker.reconnect();
    assert.deepEqual(await once(makker, "state"), ["ready", true]);
    assert.equal(makker.url, url);
    assert.ok(await ask("/"));

    // Once more while it is being reached, as after a sleep in the middle of it.
    makker.reconnect();
    while (makker._child) await new Promise((done) => setTimeout(done, 10));
    while (!makker._child) await new Promise((done) => setTimeout(done, 10));
    makker.reconnect();
    assert.deepEqual(await once(makker, "state"), ["ready", true]);
  });

  test("tells what stands in the way", async () => {
    await connectTo("nowhere");
    await reaches(makker, "unreachable");
    assert.match(makker.log.join(), /Could not resolve hostname/);

    program("makker", "echo 'error: unrecognized arguments: --background' >&2; exit 2");
    await connectTo("work");
    await reaches(makker, "outdated");

    program("makker", "echo No space. >&2; exit 1");
    await connectTo("work");
    await reaches(makker, "stopped");
    assert.deepEqual(makker.log, ["No space."]);
  });

  test("is installed there where there is none", async () => {
    rmSync(join(home, "bin", "makker"));
    await connectTo("work");
    await reaches(makker, "missing");
    writeFileSync(join(home, "install.sh"), 'echo "No network for $MAKKER_PACKAGE."; exit 1');
    await makker.install();
    assert.equal(makker.state, "failed");
    assert.deepEqual(makker.log, ["No network for makker>=0.9.0."]);

    const there = join(home, ".local", "bin", "makker");
    const command = `#!/bin/sh\\nexec "${process.execPath}" "${fake("makker")}" "$@"`;
    writeFileSync(
      join(home, "install.sh"),
      `[ "$1" = --yes ] && mkdir -p "${dirname(there)}" && printf '${command}' > "${there}" && chmod +x "${there}"`,
    );
    await makker.install();
    await reaches(makker, "ready");
  });
});
