// The app itself with the real Makker behind it: the one MAKKER_COMMAND names, else
// the one a terminal has. MAKKER_APP names a packaged app to run in place of this code.

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

import { _electron } from "playwright";

const folder = mkdtempSync(join(tmpdir(), "makker-app-"));
const { MAKKER_APP } = process.env;
let app;
let page;
let stream; // the server's end of the chat's connection
let answered; // what a `page` sent on it led to

/** Run `code` in the first window's page without Playwright, which loses a page that crashed
 *  and waits for a navigation that was refused. */
const inPage = (code) =>
  app.evaluate(
    ({ BrowserWindow }, script) => BrowserWindow.fromId(1).webContents.executeJavaScript(script),
    code,
  );
async function until(code) {
  while (!(await inPage(code).catch(() => false))) {
    await new Promise((done) => setTimeout(done, 100));
  }
}

/** Start the app with data folders of its own, and a shell with no settings to change that. */
const launch = (name, env, ...args) =>
  _electron.launch({
    chromiumSandbox: true, // as for a user, also on Linux
    executablePath: MAKKER_APP ? resolve(MAKKER_APP) : createRequire(import.meta.url)("electron"),
    args: [
      ...(MAKKER_APP ? [] : [resolve(import.meta.dirname, "..")]),
      `--user-data-dir=${join(folder, name)}`,
      ...args,
    ],
    env: {
      ...process.env,
      SHELL: "/bin/sh",
      XDG_DATA_HOME: join(folder, "data"),
      MAKKER_NO_UPDATE_CHECK: "1",
      OPENAI_API_KEY: "none", // a chat opens with one, and none here says anything
      // Without Julia, whose packages Makker would compile behind the window.
      PATH: process.env.PATH.split(delimiter).filter((path) => !/julia/i.test(path)).join(delimiter),
      ...env,
    },
  });

