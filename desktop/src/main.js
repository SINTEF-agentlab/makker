// The Makker desktop app: a window on a Makker that this app starts, and that ends
// with it. The window shows the web UI Makker serves on this computer; the app adds
// what a browser tab lacks, and sets Makker up where there is none.

import { createWriteStream, mkdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  ipcMain,
  Menu,
  nativeTheme,
  powerSaveBlocker,
  session,
  shell,
} from "electron";
import electronUpdater from "electron-updater";

import { Makker } from "./makker.js";

const MAC = process.platform === "darwin";
const DOCS = "https://sintef-agentlab.github.io/makker/";
const START_PAGE = new URL("start.html", import.meta.url).href;
const RELEASE = "https://github.com/SINTEF-agentlab/makker/releases/latest/download/";
const DAY_MS = 24 * 60 * 60 * 1000;
// What the UI may do that a browser asks the user about.
const ALLOWED = new Set(["notifications", "clipboard-sanitized-write", "fullscreen"]);

const makker = new Makker(
  // The install scripts are beside the packaged app, and in docs/ in a checkout.
  app.isPackaged
    ? process.resourcesPath
    : fileURLToPath(new URL("../../docs/", import.meta.url)),
);
const logFile = join(app.getPath("userData"), "makker.log");
let log = null;
let win = null;
let quitting = false;
// Opened again while it was quitting.
let again = false;
// Makker has ended, and the app may.
let stopped = false;
// The page crashed: the window says so until it is opened again.
let crashed = false;
// A newer app that the user has to download: its version and installer.
let newer = null;

// Websites open in the UI's side panel (webapp/src/canvas/SitePanel.tsx), in a session of
// their own that is gone with the app.
const SITES = "sites";
const isSite = (url) => /^https?:/i.test(url);

const isOurs = (url) => URL.parse(url)?.origin === makker.origin;

/** Open a link in the user's browser. Nothing but the web: a page must not start programs. */
function openOutside(url) {
  if (/^(https?|mailto):/i.test(url)) void shell.openExternal(url);
}

function showStatus() {
  if (win?.webContents.getURL() === START_PAGE) {
    win.webContents.send("status", { state: crashed ? "crashed" : makker.state, lines: makker.log });
  }
}

function showNewer() {
  if (newer && win && isOurs(win.webContents.getURL())) win.webContents.send("newer", newer);
}

/** The page for how things are: Makker's own where it is serving, else the start page. */
function show(url = makker.state === "ready" && !crashed ? makker.url : START_PAGE) {
  // A load given up for the next one is no error.
  win?.loadURL(url).catch(() => {});
}

function createWindow() {
  win = new BrowserWindow({
    name: "main",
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
      : { autoHideMenuBar: true, icon: fileURLToPath(new URL("../assets/icon.png", import.meta.url)) }),
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#1a1b1e" : "#f7f7f5",
    webPreferences: {
      preload: fileURLToPath(new URL("preload.cjs", import.meta.url)),
      webviewTag: true,
    },
  });
  win.webContents.on("will-attach-webview", (event, preferences, { src, partition }) => {
    if (partition !== SITES || !(isSite(src) || src === "about:blank")) return event.preventDefault();
    // Whatever the UI asked for, a website gets nothing of the app.
    delete preferences.preload;
    Object.assign(preferences, { nodeIntegration: false, contextIsolation: true, sandbox: true });
  });
  win.webContents.on("did-finish-load", () => {
    showStatus();
    showNewer();
  });
  win.webContents.on("render-process-gone", (_event, { reason }) => {
    if (reason === "clean-exit" || quitting) return;
    crashed = true;
    show();
  });
  win.on("close", (event) => {
    if (quitting) return;
    event.preventDefault();
    // On a Mac the app stays, and so does the chat in the window. Elsewhere the app
    // ends with it.
    if (!MAC) return app.quit();
    if (!win.isFullScreen()) return win.hide();
    win.once("leave-full-screen", () => win.hide());
    win.setFullScreen(false);
  });
  win.on("closed", () => (win = null));
  show();
}

/** Whether to quit now. Work under way would be lost, so that is asked about. */
function mayQuit() {
  if (!makker.busy) return true;
  reveal(); // hidden, it would hide the question too
  const choice = dialog.showMessageBoxSync(win, {
    type: "warning",
    message: "Makker is still working.",
    detail: "Quitting stops what it is doing.",
    buttons: ["Cancel", "Quit"],
    defaultId: 0,
    cancelId: 0,
  });
  return choice === 1;
}

/** Links lead out of the app, and only Makker's own pages open in it. A website in the
 *  side panel goes where it likes on the web, and opens nothing else. */
function guard(contents) {
  const site = contents.getType() === "webview";
  contents.on("will-navigate", (event) => {
    if (site ? isSite(event.url) : isOurs(event.url) || event.url === START_PAGE) return;
    event.preventDefault();
    if (!site) openOutside(event.url);
  });
  contents.setWindowOpenHandler(({ url }) => {
    if (site) {
      if (isSite(url)) void contents.loadURL(url).catch(() => {});
      return { action: "deny" };
    }
    // A figure in a window of its own starts empty, and is sent on to its page.
    if (url === "about:blank" || isOurs(url)) return { action: "allow" };
    openOutside(url);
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
    { role: "fileMenu" },
    { role: "editMenu" },
    { role: "viewMenu" },
    { role: "windowMenu" },
    {
      role: "help",
      submenu: [
        { label: "Documentation", click: () => openOutside(DOCS) },
        { label: "Show Log", click: () => shell.openPath(logFile) },
      ],
    },
  ]);
}

