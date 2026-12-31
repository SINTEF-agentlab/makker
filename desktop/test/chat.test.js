// A chat in the app, with the real Makker and its tools, in a folder whose name has a space
// and letters outside a to z. The model is a stand-in that does as it is told: a message
// names the tool to call. On Windows the computer's own mouse does the clicking.

import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import { after, before, test } from "node:test";

import { _electron } from "playwright";

import { click, clickAt, family, gone, mainOf, until, WINDOWS } from "./system.js";

const MINUTE = 60_000;
const folder = mkdtempSync(join(tmpdir(), "makker chåt "));
const project = join(folder, "prøve mappe æøå");
const data = join(folder, "data", "makker");
const DRIVER = resolve(import.meta.dirname, "../../src/makker/plugins/computer_use/mcp.json");
const { MAKKER_APP } = process.env;
let app;
let page;
let model;
const results = []; // of the tools, as the model gets them

/** OpenAI's chat completions, as a model server has them. */
function standIn() {
  let calls = 0;
  const server = createServer(async (request, answer) => {
    let body = "";
    for await (const part of request) body += part;
    if (request.method === "GET") return answer.end(JSON.stringify({ data: [{ id: "told" }] }));
    const { messages, stream, tools } = JSON.parse(body);
    const { role, content } = messages.at(-1);
    const text = typeof content === "string" ? content : content.map((part) => part.text ?? "").join("");
    // The calls for a title and a card, which quote the user, come without tools.
    const said = tools && role === "user" && text.match(/\{"tool".*\}/s);
    if (role === "tool") results.push(text);
    let delta = { role: "assistant", content: role === "tool" ? "It is done." : "Yes?" };
    if (said) {
      const { tool, args } = JSON.parse(said[0]);
      const call = { name: tool, arguments: JSON.stringify(args) };
      delta = { role: "assistant", content: null, tool_calls: [{ index: 0, id: `call_${++calls}`, type: "function", function: call }] };
    }
    const choice = { index: 0, finish_reason: said ? "tool_calls" : "stop" };
    const about = { id: "1", created: 1, model: "told", usage: { prompt_tokens: 9, completion_tokens: 9, total_tokens: 18 } };
    if (!stream) return answer.end(JSON.stringify({ ...about, object: "chat.completion", choices: [{ ...choice, message: delta }] }));
    answer.writeHead(200, { "content-type": "text/event-stream" });
    answer.end(`data: ${JSON.stringify({ ...about, object: "chat.completion.chunk", choices: [{ ...choice, delta }] })}\n\ndata: [DONE]\n\n`);
  });
  return new Promise((done) => server.listen(0, "127.0.0.1", () => done(server)));
}

async function start() {
  app = await _electron.launch({
    chromiumSandbox: true,
    executablePath: MAKKER_APP ? resolve(MAKKER_APP) : createRequire(import.meta.url)("electron"),
    args: [...(MAKKER_APP ? [] : [resolve(import.meta.dirname, "..")]), `--user-data-dir=${join(folder, "app")}`],
    env: {
      ...process.env,
      SHELL: "/bin/sh",
      XDG_DATA_HOME: join(folder, "data"),
      MAKKER_NO_UPDATE_CHECK: "1",
      MAKKER_MODEL: "standin:told",
      STANDIN_API_KEY: "none",
      // Without Julia, whose packages Makker would compile behind the window.
      PATH: process.env.PATH.split(delimiter).filter((path) => !/julia/i.test(path)).join(delimiter),
    },
  });
  page = await app.firstWindow();
  const chat = page.waitForEvent("websocket", { timeout: MINUTE });
  await app.evaluate(({ BrowserWindow, dialog }, path) => {
    dialog.showOpenDialog = async () => ({ filePaths: [path] });
    BrowserWindow.fromId(1).setBounds({ x: 0, y: 0, width: 1000, height: 700 });
  }, project);
  await chat;
}

/** Have the model call a tool. */
async function ask(tool, args) {
  await page.getByLabel("Message", { exact: true }).fill(JSON.stringify({ tool, args }));
  await page.keyboard.press("Enter");
}

