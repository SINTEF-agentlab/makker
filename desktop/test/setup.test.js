// The first start on a computer without Makker: the app's own button installs it, and all
// that runs then ends with the app. MAKKER_PACKAGE names the Makker to install. It stays
// installed, so CI alone runs this.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";

import { _electron } from "playwright";

const { MAKKER_APP, MAKKER_PACKAGE } = process.env;
const WINDOWS = process.platform === "win32";
const MINUTE = 60_000;

const powershell = (script) =>
  execFileSync("powershell", ["-NoProfile", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64")], {
    encoding: "utf8",
  });

/** Makker and its Julia, of all that runs here, but for what did already. */
const running = () =>
  (WINDOWS
    ? powershell('Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" }')
    : execFileSync("ps", ["-axo", "pid,command"], { encoding: "utf8" })
  )
    .split("\n")
    .filter((line) => /julia|--until-stdin-closes/i.test(line) && !before.has(parseInt(line)));
const before = new Set();

async function until(what, ready, wait) {
  for (const end = Date.now() + wait; !ready(); ) {
    assert.ok(Date.now() < end, `${what}. Running: ${running().join("\n")}`);
    await new Promise((done) => setTimeout(done, 1000));
  }
}

/** Click as a person does: on Windows with the computer's own mouse. Playwright's clicks
 *  reach a control also where the window's frame takes those of a mouse. */
async function click(app, control) {
  if (!WINDOWS) return control.click();
  await control.waitFor();
  const { x, y, width, height } = await control.boundingBox();
  const at = await app.evaluate(
    ({ BrowserWindow, screen }, [left, top]) => {
      const inside = BrowserWindow.fromId(1).getContentBounds();
      return screen.dipToScreenPoint({ x: Math.round(inside.x + left), y: Math.round(inside.y + top) });
    },
    [x + width / 2, y + height / 2],
  );
  powershell(`
    Add-Type -Namespace User -Name Mouse -MemberDefinition @'
      [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
      [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
      [DllImport("user32.dll")] public static extern void mouse_event(uint what, int x, int y, int data, IntPtr extra);
'@
    [User.Mouse]::SetProcessDPIAware()
    [User.Mouse]::SetCursorPos(${at.x}, ${at.y})
    foreach ($what in 2, 4) { Start-Sleep -Milliseconds 100; [User.Mouse]::mouse_event($what, 0, 0, 0, [IntPtr]::Zero) }
  `);
}

test("sets Makker up on a computer without it", { skip: !MAKKER_PACKAGE && "installs Makker" }, async (t) => {
  running().forEach((line) => before.add(parseInt(line)));
  const folder = mkdtempSync(join(tmpdir(), "makker-setup-"));
  t.after(() => rmSync(folder, { recursive: true, force: true, maxRetries: 20, retryDelay: 500 }));
  const app = await _electron.launch({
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
    win.setAlwaysOnTop(true);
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

  await until("Julia compiles its packages", () => running().some((line) => /julia/i.test(line)), 5 * MINUTE);
  await app.close();
  await until("Nothing is left of it", () => running().length === 0, MINUTE / 4);
});
