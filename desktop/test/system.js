// What the tests need of the system: its programs, and on Windows its mouse.

import { execFileSync } from "node:child_process";

export const WINDOWS = process.platform === "win32";

export const powershell = (script) =>
  execFileSync("powershell", ["-NoProfile", "-EncodedCommand", Buffer.from(script, "utf16le").toString("base64")], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  });

/** Every program that runs, by its number: which started it, its command line, and on Windows
 *  when it started. */
function programs() {
  const lines = WINDOWS
    ? powershell('Get-CimInstance Win32_Process | ForEach-Object { "$($_.CreationDate.Ticks) $($_.ProcessId) $($_.ParentProcessId) $($_.CommandLine)" }')
    : execFileSync("ps", ["-axwwo", "pid,ppid,command"], { encoding: "utf8" });
  const read = lines.split("\n").map((line) => line.match(/^(\d{18})?\s*(\d+)\s+(\d+)\s(.*)/));
  return new Map(read.filter(Boolean).map(([, since = 0, id, parent, command]) => [id, { since, parent, command }]));
}

/** The app's own process. The one Playwright started is on Windows a shell. */
export const mainOf = (app) => app.evaluate(() => process.pid);

/** What `app` runs, and that in turn. */
export async function family(app) {
  const main = await mainOf(app);
  const all = programs();
  const found = new Map();
  const add = (id) => {
    if (found.has(id) || !all.has(id)) return;
    const { since: started, command } = all.get(id);
    found.set(id, command);
    // Windows gives the number of a program that has ended to another one, which is then
    // younger than what the first had started.
    all.forEach(({ parent, since }, child) => parent === id && since >= started && add(child));
  };
  add(String(main));
  return found;
}

/** Wait until nothing is left of a family. */
export async function gone(family) {
  const left = () => {
    const now = programs();
    return [...family].filter(([id, command]) => now.get(id)?.command === command).map(([, command]) => command);
  };
  await until(() => `Still runs: ${left().join("\n")}`, () => !left().length, 15_000);
}

/** Click at these places of the first window's page with the computer's own mouse. Playwright's
 *  clicks reach a control also where the window's frame takes those of a mouse. */
export async function clickAt(app, places) {
  const points = await app.evaluate(({ BrowserWindow, screen }, all) => {
    const win = BrowserWindow.fromId(1);
    win.setAlwaysOnTop(true);
    const { x, y } = win.getContentBounds();
    return all.map(([left, top]) => screen.dipToScreenPoint({ x: Math.round(x + left), y: Math.round(y + top) }));
  }, places);
  powershell(`
    Add-Type -Namespace User -Name Mouse -MemberDefinition @'
      [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
      [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
      [DllImport("user32.dll")] public static extern void mouse_event(uint what, int x, int y, int data, IntPtr extra);
'@
    [void][User.Mouse]::SetProcessDPIAware()
    foreach ($at in ${points.map(({ x, y }) => `@(${x}, ${y})`).join(", ")}, $null) {
      if (-not $at) { continue }
      [void][User.Mouse]::SetCursorPos($at[0], $at[1])
      foreach ($what in 2, 4) { Start-Sleep -Milliseconds 40; [User.Mouse]::mouse_event($what, 0, 0, 0, [IntPtr]::Zero) }
    }
    Start-Sleep -Milliseconds 200
  `);
}

/** Click a control as a person does. */
export async function click(app, control) {
  if (!WINDOWS) return control.click();
  await control.waitFor();
  const { x, y, width, height } = await control.boundingBox();
  await clickAt(app, [[x + width / 2, y + height / 2]]);
}

/** Wait until `ready` says so. */
export async function until(what, ready, wait) {
  for (const end = Date.now() + wait; !(await ready()); ) {
    if (Date.now() > end) throw new Error(typeof what === "function" ? what() : what);
    await new Promise((done) => setTimeout(done, 500));
  }
}
