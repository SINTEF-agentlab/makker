// The page the window shows while there is no Makker to show: what is going on,
// what can be done about it, and what was said.

// The heading, a word more, the button for it, and the way to work elsewhere.
const HERE = {
  starting: ["Starting Makker"],
  missing: [
    "Set up Makker",
    "This downloads Makker and the Python and Julia it works in, about 1 GB. " +
      "It takes a minute or two, once.",
    "Set up",
    "Use Makker on another machine",
  ],
  outdated: [
    "Update Makker",
    "The Makker on this computer is older than this app. Your projects and chats stay as they are.",
    "Update",
  ],
  restarting: ["Updating Makker"],
  installing: ["Setting up Makker", "This takes a minute or two."],
  failed: ["Makker could not be set up", "The last lines below say why.", "Try again"],
  broken: [
    "Makker could not start",
    "The last lines below say why. Setting it up again may repair it: your projects and chats stay as they are.",
    "Set up again",
  ],
  stopped: ["Makker has stopped", "Your chats are kept. The last lines below may say why.", "Start again"],
  crashed: ["The page has crashed", "Makker still runs, and your chats go on.", "Open again"],
};
const BACK = "Work on this computer";
const there = (machine) => ({
  ...HERE,
  starting: [`Connecting to ${machine}`, "", "", BACK],
  unreachable: [
    `${machine} cannot be reached`,
    `The app connects as ssh does, but cannot ask for a password: "ssh ${machine}" has to work in a ` +
      "terminal without one. The last lines below say what went wrong.",
    "Try again",
    BACK,
  ],
  missing: [
    `Set up Makker on ${machine}`,
    "This downloads Makker and the Python and Julia it works in to your folder there, about 1 GB. " +
      "It takes a minute or two, once.",
    "Set up",
    BACK,
  ],
  outdated: [
    `Update Makker on ${machine}`,
    "The Makker there is older than this app. Your projects and chats stay as they are.",
    "Update",
    BACK,
  ],
  installing: [`Setting up Makker on ${machine}`, "This takes a minute or two."],
});
// A start that takes longer than this shows what Makker says meanwhile.
const SLOW_MS = 10_000;

const [title, text, button, other, log] = ["h1", "p", "button", ".quiet", "pre"].map((el) =>
  document.querySelector(el),
);
let shown = null;
let slow = 0;

window.makkerDesktop.onStatus(({ state, lines, machine }) => {
  const atEnd = log.scrollTop + log.clientHeight > log.scrollHeight - 24;
  log.textContent = lines.join("\n");
  if (state !== shown) {
    shown = state;
    const [heading, detail = "", action = "", elsewhere = ""] = (machine ? there(machine) : HERE)[state];
    title.textContent = heading;
    text.textContent = detail;
    button.textContent = action;
    button.hidden = !action;
    other.textContent = elsewhere;
    other.hidden = !elsewhere;
    log.hidden = !["installing", "failed", "broken", "stopped", "unreachable"].includes(state);
    clearTimeout(slow);
    if (state === "starting") slow = setTimeout(() => (log.hidden = false), SLOW_MS);
  }
  if (atEnd) log.scrollTop = log.scrollHeight;
});
button.addEventListener("click", () => window.makkerDesktop.act());
other.addEventListener("click", () => window.makkerDesktop.elsewhere());
