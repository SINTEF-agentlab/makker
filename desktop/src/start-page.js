// The page the window shows while there is no Makker to show: what is going on,
// what can be done about it, and what was said.

const SHOWN = {
  starting: ["Starting Makker"],
  missing: [
    "Set up Makker",
    "This downloads Makker and the Python and Julia it works in, and prepares them on " +
      "this computer. It takes some minutes, once.",
    "Set up",
  ],
  outdated: [
    "Update Makker",
    "The Makker on this computer is older than this app. Your projects and chats stay as they are.",
    "Update",
  ],
  restarting: ["Updating Makker"],
  installing: ["Setting up Makker", "This takes some minutes. The window can be left alone."],
  failed: ["Makker could not be set up", "The last lines below say why.", "Try again"],
  stopped: ["Makker has stopped", "Your chats are kept. The last lines below may say why.", "Start again"],
  crashed: ["The page has crashed", "Makker still runs, and your chats go on.", "Open again"],
};
// A start that takes longer than this shows what Makker says meanwhile.
const SLOW_MS = 10_000;

const [title, text, button, log] = ["h1", "p", "button", "pre"].map((el) => document.querySelector(el));
let shown = null;
let slow = 0;

window.makkerDesktop.onStatus(({ state, lines }) => {
  const atEnd = log.scrollTop + log.clientHeight > log.scrollHeight - 24;
  log.textContent = lines.join("\n");
  if (state !== shown) {
    shown = state;
    const [heading, detail = "", action = ""] = SHOWN[state];
    title.textContent = heading;
    text.textContent = detail;
    button.textContent = action;
    button.hidden = !action;
    log.hidden = !["installing", "failed", "stopped"].includes(state);
    clearTimeout(slow);
    if (state === "starting") slow = setTimeout(() => (log.hidden = false), SLOW_MS);
  }
  if (atEnd) log.scrollTop = log.scrollHeight;
});
button.addEventListener("click", () => window.makkerDesktop.act());
