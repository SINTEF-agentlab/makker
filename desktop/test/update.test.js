// The packaged app updates itself: installed as a user has it, it finds a newer release,
// quits, and starts again as the new one. MAKKER_DIST names the folder with the installers
// just made, which also play the newer release. It installs a program, so CI alone runs it.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, createReadStream, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { delimiter, dirname, join, resolve } from "node:path";
import { test } from "node:test";

import { _electron } from "playwright";

import { family, gone, powershell, until, WINDOWS } from "./system.js";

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
  if (WINDOWS) {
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

/** A copy of what an app may keep, and the app started on it. */
function computer(t) {
  const folder = mkdtempSync(join(tmpdir(), "makker-update-"));
  let started;
  t.after(() => {
    started?.kill("SIGKILL"); // where the test failed
    rmSync(folder, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  });
  const data = join(folder, "data");
  const log = () => {
    const file = join(data, "makker.log");
    return existsSync(file) ? readFileSync(file, "utf8") : "";
  };
  const start = async (executablePath) => {
    const app = await _electron.launch({
      chromiumSandbox: true,
      executablePath,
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
    started = app.process();
    return app;
  };
  return { folder, log, start };
}

const ready = async (app) => {
  const page = await app.firstWindow();
  await page.waitForSelector(".topbar", { timeout: 60_000 });
  return page;
};

test("the installed app puts a newer one in its place", { skip: !MAKKER_DIST && "installs a program" }, async (t) => {
  const { folder, log, start } = computer(t);
  const server = await release();
  t.after(() => server.close());
  const [program, replaced] = install(folder);
  const within = (what, done) => until(() => `${what} within two minutes:\n${log()}`, done, 120_000);
  const which = () => {
    try {
      const { ino, birthtimeMs } = statSync(replaced);
      return `${ino} ${birthtimeMs}`;
    } catch {
      return null; // between the two
    }
  };

  const before = which();
  let app = await start(program);
  // An older app than the Makker here, with this server for its releases. The window comes
  // first, and the look for a newer app when Makker is serving.
  await app.evaluate(({ app: it }, url) => {
    it.getVersion = () => "0.0.1";
    const load = process.getBuiltinModule("node:module").createRequire(`${it.getAppPath()}/`);
    load("electron-updater").autoUpdater.setFeedURL({ provider: "generic", url });
  }, `http://127.0.0.1:${server.address().port}/`);
  await within("the update is fetched", () => log().includes(`${NEWER} is put in place`));
  assert.equal(which(), before); // not while the user works
  await app.close();
  await within("the new app is in place", () => which() !== null && which() !== before);

  app = await start(program);
  await ready(app);
  await app.close();
});

// What Windows keeps of an installed program, and only that of an installed one.
test("Windows knows the app until it is uninstalled", { skip: !(MAKKER_DIST && WINDOWS) && "installs a program" }, async (t) => {
  const { folder, start } = computer(t);
  const [program] = install(folder);
  const entry = `(New-Object -ComObject Shell.Application).Namespace(2).ParseName("Makker.lnk")`;
  const id = () => powershell(`${entry}.ExtendedProperty("System.AppUserModel.ID")`).trim();
  assert.equal(id(), "no.sintef.makker"); // in the Start menu

  let app = await start(program);
  const told = await (await ready(app)).evaluate(
    () =>
      new Promise((say) => {
        const note = new Notification("Makker", { body: "The agent finished your turn." });
        note.onshow = () => say("shown");
        note.onerror = () => say("refused");
      }),
  );
  assert.equal(told, "shown");

  const all = await family(app);
  install(folder); // over the open app, which it closes
  await gone(all);
  app = await start(program);
  await ready(app);
  await app.close();

  execFileSync(join(dirname(program), "Uninstall Makker.exe"), ["/S"]);
  await until("The program is still there", () => !existsSync(program), 60_000);
  await until("It is still in the Start menu", () => !powershell(entry).trim(), 10_000);
});
