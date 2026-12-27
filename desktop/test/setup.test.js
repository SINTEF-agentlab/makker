// The first start on a computer without Makker: the app's own button installs it, and all
// that runs then ends with the app. MAKKER_PACKAGE names the Makker to install. It stays
// installed, so CI alone runs this.

import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";

import { _electron } from "playwright";

import { click, family, gone, until } from "./system.js";

const { MAKKER_APP, MAKKER_PACKAGE } = process.env;
const MINUTE = 60_000;

test("sets Makker up on a computer without it", { skip: !MAKKER_PACKAGE && "installs Makker" }, async (t) => {
  const folder = mkdtempSync(join(tmpdir(), "makker-setup-"));
  t.after(() => rmSync(folder, { recursive: true, force: true, maxRetries: 20, retryDelay: 500 }));
  const app = await _electron.launch({
    chromiumSandbox: true,
    executablePath: MAKKER_APP ? resolve(MAKKER_APP) : createRequire(import.meta.url)("electron"),
    args: [...(MAKKER_APP ? [] : [resolve(import.meta.dirname, "..")]), `--user-data-dir=${folder}`],
    env: {
      ...process.env,
      SHELL: "/bin/sh",
      MAKKER_PACKAGE: resolve(MAKKER_PACKAGE),
      MAKKER_NO_UPDATE_CHECK: "1",
      OPENAI_API_KEY: "none",
    },
  });
  const page = await app.firstWindow();
  await app.evaluate(({ BrowserWindow, dialog }, project) => {
    dialog.showOpenDialog = async () => ({ filePaths: [project] });
    dialog.showMessageBoxSync = () => 1; // quit, though Julia is at work
    const win = BrowserWindow.fromId(1);
    win.setBounds({ x: 0, y: 0, width: 1000, height: 700 });
  }, mkdtempSync(join(folder, "project-")));
  try {
    await click(app, page.getByRole("button", { name: "Set up", exact: true }));
    await page.waitForSelector(".topbar", { timeout: 15 * MINUTE });
  } catch (error) {
    error.message += `\n${readFileSync(join(folder, "makker.log"), "utf8")}`;
    throw error;
  }
  await click(app, page.getByRole("button", { name: "Toggle sidebar" }));
  await page.getByTitle("Show chats").waitFor();

  const compiles = async () => [...(await family(app)).values()].some((command) => /julia/i.test(command));
  await until("Julia does not compile its packages", compiles, 5 * MINUTE);
  const all = await family(app);
  await app.close();
  await gone(all);
});
