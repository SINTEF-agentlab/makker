// What a phone changes: the keys of an on-screen keyboard, the panels that lie over
// the chat, menus in a small window, and a connection cut while the page is hidden.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { ApiError, api, type HistoryEntry } from "./api";
import { stageSize } from "./canvas/stageSize";
import { Canvas } from "./components/Canvas";
import { Composer } from "./components/Composer";
import { Dialog } from "./components/Dialog";
import { MenuButton, MenuItem } from "./components/Menu";
import { Controller } from "./controller";
import { fitToKeyboard, NARROW } from "./screen";
import { createSessionStore } from "./store";
import { renderWithStore } from "./test/util";

const chat = (id: string): HistoryEntry => ({
  id,
  title: `Chat ${id}`,
  started: "2026-01-01T00:00:00Z",
  last_active: "2026-01-01T00:00:00Z",
  plugins: [],
});

function setWindow(width: number, height: number) {
  Object.defineProperty(window, "innerWidth", { value: width, configurable: true });
  Object.defineProperty(window, "innerHeight", { value: height, configurable: true });
}

/** A phone: every media query the app asks about holds. */
function phone(matches = true) {
  setWindow(390, 844);
  vi.stubGlobal("matchMedia", () => ({ matches, addEventListener() {}, removeEventListener() {} }));
}

beforeEach(() => phone());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  setWindow(1024, 768);
});

describe("the message box", () => {
  it("starts a new line on Enter and sends with the button, where a finger types", () => {
    const { controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller, "send").mockReturnValue(true);
    const box = screen.getByRole("textbox", { name: "Message" });
    fireEvent.change(box, { target: { value: "Hello" } });
    // Not prevented: the browser puts the line break in.
    expect(fireEvent.keyDown(box, { key: "Enter" })).toBe(true);
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(send).toHaveBeenCalledWith("Hello", [], false);
    // A keyboard with the keys for it sends from there.
    fireEvent.change(box, { target: { value: "Again" } });
    fireEvent.keyDown(box, { key: "Enter", metaKey: true });
    expect(send).toHaveBeenLastCalledWith("Again", [], false);
  });

  it("offers when to send to a finger that holds the button", () => {
    vi.useFakeTimers();
    const { controller, store } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller, "send").mockReturnValue(true);
    const box = screen.getByRole("textbox", { name: "Message" });
    const hold = (ms: number) => {
      const button = screen.getByRole("button", { name: "Send" });
      fireEvent.pointerEnter(button, { pointerType: "touch" });
      act(() => void vi.advanceTimersByTime(ms));
      fireEvent.pointerLeave(button, { pointerType: "touch" });
      fireEvent.click(button);
    };
    const menu = () => screen.queryByRole("menu", { name: "When to send" });

    // At rest there is one time to send for.
    fireEvent.change(box, { target: { value: "Hello" } });
    hold(1000);
    expect(send).toHaveBeenLastCalledWith("Hello", [], false);
    act(() => store.setState({ busy: true }));
    fireEvent.change(box, { target: { value: "A tap" } });
    hold(80);
    act(() => void vi.advanceTimersByTime(1000));
    expect(menu()).toBeNull();
    expect(send).toHaveBeenLastCalledWith("A tap", [], false);

    fireEvent.change(box, { target: { value: "Then plot it" } });
    hold(1000);
    expect(send).toHaveBeenCalledTimes(2);
    fireEvent.pointerDown(document.body);
    expect(menu()).toBeNull();
    hold(1000);
    fireEvent.click(within(menu()!).getByRole("menuitem", { name: "Send after this turn" }));
    expect(send).toHaveBeenLastCalledWith("Then plot it", [], true);
    expect(menu()).toBeNull();
  });
});

