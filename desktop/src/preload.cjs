// What the window's page can ask of the app. The Makker UI looks for
// `makkerDesktop` (webapp/src/desktop.ts); the start page uses the rest.

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("makkerDesktop", {
  /** The system's folder dialog. Resolves to a path, or null when it was closed. */
  pickFolder: (ask, action, from) => ipcRenderer.invoke("pick-folder", ask, action, from),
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
