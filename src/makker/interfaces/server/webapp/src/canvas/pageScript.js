// What the agent's scripts use a page with (`use_page`). It runs in the page itself,
// a page of the user's own or a website, so it is plain JavaScript that brings nothing
// in, and is read as text (`pages.ts`). Its value is the page's hand.
(() => {
  if (window.makkerHand) return window.makkerHand;

  const MAX_EDGE = 1024; // of the picture the model is sent
  const GLIDE_MS = 300;
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  /** A page nobody sees, in a tab behind another say, draws no frames. */
  const drawn = () => Promise.race([new Promise((done) => requestAnimationFrame(done)), wait(100)]);
  const shrink = () => Math.min(1, MAX_EDGE / Math.max(innerWidth, innerHeight));

  // Bumped by each run and by a stop: what an earlier one still does ends.
  let run = 0;

  // --- the pointer the user sees, above everything and out of the page's reach ---

  const pointer = document.createElement("makker-pointer");
  pointer.popover = "manual";
  const drawing = pointer.attachShadow({ mode: "closed" });
  drawing.innerHTML = `<style>
    :host { all: initial; position: fixed; inset: 0 auto auto 0; overflow: visible; pointer-events: none;
      transition: transform ${GLIDE_MS}ms cubic-bezier(.3,.7,.2,1); }
    svg { display: block; width: 22px; filter: drop-shadow(0 1px 2px #0006); }
    i { position: absolute; left: -11px; top: -11px; width: 22px; height: 22px; border: 2px solid #22a6c4;
      border-radius: 50%; opacity: 0; }
    .press i { animation: press .4s; }
    @keyframes press { from { opacity: 1; transform: scale(.3) } to { opacity: 0; transform: scale(1.5) } }
    </style><div><i></i><svg viewBox="0 0 24 24"><path d="M3 2l7 19 3-8 8-3z" fill="#0e7490" stroke="#fff"
    stroke-width="1.8" stroke-linejoin="round"/></svg></div>`;

  function pressed() {
    const ring = drawing.querySelector("div");
    ring.classList.remove("press");
    void ring.offsetWidth; // so that it runs again
    ring.classList.add("press");
  }

  async function glide({ x, y }) {
    if (!pointer.isConnected) document.documentElement.append(pointer);
    pointer.hidePopover?.(); // shown anew, it is above a dialog that has opened since
    pointer.showPopover?.();
    pointer.style.transform = `translate(${x}px, ${y}px)`;
    if (!document.hidden) await wait(GLIDE_MS);
  }

  // --- finding things ---

  const shown = (el) => el.checkVisibility?.({ visibilityProperty: true }) ?? true;
  const words = (el) =>
    [el.innerText ?? el.textContent, el.ariaLabel, el.placeholder, el.title, el.type !== "password" && el.value];

  /** The element `what` names: itself, by a CSS selector, or by the words on it. */
  function find(what) {
    if (what instanceof Element) return what;
    let found = null;
    try {
      // "Title" is a word on the page, and not the element.
      if (!/^[A-Z]\w*$/.test(what)) found = document.querySelector(what);
    } catch {
      // Words, then.
    }
    if (found) return found;
    const wanted = String(what).trim();
    const saying = (within, says) =>
      [...document.querySelectorAll(within)].filter(
        (el) => words(el).some((text) => typeof text === "string" && says(text.trim())) && shown(el),
      );
    const named = saying("body *", (text) => text === wanted);
    // The control itself, not a box around it that says no more.
    found = named.find((el) => !named.some((other) => other !== el && el.contains(other)));
    if (!found && wanted) {
      // The one control that says more than this: "Run" for "▶ Run".
      const controls = saying("a, button, summary, label, [role=button], [role=tab]", (text) => text.includes(wanted));
      if (controls.length === 1) [found] = controls;
    }
    if (!found) throw new Error(`nothing on the page is ${JSON.stringify(what)}`);
    return found;
  }

  /** What a mouse would touch at a place, inside a web component too. */
  function topmost(x, y, root = document) {
    const el = root.elementFromPoint(x, y);
    const inner = el?.shadowRoot && el.shadowRoot !== root ? topmost(x, y, el.shadowRoot) : null;
    return inner ?? el;
  }

  /** Where `what` can be reached with a mouse; `[x, y]` is a point of the picture. */
  async function reach(what) {
    if (Array.isArray(what)) {
      const [x, y] = what.map((n) => n / shrink());
      const el = topmost(x, y);
      if (!el) throw new Error(`[${what}] is outside the page`);
      return { x, y, el };
    }
    const el = find(what);
    el.scrollIntoView({ block: "nearest", inline: "nearest" });
    await drawn();
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) throw new Error(`${JSON.stringify(what)} is not visible`);
    const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
    const top = topmost(x, y);
    // A label's text is pressed for its box, and the box for the label.
    const reached = top && (el.contains(top) || top.contains(el) || top.closest("label")?.control === el);
    if (!reached && el.getRootNode() === document) {
      const by = top ? `<${top.localName}${top.id ? ` id="${top.id}"` : ""}>` : "the edge of the page";
      throw new Error(`${JSON.stringify(what)} is covered by ${by}, so a mouse cannot reach it`);
    }
    return { x, y, el: reached ? top : el };
  }

  // --- what a browser does itself for a real mouse or key, and not for ours ---

  /** Give a control `value` as the user's hand does. */
  function put(el, value, events = ["input", "change"]) {
    // The element's own setter: React keeps one of its own in front of it.
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value").set.call(el, String(value));
    for (const type of events) el.dispatchEvent(new Event(type, { bubbles: true }));
  }

  const isSlider = (el) => el.type === "range" && !el.disabled;
  const ends = (el) => [Number(el.min || 0), Number(el.max || 100)];
  const THUMB = 16; // the width of a slider's knob, which stays inside it

  function slide(el, x, events) {
    const box = el.getBoundingClientRect();
    const [min, max] = ends(el);
    put(el, min + ((max - min) * (x - box.x - THUMB / 2)) / (box.width - THUMB), events);
  }

  function pressKey(el, name) {
    const kind = el.localName === "input" ? el.type : el.localName;
    const step = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1 }[name];
    if (el.disabled) return;
    if (name === "Enter" && el.form && el.localName === "input") el.form.requestSubmit();
    else if (name === "Enter" && /^(a|button|summary)$/.test(kind)) el.click();
    else if (name === " " && /^(button|submit|reset|checkbox|radio|summary)$/.test(kind)) el.click();
    else if (kind === "range" && step) {
      const [min, max] = ends(el);
      put(el, Number(el.value) + step * (Number(el.step || 1) || (max - min) / 100));
    } else if (kind === "range" && /^(Home|End)$/.test(name)) put(el, ends(el)[name === "End" ? 1 : 0]);
    else if (kind === "number" && /Up|Down/.test(name)) {
      el[name === "ArrowUp" ? "stepUp" : "stepDown"]();
      put(el, el.value);
    } else if (kind === "select" && step) {
      const option = el.options[el.selectedIndex + (/Down|Right/.test(name) ? 1 : -1)];
      if (option) put(el, option.value);
    } else if (/^(text|search|email|url|tel|password|number|textarea)$/.test(kind) && !el.readOnly) {
      if (name === "Backspace") put(el, el.value.slice(0, -1), ["input"]);
      else if ([...name].length === 1) put(el, el.value + name, ["input"]);
      else if (name === "Enter") put(el, `${el.value}\n`, ["input"]);
    } else if (el.isContentEditable && [...name].length === 1) document.execCommand("insertText", false, name);
  }

  // What was focused last. A browser leaves the focus where the user types, outside
  // this page: then the page has none, and our keys still go here.
  let focused = null;
  const ownFocus = HTMLElement.prototype.focus;
  HTMLElement.prototype.focus = function (options) {
    focused = this;
    ownFocus.call(this, options);
  };
  function keysGoTo() {
    const { activeElement: el, body } = document;
    return el && el !== body ? el : focused?.isConnected ? focused : body;
  }

  // --- the mouse and the keyboard ---

  const MOUSE = 7265; // our pointer's number, which no real one has
  for (const name of ["setPointerCapture", "releasePointerCapture"]) {
    // A 3D view captures the pointer that presses it; the browser knows none of this number.
    const own = Element.prototype[name];
    Element.prototype[name] = function (id) {
      if (id !== MOUSE) own.call(this, id);
    };
  }

  function mouse(kind, { x, y, el }, buttons = 0) {
    const init = {
      bubbles: !/enter|leave/.test(kind), cancelable: true, composed: true, view: window,
      clientX: x, clientY: y, screenX: x, screenY: y, button: 0, buttons, detail: 1,
    };
    const at = kind === "move" || kind === "up" ? (topmost(x, y) ?? el) : el;
    for (const [type, Event] of [["pointer", PointerEvent], ["mouse", MouseEvent]]) {
      at.dispatchEvent(new Event(type + kind, { ...init, pointerId: MOUSE, pointerType: "mouse", isPrimary: true }));
    }
  }

  function over(at) {
    for (const kind of ["over", "enter", "move"]) mouse(kind, at);
  }

  async function hover(what) {
    const at = await reach(what);
    await glide(at);
    over(at);
    await drawn();
  }

  async function click(what) {
    const at = await reach(what);
    await glide(at);
    pressed();
    over(at);
    mouse("down", at, 1);
    at.el.closest("a, button, input, select, textarea, [tabindex], [contenteditable]")?.focus();
    mouse("up", at);
    if (isSlider(at.el)) slide(at.el, at.x);
    if (at.el.click) at.el.click();
    else at.el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, clientX: at.x, clientY: at.y }));
    await drawn();
  }

  async function drag(from, to) {
    const start = await reach(from);
    const end = await reach(to);
    await glide(start);
    pressed();
    over(start);
    mouse("down", start, 1);
    void glide(end);
    for (let step = 1; step <= 12; step++) {
      const part = step / 12;
      const at = { ...start, x: start.x + (end.x - start.x) * part, y: start.y + (end.y - start.y) * part };
      mouse("move", at, 1);
      if (isSlider(start.el)) slide(start.el, at.x, step < 12 ? ["input"] : undefined);
      await drawn();
    }
    mouse("up", end);
    await drawn();
  }

  /** Give a field, slider, list or box a value, as typing or choosing would. */
  async function set(what, value) {
    let el = find(what);
    if (el instanceof HTMLLabelElement && el.control) el = el.control;
    await glide(await reach(el).catch(() => ({ x: 0, y: 0 })));
    if (/^(checkbox|radio)$/.test(el.type)) {
      if (el.checked !== Boolean(value)) el.click();
      return drawn();
    }
    el.focus();
    if (el instanceof HTMLSelectElement) {
      const option = [...el.options].find((o) => o.value === String(value) || o.text.trim() === String(value).trim());
      if (!option) throw new Error(`${JSON.stringify(what)} has no ${JSON.stringify(value)}`);
      put(el, option.value);
    } else if (el.isContentEditable) {
      document.getSelection().selectAllChildren(el);
      document.execCommand("insertText", false, String(value));
    } else put(el, value);
    await drawn();
  }

  /** Press a key, by its name in JavaScript, with others held: `Control+Enter`. */
  async function key(name) {
    const el = keysGoTo();
    const [, holds, named] = /^((?:\w+\+)*)(.+)$/s.exec(name);
    const last = named === "Space" ? " " : named;
    const held = (names) => names.test(holds);
    const init = {
      key: last, code: /^[a-z]$/i.test(last) ? `Key${last.toUpperCase()}` : /^\d$/.test(last) ? `Digit${last}` : named,
      ctrlKey: held(/\b(ctrl|control)\b/i), shiftKey: held(/\bshift\b/i), altKey: held(/\b(alt|option)\b/i),
      metaKey: held(/\b(meta|cmd|command)\b/i), bubbles: true, cancelable: true, composed: true,
    };
    const goesOn = el.dispatchEvent(new KeyboardEvent("keydown", init));
    if (goesOn && !holds) pressKey(el, last);
    el.dispatchEvent(new KeyboardEvent("keyup", init));
    await drawn();
  }

  // --- for the window around the page ---

  /** The helpers for one run; they stop working when another one begins, or at a stop. */
  function begin() {
    const mine = ++run;
    const own = (does) => (...args) => {
      if (mine !== run) throw new Error("stopped");
      return does(...args);
    };
    return { click: own(click), hover: own(hover), drag: own(drag), set: own(set), key: own(key), wait: own(wait) };
  }

  function stop() {
    run += 1;
    pointer.remove();
  }

  /** What a script returned, as text. */
  const say = (value) => (typeof value === "string" ? value : (JSON.stringify(value) ?? ""));

  /** Let what the script did reach the screen. */
  async function settle() {
    await drawn();
    await wait(document.hidden ? 0 : 150);
  }

  return (window.makkerHand = { begin, stop, say, settle, shrink });
})()