describe("the panels over the chat", () => {
  beforeEach(() => {
    vi.spyOn(api, "projects").mockResolvedValue({ projects: [] });
    vi.spyOn(api, "credentials").mockResolvedValue([]);
    vi.spyOn(api, "version").mockResolvedValue({ makker: null, update: null });
    vi.spyOn(api, "start").mockResolvedValue({ welcome: { display_name: "", examples: [] } });
    vi.spyOn(api, "models").mockResolvedValue({ default: "m", providers: [], models: [] });
    vi.spyOn(api, "liveModels").mockResolvedValue({ models: [] });
    vi.spyOn(api, "history").mockResolvedValue([chat("a"), chat("b")]);
    vi.spyOn(api, "createSession").mockRejectedValue(new ApiError(409, "stop"));
  });

  it("are closed at first, and by a tap beside them", async () => {
    localStorage.setItem("ja_sidebar", "open"); // left open on a wide window
    const { container } = render(<App />);
    const toggle = screen.getByRole("button", { name: "Toggle sidebar" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(container.querySelector(".scrim")!);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".scrim")).toBeNull();
    // The wide window's own is as it was left.
    expect(localStorage.getItem("ja_sidebar")).toBe("open");
    await screen.findByText("Chat a");
  });

  it("give way to the chat chosen there", async () => {
    const resume = vi.spyOn(Controller.prototype, "resume").mockResolvedValue(undefined);
    render(<App />);
    const toggle = screen.getByRole("button", { name: "Toggle sidebar" });
    fireEvent.click(toggle);
    fireEvent.click(await screen.findByTitle("Chat b"));
    expect(resume).toHaveBeenCalledWith("b", undefined);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });

  it("give way to the settings", () => {
    const open = vi.spyOn(Controller.prototype, "openSettings").mockImplementation(() => {});
    render(<App />);
    const toggle = screen.getByRole("button", { name: "Toggle sidebar" });
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    expect(open).toHaveBeenCalled();
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });
});

describe("the narrow layout", () => {
  type Shown = { width: number; screen: [width: number, height: number]; coarse: boolean };
  /** Whether a media query of the few features NARROW asks about holds. */
  const holds = (query: string, { width, screen: [w, h], coarse }: Shown) => {
    const least: Record<string, number> = { "max-width": width, "max-device-width": w, "max-device-height": h };
    return query.split(", ").some((all) =>
      all.split(" and ").every((one) => {
        const [name, value] = one.slice(1, -1).split(": ");
        return name === "pointer" ? coarse : least[name] <= parseFloat(value);
      }),
    );
  };

  it("is a phone's however it is held, and not a tablet's with its keyboard up", () => {
    const upright = { width: 402, screen: [402, 874] as [number, number], coarse: true };
    expect(holds(NARROW, upright)).toBe(true);
    // On its side, iOS says the screen is as before, and Android that it is turned.
    expect(holds(NARROW, { ...upright, width: 874 })).toBe(true);
    expect(holds(NARROW, { ...upright, width: 874, screen: [874, 402] })).toBe(true);
    expect(holds(NARROW, { width: 1024, screen: [1024, 768], coarse: true })).toBe(false);
    expect(holds(NARROW, { width: 700, screen: [1920, 1080], coarse: false })).toBe(true);
    expect(holds(NARROW, { width: 1200, screen: [1920, 480], coarse: false })).toBe(false);
  });

  it("is the same for the styles and the code", () => {
    const css = readFileSync(resolve(__dirname, "styles/mobile.css"), "utf8");
    expect(css).toContain(`@media ${NARROW} {`);
  });
});

it("a page that is asked for opens over the chat, and a plot waits to be", () => {
  const store = createSessionStore();
  store.getState().handle({ type: "viz", url: "/p.png", kind: "plot", slot: "res" });
  expect(store.getState().canvasOpen).toBe(false);
  store.getState().pinDoc("/transcript", "Transcript", "transcript", false);
  expect(store.getState()).toMatchObject({ canvasOpen: true, activeView: "slot:transcript" });
});

it("a dialog that starts with a field does not raise the keyboard", () => {
  render(
    <Dialog className="d" label="Folder" onClose={() => {}}>
      <input aria-label="Path" />
    </Dialog>,
  );
  expect(screen.getByRole("dialog")).toHaveFocus();
});

describe("a menu in a small window", () => {
  const at = (box: Partial<DOMRect>) => ({ left: 0, right: 0, top: 0, bottom: 0, ...box }) as DOMRect;

  it("stays inside it, and follows its button when a keyboard goes", () => {
    let button = at({ left: 200, right: 260, top: 500, bottom: 530 });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      // As wide as it is, it would start outside the window at the left.
      return this.getAttribute("role") === "menu"
        ? at({ left: -30, right: 260 })
        : button;
    });
    setWindow(390, 560); // the keyboard is up
    render(
      <MenuButton className="b" menuLabel="Mode" items={() => <MenuItem onClick={() => {}}>Ask</MenuItem>}>
        Mode
      </MenuButton>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Mode" }));
    const menu = screen.getByRole("menu");
    expect(menu).toHaveStyle({ left: "8px", bottom: "64px", maxHeight: "488px" });
    button = at({ left: 200, right: 260, top: 780, bottom: 810 });
    setWindow(390, 844);
    act(() => void window.dispatchEvent(new Event("resize")));
    expect(screen.getByRole("menu")).toHaveStyle({ left: "8px", bottom: "68px" });
  });
});