/** Have the model call a tool. What it then gets. */
async function call(tool, args, meanwhile = async () => {}) {
  const had = results.length;
  await ask(tool, args);
  await meanwhile();
  await until(`${tool} gives no result`, () => results.length > had, 5 * MINUTE);
  await page.getByText("It is done.").nth(had).waitFor();
  await page.locator(".send[aria-label=Stop]").waitFor({ state: "detached" });
  return results.at(-1);
}

const python = (code) => call("run_python", { code });

const runs = async (what) => [...(await family(app)).values()].some((command) => command.includes(what));

before(async () => {
  model = await standIn();
  mkdirSync(project);
  mkdirSync(data, { recursive: true });
  writeFileSync(
    join(data, "providers.toml"),
    `[standin]\nbase_url = "http://127.0.0.1:${model.address().port}/v1"\n[standin.models.told]\nsupports_vision = true\n`,
  );
  await start();
});

after(async () => {
  await app?.close().catch(() => {}); // it may have ended
  model.close();
  rmSync(folder, { recursive: true, maxRetries: 20, retryDelay: 500 });
});

test("asks before a command, and reads what it says", async () => {
  await page.getByText("prøve mappe æøå").first().waitFor();
  writeFileSync(join(data, "config.toml"), 'approval_mode = "auto"\n'); // of the chats to come
  const said = await call("execute", { command: "echo Blåbærsyltetøy" }, () =>
    click(app, page.getByRole("button", { name: "approve", exact: true })),
  );
  assert.match(said, /Blåbærsyltetøy/);
});

test("writes, reads and shows files whose names have other letters", async () => {
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  results.length = 0;
  await call("write_file", { file_path: "målinger æøå.csv", content: "tid,høyde\n0,1.5\n1,2.5\n" });
  assert.equal(readFileSync(join(project, "målinger æøå.csv"), "utf8").split("\n").length, 4);
  const said = await python(`
import pandas, matplotlib.pyplot as plt
table = pandas.read_csv("målinger æøå.csv")
table.plot(x="tid", y="høyde"); plt.savefig("høyde.png")
print("Høyde:", table["høyde"].sum(), "→")
`);
  assert.match(said, /Høyde: 4\.0 →/);
  await page.locator("img").first().waitFor();
  await call("show", { path: "høyde.png" });
});

test("has no control a mouse cannot reach", { skip: !WINDOWS && "a mouse to use" }, async () => {
  const missed = {};
  const look = async (when) => {
    const places = await page.evaluate(() => {
      const kinds = "button, a, input, textarea, select, [role=button], [role=tab]";
      globalThis.places = [...document.querySelectorAll(kinds)].flatMap((el) => {
        const { x, y, width, height } = el.getBoundingClientRect();
        const middle = y + height / 2;
        return [x + 4, x + width / 2, x + width - 4]
          .filter((left) => el.contains(document.elementFromPoint(left, middle)))
          .map((left) => ({ el, left, middle, got: false }));
      });
      // The clicks are only counted: nothing opens or closes under the mouse.
      globalThis.watch = new AbortController();
      for (const kind of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
        const note = (event) => {
          event.preventDefault();
          event.stopImmediatePropagation();
          if (kind !== "pointerdown") return; // refused, it has no mousedown after it
          const hit = ({ el, left, middle }) =>
            el.contains(event.target) && Math.abs(left - event.clientX) < 3 && Math.abs(middle - event.clientY) < 3;
          globalThis.places.filter(hit).forEach((place) => (place.got = true));
        };
        window.addEventListener(kind, note, { capture: true, signal: globalThis.watch.signal });
      }
      return globalThis.places.map(({ left, middle }) => [left, middle]);
    });
    assert.ok(places.length > 20, `${places.length} places`);
    await clickAt(app, places);
    missed[when] = await page.evaluate(() => {
      globalThis.watch.abort();
      const name = ({ el, left }) => `${el.ariaLabel || el.title || el.textContent} at ${Math.round(left)}`;
      return globalThis.places.filter(({ got }) => !got).map(name);
    });
  };
  await look("with a picture beside the chat");
  await click(app, page.getByRole("button", { name: "Overview" }));
  await look("with the overview the other way");
  await click(app, page.getByRole("button", { name: "Toggle sidebar" }));
  await look("without the sidebar");
  await click(app, page.getByRole("button", { name: "Toggle sidebar" }));
  await click(app, page.getByRole("button", { name: "Settings" }));
  await page.locator(".modal-head").waitFor();
  await look("in the settings");
  await page.keyboard.press("Escape");
  assert.deepEqual(missed, Object.fromEntries(Object.keys(missed).map((when) => [when, []])));
});

