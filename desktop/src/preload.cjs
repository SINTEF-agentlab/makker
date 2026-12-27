// What the window's page can ask of the app. The Makker UI looks for
// `makkerDesktop` (webapp/src/desktop.ts); the pages of the
// app itself use the rest.

const { contextBridge, ipcRenderer } = require("electron");

// A newer app may be found before the page asks to be told.
let newer = null;
// The other machine this window is on, or null.
const machine = process.argv.find((arg) => arg.startsWith("--machine="))?.slice(10) ?? null;
let tellOfNewer = () => {};
ipcRenderer.on("newer", (_event, app) => tellOfNewer((newer = app)));

contextBridge.exposeInMainWorld("makkerDesktop", {
  machine,
  /** Whether websites open beside the chat. */
  sites: process.argv.includes("--sites"),
  /** Brings the window to the user, also where it is minimised. */
  reveal: () => ipcRenderer.send("reveal"),
  /** Shows the machines to work on. */
  showPlaces: () => ipcRenderer.send("places"),
  /** The system's folder dialog, which knows this computer only. Resolves to a path, or
   *  null when it was closed. */
  ...(!machine && {
    pickFolder: (ask, action, from) => ipcRenderer.invoke("pick-folder", ask, action, from),
    openFile: (path) => ipcRenderer.send("open-file", path),
  }),
  /** Tells of a newer app that the user has to install, as `{ version, url }`. */
  onNewer: (show) => {
    tellOfNewer = show;
    if (newer) show(newer);
  },
  /** Tells of a link to open beside the chat. */
  onSite: (open) => ipcRenderer.on("site", (_event, url) => open(url)),
  onStatus: (show) => ipcRenderer.on("status", (_event, status) => show(status)),
  act: () => ipcRenderer.send("act"),
  elsewhere: () => ipcRenderer.send("elsewhere"),
  machines: () => ipcRenderer.invoke("machines"),
  connect: (name) => ipcRenderer.send("connect", name),
});

// The window's frame, menus and dialogs follow the theme chosen in Makker's settings.
window.addEventListener("DOMContentLoaded", () => {
  if (location.protocol === "file:") return; // the start page
  const root = document.documentElement;
  const tell = () => ipcRenderer.send("theme", root.dataset.theme || "system");
  new MutationObserver(tell).observe(root, { attributeFilter: ["data-theme"] });
  tell();
});
