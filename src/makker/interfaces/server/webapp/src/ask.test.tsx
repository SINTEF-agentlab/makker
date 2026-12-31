// The agent's questions: from the card that shows one to the answers the server gets, and
// what the thread keeps of them.

import { act, fireEvent, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { answerTo, asking, withAnswer, withSaid } from "./ask";
import { Composer } from "./components/Composer";
import { Thread } from "./components/Thread";
import { IDLE, renderChat } from "./test/util";

const POROSITY = {
  question: "Which **porosity** should the model use?",
  options: [
    { label: "0.2 (Recommended)", description: "Typical of a clean sandstone." },
    { label: "0.3", description: "" },
  ],
};
const YEARS = { question: "How many years should it run?", options: [] };
const OUTPUTS = {
  question: "What should the page show?",
  options: [{ label: "Pressure" }, { label: "Temperature" }, { label: "Cost" }],
  several: true,
};

let { socket, store, get } = {} as Awaited<ReturnType<typeof renderChat>>;
const waits = (questions: unknown[], actions: unknown[] = []) =>
  get({
    type: "interrupt",
    interrupt_id: "i",
    questions,
    actions,
    allowed_decisions: ["approve", "reject"],
    allowlist: [],
  });
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const asked = () => screen.queryByRole("group", { name: "Question" });
const type = (box: HTMLElement, text: string) => {
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
};
const answer = (text: string) => type(asked()!.querySelector("textarea")!, text);
const message = (text: string) => type(screen.getByRole("textbox", { name: "Message" }), text);

beforeEach(async () => {
  ({ socket, store, get } = await renderChat(
    <>
      <Thread />
      <Composer />
    </>,
  ));
});

describe("a question of the agent's", () => {
  it("is answered by a click", () => {
    waits([POROSITY]);
    expect(asked()?.textContent).toContain("Which porosity should the model use?");
    expect(screen.getByText("Recommended")).toBeTruthy();
    click(/^A\s*0\.2/);
    expect(socket.sent.at(-1)).toEqual({
      type: "decision",
      decision: "approve",
      answers: { [POROSITY.question]: "0.2" },
    });
    expect(asked()).toBeNull();
  });

  it("takes an answer in the user's own words on its last line", () => {
    waits([POROSITY]);
    const own = screen.getByPlaceholderText("Something else");
    fireEvent.change(own, { target: { value: "0.17" } });
    fireEvent.keyDown(own, { key: "Enter", shiftKey: true });
    expect(asked()).toBeTruthy();
    type(own, "0.17, as in the core");
    expect(socket.sent.at(-1)).toMatchObject({ answers: { [POROSITY.question]: "0.17, as in the core" } });

    get({ type: "turn_end", text: "" });
    // With no answers to click, there is the line alone, and typing goes there.
    waits([YEARS]);
    expect(document.activeElement).toBe(screen.getByPlaceholderText("Your answer"));
    answer("40");
    expect(socket.sent.at(-1)).toMatchObject({ answers: { [YEARS.question]: "40" } });
  });

  it("can be skipped, also when it is the only one", () => {
    waits([YEARS]);
    click("Skip");
    expect(socket.sent.at(-1)).toEqual({ type: "decision", decision: "approve", answers: {} });
    expect(asked()).toBeNull();
  });

  it("leaves the message box for something else, which the agent then reads instead", () => {
    waits([POROSITY, YEARS]);
    click(/^B\s*0\.3/);
    message("What is it to be used for?");
    expect(socket.sent.slice(-2)).toEqual([
      { type: "prompt", text: "What is it to be used for?", id: expect.any(String) },
      { type: "decision", decision: "approve", answers: { [POROSITY.question]: "0.3" } },
    ]);
    expect(asked()).toBeNull();
  });

  it("takes the keys only where the user is at nothing else", () => {
    const box = screen.getByRole("textbox", { name: "Message" });
    const title = document.body.appendChild(document.createElement("input"));
    for (const [at, written, free] of [[box, "And then", false], [title, "", false], [box, "", true]] as const) {
      fireEvent.change(box, { target: { value: written } });
      at.focus();
      waits([YEARS]);
      expect(document.activeElement).toBe(free ? screen.getByRole("textbox", { name: "Your answer" }) : at);
      get({ type: "turn_end", text: "" });
    }
    title.remove();
  });

  it("does not send the Enter that ends a word being composed", () => {
    waits([YEARS]);
    const line = screen.getByRole("textbox", { name: "Your answer" });
    fireEvent.change(line, { target: { value: "四十" } });
    fireEvent.keyDown(line, { key: "Enter", keyCode: 229 });
    expect(asked()).toBeTruthy();
  });

  it("is not hidden behind the side panel", () => {
    const { setCanvasFull, openStudy } = store.getState();
    act(() => (openStudy("investigation"), setCanvasFull(true)));
    waits([YEARS]);
    expect(store.getState()).toMatchObject({ canvasFull: false, canvasOpen: true });
    get({ type: "turn_end", text: "" });
    // Where there is no room beside it, the panel lies over the chat.
    const matches = (media: string) => media === "(max-width: 1024px)";
    vi.stubGlobal("matchMedia", (media: string) => ({ matches: matches(media), addEventListener() {}, removeEventListener() {} }));
    waits([YEARS]);
    expect(store.getState().canvasOpen).toBe(false);
    vi.unstubAllGlobals();
  });

  it("comes one at a time when there are several, and the answers go together", () => {
    waits([POROSITY, YEARS, OUTPUTS]);
    const before = socket.sent.length;
    click(/^B\s*0\.3/);
    expect(asked()?.textContent).toContain("How many years should it run?");
    click("Skip");
    click("Previous question");
    click("Previous question");
    // Back at the first: the answer it has is marked, and another takes its place.
    expect(screen.getByRole("button", { name: /0\.3/ }).getAttribute("aria-pressed")).toBe("true");
    click(/0\.2/);
    expect(asked()?.textContent).toContain("What should the page show?");
    const send = () => screen.getByRole("button", { name: "Send all" }) as HTMLButtonElement;
    expect(send().disabled).toBe(true);
    click("Pressure");
    click("Cost");
    click("Pressure");
    fireEvent.change(screen.getByPlaceholderText("Something else"), { target: { value: "Flow rate" } });
    expect(socket.sent.length).toBe(before);
    fireEvent.click(send());
    expect(socket.sent.slice(before)).toEqual([
      {
        type: "decision",
        decision: "approve",
        answers: { [POROSITY.question]: "0.2", [OUTPUTS.question]: "Cost, Flow rate" },
      },
    ]);
  });

  it("leaves no approval behind it once the user has switched to auto", () => {
    waits([YEARS], [{ name: "execute", label: "Shell", args: {} }]);
    get({ type: "approval_mode", mode: "auto" });
    answer("40");
    expect(socket.sent.at(-1)).toMatchObject({ decision: "approve", answers: { [YEARS.question]: "40" } });
  });

  it("keeps the keyboard on the card from one question to the next", () => {
    waits([YEARS, POROSITY]);
    const skip = screen.getByRole("button", { name: "Skip" });
    skip.focus();
    skip.blur(); // as a button that goes away does
    fireEvent.click(skip);
    expect(document.activeElement).toBe(asked());
  });

  it("comes back with what was answered when the server refuses the answer", () => {
    waits([POROSITY, YEARS]);
    click(/0\.2/);
    answer("40");
    expect(asked()).toBeNull();
    get({ type: "error", message: "Makker is changing its plugins." });
    waits([POROSITY, YEARS]);
    expect(screen.getByRole("textbox", { name: "Your answer" })).toHaveValue("40");
    answer("40");
    expect(socket.sent.at(-1)).toMatchObject({ answers: { [POROSITY.question]: "0.2", [YEARS.question]: "40" } });
  });

  it("is not answered by the second click of a double click on the one before it", () => {
    const next = { ...POROSITY, question: "And in the shale?" };
    waits([POROSITY, next]);
    const first = () => screen.getByRole("button", { name: /0\.2/ });
    fireEvent.click(first(), { detail: 1 });
    fireEvent.click(first(), { detail: 2 });
    fireEvent.click(screen.getByRole("button", { name: "Skip" }), { detail: 2 });
    expect(asked()?.textContent).toContain("And in the shale?");
    expect(socket.sent.some((m) => m.type === "decision")).toBe(false);
  });

  it("keeps what the user has said when the connection breaks, or more is asked", () => {
    waits([POROSITY, OUTPUTS]);
    click(/^B\s*0\.3/);
    click("Cost");
    get(IDLE);
    expect(asked()).toBeNull();
    waits([POROSITY, OUTPUTS]);
    // At the one that is still open, with what was ticked.
    expect(asked()?.textContent).toContain("What should the page show?");
    expect(screen.getByRole("button", { name: "Cost" }).getAttribute("aria-pressed")).toBe("true");
    // A subagent asks something meanwhile, and the connection breaks again.
    const more = { type: "interrupt", interrupt_id: "j", questions: [YEARS], actions: [], allowed_decisions: ["approve"], allowlist: [] };
    get(more);
    click("Next");
    fireEvent.change(asked()!.querySelector("textarea")!, { target: { value: "40" } });
    get(IDLE);
    waits([POROSITY, OUTPUTS]);
    get(more);
    expect(asked()?.textContent).toContain("How many years should it run?");
    fireEvent.keyDown(asked()!.querySelector("textarea")!, { key: "Enter" });
    expect(socket.sent.at(-1)).toMatchObject({
      answers: { [POROSITY.question]: "0.3", [OUTPUTS.question]: "Cost", [YEARS.question]: "40" },
    });
  });

  it("keeps what the user has said while they are at another chat that waits too", () => {
    const at = (chat: string) => act(() => store.getState().setSession(chat, ""));
    waits([POROSITY, YEARS]);
    click(/^B\s*0\.3/);
    at("s2");
    get(IDLE);
    get({ type: "interrupt", interrupt_id: "j", questions: [OUTPUTS, YEARS], actions: [], allowed_decisions: ["approve"], allowlist: [] });
    click("Cost");
    at("s1");
    get(IDLE);
    waits([POROSITY, YEARS]);
    answer("40");
    expect(socket.sent.at(-1)).toMatchObject({ answers: { [POROSITY.question]: "0.3", [YEARS.question]: "40" } });
  });

  it("can be left unanswered by stopping the turn", () => {
    waits([POROSITY]);
    click("Stop");
    expect(socket.sent.at(-1)).toEqual({ type: "cancel" });
    get({ type: "turn_end", text: "", cancelled: true });
    expect(asked()).toBeNull();
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    waits([POROSITY]);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Message" }), { key: "Escape" });
    expect(socket.sent.at(-1)).toEqual({ type: "cancel" });
  });

  it("comes before an approval that waits with it, and one decision carries both", () => {
    waits([YEARS], [{ name: "execute", label: "Shell", args: { command: "ls" } }]);
    expect(screen.queryByText("Approve Shell?")).toBeNull();
    answer("40");
    expect(socket.sent.some((m) => m.type === "decision")).toBe(false);
    screen.getByText("Approve Shell?");
    message("list the results folder instead");
    expect(socket.sent.at(-1)).toEqual({
      type: "decision",
      decision: "reject",
      message: "list the results folder instead",
      answers: { [YEARS.question]: "40" },
    });
  });

  it("stays in the thread with its answer", () => {
    const args = { questions: [POROSITY, YEARS] };
    const call = (event: string, id: string, extra = {}) =>
      get({ type: "tool", event, name: "ask_user", label: "Question", tool_call_id: id, args, ...extra });
    get({ type: "turn_start", text: "Model it" });
    call("started", "a");
    call("finished", "a", {
      content: `The user answered.\n${POROSITY.question}\n→ 0.17\nas in the core\n${YEARS.question}\n→ (skipped: choose …)`,
    });
    const said = document.querySelector(".asked")!;
    expect(said.textContent).toContain("Which porosity should the model use?0.17\nas in the core");
    expect(said.textContent).toContain("How many years should it run?No answer");

    // One nobody could be asked is a step like any other.
    call("started", "b");
    call("finished", "b", { content: "Nobody can answer now. Choose …" });
    get({ type: "turn_end", text: "" });
    expect(document.querySelectorAll(".asked")).toHaveLength(1);
    expect(document.querySelector(".step-group")?.textContent).toContain(`Question${POROSITY.question}`);
  });
});

describe("answers", () => {
  it("go to the next question that has none, whatever the order", () => {
    let now = { ...asking([YEARS, YEARS, YEARS]), at: 1 };
    now = withAnswer(now, "b");
    expect(now.at).toBe(2);
    now = withAnswer(now, null);
    expect(now.at).toBe(0);
    expect(withAnswer(now, "a").questions.map((q) => q.answer)).toEqual(["a", "b", null]);
  });

  it("are all that was ticked and written where several can be chosen", () => {
    const put = asking([OUTPUTS]);
    const said = withSaid(put, { ticked: ["Cost", "Pressure"], written: " Flow rate " });
    expect(answerTo(said.questions[0])).toBe("Cost, Pressure, Flow rate");
    expect(answerTo(put.questions[0])).toBe("");
  });
});
