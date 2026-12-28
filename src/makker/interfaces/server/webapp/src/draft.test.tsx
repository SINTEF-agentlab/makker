// Long input: what the message box does with a long paste, how the draft is kept,
// and how a long message shows once it is sent.

import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Composer } from "./components/Composer";
import { Thread } from "./components/Thread";
import { UserBubble } from "./components/messages";
import { cleanPaste, draftOf, isLongPaste, messageOf, sizeOf, tooLarge } from "./draft";
import { renderWithStore } from "./test/util";

const log = (n: number) => Array.from({ length: n }, (_, i) => `step ${i + 1}`).join("\n");

const box = () => screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
const type = (value: string) => fireEvent.change(box(), { target: { value } });
const press = (key: string) => fireEvent.keyDown(box(), { key });
/** Whether the box left the paste to the browser. */
const paste = (text: string, files: File[] = [], html = "") =>
  fireEvent.paste(box(), { clipboardData: { files, getData: (kind: string) => (kind === "text/html" ? html : text) } });
const pasted = () => screen.queryAllByRole("button", { name: /^Pasted text/ }).map((b) => b.textContent);

describe("a paste", () => {
  it("is long by its lines or its characters", () => {
    expect(isLongPaste(log(30))).toBe(false);
    expect(isLongPaste(log(31))).toBe(true);
    expect(isLongPaste("x".repeat(4000))).toBe(false);
    expect(isLongPaste("x".repeat(4001))).toBe(true);
    expect(sizeOf(log(1200))).toBe("1,200 lines");
    expect(sizeOf("x".repeat(5000))).toBe("5,000 characters");
  });

  it("loses the blank lines around it, and keeps the first line's indent", () => {
    expect(cleanPaste("\r\n  \r\n    a = 1\r\n    b = 2\r\n\r\n")).toBe("    a = 1\n    b = 2");
    expect(messageOf({ text: " why? ", pastes: ["    a", "b"] })).toBe("why?\n\n    a\n\nb");
  });

  it("is found again in the message it was sent in", () => {
    const [short, long] = [log(40), `    ${log(90)}`];
    for (const draft of [
      { text: "why?", pastes: [long, "other"] },
      { text: "", pastes: [long] },
      { text: "no paste", pastes: [] },
    ]) {
      expect(draftOf(messageOf(draft), ["other", short, long, short])).toEqual(draft);
    }
    // Two messages that come back as one.
    expect(draftOf(`one\n\n${short}\n\ntwo`, [short])).toEqual({ text: "one\n\ntwo", pastes: [short] });
  });
});

