// What the window's page can ask of the app. The Makker UI looks for
// `makkerDesktop` (webapp/src/desktop.ts); the start page uses the rest.

const { contextBridge, ipcRenderer } = require("electron");

// A newer app may be found before the page asks to be told.
let newer = null;
let tellOfNewer = () => {};
ipcRenderer.on("newer", (_event, app) => tellOfNewer((newer = app)));

contextBridge.exposeInMainWorld("makkerDesktop", {
  /** The system's folder dialog. Resolves to a path, or null when it was closed. */
  pickFolder: (ask, action, from) => ipcRenderer.invoke("pick-folder", ask, action, from),
  /** Tells of a newer app that the user has to install, as `{ version, url }`. */
  onNewer: (show) => {
    tellOfNewer = show;
    if (newer) show(newer);
  },
  onStatus: (show) => ipcRenderer.on("status", (_event, status) => show(status)),
  act: () => ipcRenderer.send("act"),
});

// The window's frame, menus and dialogs follow the theme chosen in Makker's settings.
window.addEventListener("DOMContentLoaded", () => {
  if (location.protocol === "file:") return; // the start page
  const root = document.documentElement;
  const tell = () => ipcRenderer.send("theme", root.dataset.theme || "system");
  new MutationObserver(tell).observe(root, { attributeFilter: ["data-theme"] });
  tell();
});