it("the app is as high as an on-screen keyboard leaves it, but not when zoomed in", () => {
  const seen = Object.assign(new EventTarget(), { height: 844, scale: 1 });
  vi.stubGlobal("visualViewport", seen);
  const page = vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(844);
  const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  const height = () => document.documentElement.style.getPropertyValue("--app-h");
  const stop = fitToKeyboard();
  const resize = (change: object) => {
    Object.assign(seen, change);
    seen.dispatchEvent(new Event("resize"));
  };
  resize({ height: 500 });
  expect(height()).toBe("500px");
  resize({ height: 844 });
  expect(height()).toBe("");
  resize({ height: 422, scale: 2 });
  expect(height()).toBe("");
  // The page made shorter by itself, and then scrolled to the field by iOS.
  page.mockReturnValue(384);
  vi.stubGlobal("scrollY", 98);
  resize({ height: 286, scale: 2 });
  expect(scrollTo).not.toHaveBeenCalled();
  resize({ height: 286, scale: 1 });
  expect(scrollTo).toHaveBeenCalledWith(0, 0);
  expect(height()).toBe("");
  // On its side the keyboard leaves a line, which is the field's.
  const low = () => document.documentElement.hasAttribute("data-low");
  expect(low()).toBe(false);
  page.mockReturnValue(46);
  resize({ height: 46 });
  expect(low()).toBe(true);
  resize({ height: 338 });
  expect(low()).toBe(false);
  stop();
});

it("a plot is shaped for the whole window, which the canvas covers", () => {
  setWindow(844, 390); // on its side
  expect(stageSize()).toEqual({ width: 844, height: 342 });
  phone(false);
  setWindow(844, 390);
  expect(stageSize().width).toBe(640);
});

it("a plot drawn again says so in the panel, and a failure is read in the chat", () => {
  const { store, controller } = renderWithStore(<Canvas />);
  const regenerate = vi.spyOn(controller.plots, "regenerate").mockImplementation(() => {
    store.getState().beginWorking();
    return true;
  });
  act(() => {
    store.getState().handle({ type: "viz", url: "/p.png", kind: "plot", slot: "res", record: "artifacts/res.png" });
  });
  // It does not cover the chat before it is asked for.
  expect(store.getState().canvasOpen).toBe(false);
  act(() => store.getState().openView("slot:res"));
  fireEvent.click(screen.getByTitle(/^Regenerate/));
  screen.getByText("Drawing the plot again…");
  act(() => store.getState().handle({ type: "error", message: "it failed" }));
  expect(store.getState().canvasOpen).toBe(false);
  // Drawn, it stays.
  act(() => store.getState().openView("slot:res"));
  fireEvent.click(screen.getByTitle(/^Regenerate/));
  act(() => {
    store.getState().handle({ type: "viz", url: "/p.png", kind: "plot", slot: "res", record: "artifacts/res.png" });
    store.getState().handle({ type: "turn_end" } as never);
  });
  expect(screen.queryByText("Drawing the plot again…")).toBeNull();
  expect(store.getState().canvasOpen).toBe(true);
  // Refused: the note that says why is in the chat too.
  regenerate.mockReturnValue(false);
  fireEvent.click(screen.getByTitle(/^Regenerate/));
  expect(store.getState().canvasOpen).toBe(false);
});

it("a connection given up on is tried again when the page is looked at", async () => {
  vi.useFakeTimers();
  try {
    vi.spyOn(api, "history").mockResolvedValue([]);
    vi.spyOn(api, "version").mockResolvedValue({ makker: null, update: null });
    const resume = vi.spyOn(api, "resumeSession").mockRejectedValue(new Error("offline"));
    const store = createSessionStore();
    const controller = new Controller(store);
    act(() => store.setState({ sessionId: "s1" }));
    const dropped = (controller as unknown as { reconnect(): Promise<void> }).reconnect();
    await vi.advanceTimersByTimeAsync(20_000);
    await dropped;
    const tries = resume.mock.calls.length;
    expect(store.getState().reconnecting).toBe(false);
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
    expect(resume.mock.calls.length).toBe(tries + 1);
    expect(store.getState().reconnecting).toBe(true);
    await vi.advanceTimersByTimeAsync(20_000);
    // Opened again from the list, after another chat: it is not lost any more.
    vi.spyOn(controller.transport, "open").mockImplementation(() => {});
    resume.mockImplementation(async (id) => ({ session_id: id, kernel_restarted: false }) as never);
    for (const id of ["s2", "s1"]) await controller.resume(id);
    expect(store.getState().sessionId).toBe("s1");
    resume.mockClear();
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
    expect(resume).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});
