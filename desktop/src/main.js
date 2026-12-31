// The Makker desktop app: a window on a Makker that this app starts, and that ends
// with it, and one on the Makker of each other machine the user works on. A window shows
// the web UI that Makker serves; the app adds what a browser tab lacks, and sets Makker
// up where there is none.

import { createWriteStream, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { extname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  ipcMain,
  Menu,
  nativeTheme,
  powerMonitor,
  powerSaveBlocker,
  session,
  shell,
} from "electron";
import electronUpdater from "electron-updater";

import { putInPlace, unpack } from "./mac-update.js";
import { Makker } from "./makker.js";
import { isMachine, knownMachines, RemoteMakker } from "./remote.js";

const MAC = process.platform === "darwin";
const ICON = fileURLToPath(new URL("../assets/icon.png", import.meta.url));
const DOCS = "https://sintef-agentlab.github.io/makker/";
const START_PAGE = new URL("start.html", import.meta.url).href;
const CONNECT_PAGE = new URL("connect.html", import.meta.url).href;
const RELEASE = "https://github.com/SINTEF-agentlab/makker/releases/latest/download/";
// What the UI may do that a browser asks the user about.
const ALLOWED = new Set(["notifications", "clipboard-sanitized-write", "fullscreen"]);

// Websites open in the UI's side panel (webapp/src/canvas/SitePanel.tsx), in a session of
// their own that is gone with the app.
const SITES = "sites";
// An AppImage goes without Chromium's sandbox where the system does not let it have one, as
// Ubuntu does not. No website opens in it then.
const SANDBOX = !app.commandLine.hasSwitch("no-sandbox");
const PRELOAD = fileURLToPath(new URL("preload.cjs", import.meta.url));
// The install scripts are beside the packaged app, and in docs/ in a checkout.
const INSTALLER = {
  scripts: app.isPackaged
    ? process.resourcesPath
    : fileURLToPath(new URL("../../docs/", import.meta.url)),
  version: app.getVersion() === "0.0.0" ? null : app.getVersion(),
};

const logFile = join(app.getPath("userData"), "makker.log");
const lastLog = join(app.getPath("userData"), "makker.old.log"); // of the start before
let log = null;
let quitting = false;
// Opened again while it was quitting.
let again = false;
// Makker has ended, and the app may.
let stopped = false;
// A newer app that the user has to download: its version and installer.
let newer = null;
// The newer app that takes this one's place when it quits, on a Mac.
let unpacked = null;

const isSite = (url) => /^https?:/i.test(url);

/** A Makker and the window on it: this computer's, or another machine's. */
class Place {
  win = null;
  // The page crashed: the window says so until it is opened again.
  crashed = false;

  constructor(makker) {
    this.makker = makker;
    this.machine = makker.machine;
    // One each, for cookies and settings: every Makker has the same address here.
    this.session = this.machine
      ? session.fromPartition(`persist:${this.machine}`)
      : session.defaultSession;
    this.sites = session.fromPartition(this.machine ? `${SITES} ${this.machine}` : SITES);
    this.#limit();
    this.#follow();
  }

  isOurs(url) {
    return URL.parse(url)?.origin === this.makker.origin;
  }

  /** What its pages may do that a browser asks the user about. */
  #limit() {
    const allowed = (permission, url) => ALLOWED.has(permission) && this.isOurs(url);
    this.session.setPermissionRequestHandler((_contents, permission, answer, details) =>
      answer(allowed(permission, details.requestingUrl)),
    );
    this.session.setPermissionCheckHandler((_contents, permission, origin) =>
      allowed(permission, origin),
    );
    this.sites.setPermissionRequestHandler((_contents, _permission, answer) => answer(false));
    this.sites.setPermissionCheckHandler(() => false);
    // Some sites turn away what does not call itself a browser.
    this.sites.setUserAgent(this.sites.getUserAgent().replace(/ (makker|electron)[^ ]*/gi, ""));
    // The dialog a download opens is named after its address where nothing else is said.
    for (const its of [this.session, this.sites]) {
      its.on("will-download", (_event, item) => {
        const name = item.getFilename();
        item.setSaveDialogOptions({ title: `Save ${name}`, defaultPath: join(app.getPath("downloads"), name) });
      });
    }
  }

  #follow() {
    const { makker } = this;
    makker.on("log", (line) => {
      log.write(`${this.machine ? `[${this.machine}] ` : ""}${line}\n`);
      this.showStatus();
    });
    makker.on("state", async (state, restarted) => {
      // The panel's pages are looked up on the machine, so that what a program serves there
      // for itself opens as it does there.
      if (state === "ready" && this.machine) {
        await this.sites.setProxy({ proxyRules: makker.proxy, proxyBypassRules: "<-loopback>" });
      }
      if (state === "ready") void followMakker(this);
      // A page that asked for an update waits for the new Makker by itself, as one does
      // whose connection was lost.
      if (state === "restarting" || (restarted && this.win && this.isOurs(this.#at()))) return;
      // The start page only has something new to say.
      if (state !== "ready" && this.#at() === START_PAGE) this.showStatus();
      else this.show();
    });
    if (this.machine) return;
    // A long simulation goes on while nobody touches the computer.
    let awake = null;
    makker.on("busy", (busy) => {
      if (busy) awake = powerSaveBlocker.start("prevent-app-suspension");
      else if (awake !== null) powerSaveBlocker.stop(awake);
    });
  }

  /** Where the window is. One just opened does not say so until the start page is there. */
  #at() {
    return this.win && (this.win.webContents.getURL() || START_PAGE);
  }

  showStatus() {
    if (this.#at() !== START_PAGE) return;
    const { state, log: lines } = this.makker;
    const { machine } = this;
    this.win.webContents.send("status", { state: this.crashed ? "crashed" : state, lines, machine });
  }

  showNewer() {
    if (newer && this.win && this.isOurs(this.#at())) this.win.webContents.send("newer", newer);
  }

  /** The page for how things are: Makker's own where it is serving, else the start page. */
  show() {
    const url = this.makker.state === "ready" && !this.crashed ? this.makker.url : START_PAGE;
    // A load given up for the next one is no error.
    this.win?.loadURL(url).catch(() => {});
  }

  open() {
    this.win = new BrowserWindow({
      name: this.machine ? `machine ${this.machine}` : "main",
      windowStatePersistence: true,
      width: 1440,
      height: 900,
      minWidth: 480,
      minHeight: 400,
      // On a Mac the window's buttons are in the UI's own top row, which leaves room for
      // them (styles/tokens.css). Elsewhere the frame is the system's.
      ...(MAC
        ? {
            titleBarStyle: "hidden",
            titleBarOverlay: { height: 52 },
            trafficLightPosition: { x: 18, y: 19 },
          }
        : { autoHideMenuBar: true, icon: ICON }),
      backgroundColor: nativeTheme.shouldUseDarkColors ? "#1a1b1e" : "#f7f7f5",
      webPreferences: {
        preload: PRELOAD,
        additionalArguments: [
          ...(this.machine ? [`--machine=${this.machine}`] : []),
          ...(SANDBOX ? ["--sites"] : []),
        ],
        session: this.session,
        webviewTag: true,
      },
    });
    const { win } = this;
    const { webContents } = win;
    webContents.on("did-finish-load", () => {
      this.showStatus();
      this.showNewer();
    });
    webContents.on("render-process-gone", (_event, { reason, exitCode }) => {
      if (reason === "clean-exit" || quitting) return;
      log.write(`The page has crashed: ${reason} (${exitCode})\n`);
      this.crashed = true;
      this.show();
    });
    win.on("page-title-updated", (event, title) => {
      if (!this.machine) return;
      event.preventDefault();
      win.setTitle(`${title} (${this.machine})`);
    });
    win.on("focus", () => remember(this.machine));
    win.on("close", (event) => this.#close(event));
    win.on("closed", () => {
      this.win = null;
      // Makker goes on there; what ends is the way to it.
      if (this.machine && !quitting) {
        places.delete(this.machine);
        void this.makker.stop();
      }
    });
    this.show();
  }

  #close(event) {
    if (quitting) return;
    const others = [...places.values()].some((place) => place !== this && place.win?.isVisible());
    // On a Mac the app stays without a window. Elsewhere it ends with the last one.
    if (!MAC && !others) {
      event.preventDefault();
      return app.quit();
    }
    if (this.machine) return;
    // This computer's Makker, and the chat in the window, stay as long as the app.
    event.preventDefault();
    if (!this.win.isFullScreen()) return this.win.hide();
    this.win.once("leave-full-screen", () => this.win.hide());
    this.win.setFullScreen(false);
  }

  reveal() {
    this.win.show();
    if (this.win.isMinimized()) this.win.restore();
    this.win.focus();
  }

  /** The start page's button, which does what the state it shows calls for. */
  act() {
    const { state } = this.makker;
    if (this.crashed) {
      this.crashed = false;
      this.show();
    } else if (["stopped", "unreachable"].includes(state)) void this.makker.start();
    else if (["missing", "outdated", "failed", "broken"].includes(state)) void this.makker.install();
  }
}

// By machine; this computer is "".
const places = new Map();
const placeOf = (contents) =>
  [...places.values()].find(({ session: own, sites }) => [own, sites].includes(contents.session));
/** The place whose window this is, and not a pop-out of it. */
const windowOf = (contents) => [...places.values()].find(({ win }) => win?.webContents === contents);

/** Show the window on `machine`, or on this computer. */
function go(machine = "") {
  if (!places.has(machine)) {
    const place = new Place(machine ? new RemoteMakker(INSTALLER, machine) : new Makker(INSTALLER));
    places.set(machine, place);
    place.open();
    void place.makker.start();
  }
  places.get(machine).reveal();
}

// The machines the user has worked on, the last one first, and where they were last.
const machinesFile = join(app.getPath("userData"), "machines.json");
let known = { machines: [], last: "" };
try {
  known = { ...known, ...JSON.parse(readFileSync(machinesFile, "utf8")) };
} catch {
  // none yet
}

function remember(machine, reached = false) {
  known.last = machine ?? "";
  if (reached) known.machines = [...new Set([machine, ...known.machines])].slice(0, 9);
  writeFileSync(machinesFile, JSON.stringify(known));
  Menu.setApplicationMenu(appMenu());
}

/** The places to work, for a menu. */
const placeItems = (here) => [
  ...["", ...known.machines].map((machine) => ({
    label: machine || "This Computer",
    ...(here !== undefined && { type: "checkbox", checked: machine === here }),
    click: () => go(machine),
  })),
  { type: "separator" },
  { label: "Connect to a Machine…", click: askForMachine },
];

let asking = null;
function askForMachine() {
  if (asking) return asking.focus();
  asking = new BrowserWindow({
    width: 460,
    height: 260,
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    autoHideMenuBar: true,
    title: "Connect to a Machine",
    ...(!MAC && { icon: ICON }),
    webPreferences: { preload: PRELOAD },
  });
  asking.on("closed", () => (asking = null));
  void asking.loadURL(CONNECT_PAGE);
}

/** Whether to quit now. Work under way would be lost, so that is asked about. What runs on
 *  another machine goes on. */
function mayQuit() {
  const here = places.get("");
  if (!here?.makker.busy) return true;
  here.reveal(); // hidden, it would hide the question too
  const choice = dialog.showMessageBoxSync(here.win, {
    type: "warning",
    message: "Makker is still working.",
    detail: "Quitting stops what it is doing.",
    buttons: ["Cancel", "Quit"],
    defaultId: 0,
    cancelId: 0,
  });
  return choice === 1;
}

const isLocal = (url) => ["localhost", "127.0.0.1", "[::1]"].includes(URL.parse(url)?.hostname);

/** Open a link in the user's browser. Nothing but the web: a page must not start programs.
 *  What another machine serves for itself opens beside the chat, which reaches it. */
function openOutside(url, place) {
  if (SANDBOX && place?.machine && isSite(url) && isLocal(url)) place.win.webContents.send("site", url);
  else if (/^(https?|mailto):/i.test(url)) void shell.openExternal(url);
}

/** Links lead out of the app, and only Makker's own pages open in it. A website in the
 *  side panel goes where it likes on the web, and opens nothing else. */
function guard(contents) {
  const site = contents.getType() === "webview";
  const isOurs = (url) => placeOf(contents)?.isOurs(url);
  const leave = (url) => openOutside(url, placeOf(contents));
  contents.on("will-attach-webview", (event, preferences, { src, partition }) => {
    const place = windowOf(contents);
    if (!SANDBOX || !place || partition !== SITES || !(isSite(src) || src === "about:blank")) {
      return event.preventDefault();
    }
    // Whatever the UI asked for, a website gets nothing of the app.
    delete preferences.preload;
    delete preferences.partition;
    Object.assign(preferences, {
      session: place.sites,
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
    });
  });
  contents.on("will-navigate", (event) => {
    if (site ? isSite(event.url) : isOurs(event.url) || event.url === START_PAGE) return;
    event.preventDefault();
    if (!site) leave(event.url);
  });
  contents.setWindowOpenHandler(({ url }) => {
    if (site) {
      if (isSite(url)) void contents.loadURL(url).catch(() => {});
      return { action: "deny" };
    }
    // A figure in a window of its own starts empty, and is sent on to its page.
    if (url === "about:blank" || isOurs(url)) return { action: "allow" };
    leave(url);
    return { action: "deny" };
  });
  contents.on("context-menu", (_event, at) => {
    const items = [
      ...at.dictionarySuggestions.map((word) => ({
        label: word,
        click: () => contents.replaceMisspelling(word),
      })),
      { type: "separator" },
      at.isEditable && { role: "cut", enabled: at.editFlags.canCut },
      (at.isEditable || at.selectionText) && { role: "copy", enabled: at.editFlags.canCopy },
      at.isEditable && { role: "paste", enabled: at.editFlags.canPaste },
      at.linkURL && { label: "Copy Link", click: () => clipboard.writeText(at.linkURL) },
      ...(at.mediaType === "image"
        ? [
            { label: "Copy Image", click: () => contents.copyImageAt(at.x, at.y) },
            { label: "Save Image As…", click: () => contents.downloadURL(at.srcURL) },
          ]
        : []),
    ].filter(Boolean);
    if (items.length > 1) Menu.buildFromTemplate(items).popup();
  });
}

function appMenu() {
  return Menu.buildFromTemplate([
    ...(MAC ? [{ role: "appMenu" }] : []),
    { role: "fileMenu", submenu: [...placeItems(), { type: "separator" }, { role: MAC ? "close" : "quit" }] },
    { role: "editMenu" },
    { role: "viewMenu" },
    { role: "windowMenu" },
    {
      role: "help",
      submenu: [
        { label: "Documentation", click: () => openOutside(DOCS) },
        { label: "Show Log", click: () => shell.openPath(logFile) },
        ...(MAC ? [] : [{ role: "about" }]),
      ],
    },
  ]);
}

// What a system may run when it is opened, beside what Windows itself lists. A Mac also runs
// a program whose name has no ending.
const PROGRAMS =
  " .app .command .desktop .exe .hta .jar .lnk .msi .ps1 .py .pyw .reg .scr .sh .terminal .tool .url";

/** Whether opening a file would run it. */
function runs(path) {
  const kinds = [...PROGRAMS.split(" "), ...(process.env.PATHEXT?.toLowerCase().split(";") ?? [])];
  return kinds.includes(extname(path).toLowerCase());
}

function answerPages() {
  const placeIn = (event) => windowOf(event.sender);
  ipcMain.handle("pick-folder", async (event, ask, action, from) => {
    const place = placeIn(event);
    if (!place) return null;
    const { filePaths } = await dialog.showOpenDialog(place.win, {
      title: ask,
      message: ask, // a Mac shows no title
      properties: ["openDirectory", "createDirectory"],
      defaultPath: from || app.getPath("home"),
      buttonLabel: action,
    });
    return filePaths[0] ?? null;
  });
  ipcMain.on("open-file", async (event, path) => {
    if (!placeIn(event) || placeIn(event).machine) return;
    // One that would run, or that no app opens, is shown in its folder.
    if (runs(path) || (await shell.openPath(path))) shell.showItemInFolder(path);
  });
  ipcMain.on("reveal", (event) => placeIn(event)?.reveal());
  ipcMain.on("theme", (event, theme) => {
    if (placeIn(event)) nativeTheme.themeSource = theme;
  });
  ipcMain.on("act", (event) => placeIn(event)?.act());
  // The start page's way out: to another machine from this computer, and back.
  ipcMain.on("elsewhere", (event) => (placeIn(event)?.machine ? go() : askForMachine()));
  ipcMain.on("places", (event) => {
    const place = placeIn(event);
    if (place) Menu.buildFromTemplate(placeItems(place.machine ?? "")).popup({ window: place.win });
  });
  const fromAsking = (event) => event.sender === asking?.webContents;
  ipcMain.handle("machines", (event) =>
    fromAsking(event) ? [...new Set([...known.machines, ...knownMachines()])] : [],
  );
  ipcMain.on("connect", (event, machine) => {
    if (!fromAsking(event) || !isMachine(machine)) return;
    go(machine);
    asking.close();
  });
}

// The z puts a release after its pre-releases: 0.9.0rc1z, 0.9.0z.
const isNewer = (one, other) => `${one}z`.localeCompare(`${other}z`, "en", { numeric: true }) > 0;
let followed = null;

/** Keep the app at the version of Makker, which a release gives them both and the user
 *  updates in its UI. The app fetches its own then, and installs it when it quits. Where the
 *  system does not let it, the UI offers the installer. */
async function followMakker({ makker, machine }) {
  if (machine) remember(machine, true);
  const version = (await makker.ask("/version"))?.makker;
  if (!version) return;
  if (!machine) app.setAboutPanelOptions({ applicationVersion: version });
  const own = app.getVersion().replace("-", ""); // 0.9.0-rc1 here is Makker's 0.9.0rc1
  if (!app.isPackaged || version === followed || !isNewer(version, own)) return;
  followed = version;
  const { autoUpdater } = electronUpdater;
  const note = (text) => log.write(`App update: ${text}\n`);
  // Of an error, what it says: a page of its trace follows.
  autoUpdater.logger = { info: note, warn: note, error: (text) => note(`${text}`.split("\n")[0]) };
  // A .deb is the system's to install, and asks for a password.
  const deb = process.platform === "linux" && !process.env.APPIMAGE;
  autoUpdater.autoDownload = !deb;
  autoUpdater.autoInstallOnAppQuit = !MAC; // done below
  autoUpdater.allowPrerelease = false; // a release that follows one is an update too
  let zip;
  autoUpdater.once("update-downloaded", ({ downloadedFile }) => (zip = downloadedFile));
  const found = await autoUpdater.checkForUpdates().catch(() => null); // noted by its logger
  if (!found?.isUpdateAvailable) return;
  try {
    if (!deb) await found.downloadPromise;
    if (MAC) unpacked = await unpack(zip);
    if (!deb) return note(`${found.updateInfo.version} is put in place when the app quits`);
  } catch (error) {
    note(error.message);
    if (!MAC) return; // it tries again at the next start
  }
  const file = deb
    ? `Makker-linux-${process.arch === "x64" ? "amd64" : process.arch}.deb`
    : `Makker-mac-${process.arch}.dmg`;
  newer = { version: found.updateInfo.version, url: RELEASE + file };
  places.forEach((place) => place.showNewer());
}

/** Show the window the user was in last. */
function reveal() {
  if (quitting) again = true;
  else go(known.last);
}

// Whose notifications these are, as the installer registers it (installers.js).
app.setAppUserModelId("no.sintef.makker");
// One app, and one Makker: opened again, it shows the window it has.
if (!app.requestSingleInstanceLock()) app.exit();
app.on("second-instance", reveal);
app.on("activate", () => app.isReady() && reveal());
app.on("web-contents-created", (_event, contents) => guard(contents));
app.on("before-quit", (event) => {
  if (quitting || mayQuit()) quitting = true;
  else event.preventDefault();
});
app.on("will-quit", async (event) => {
  if (stopped) return;
  event.preventDefault();
  await Promise.all([...places.values()].map(({ makker }) => makker.stop()));
  stopped = true;
  try {
    if (unpacked) putInPlace(unpacked);
  } catch (error) {
    log.write(`App update: ${error.message}\n`);
  }
  // An AppImage's own files are gone once it has ended.
  if (again) app.relaunch(process.env.APPIMAGE && { execPath: process.env.APPIMAGE, args: [] });
  app.quit();
});

// Not awaited here: the app is not ready until this file has been read to its end.
void app.whenReady().then(async () => {
  Menu.setApplicationMenu(appMenu());
  mkdirSync(app.getPath("userData"), { recursive: true });
  if (existsSync(logFile)) renameSync(logFile, lastLog);
  log = createWriteStream(logFile, { mode: 0o600 });
  // The cookie of the last start's token, and those before it.
  await session.defaultSession.clearStorageData({ storages: ["cookies"] });
  answerPages();
  powerMonitor.on("resume", () => places.forEach(({ makker }) => makker.reconnect?.()));
  go(known.last);
});