test("comes back when its notification is clicked", async () => {
  const seen = () => app.evaluate(({ BrowserWindow }) => BrowserWindow.fromId(1).isVisible());
  await page.evaluate(() => {
    // Under test a page is told it is in view, whatever becomes of its window.
    Object.defineProperty(document, "hidden", { value: true });
    globalThis.Notification = class {
      static permission = "granted";
      constructor() {
        globalThis.told = this;
      }
    };
  });
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.fromId(1).hide());
  await call("list_jobs", {});
  assert.equal(await seen(), false);
  await page.evaluate(() => globalThis.told.onclick());
  await until("The window stays away", seen, MINUTE / 4);
});

test("uses the window of another program", { skip: !WINDOWS && "a program every computer has" }, async () => {
  // Before the chat, which waits for the driver no longer than for any server.
  const { mcpServers } = JSON.parse(readFileSync(DRIVER, "utf8"));
  execFileSync("uvx", [mcpServers.computer.args[0], "--version"]);
  writeFileSync(join(data, "config.toml"), 'approval_mode = "auto"\ncomputer_use = true\n');
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  results.length = 0;
  writeFileSync(join(project, "notat.txt"), "");
  const notepad = spawn("notepad.exe", [join(project, "notat.txt")]);
  try {
    let apps;
    const open = async () => /notat/.test((apps = await call("mcp__computer__apps", {})));
    await until(() => `No Notepad: ${apps}`, open, MINUTE / 2);
    await call("mcp__computer__apps", { select: notepad.pid });
    const view = await call("mcp__computer__computer", {});
    const actions = [{ type: { row: 0, value: "Blåbær" } }, { shortcut: "save" }];
    const did = await call("mcp__computer__computer", { view: Number(view.match(/Current view (\d+)/)?.[1]), actions });
    const saved = () => readFileSync(join(project, "notat.txt"), "utf8") === "Blåbær";
    await until(`Nothing is saved:\n${view}\n${did}`, saved, MINUTE / 4);
  } finally {
    notepad.kill();
  }
});

const LONG = "import time\nfor i in range(600): print(i, flush=True); time.sleep(1)\n";

test("asks before it ends a job, and leaves nothing behind", async () => {
  writeFileSync(join(project, "lang jobb.py"), LONG);
  await call("start_job", { command: 'python "lang jobb.py"' });
  await until("The job does not run", () => runs("lang jobb.py"), MINUTE);
  // It keeps the computer awake from when it knows of the job, which it asks for now and then.
  const awake = ({ powerSaveBlocker }) => [...Array(9).keys()].some((id) => powerSaveBlocker.isStarted(id));
  await until("The app knows of no work", () => app.evaluate(awake), MINUTE / 4);
  const quit = (answer) =>
    app.evaluate(({ dialog }, button) => {
      dialog.showMessageBoxSync = (_window, { message }) => ((globalThis.asked = message), button);
    }, answer);
  const close = async () => {
    if (!WINDOWS) return app.evaluate(({ app: electron }) => electron.quit()).catch(() => {});
    const { width } = await app.evaluate(({ BrowserWindow }) => BrowserWindow.fromId(1).getContentBounds());
    await clickAt(app, [[width - 23, -16]]); // the window's X
  };
  await quit(0);
  await close();
  await until("It does not ask", () => app.evaluate(() => globalThis.asked), MINUTE / 4);
  assert.equal(await app.evaluate(() => globalThis.asked), "Makker is still working.");
  assert.ok(await runs("lang jobb.py"));

  const all = await family(app);
  const closed = app.waitForEvent("close");
  await quit(1);
  await close();
  await closed;
  await gone(all);
});

test("ends with the app also when that is killed", async () => {
  await start();
  await ask("run_python", { code: LONG });
  await page.getByRole("button", { name: "Run in background" }).waitFor({ timeout: MINUTE });
  const all = await family(app);
  assert.ok(all.size > 5, [...all.values()].join("\n")); // the session's Python among them
  process.kill(await mainOf(app), "SIGKILL");
  await gone(all);
});
