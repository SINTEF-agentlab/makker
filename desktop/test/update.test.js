// The packaged app updates itself: installed as a user has it, it finds a newer release,
// quits, and starts again as the new one. MAKKER_DIST names the folder with the installers
// just made, which also play the newer release. It installs a program, so CI alone runs it.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, createReadStream, mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import { test } from "node:test";

import { _electron } from "playwright";

const { MAKKER_DIST } = process.env;
const dist = resolve(MAKKER_DIST ?? ".");
const NEWER = "99.0.0";

/** Install the app in `folder`. The program to start, and what an update replaces. */
function install(folder) {
  if (process.platform === "darwin") {
    const built = readdirSync(dist).find((name) => name.startsWith("mac") && name.includes(process.arch));
    const bundle = join(folder, "Makker.app");
    execFileSync("ditto", [join(dist, built ?? "mac", "Makker.app"), bundle]);
    return [join(bundle, "Contents/MacOS/Makker"), bundle];
  }
  if (process.platform === "win32") {
    execFileSync(join(dist, "Makker-win-x64.exe"), ["/S"]);
    const program = join(process.env.LOCALAPPDATA, "Programs", "makker-desktop", "Makker.exe");
    return [program, program];
  }
  const image = join(folder, "Makker.AppImage");
  copyFileSync(join(dist, "Makker-linux-x86_64.AppImage"), image);
  return [image, image];
}

/** Serve the installers as a release that is newer than any. */
function release() {
  const server = createServer((request, answer) => {
    const name = new URL(request.url, "http://localhost").pathname.slice(1);
    if (name.endsWith(".yml")) {
      return answer.end(readFileSync(join(dist, name), "utf8").replace(/^version: .*/m, `version: ${NEWER}`));
    }
    createReadStream(join(dist, name)).on("error", () => answer.writeHead(404).end()).pipe(answer);
  });
  return new Promise((done) => server.listen(0, "127.0.0.1", () => done(server)));
}

test("the installed app puts a newer one in its place", { skip: !MAKKER_DIST && "installs a program" }, async (t) => {
  const folder = mkdtempSync(join(tmpdir(), "makker-update-"));
  const server = await release();
  t.after(() => {
    server.close();
    rmSync(folder, { recursive: true, force: true, maxRetries: 20, retryDelay: 500 });
  });
  const [program, replaced] = install(folder);
  const data = join(folder, "data");
  const start = () =>
    _electron.launch({
      executablePath: program,
      args: [`--user-data-dir=${data}`],
      env: {
        ...process.env,
        SHELL: "/bin/sh",
        XDG_DATA_HOME: join(folder, "share"),
        MAKKER_NO_UPDATE_CHECK: "1",
        // Without Julia: while Makker compiles its packages, quitting asks.
        PATH: process.env.PATH.split(delimiter).filter((path) => !/julia/i.test(path)).join(delimiter),
      },
    });
  const until = async (what, ready) => {
    for (let waited = 0; !ready(); waited += 1) {
      const log = readFileSync(join(data, "makker.log"), "utf8");
      assert.ok(waited < 120, `${what} within two minutes:\n${log}`);
      await new Promise((done) => setTimeout(done, 1000));
    }
  };
  const which = () => {
    try {
      const { ino, birthtimeMs } = statSync(replaced);
      return `${ino} ${birthtimeMs}`;
    } catch {
      return null; // between the two
    }
  };

  const before = which();
  let app = await start();
  // An older app than the Makker here, with this server for its releases. The window comes
  // first, and the look for a newer app when Makker is serving.
  await app.evaluate(({ app: it }, url) => {
    it.getVersion = () => "0.0.1";
    const load = process.getBuiltinModule("node:module").createRequire(`${it.getAppPath()}/`);
    load("electron-updater").autoUpdater.setFeedURL({ provider: "generic", url });
  }, `http://127.0.0.1:${server.address().port}/`);
  await until("the update is fetched", () =>
    readFileSync(join(data, "makker.log"), "utf8").includes(`${NEWER} is put in place`),
  );
  assert.equal(which(), before); // not while the user works
  await app.close();
  await until("the new app is in place", () => which() !== null && which() !== before);

  app = await start();
  await (await app.firstWindow()).waitForSelector(".topbar", { timeout: 60_000 });
  await app.close();
});
