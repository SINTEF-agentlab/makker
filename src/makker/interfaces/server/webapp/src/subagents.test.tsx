// The agent's subagents, from the messages the server sends to what the chat, the
// overview and the side panel show of them.

import { act, fireEvent, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { Canvas } from "./components/Canvas";
import { PanelToggle, SessionPanel } from "./components/SessionPanel";
import { Thread } from "./components/Thread";
import type { ReplayMessage, ServerMessage } from "./protocol";
import { groupSteps, openGroup, snippet, withSubagents } from "./steps";
import type { SessionStore, ThreadItem } from "./store";
import { renderWithStore } from "./test/util";

type Tool = Extract<ServerMessage, { type: "tool" }>;
type Inner = Extract<ServerMessage, { type: "subagent" }>["message"];

const tool = (event: Tool["event"], name: string, id: string, extra: Partial<Tool> = {}): Tool =>
  ({ type: "tool", event, name, label: name, tool_call_id: id, ...extra }) as Tool;
const task = (event: Tool["event"], id: string, extra: Partial<Tool> = {}) =>
  tool(event, "task", id, { label: "Subagent", ...extra });
const by = (id: string, message: Inner): Extract<ServerMessage, { type: "subagent" }> => ({
  type: "subagent",
  task: id,
  message,
});
const asked = (description: string) => ({ args: { description, subagent_type: "general-purpose" } });
const approval: ServerMessage = {
  type: "interrupt",
  interrupt_id: "i1",
  actions: [{ name: "execute", args: { command: "ls" } }],
  allowed_decisions: ["approve", "reject"],
  allowlist: [],
} as never;

let state: () => SessionStore;
const send = (...messages: ServerMessage[]) =>
  act(() => messages.forEach((message) => state().handle(message)));

/** The chat, the overview and the side panel of one session, with a turn begun. */
function page() {
  const { store, ...rest } = renderWithStore(
    <>
      <Thread />
      <PanelToggle />
      <SessionPanel />
      <Canvas />
    </>,
  );
  state = () => store.getState();
  act(() => {
    store.setState({ panelOpen: true, sessionId: "s1" });
    state().startTurn("Compare the two files");
  });
  return { store, ...rest };
}

const overview = () => within(screen.getByRole("region", { name: "Subagents" }));
const row = (name: string) => overview().getByText(name).closest(".panel-job") as HTMLElement;
const statuses = () =>
  state().items.flatMap((item) => (item.kind === "tool" ? [item.status] : []));

describe("subagents at work", () => {
  beforeEach(() => {
    page();
    send(
      task("started", "a", asked("Read the wells\nSum up wells.csv in the folder.")),
      task("started", "b", asked("- Read the rates\n- Sum up rates.csv in the folder.")),
      by("a", tool("started", "read_file", "a1", { label: "Read", args: { file_path: "/w/wells.csv" } })),
      by("b", { type: "reasoning", text: "Which columns are there?" }),
    );
  });

  it("each have a row in the overview, with what they do now", () => {
    expect(row("Read the wells").textContent).toMatch(/Read: .*wells\.csv.*Running/);
    expect(row("Read the rates").textContent).toMatch(/Working.*Running/);
  });

  it("each have a line in the chat, and their steps stay out of it", () => {
    const lines = [...document.querySelectorAll(".status .status-line")].map((line) => line.textContent);
    expect(lines).toHaveLength(2);
    expect(lines[0]).toContain("Read the wells");
    expect(lines[1]).toContain("Read the rates");
    expect(state().items.filter((item) => item.kind === "tool")).toHaveLength(2);
  });

  it("are counted on the overview's button while it is closed", () => {
    act(() => state().setConfig({ panelOpen: false }));
    const button = screen.getByRole("button", { name: "Overview" });
    expect(button.textContent).toBe("2");
    expect(button.title).toBe("Show the overview (2 subagents going)");
  });

  it("open in the side panel, which follows what they do", () => {
    fireEvent.click(overview().getByText("Read the wells"));
    expect(state().canvasOpen).toBe(true);
    const view = document.querySelector(".canvas-file") as HTMLElement;
    expect(view.textContent).toContain("Sum up wells.csv in the folder.");
    expect(view.textContent).toContain("wells.csv");

    send(
      by("a", tool("finished", "read_file", "a1", { content: "well,porosity" })),
      by("a", { type: "assistant", text: "Two wells, mean porosity 0.2." }),
      task("finished", "a", { content: "Two wells, mean porosity 0.2." }),
    );
    // Its last reply is the report: shown once.
    expect(within(view).getAllByText("Two wells, mean porosity 0.2.")).toHaveLength(1);
    expect(view.querySelector(".status")).toBeNull();
    // Opened again, it is the same tab.
    fireEvent.click(overview().getByText("Read the wells"));
    expect(state().viewOrder).toEqual(["subagent:a"]);
  });

  it("end on their own, the others going on", () => {
    send(task("finished", "a", { content: "Done." }));
    expect(row("Read the wells").textContent).toContain("Done");
    expect(row("Read the rates").textContent).toContain("Running");
    // Those at work come first.
    expect([...document.querySelectorAll(".panel-job")].map((r) => r.textContent)[0]).toContain("rates");
    send(task("error", "b", { content: "ERROR: no such file" }));
    expect(row("Read the rates").textContent).toContain("Failed");
  });

  it("wait while an approval does, and go on after it", () => {
    send(approval);
    expect(row("Read the wells").textContent).toContain("Needs approval");
    send({ type: "interrupt_resolved" });
    expect(row("Read the wells").textContent).toContain("Running");
  });

  it("stop with the turn, their steps too", () => {
    send({ type: "turn_end", text: "", cancelled: true });
    expect(statuses()).toEqual(["stopped", "stopped"]);
    expect(state().subagents.a[0]).toMatchObject({ kind: "tool", status: "stopped" });
    expect(row("Read the wells").textContent).toContain("Stopped");
    expect(document.querySelector(".status")).toBeNull();
    expect(screen.getByText("Ran 2 subagents")).toBeTruthy();
  });

  it("add the files they write to the chat's outputs", () => {
    send(
      by("a", tool("started", "write_file", "a2", { args: { file_path: "/w/summary.md", content: "x" } })),
      by("a", tool("finished", "write_file", "a2", { content: "Updated file /w/summary.md" })),
    );
    expect(within(screen.getByRole("region", { name: "Outputs" })).getByText("summary.md")).toBeTruthy();
  });
});

describe("a chat opened again", () => {
  const recorded: ReplayMessage[] = [
    { type: "user", text: "Compare the two files" },
    task("started", "a", { ...asked("Read the wells\nAll of it."), at: 1_000 }),
    by("a", tool("started", "read_file", "a1", { args: { file_path: "/w/wells.csv" }, at: 2_000 })),
    by("a", tool("finished", "read_file", "a1", { content: "well,porosity", at: 3_000 })),
    by("a", { type: "assistant", text: "Two wells." }),
    task("finished", "a", { content: "Two wells.", at: 13_000 }),
    { type: "assistant", text: "There are two wells." },
  ];

  it("shows its subagents as they ended, with what they did", () => {
    page();
    act(() => state().replay(recorded));
    expect(row("Read the wells").textContent).toContain("Done · 12s");
    expect(state().subagents.a.map((item) => item.kind)).toEqual(["tool", "assistant"]);
  });

  it("shows one the turn was stopped in as stopped", () => {
    page();
    act(() => state().replay([...recorded.slice(0, 3), by("a", tool("stopped", "read_file", "a1")), task("stopped", "a")]));
    expect(row("Read the wells").textContent).toContain("Stopped");
    fireEvent.click(overview().getByText("Read the wells"));
    expect(document.querySelector(".canvas-file")?.textContent).toContain("Stopped before it was done");
  });

  it("carries on with one that runs, timed from when it started", () => {
    page();
    const serverNow = Date.now() - 3_600_000; // the server's clock is an hour behind
    send({
      type: "snapshot",
      messages: [{ type: "user", text: "Compare the two files" }],
      busy: true,
      model: null,
      now: serverNow,
      started_at: serverNow - 60_000,
      turn: [
        task("started", "a", { ...asked("Read the wells"), at: serverNow - 50_000 }),
        by("a", tool("started", "read_file", "a1", { args: {}, at: serverNow - 20_000 })),
      ],
    });
    expect(row("Read the wells").textContent).toContain("Running · 50s");
    const inner = state().subagents.a[0] as Extract<ThreadItem, { kind: "tool" }>;
    expect(Math.round((Date.now() - (inner.startedAt ?? 0)) / 1000)).toBe(20);
  });

  it("shows none of another chat's", () => {
    page();
    act(() => state().replay(recorded));
    act(() => state().reset());
    expect(state().subagents).toEqual({});
    expect(screen.queryByRole("region", { name: "Subagents" })).toBeNull();
  });
});

describe("a subagent's step in the chat", () => {
  it("shows its task and report, and leads to its steps", () => {
    page();
    send(
      task("started", "a", asked("Read the wells\nAll of **it**.")),
      task("finished", "a", { content: "There are *two* wells." }),
      { type: "text", text: "Two." },
      { type: "turn_end", text: "Two." },
    );
    fireEvent.click(document.querySelector(".step-line") as HTMLElement);
    const detail = document.querySelector(".step-detail") as HTMLElement;
    expect(detail.querySelector(".subagent-task p")?.textContent).toBe("Read the wells");
    expect(detail.querySelector("strong")?.textContent).toBe("it");
    expect(detail.querySelector("em")?.textContent).toBe("two");
    fireEvent.click(within(detail).getByRole("button", { name: "Show its steps" }));
    expect(state().activeView).toBe("subagent:a");
  });
});

describe("the calls of a chat", () => {
  const call = (id: string, name: string, status: "running" | "done" = "done"): ThreadItem => ({
    kind: "tool", id, toolCallId: id, name, status, output: "",
  });

  it("are the subagents' too, each after the call it works for", () => {
    const items = [call("a", "task"), call("x", "read_file")];
    const did: ThreadItem[] = [{ kind: "assistant", id: "t", text: "hm" }, call("a1", "run_python")];
    expect(withSubagents(items, { a: did }).map((item) => item.id)).toEqual(["a", "a1", "x"]);
  });

  it("stay under way when a subagent shows a picture", () => {
    const picture: ThreadItem = { kind: "artifact-image", id: "p", url: "/p.png", title: "p" };
    const running = openGroup(groupSteps([call("a", "task", "running"), picture]));
    expect(running?.steps).toHaveLength(1);
    expect(openGroup(groupSteps([call("a", "task"), picture]))).toBeUndefined();
  });

  it("are named without the mark of a list", () => {
    expect(snippet("- Read the wells\n- all")).toBe("Read the wells");
    expect(snippet("-5 degrees")).toBe("-5 degrees");
  });
});