before(async () => {
  mkdirSync(join(folder, "app"));
  writeFileSync(join(folder, "app", "makker.log"), "The start before.\n");
  app = await launch("app");
  await app.evaluate(({ app: electron }) => {
    globalThis.loads = [];
    electron.once("web-contents-created", (_event, contents) =>
      contents.on("did-start-navigation", ({ url }) => loads.push(url)),
    );
  });
  page = await app.firstWindow();
  // First: on a first start the UI asks for a folder by itself.
  await app.evaluate(({ dialog, shell }) => {
    globalThis.opened = [];
    shell.openExternal = async (url) => opened.push(url);
    dialog.showOpenDialog = async () => ({ filePaths: [globalThis.folder] });
  });
  await page.routeWebSocket(/\/stream$/, (route) => {
    const server = route.connectToServer();
    server.onMessage((message) => route.send(message));
    route.onMessage((message) => {
      const { type, id, ...answer } = JSON.parse(message);
      if (type === "page_answer") answered(answer);
      else server.send(message);
      if (type === "pages") stream = route; // the chat is open
    });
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

// Asked for again while it is still on its way, a page can crash in an app that is steered, as here.
test("loads its start page once", async () => {
  const loads = await app.evaluate(() => globalThis.loads.filter((url) => url.startsWith("file:")));
  assert.ok(loads.length < 2, loads.join());
});

test("keeps the log of the start before", () => {
  const [now, before] = ["makker.log", "makker.old.log"].map((name) =>
    readFileSync(join(folder, "app", name), "utf8"),
  );
  assert.equal(before, "The start before.\n");
  assert.doesNotMatch(now, /The start before/);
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

test("gives no website to a window of its pages", async () => {
  const popOut = app.waitForEvent("window");
  const tried = await inPage(`new Promise((done) => {
    const popOut = window.open("about:blank", "", "webviewTag=yes");
    const site = popOut.document.createElement("webview");
    site.src = location.origin;
    popOut.document.body.append(site);
    site.addEventListener("did-attach", () => done("attached"));
    setTimeout(() => done(typeof site.getURL), 2000);
  })`);
  const guests = await app.evaluate(({ webContents }) =>
    webContents.getAllWebContents().filter((its) => its.getType() === "webview").length,
  );
  await (await popOut).close();
  assert.deepEqual([tried, guests], ["function", 0]);
});

test("opens a file in the app the system has for it, and runs none", async () => {
  await app.evaluate(({ shell }) => {
    globalThis.files = [];
    shell.openPath = async (path) => (files.push(`open ${path}`), path.endsWith(".odd") ? "no app" : "");
    shell.showItemInFolder = (path) => files.push(`show ${path}`);
  });
  const runs = ["/p/fit.py", "/p/fit", process.platform === "win32" ? "/p/fit.BAT" : "/p/fit.command"];
  for (const path of ["/p/rates.csv", ...runs, "/p/a.odd"]) await inPage(`makkerDesktop.openFile("${path}")`);
  while ((await app.evaluate(() => files.length)) < 6);
  assert.deepEqual(await app.evaluate(() => files), [
    "open /p/rates.csv", ...runs.map((path) => `show ${path}`), "open /p/a.odd", "show /p/a.odd",
  ]);
});

test("saves a file where the user says", async () => {
  await app.evaluate(({ session }, path) => {
    session.defaultSession.once("will-download", (_event, item) => {
      globalThis.asked = item.getSaveDialogOptions().title;
      item.setSavePath(path); // as the dialog does
      item.once("done", (_done, state) => (globalThis.saved = state));
    });
  }, join(folder, "kept"));
  await inPage(`Object.assign(document.createElement("a"), { href: "/", download: "page.html" }).click()`);
  while (!(await app.evaluate(() => globalThis.saved)));
  assert.deepEqual(await app.evaluate(() => [asked, saved]), ["Save page.html", "completed"]);
  assert.match(readFileSync(join(folder, "kept"), "utf8"), /<title>Makker/);
});

/** Have the window use a page, as the server does for the agent. */
function use(request) {
  stream.send(JSON.stringify({ type: "page", id: 1, script: "", ...request }));
  return new Promise((done) => (answered = done));
}
const PICTURE = /^data:image\/png;base64,.{1000}/;

test("lets the agent use a page it made", async () => {
  const html = `<title>Rate</title><a href="#out">Result</a><input id="rate" type="range" value="20" oninput="out.textContent = value">
    <b id="out"></b><button onclick="out.textContent = 'reset'">↺ Reset</button><script>drawLegend()</script>`;
  const file = "/project/rate.html";
  while (!stream) await new Promise((done) => setTimeout(done, 100));
  stream.send(
    JSON.stringify({ type: "viz", kind: "page", title: "Rate", file, url: `data:text/html,${encodeURIComponent(html)}` }),
  );

  const looked = await use({ file });
  assert.match(looked.picture, PICTURE);
  assert.match(looked.reported.join(), /drawLegend is not defined/);

  const set = await use({ file, script: `await set("#rate", 70); return [out.textContent, document.title]` });
  assert.deepEqual([set.value, set.reported], ['["70","Rate"]', []]);
  assert.equal((await use({ file, script: `await click("Reset"); return out.textContent` })).value, "reset");
  // A link within the page stays in it.
  assert.equal((await use({ file, script: `await click("Result"); return location.hash` })).value, "#out");
  // What a browser does itself for a real mouse or key, wherever the user is typing.
  await inPage(`document.querySelector("textarea").focus()`);
  const byHand = `await key("ArrowRight"); const seen = [out.textContent]; await key("Home"); seen.push(out.textContent);
    await drag("#rate", "Reset"); seen.push(out.textContent); return seen`;
  assert.equal((await use({ file, script: `await set("#rate", 70); ${byHand}` })).value, '["71","0","100"]');
  assert.match((await use({ file, script: `await click("Send")` })).error, /nothing on the page is "Send"/);
  assert.match((await use({ file: "/project/other.html" })).refused, /not open/);
});

test("has websites in the side panel, for the agent and closed off", async () => {
  const pages = {
    "/": `<title>Wells</title><form onsubmit="event.preventDefault(); out.textContent = new URLSearchParams(new FormData(this))">
      <label>Name <input name="name"></label><button>Send</button></form><b id="out"></b>
      <a href="/next">Next</a> <a href="/next" target="_blank">Window</a>`,
    "/next": "<title>Second</title><h1>Second</h1>",
    // Leaves for another site by itself, which takes its time to answer.
    "/leaves": `<title>Leaves</title><script>setTimeout(() => (location = "/away"), 300)</script>`,
  };
  let ran = 0; // scripts of the agent's on the other site
  const server = createServer(({ url, headers }, reply) => {
    const away = url === "/away" && { location: `http://localhost:${server.address().port}/next` };
    const there = headers.host.startsWith("localhost");
    if (there && url === "/ran") ran += 1;
    reply.writeHead(away ? 302 : 200, { "content-type": "text/html", ...away });
    setTimeout(() => reply.end(pages[url]), there ? 1000 : 0);
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  const site = `http://127.0.0.1:${server.address().port}`;
  try {
    const url = `${site}/`;
    const sent = await use({ url, script: `await set("Name", "P-1"); await click("Send"); return out.textContent` });
    assert.equal(sent.value, "name=P-1");
    assert.match(sent.picture, PICTURE);
    // It has nothing of the app, and may ask for nothing.
    const reach = `[typeof makkerDesktop, typeof require, (await navigator.permissions.query({ name: "geolocation" })).state]`;
    assert.equal((await use({ url, script: `return ${reach}` })).value, '["undefined","undefined","denied"]');
    // Where it goes, the next script finds it, in the same tab.
    assert.equal((await use({ url, script: `await click("Next")` })).at, `${site}/next`);
    assert.equal((await use({ url, script: "return document.title" })).value, "Second");
    await use({ url, script: `history.back(); await wait(500)` });
    assert.equal((await use({ url, script: `await click("Window"); await wait(500)` })).at, `${site}/next`);
    assert.equal(await page.locator(".tab", { hasText: "Second" }).count(), 1);
    // The user agreed to the one site, not to where it leads.
    for (const script of ["return 1", ""]) {
      const { error, picture } = await use({ url: `${site}/away`, script });
      assert.match(error, /gone on to another site/);
      assert.equal(picture, undefined);
    }
    await use({ url: `${site}/leaves` });
    for (let i = 0; i < 4; i++) await use({ url: `${site}/leaves`, script: `await fetch("/ran")` });
    assert.equal(ran, 0);
  } finally {
    server.close();
  }
});

test("opens no website where the system leaves it no sandbox", async () => {
  const open = await launch("open", {}, "--no-sandbox");
  const window = await open.firstWindow();
  await window.waitForSelector(".topbar");
  assert.equal(await window.evaluate(() => makkerDesktop.sites), false);
  await open.close();
});

test("says when its page crashed, and opens it again", async () => {
  // Killed, as where memory runs out: what crashes is first collected by the system, which
  // can take minutes.
  await app.evaluate(({ BrowserWindow }) =>
    process.kill(BrowserWindow.getAllWindows()[0].webContents.getOSProcessId(), "SIGKILL"),
  );
  await until(`document.querySelector("h1")?.textContent === "The page has crashed"`);
  assert.match(readFileSync(join(folder, "app", "makker.log"), "utf8"), /^The page has crashed: \w/m);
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

test("has a window for each machine", { skip: process.platform === "win32" }, async () => {
  const home = join(folder, "home");
  const program = (name, text) => writeFileSync(join(home, name), `#!/bin/sh\n${text}\n`, { mode: 0o755 });
  const fake = (name) => fileURLToPath(new URL(`fake/${name}`, import.meta.url));
  mkdirSync(home);
  program("shell", 'eval "$2"');
  for (const name of ["ssh", "makker"]) program(name, `exec "${process.execPath}" "${fake(name)}" "$@"`);
  const both = await launch("machines", {
    HOME: home,
    SHELL: join(home, "shell"),
    PATH: [home, process.env.PATH].join(delimiter),
    MAKKER_COMMAND: fake("makker"),
  });
  const about = (window) => window.evaluate(() => [makkerDesktop.machine, typeof makkerDesktop.pickFolder]);
  const here = await both.firstWindow();
  await here.waitForURL(/^http/);
  assert.deepEqual(await about(here), [null, "function"]);

  const asking = both.waitForEvent("window");
  await both.evaluate(({ Menu }) => {
    const { items } = Menu.getApplicationMenu().items.find(({ role }) => role === "filemenu").submenu;
    items.find(({ label }) => label.startsWith("Connect")).click();
  });
  const form = await asking;
  const opened = both.waitForEvent("window");
  await form.getByRole("combobox").fill("work");
  await form.getByRole("button").click().catch(() => {}); // it closes
  const there = await opened;
  await there.waitForURL(/^http/);
  // The system's dialog knows no folders of another machine.
  assert.deepEqual(await about(there), ["work", "undefined"]);
  assert.notEqual(new URL(there.url()).origin, new URL(here.url()).origin);

  const { pid } = JSON.parse(await there.innerText("body"));
  await there.close();
  // It runs on. On Linux it also holds on to the connections it was started beside, for
  // the end of which Playwright waits.
  process.kill(pid);
  await both.close();
});

test("ends once Makker has", async () => {
  const { origin } = new URL(page.url());
  await app.close();
  await assert.rejects(fetch(origin));
});
