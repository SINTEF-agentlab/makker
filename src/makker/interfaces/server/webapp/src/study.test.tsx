// The study a chat is: how what was tried is laid out, and how it is written, shown and gone on from.

import { act, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "./api";
import { Canvas } from "./components/Canvas";
import { Prose } from "./components/messages";
import { SessionPanel } from "./components/SessionPanel";
import type { ThreadItem } from "./store";
import { fewer, nextOrder, ordered, tree } from "./study";
import type { Grown, Order, Outcome, Question, Study, StudyListing, Try } from "./study";
import { renderWithStore } from "./test/util";

const tried = (id: string, outcome: Outcome = "shown", from: string | null = null, extra: Partial<Try> = {}): Try => ({
  id,
  name: `Try ${id}`,
  from,
  values: [],
  numbers: (extra.values ?? []).map((value) => (value === null ? "" : String(value))),
  outcome,
  why: `Why ${id}`,
  picture: null,
  steps: [],
  ...extra,
});

const plate = (extra: Partial<Study> = {}): Study => ({
  question: "Where should the metal go?",
  answer: "In the middle.",
  parts: [
    {
      id: "1",
      question: "Which layout is coolest?",
      from: null,
      measures: [{ name: "Peak", unit: "°C", better: "lower" }],
      tries: [
        tried("a", "dropped", null, { values: [185.1] }),
        tried("b", "kept", "a", { values: [175.5], picture: 7, steps: [12, 3] }),
      ],
      pictures: [7],
      answer: "The taper is.",
    },
  ],
  assumptions: [
    { id: "A1", what: "The metal conducts 205 W/m·K.", by: "agent", why: "Pure metal", effect: "9 °C hotter at half", steps: [] },
    { id: "A2", what: "No radiation", by: "default", why: "", effect: "", steps: [] },
  ],
  open: [
    { question: "Does the air flow evenly?", by: "agent" },
    { question: "What does the fan give?", by: "user" },
  ],
  steps: {
    12: { kind: "run_python", call: "call-1", task: null, said: "" },
    3: { kind: "user", call: null, task: null, said: "At most 15 g" },
  },
  pictures: { 7: { url: "/a.png", title: "The taper" } },
  ...extra,
});

/** A question with the tries of these ids, and what it says it grew out of. */
const asked = (id: string, tries: string[], from: string | null = null): Question => ({
  id,
  question: `Question ${id}`,
  from,
  measures: [],
  tries: tries.map((name) => tried(name)),
  pictures: [],
  answer: `Answer ${id}`,
});

describe("how what was tried is laid out", () => {
  const drawn = (of: Grown[]): unknown[] => of.map(({ part, led }) => [part.id, ...drawn(led)]);

  it("hangs each question from the one it grew out of, by a try of it or by itself", () => {
    const parts = [asked("1", ["a", "b"]), asked("2", ["c"], "b"), asked("3", [], "1"), asked("4", [], "c"), asked("5", [])];
    expect(drawn(tree(parts))).toEqual([["1", ["2", ["4"]], ["3"]], ["5"]]);
    expect(tree(parts)[0].led.map((grown) => grown.number)).toEqual([2, 3]);
  });

  it("shows every question once, whatever they say they grew out of", () => {
    // Itself, one that comes later, and nothing there is.
    const parts = [asked("1", ["a"], "a"), asked("2", ["b"], "c"), asked("3", ["c"], "gone")];
    expect(drawn(tree(parts))).toEqual([["1"], ["2"], ["3"]]);
    // Two that a model gave the same id: what names it grew out of the first.
    expect(drawn(tree([asked("1", ["a"]), asked("1", ["a"]), asked("2", [], "a")]))).toEqual([["1", ["2"]], ["1"]]);
  });

  it("leaves out tries that were neither kept nor led on, where there are many", () => {
    const tries = ["a", "b", "c", "d", "e"].map((id) => tried(id, id === "e" ? "kept" : "dropped"));
    const led = tree([asked("2", [], "c")]);
    const ids = (most: number) => fewer(tries, most, led).map((t) => t.id).join("");
    expect([5, 4, 3, 1].map(ids)).toEqual(["abcde", "abce", "ace", "ce"]);
  });

  it("sorts tries by a measure, the best first, then the worst, and then as they came", () => {
    const tries = [3, null, 1, 2].map((value, i) => tried("abcd"[i], "shown", null, { values: [value] }));
    const ids = (order: Order | null) => ordered(tries, order).map((t) => t.id).join("");
    const clicks = (lower: boolean) => {
      const first = nextOrder(null, 0, lower);
      const second = nextOrder(first, 0, lower);
      return [first, second, nextOrder(second, 0, lower)].map(ids);
    };
    expect(clicks(true)).toEqual(["cdab", "adcb", "abcd"]);
    expect(clicks(false)).toEqual(["adcb", "cdab", "abcd"]);
    expect(nextOrder({ at: 1, rising: true }, 0, false)).toEqual({ at: 0, rising: false });
  });
});

describe("the study in the side panel", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  const call: ThreadItem = {
    kind: "tool",
    id: "s1",
    toolCallId: "call-1",
    name: "run_python",
    args: { code: "solve()", description: "Try a taper" },
    status: "done",
    output: "175.5",
  } as ThreadItem;

  /** What the server says of a study. */
  const told = (study: Study | null, rest: Partial<StudyListing> = {}): StudyListing => ({
    study,
    behind: false,
    writing: false,
    problem: null,
    local: false,
    ...rest,
  });

  /** The page on a server that says `server.says`, and is writing once it was told to. */
  function open(study: Study | null, { items = [call] as ThreadItem[], ...rest }: Partial<StudyListing> & { items?: ThreadItem[] } = {}) {
    const server = { says: told(study, rest) };
    const read = vi.spyOn(api, "study").mockImplementation(async () => server.says);
    const write = vi.spyOn(api, "writeStudy").mockImplementation(async () => {
      server.says = { ...server.says, writing: true, problem: null };
      return server.says;
    });
    const page = renderWithStore(
      <>
        <SessionPanel />
        <Canvas />
      </>,
    );
    const { transport } = page.controller;
    const connected = vi.spyOn(transport, "isOpen").mockReturnValue(true);
    vi.spyOn(transport, "send").mockReturnValue(true);
    act(() => page.store.setState({ sessionId: "s", items, panelOpen: true }));
    return { ...page, server, read, write, connected };
  }

  /** The page with the study opened. */
  function look(...how: Parameters<typeof open>) {
    const page = open(...how);
    fireEvent.click(screen.getByText("Investigation"));
    return page;
  }

  it("is offered once something was run", () => {
    const { store } = open(null, { items: [] });
    expect(screen.queryByText("Assumptions")).toBeNull();
    act(() => store.setState({ items: [call] }));
    expect(screen.getByText("Assumptions")).toBeTruthy();
  });

  it("opens from a link to it in a reply", () => {
    const { store } = renderWithStore(<Prose text="It is all in [the study](#study)." />);
    expect(fireEvent.click(screen.getByText("the study"))).toBe(false); // taken: no new tab
    expect(store.getState()).toMatchObject({ canvasOpen: true, activeView: "study", study: { tab: "investigation" } });
  });

  /** Let the page read it again, as it does while it is written. */
  const later = () => act(() => vi.advanceTimersByTimeAsync(1300));

  it("is written when it is first looked at, and shown as far as it has come", async () => {
    vi.useFakeTimers();
    const { server, read, write } = look(null, { behind: true });
    await later();
    expect(screen.getByText(/Going through the chat/)).toBeTruthy();

    server.says = { ...server.says, study: plate({ question: "Half a question", parts: [] }) };
    await later();
    expect(screen.getByText("Half a question")).toBeTruthy();
    expect(screen.getByText("Updating")).toBeTruthy();

    server.says = told(plate());
    await later();
    expect(screen.getByText("Where should the metal go?")).toBeTruthy();
    expect(screen.getByText("2 tried")).toBeTruthy();
    expect(screen.queryByText("Updating")).toBeNull();
    expect(write.mock.calls).toEqual([["s", false]]);

    // It is not read again until the chat goes on.
    const reads = read.mock.calls.length;
    await later();
    expect(read.mock.calls.length).toBe(reads);
  });

  it("says that nothing was tried once it is known, and not before", async () => {
    const { read, store } = open(null);
    let answer!: (listing: StudyListing) => void;
    read.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    fireEvent.click(screen.getByText("Investigation"));
    expect(screen.queryByText(/Nothing has been tried/)).toBeNull();
    await act(async () => answer(told(null)));
    expect(screen.getByText(/Nothing has been tried/)).toBeTruthy();
    // Also of a turn that has only begun, which is not read again before it ends.
    act(() => store.setState({ busy: true }));
    expect(screen.getByText("What this turn tries is shown when it ends.")).toBeTruthy();
  });

  it("is brought up to date when a turn has ended, not while one waits for the user", async () => {
    const { server, read, write, store } = open(plate(), { behind: true });
    act(() => store.setState({ busy: true }));
    fireEvent.click(screen.getByText("Investigation"));
    await screen.findByText("Where should the metal go?");
    const waits = { ids: ["i"], asking: null, actions: [], allowed: ["approve"], allowlist: [] };
    await act(async () => store.setState({ busy: false, pending: waits }));
    expect(write).not.toHaveBeenCalled();
    await act(async () => store.setState({ pending: null }));
    expect(write).toHaveBeenCalledTimes(1);

    // Nor when nobody looks at it.
    server.says = told(plate(), { behind: true });
    act(() => store.getState().closeCanvas());
    read.mockClear();
    await act(async () => store.setState({ busy: true }));
    await act(async () => store.setState({ busy: false }));
    expect(read).not.toHaveBeenCalled();
    expect(write).toHaveBeenCalledTimes(1);
  });

  it("is not written again and again on a page that has lost the chat, which goes on elsewhere", async () => {
    const { write, connected } = open(plate(), { behind: true });
    connected.mockReturnValue(false);
    fireEvent.click(screen.getByText("Investigation"));
    await screen.findByText("Where should the metal go?");
    expect(write).not.toHaveBeenCalled();
  });

  it("is left alone once the page is on its way to another chat", async () => {
    vi.useFakeTimers();
    const { read, write, store } = look(null, { behind: true });
    await later();
    read.mockClear();
    act(() => store.getState().setSession("next", ""));
    await later();
    expect(read).not.toHaveBeenCalled();
    expect(write.mock.calls).toEqual([["s", false]]);
  });

  it("says that a session that was stopped has to be resumed for it", async () => {
    const { read } = open(null);
    read.mockRejectedValue(new ApiError(404, "no such session"));
    fireEvent.click(screen.getByText("Investigation"));
    await screen.findByText("The session is not running. Send a message to resume it.");
  });

  it("says so where questions were answered and nothing was tried", async () => {
    look(plate({ parts: [], open: [] }));
    await screen.findByText("In the middle.");
    expect(screen.getByText(/Nothing has been tried/)).toBeTruthy();
  });

  it("says why it could not be written, and leaves it to the user to try again", async () => {
    const { write, store } = look(plate(), { behind: true, problem: "No key" });
    await screen.findByText("No key");
    // What there was is still there.
    expect(screen.getByText("Try b")).toBeTruthy();
    await act(async () => store.setState({ busy: true }));
    await act(async () => store.setState({ busy: false }));
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Update"));
    await screen.findByText("Updating");
    expect(screen.queryByText("No key")).toBeNull();
    expect(write.mock.calls).toEqual([["s", false]]);
  });

  it("says so when it could not be read", async () => {
    const { server, read } = open(null);
    read.mockRejectedValueOnce(new ApiError(500, "the trace is locked"));
    fireEvent.click(screen.getByText("Investigation"));
    await screen.findByText("The trace is locked");
    server.says = told(plate());
    fireEvent.click(screen.getByText("Try again"));
    await screen.findByText("Where should the metal go?");
  });

  it("waits for the user to ask for it with a local model, which the chat would wait for", async () => {
    const { write } = look(plate(), { behind: true, local: true });
    const update = await screen.findByText("Update");
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(update);
    await screen.findByText("Updating");
    expect(screen.queryByText("Update")).toBeNull();
  });

  it("can be brought up to date while a turn runs, and says nothing of it where there is nothing new", async () => {
    const { server, write, store } = open(plate(), { behind: true });
    act(() => store.setState({ busy: true }));
    fireEvent.click(screen.getByText("Investigation"));
    fireEvent.click(await screen.findByText("Update"));
    await screen.findByText("Updating");
    expect(write.mock.calls).toEqual([["s", false]]);
    server.says = told(plate());
    act(() => store.getState().setStudy({ ...server.says }));
    expect(screen.queryByText("Update")).toBeNull();
  });

  it("is downloaded as a file named after its question, or written again, from its menu", async () => {
    const { write } = open(plate({ question: "Which is best: 1/2 or 3?" }));
    const files: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      files.push(`${this.getAttribute("href")} ${this.download}`);
    });
    fireEvent.click(screen.getByText("Investigation"));
    const choose = async (what: string) => {
      fireEvent.click(await screen.findByLabelText("Download, or write it again"));
      fireEvent.click(screen.getByRole("menuitem", { name: what }));
    };
    await choose("Download");
    expect(files).toEqual(["/sessions/s/study/page Which is best 1 2 or 3.html"]);
    await choose("Write it again");
    expect(write.mock.calls).toEqual([["s", true]]);
    await screen.findByText("Updating");
    // Neither goes while it is written.
    expect(screen.queryByLabelText("Download, or write it again")).toBeNull();
  });

  it("opens a try to its reason, its picture and the chat's own steps", async () => {
    look(plate());
    const line = (await screen.findByText("Try b")).closest("button")!;
    fireEvent.click(line);
    expect(screen.getByText("Kept.").parentElement?.textContent).toBe("Kept. Why b Made from “Try a”.");
    expect(screen.getAllByAltText("The taper")).toHaveLength(2);
    expect(screen.getByText("Try a taper")).toBeTruthy();
    expect(screen.getByText("At most 15 g").closest("button")!.textContent).toBe("YouAt most 15 g");
  });

  it("opens a picture beside the chat when that was cleared and has none", async () => {
    const { store } = look(plate());
    fireEvent.click((await screen.findByText("Try b")).closest("button")!);
    fireEvent.click(screen.getAllByAltText("The taper")[0]);
    expect(Object.values(store.getState().views)).toContainEqual(expect.objectContaining({ url: "/a.png" }));
  });

  it("says to a screen reader what a row shows by its place and its mark", async () => {
    look(plate());
    const line = (await screen.findByText("Try b")).closest("button")!;
    expect(line.textContent).toBe("✓Try b, keptWhy bPeak (°C) 175.5");
  });

  it("finds the call of the subagent that made it, where the agent has one of the same id", async () => {
    const task = { ...call, id: "s0", toolCallId: "task-1", name: "task", args: { description: "Look it up" } } as ThreadItem;
    const its = { ...call, id: "s2", task: "task-1", args: { code: "other()", description: "Try it there" } } as ThreadItem;
    const { steps } = plate();
    const page = open(plate({ steps: { ...steps, 12: { ...steps[12], task: "task-1" } } }), {
      items: [call, task],
    });
    act(() => page.store.setState({ subagents: { "task-1": [its] } }));
    fireEvent.click(screen.getByText("Investigation"));
    fireEvent.click((await screen.findByText("Try b")).closest("button")!);
    expect(screen.getByText("Try it there")).toBeTruthy();
    expect(screen.queryByText("Try a taper")).toBeNull();
  });

  it("opens a message a try rests on to all of it, as the chat shows it", async () => {
    const said = "**The taper** is best.\n\nIt peaks at 175.5 °C.";
    look(plate({ steps: { ...plate().steps, 12: { kind: "agent", call: null, task: null, said } } }));
    fireEvent.click((await screen.findByText("Try b")).closest("button")!);
    fireEvent.click(screen.getByText("The taper is best."));
    expect(screen.getByText("The taper").tagName).toBe("STRONG");
    expect(screen.getByText("It peaks at 175.5 °C.")).toBeTruthy();
  });

  it("sends what can be asked as it stands, and leaves the rest to the user to finish", async () => {
    const { controller } = open(plate());
    const [written, sent] = [vi.fn(), vi.spyOn(controller, "ask").mockImplementation(() => {})];
    controller.setComposerSink(written);
    fireEvent.click(screen.getByText("Investigation"));
    const ask = await screen.findByTitle("Does the air flow evenly?");
    fireEvent.click(ask, { detail: 1 });
    fireEvent.click(ask, { detail: 2 }); // a double click asks once
    expect(sent.mock.calls).toEqual([["Does the air flow evenly?"]]);
    const click = (what: string) => act(async () => void fireEvent.click(screen.getByText(what)));
    await click("Answer…");
    expect(written).toHaveBeenLastCalledWith("What does the fan give?");
    await click("Try b");
    await click("Go on from here…");
    expect(written).toHaveBeenLastCalledWith("Go on from “Try b” (Which layout is coolest?):");
    fireEvent.click(screen.getByRole("button", { name: /Assumptions/, pressed: false }));
    fireEvent.click(screen.getByText("The metal conducts 205 W/m·K."));
    fireEvent.click(screen.getByText("Test how much it matters"));
    expect(sent).toHaveBeenLastCalledWith(
      "Our answer rests on an assumption: The metal conducts 205 W/m·K. Test how much the answer changes when it is otherwise.",
    );
    await click("Change it…");
    expect(written).toHaveBeenLastCalledWith("Change this, and update the results: The metal conducts 205 W/m·K →");
  });

  it("gives the message box what is to be finished once the box shows again", async () => {
    const { controller, store, container } = open(plate());
    const full = () => container.querySelector(".canvas.full") !== null;
    const seen: boolean[] = [];
    controller.setComposerSink(() => seen.push(full()));
    fireEvent.click(screen.getByText("Investigation"));
    act(() => store.getState().setCanvasFull(true));
    expect(full()).toBe(true);
    await act(async () => void fireEvent.click(await screen.findByText("Answer…")));
    expect(seen).toEqual([false]);
  });

  it("asks for after the turn that runs, with the chat there to see it", async () => {
    const { controller, store } = look(plate());
    act(() => store.setState({ busy: true, canvasFull: true }));
    fireEvent.click(await screen.findByTitle("Does the air flow evenly?"));
    expect(store.getState().queue).toMatchObject([{ text: "Does the air flow evenly?", after: true }]);
    expect(store.getState().canvasFull).toBe(false);
    expect(controller).toBeTruthy();
  });

  it("says who chose what the answer rests on, and what came of trying it otherwise", async () => {
    open(plate());
    fireEvent.click(screen.getByText("Assumptions"));
    const chosen = (await screen.findByText("Chosen by the agent")).closest("section")!;
    expect(chosen.textContent).toContain("The metal conducts 205 W/m·K.");
    expect(chosen.textContent).toContain("9 °C hotter at half");
    const left = screen.getByText("Taken for granted").closest("section")!;
    expect(left.textContent).toContain("Not tested");
    expect(screen.queryByText("Given by you")).toBeNull();
  });

  it("asks for all that is not tested at once, with what is, for one ranking", async () => {
    const [tested, left] = plate().assumptions;
    const { controller, store } = open(plate({ assumptions: [tested, left, { ...left, id: "A3", what: "Air at 25 °C." }] }));
    const written = vi.spyOn(controller, "ask").mockImplementation(() => {});
    fireEvent.click(screen.getByText("Assumptions"));
    fireEvent.click(await screen.findByText("Test the rest"));
    const asked = String(written.mock.lastCall![0]);
    expect(asked).toMatch(/rank them:\n- No radiation\n- Air at 25 °C\n\nThese are tested already/);
    expect(asked).toMatch(/\n- The metal conducts 205 W\/m·K: 9 °C hotter at half$/);
    act(() => store.getState().setStudy({ study: plate({ assumptions: [left, { ...left, id: "A3" }] }) }));
    fireEvent.click(screen.getByText("Test them all"));
    expect(written.mock.lastCall![0]).not.toContain("tested already");
    act(() => store.getState().setStudy({ study: plate() }));
    expect(screen.queryByText(/^Test /)).toBeNull();
  });

  it("offers to look for what the chat does not name, also where it names nothing", async () => {
    const { controller } = open(plate({ assumptions: [] }));
    const written = vi.spyOn(controller, "ask").mockImplementation(() => {});
    fireEvent.click(screen.getByText("Assumptions"));
    expect(await screen.findByText(/names none/)).toBeTruthy();
    fireEvent.click(screen.getByText("Look for more"));
    expect(written).toHaveBeenLastCalledWith(expect.stringContaining("nobody has mentioned"));
  });

  it("folds the questions of a long study to their answers", async () => {
    const many = Array.from({ length: 30 }, (_, i) => tried(`t${i}`, i ? "dropped" : "kept"));
    look(plate({ parts: [{ ...plate().parts[0], tries: many }] }));
    await screen.findByText("Which layout is coolest?");
    expect(screen.queryByText("Try t0")).toBeNull();
    expect(screen.getByText("The taper is.")).toBeTruthy();
    fireEvent.click(screen.getAllByText("30 tried").at(-1)!);
    expect(screen.getByText("Try t29")).toBeTruthy();
    fireEvent.click(screen.getByText("Which layout is coolest?"));
    expect(screen.queryByText("Try t0")).toBeNull();
  });

  it("is a tree of cards where there is room, each with what tells most until it is opened", async () => {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1200);
    const many = Array.from({ length: 9 }, (_, i) => tried(`t${i}`, i === 7 ? "kept" : "dropped", null, { values: [i, i] }));
    const [part] = plate().parts;
    const measures = [...part.measures, { name: "Mass", unit: "g", better: null }];
    const { container } = look(plate({ parts: [{ ...part, measures, tries: many }, asked("2", ["x"], "t8")] }));
    await screen.findByText("Question 2");
    expect(container.querySelector(".study-tree.wide .study-led")!.textContent).toContain("Question 2");
    const names = () => [...container.querySelectorAll("[data-try]")].map((row) => (row as HTMLElement).dataset.try).join(" ");
    expect(names()).toBe("t0 t1 t2 t3 t7 t8 x");
    // The coolest first, and what was kept or led on however hot.
    const sort = () => fireEvent.click(screen.getByTitle("Sort by Peak (°C)"));
    sort();
    sort();
    expect(screen.getByRole("button", { name: "Peak (°C) ↓" })).toBeTruthy();
    expect(names()).toBe("t8 t7 t6 t5 t4 t3 x");
    sort();
    // One number to a row, and all of them once it is opened.
    const columns = () => container.querySelector(".study-cols")!.textContent;
    expect(columns()).toBe("Peak (°C)");
    fireEvent.click(screen.getByText("3 more"));
    expect(names()).toBe("t0 t1 t2 t3 t4 t5 t6 t7 t8 x");
    expect(columns()).toBe("Peak (°C)Mass (g)");
  });

  it("shows on a card the first number that tells its tries apart", async () => {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1200);
    const [part] = plate().parts;
    const measures: Question["measures"] = [...part.measures, { name: "Mass", unit: "g", better: "lower" }];
    const tries = [15, 12].map((mass, i) => tried("ab"[i], "shown", null, { values: [175, mass] }));
    const { container } = look(plate({ parts: [{ ...part, measures, tries }, asked("2", ["x"], "a")] }));
    await screen.findByText("Question 2");
    const table = () => [...container.querySelectorAll(".study-cols > *, .study-value")].map((cell) => cell.textContent);
    expect(table()).toEqual(["Mass (g)", "Mass (g) 15", "Mass (g) 12"]);
    fireEvent.click(screen.getByTitle("Sort by Mass (g)"));
    expect(table()).toEqual(["Mass (g) ↑", "Mass (g) 12", "Mass (g) 15"]);
  });

  it.each([
    ["a", "b", [50, 90]],
    ["b", "a", [10, 50]],
    ["b", "1", [10, 10]],
  ])("starts a line at the try that led on, or at the question where lines would cross: %s, %s", async (second, third, starts) => {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1200);
    // Cards 300 wide with 100 between them: the question at a height of 10, its tries at 50 and 90.
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      const card = this.closest(".study-part");
      const left = card ? 400 * [...document.querySelectorAll(".study-part")].indexOf(card) : 0;
      const row = card ? [...card.querySelectorAll("[data-try]")].indexOf(this) : -1;
      return { left, right: left + 300, top: card ? 10 + 40 * (row + 1) : 0, height: 0 } as DOMRect;
    });
    const { container } = look(plate({ parts: [asked("1", ["a", "b"]), asked("2", ["c"], second), asked("3", ["d"], third)] }));
    await screen.findByText("Question 3");
    const lines = container.querySelector(".study-wires path")!.getAttribute("d")!;
    expect([...lines.matchAll(/M300 (\d+)/g)].map((found) => Number(found[1])).reverse()).toEqual(starts);
  });
});