describe("the message box", () => {
  // jsdom has no socket; the sent message is what the controller hands over.
  let sent: string[];
  const open = () => {
    const ui = renderWithStore(<Composer />);
    sent = [];
    vi.spyOn(ui.controller.transport, "send").mockImplementation((msg) => {
      if (msg.type === "prompt") sent.push(msg.text);
      return true;
    });
    vi.spyOn(ui.controller.transport, "isOpen").mockReturnValue(true);
    return ui;
  };
  beforeEach(() => vi.restoreAllMocks());

  it("keeps long pastes beside the text, and sends them after it", () => {
    open();
    type("compare these");
    expect(paste("a short one")).toBe(true);
    expect(paste(log(300))).toBe(false);
    expect(paste(`RUNSPEC\n${log(80)}`)).toBe(false);
    expect(box().value).toBe("compare these");
    expect(pasted()).toEqual(["step 1300 lines", "RUNSPEC81 lines"]);

    fireEvent.click(screen.getAllByRole("button", { name: "Remove the pasted text" })[1]);
    press("Enter");
    expect(sent).toEqual([`compare these\n\n${log(300)}`]);
    expect(box().value).toBe("");
    expect(pasted()).toEqual([]);
  });

  it("uploads a pasted picture, but takes the text of a spreadsheet's cells", () => {
    const upload = vi.spyOn(open().controller, "upload").mockResolvedValue(null);
    const picture = new File(["x"], "image.png", { type: "image/png" });
    expect(paste("", [picture])).toBe(false);
    expect(upload).toHaveBeenCalledExactlyOnceWith(picture);
    expect(paste("1\t2", [picture], "<table>")).toBe(true);
    expect(upload).toHaveBeenCalledOnce();
  });

  it("takes the place of what was selected", () => {
    open();
    type("look at THIS please");
    box().setSelectionRange(8, 12);
    paste(log(40));
    expect(box().value).toBe("look at  please");
  });

  it("sends a paste alone, and moves one into the text to change it", () => {
    open();
    paste(log(40));
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(sent).toEqual([log(40)]);

    type("why?");
    paste(log(50));
    fireEvent.click(screen.getByRole("button", { name: /^Pasted text, 50 lines/ }));
    expect(box().value).toBe(`why?\n\n${log(50)}`);
    expect(pasted()).toEqual([]);
  });

  it("brings a sent message back with its paste beside it", () => {
    const { store } = open();
    type("why?");
    paste(log(300));
    press("Enter");
    act(() => store.setState({ busy: false }));
    type("another draft");
    box().setSelectionRange(0, 0);
    press("ArrowUp");
    expect(box().value).toBe("why?");
    expect(pasted()).toEqual(["step 1300 lines"]);
    press("ArrowDown");
    expect(box().value).toBe("another draft");
    expect(pasted()).toEqual([]);
  });

  it("waits as one line with its paste, and comes back as it was written", () => {
    const { store, controller } = open();
    act(() => store.setState({ busy: true }));
    type("why does it stop?");
    paste(log(300));
    fireEvent.keyDown(box(), { key: "Enter", ctrlKey: true });
    expect(sent).toEqual([`why does it stop?\n\n${log(300)}`]);
    expect([box().value, pasted()]).toEqual(["", []]);
    const row = screen.getByRole("listitem");
    expect(row.textContent!.length).toBeLessThan(600);
    expect(within(row).getByText("After this turn")).toBeInTheDocument();

    type("and this");
    paste(log(50));
    act(() => controller["effects"]({ type: "returned", text: sent[0] }));
    expect(box().value).toBe("why does it stop?\n\nand this");
    expect(pasted()).toEqual(["step 1300 lines", "step 150 lines"]);
  });

  it("keeps a waiting paste while it goes through earlier messages", () => {
    const { store } = open();
    const sendAs = (text: string, lines: number) => {
      type(text);
      if (lines) paste(log(lines));
      press("Enter");
      act(() => store.setState({ busy: false }));
    };
    sendAs("why?", 300);
    sendAs("and now?", 0);
    paste(log(40));
    const up = () => {
      box().setSelectionRange(0, 0);
      press("ArrowUp");
    };
    up();
    expect(box().value).toBe("and now?");
    expect(pasted()).toEqual(["step 140 lines"]);
    up();
    expect(box().value).toBe("why?");
    expect(pasted()).toEqual(["step 1300 lines", "step 140 lines"]);
    press("ArrowDown");
    expect(pasted()).toEqual(["step 140 lines"]);
    press("Enter");
    expect(sent.at(-1)).toBe(`and now?\n\n${log(40)}`);
  });

  it("keeps a message the server would not take, and says so", () => {
    const { store } = open();
    type("what went wrong?");
    paste("x".repeat(17 * 1024 * 1024));
    press("Enter");
    expect(sent).toEqual([]);
    expect(box().value).toBe("what went wrong?");
    expect(pasted()).toHaveLength(1);
    expect(store.getState().busy).toBe(false);
    expect(store.getState().items.at(-1)).toMatchObject({ kind: "sys-note", level: "warn" });
    // Its size is in bytes as they are sent: two for each of these.
    expect(tooLarge("ø".repeat(8 * 1024 * 1024))).not.toBeNull();
    expect(tooLarge("x".repeat(8 * 1024 * 1024))).toBeNull();
  });

  it("keeps the draft over a reload of the page", () => {
    const { unmount } = open();
    type("a long prompt");
    paste(log(300));
    unmount();
    open();
    expect(box().value).toBe("a long prompt");
    expect(pasted()).toEqual(["step 1300 lines"]);
  });

  it("keeps a paste while a command runs, and a command it does not know", () => {
    const { store } = open();
    paste(log(300));
    type("/clear");
    press("Enter");
    expect(box().value).toBe("");
    expect(pasted()).toHaveLength(1);

    type("/memroy");
    press("Enter");
    expect(box().value).toBe("/memroy");
    expect(store.getState().items.at(-1)).toMatchObject({ kind: "sys-note", level: "warn" });
    expect(sent).toEqual([]);
  });

  it("sends a message that starts with a path", () => {
    open();
    type("/home/me/run.log stops early");
    press("Enter");
    expect(sent).toEqual(["/home/me/run.log stops early"]);
  });

  it("can be made larger once the text does not fit, until it is sent", () => {
    open();
    expect(screen.queryByRole("button", { name: "Larger message box" })).toBeNull();
    vi.spyOn(HTMLTextAreaElement.prototype, "scrollHeight", "get").mockReturnValue(900);
    vi.spyOn(HTMLTextAreaElement.prototype, "clientHeight", "get").mockReturnValue(300);
    type(log(20));
    const larger = screen.getByRole("button", { name: "Larger message box" });
    expect(larger).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(larger);
    expect(larger).toHaveAttribute("aria-pressed", "true");
    expect(document.querySelector(".composer.tall")).not.toBeNull();
    press("Enter");
    expect(document.querySelector(".composer.tall")).toBeNull();
  });
});

describe("the chat above the box", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("keeps its end in view as the box grows, but not once a message is opened", () => {
    let resized = () => {};
    vi.stubGlobal("requestAnimationFrame", (callback: () => void) => callback());
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: () => void) {
          resized = callback;
        }
        observe() {}
        disconnect() {}
      },
    );
    const size = { scrollHeight: 2000, clientHeight: 700 };
    const { store } = renderWithStore(<Thread />);
    const chat = document.querySelector(".conversation")!;
    for (const key of ["scrollHeight", "clientHeight"] as const) {
      Object.defineProperty(chat, key, { get: () => size[key] });
    }
    act(() => store.getState().startTurn(log(300)));
    expect(chat.scrollTop).toBe(2000);
    chat.scrollTop = 1300; // as far as a browser goes

    size.clientHeight = 600;
    resized();
    expect(chat.scrollTop).toBe(2000);
    chat.scrollTop = 1400;

    size.scrollHeight = 9000; // longer once the message is open, and nothing scrolled
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    size.clientHeight = 580;
    resized();
    expect(chat.scrollTop).toBe(1400);
  });
});

describe("a sent message", () => {
  it("shows its start when it is long, and all of it on request", () => {
    const { rerender } = renderWithStore(<UserBubble text="short" />);
    expect(screen.queryByRole("button")).toBeNull();
    rerender(<UserBubble text={log(300)} />);
    expect(document.querySelector(".folded")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(document.querySelector(".folded")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show less" }));
    expect(document.querySelector(".folded")).not.toBeNull();
  });
});
