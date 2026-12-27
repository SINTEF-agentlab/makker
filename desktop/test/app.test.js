// The app itself with the real Makker behind it: the one MAKKER_COMMAND names, else
// the one a terminal has. MAKKER_APP names a packaged app to run in place of this code.

import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

import { _electron } from "playwright";

const folder = mkdtempSync(join(tmpdir(), "makker-app-"));
const { MAKKER_APP } = process.env;
let app;
let page;

/** Run `code` in the window's page without Playwright, which loses a page that crashed
 *  and waits for a navigation that was refused. */
const inPage = (code) =>
  app.evaluate(
    ({ BrowserWindow }, script) =>
      BrowserWindow.getAllWindows()[0].webContents.executeJavaScript(script),
    code,
  );
async function until(code) {
  while (!(await inPage(code).catch(() => false))) {
    await new Promise((done) => setTimeout(done, 100));
  }
}

/** Start the app with data folders of its own, and a shell with no settings to change that. */
const launch = (name, env) =>
  _electron.launch({
    executablePath: MAKKER_APP ?? createRequire(import.meta.url)("electron"),
    args: [
      ...(MAKKER_APP ? [] : [fileURLToPath(new URL("..", import.meta.url))]),
      `--user-data-dir=${join(folder, name)}`,
    ],
    env: {
      ...process.env,
      SHELL: "/bin/sh",
      XDG_DATA_HOME: join(folder, "data"),
      MAKKER_NO_UPDATE_CHECK: "1",
      // Without Julia, whose packages Makker would compile behind the window.
      PATH: process.env.PATH.split(delimiter).filter((path) => !/julia/i.test(path)).join(delimiter),
      ...env,
    },
  });

before(async () => {
  app = await launch("app");
  page = await app.firstWindow();
  await app.evaluate(({ dialog, shell }) => {
    globalThis.opened = [];
    shell.openExternal = async (url) => opened.push(url);
    dialog.showOpenDialog = async () => ({ filePaths: [globalThis.folder] });
  });
});

after(async () => {
  await app?.close();
  // Windows lets go of an ended program's files a moment later.
  rmSync(folder, { recursive: true, maxRetries: 20, retryDelay: 500 });
});

test("shows Makker's UI", async () => {
  await page.waitForSelector(".topbar");
  assert.match(page.url(), /^http:\/\/127\.0\.0\.1:\d+\//);
});

test("opens a folder with the system's dialog", async () => {
  const project = mkdtempSync(join(folder, "project-"));
  await app.evaluate((_electron, path) => (globalThis.folder = path), project);
  await page.getByText("Open folder").click();
  await page.getByText(project.slice(-14)).first().waitFor();
});

/** The controls that a mouse cannot reach, for the area over them moves the window. Of the
 *  areas of a page the last one over a point counts, whatever is on top there. Playwright's
 *  clicks go past this, so the page is asked. */
const outOfReach = () =>
  page.evaluate(() => {
    const areas = [...document.querySelectorAll("*")]
      .map((el) => [getComputedStyle(el).webkitAppRegion, el.getBoundingClientRect()])
      .filter(([region, { width, height }]) => region !== "none" && width && height);
    const controls = [...document.querySelectorAll("button, a, input, textarea, select, [role=button], [role=tab]")];
    const seen = controls.flatMap((el) => {
      const { x, y, width, height } = el.getBoundingClientRect();
      const [left, top] = [x + width / 2, y + height / 2];
      if (!el.contains(document.elementFromPoint(left, top))) return []; // hidden, or behind a dialog
      const over = areas.filter(([, at]) => left >= at.left && left < at.right && top >= at.top && top < at.bottom);
      return [[el.ariaLabel || el.title || el.textContent, over.at(-1)?.[0] === "drag"]];
    });
    if (!seen.length) throw new Error("no controls to look at");
    return seen.filter(([, moves]) => moves).map(([name]) => name);
  });

test("moves its window by the top row, but not by what can be clicked there", async () => {
  const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
  const looks = {};
  const look = async (when) => (looks[when] = await outOfReach());
  await look("at the start");
  await sidebar.click();
  await look("without the sidebar");
  await sidebar.click();
  await page.getByRole("button", { name: "Overview" }).click();
  await look("with the overview the other way");
  await page.getByRole("button", { name: "Settings" }).click();
  await page.locator(".modal-head").waitFor();
  await look("in a dialog");
  await page.keyboard.press("Escape");
  assert.deepEqual(looks, Object.fromEntries(Object.keys(looks).map((when) => [when, []])));
});

test("opens its own pages in windows, and links in the browser", async () => {
  const windows = () => app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().length);
  const popOut = app.waitForEvent("window");
  await page.evaluate(() => (window.open("about:blank").location = `${location.origin}/sessions`));
  await (await popOut).waitForURL("**/sessions");
  assert.equal(await windows(), 2);
  await (await popOut).close();

  await inPage(`for (const url of ["https://example.org/", "file:///etc/hosts", "app:x"]) window.open(url)`);
  await inPage(`location.href = "https://example.com/"; 0`);
  while ((await app.evaluate(() => opened.length)) < 2);
  assert.deepEqual(await app.evaluate(() => opened), ["https://example.org/", "https://example.com/"]);
  assert.equal(await windows(), 1);
  assert.match(await inPage("location.href"), /^http:\/\/127/);
});

test("says when its page crashed, and opens it again", async () => {
  await app.evaluate(({ BrowserWindow }) =>
    BrowserWindow.getAllWindows()[0].webContents.forcefullyCrashRenderer(),
  );
  await until(`document.querySelector("h1")?.textContent === "The page has crashed"`);
  await inPage(`document.querySelector("button").click()`);
  await until(`Boolean(document.querySelector(".topbar"))`);
});

// With the stand-in for Makker, a script that Windows cannot start as a program.
test("asks before it ends work under way", { skip: process.platform === "win32" }, async () => {
  const busy = await launch("busy", {
    MAKKER_COMMAND: fileURLToPath(new URL("fake/makker", import.meta.url)),
    FAKE_MAKKER: "busy",
  });
  // While Makker works the computer is kept awake.
  while (!(await busy.evaluate(({ powerSaveBlocker }) => powerSaveBlocker.isStarted(0)))) {
    await new Promise((done) => setTimeout(done, 100));
  }
  const quit = (answer) =>
    busy.evaluate(({ app: electron, dialog }, button) => {
      globalThis.asked = null;
      dialog.showMessageBoxSync = (_window, { message }) => {
        globalThis.asked = message;
        return button;
      };
      electron.quit();
      return globalThis.asked;
    }, answer);
  assert.equal(await quit(0), "Makker is still working.");
  assert.equal(await busy.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().length), 1);
  const closed = busy.waitForEvent("close");
  await quit(1).catch(() => {}); // it may be gone before it answers
  await closed;
});

test("ends once Makker has", async () => {
  const { origin } = new URL(page.url());
  await app.close();
  await assert.rejects(fetch(origin));
});