function answerPages() {
  const fromWindow = (event) => event.sender === win?.webContents; // not from a pop-out
  ipcMain.handle("pick-folder", async (event, ask, action, from) => {
    if (!fromWindow(event)) return null;
    const { filePaths } = await dialog.showOpenDialog(win, {
      title: ask,
      message: ask, // a Mac shows no title
      properties: ["openDirectory", "createDirectory"],
      defaultPath: from || app.getPath("home"),
      buttonLabel: action,
    });
    return filePaths[0] ?? null;
  });
  ipcMain.on("theme", (event, theme) => {
    if (fromWindow(event)) nativeTheme.themeSource = theme;
  });
  // The start page's one button, which does what the state it shows calls for.
  ipcMain.on("act", (event) => {
    if (!fromWindow(event)) return;
    if (crashed) {
      crashed = false;
      show();
    } else if (makker.state === "stopped") void makker.start();
    else if (["missing", "outdated", "failed"].includes(makker.state)) void makker.install();
  });
}

function followMakker() {
  mkdirSync(app.getPath("userData"), { recursive: true });
  log = createWriteStream(logFile, { mode: 0o600 });
  makker.on("log", (line) => {
    log.write(`${line}\n`);
    showStatus();
  });
  makker.on("state", (state, restarted) => {
    // A page that asked for an update waits for the new Makker by itself.
    if (state === "restarting" || (restarted && win && isOurs(win.webContents.getURL()))) return;
    // The start page only has something new to say.
    if (state !== "ready" && win?.webContents.getURL() === START_PAGE) showStatus();
    else show();
  });
  // A long simulation goes on while nobody touches the computer.
  let awake = null;
  makker.on("busy", (busy) => {
    if (busy) awake = powerSaveBlocker.start("prevent-app-suspension");
    else if (awake !== null) powerSaveBlocker.stop(awake);
  });
}

/** Keep the app itself up to date: a new release is fetched in the background and
 *  installed when the app quits. Where the system does not let it, the UI offers the
 *  installer. Makker's own updates are offered in its UI, where the setting is for both. */
function followReleases() {
  if (!app.isPackaged) return;
  const { autoUpdater } = electronUpdater;
  const note = (text) => log.write(`App update: ${text}\n`);
  autoUpdater.logger = { info: note, warn: note, error: note };
  // A .deb is the system's to install, and asks for a password.
  const deb = process.platform === "linux" && !process.env.APPIMAGE;
  autoUpdater.autoDownload = !deb;
  const check = async () => {
    const setting = (await makker.ask("/settings"))?.user.update_check;
    if (!(setting?.value ?? setting?.default)) return; // off, or no Makker to say
    const found = await autoUpdater.checkForUpdates().catch(() => null); // noted by its logger
    if (!found?.isUpdateAvailable) return;
    // On a Mac only a signed app can.
    if (!deb && ((await found.downloadPromise.then(() => true, () => false)) || !MAC)) return;
    const file = deb
      ? `Makker-linux-${process.arch === "x64" ? "amd64" : process.arch}.deb`
      : `Makker-mac-${process.arch}.dmg`;
    newer = { version: found.updateInfo.version, url: RELEASE + file };
    showNewer();
  };
  setTimeout(check, 30_000); // not while Makker starts
  setInterval(check, DAY_MS);
}

function reveal() {
  if (quitting) again = true;
  win?.show();
  if (win?.isMinimized()) win.restore();
  win?.focus();
}

// Whose notifications these are, as the installer registers it (electron-builder.js).
app.setAppUserModelId("no.sintef.makker");
// One app, and one Makker: opened again, it shows the window it has.
if (!app.requestSingleInstanceLock()) app.exit();
app.on("second-instance", reveal);
app.on("activate", reveal);
app.on("web-contents-created", (_event, contents) => guard(contents));
app.on("before-quit", (event) => {
  if (quitting || mayQuit()) quitting = true;
  else event.preventDefault();
});
app.on("will-quit", async (event) => {
  if (stopped) return;
  event.preventDefault();
  await makker.stop();
  stopped = true;
  // An AppImage's own files are gone once it has ended.
  if (again) app.relaunch(process.env.APPIMAGE && { execPath: process.env.APPIMAGE, args: [] });
  app.quit();
});

// Not awaited here: the app is not ready until this file has been read to its end.
void app.whenReady().then(async () => {
  Menu.setApplicationMenu(appMenu());
  const allowed = (permission, url) => ALLOWED.has(permission) && isOurs(url);
  session.defaultSession.setPermissionRequestHandler((_contents, permission, answer, details) =>
    answer(allowed(permission, details.requestingUrl)),
  );
  session.defaultSession.setPermissionCheckHandler((_contents, permission, origin) =>
    allowed(permission, origin),
  );
  const sites = session.fromPartition(SITES);
  sites.setPermissionRequestHandler((_contents, _permission, answer) => answer(false));
  sites.setPermissionCheckHandler(() => false);
  // Some sites turn away what does not call itself a browser.
  sites.setUserAgent(sites.getUserAgent().replace(/ (makker|electron)[^ ]*/gi, ""));
  // The cookie of the last start's token, and those before it.
  await session.defaultSession.clearStorageData({ storages: ["cookies"] });
  answerPages();
  followMakker();
  createWindow();
  followReleases();
  void makker.start();
});
