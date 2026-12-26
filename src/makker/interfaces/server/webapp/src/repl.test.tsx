// What ran in a REPL: read from the chat's calls, and shown in the side panel.

import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type JobInfo } from "./api";
import { Canvas } from "./components/Canvas";
import { SessionPanel } from "./components/SessionPanel";
import type { ServerMessage } from "./protocol";
import { doneBy, replHistory } from "./repl";
import { groupSteps, type ToolStep } from "./steps";
import type { SessionStore, ThreadItem } from "./store";
import { renderWithStore } from "./test/util";

const call = (name: string, args: Record<string, unknown>, extra: Partial<ToolStep> = {}): ToolStep => ({
  kind: "tool",
  id: `${name}-${JSON.stringify(args)}`,
  toolCallId: `${name}-${JSON.stringify(args)}`,
  name,
  args,
  status: "done",
  output: "",
  ...extra,
});
const julia = (code: string, extra: Partial<ToolStep> = {}) => call("run_julia", { code }, extra);
const fresh = (name: string | null, at = 0): ThreadItem => ({ kind: "repl-start", id: `new-${name}`, name, at });
const still = (job: string, printed = "", tool = "run_julia") =>
  `Still running after 2 min 0 s (${job}: ${tool}).${printed && `\n\nOutput so far:\n${printed}`}` +
  "\n\nThe code keeps running in the session and other calls to this REPL wait their turn. " +
  "`wait_job` waits for its result; `stop_job` interrupts it.";

/** The history in short: `code → output (how it stands)`, and `---` for a new start. */
const read = (items: ThreadItem[], name = "Julia") =>
  replHistory(items, name).map((entry) =>
    entry.kind === "repl-start" ? "---" : `${entry.step.args?.code} → ${entry.output} (${entry.status})`,
  );

describe("what ran in a REPL", () => {
  const long = julia("simulate()", { output: still("eval-1", "step 1"), startedAt: 1000, endedAt: 121000 });

  it("is each call's code and output, of that REPL alone", () => {
    const items = [
      julia("1 + 1", { output: "2" }),
      call("run_python", { code: "2 * 3" }, { output: "6" }),
      call("read_file", { file_path: "a.jl" }, { output: "x" }),
      call("plot_julia", { code: "lines(1:3)" }, { output: "ERROR: no such thing", status: "error" }),
    ];
    expect(read(items)).toEqual(["1 + 1 → 2 (done)", "lines(1:3) → ERROR: no such thing (error)"]);
    expect(read(items, "Python")).toEqual(["2 * 3 → 6 (done)"]);
  });

  it("leaves out a call still being written, and one that was declined", () => {
    const written = { ...julia(""), args: null, status: "running" as const };
    expect(read([written, julia("rm()", { status: "rejected" })])).toEqual([]);
  });

  it("joins a call that became a job to the result a later call collected", () => {
    expect(read([long])).toEqual(["simulate() → step 1 (running)"]);
    const again = call("wait_job", { job_id: "eval-1" }, { output: still("eval-1", "step 1\nstep 2") });
    expect(read([long, again])).toEqual(["simulate() → step 1\nstep 2 (running)"]);
    const ended = call("wait_job", {}, { id: "w2", output: "step 1\nstep 2\nstep 3", endedAt: 200000 });
    expect(read([long, again, ended])).toEqual(["simulate() → step 1\nstep 2\nstep 3 (done)"]);
    expect(replHistory([long, again, ended], "Julia")[0]).toMatchObject({ endedAt: 200000, job: undefined });
  });

  it("joins the call that ended of two, where the other still runs", () => {
    const second = julia("next()", { output: still("eval-2") });
    const waited = call("wait_job", {}, { output: `42\n\n${still("eval-2", "on it")}` });
    expect(read([long, second, waited])).toEqual(["simulate() → 42 (done)", "next() → on it (running)"]);
  });

  it("says how a long call failed or was stopped", () => {
    const after = (step: ToolStep) => read([long, step]);
    expect(after(call("wait_job", {}, { output: "ERROR: diverged", status: "error" }))).toEqual([
      "simulate() → ERROR: diverged (error)",
    ]);
    expect(after(call("wait_job", {}, { status: "stopped" }))).toEqual(["simulate() → step 1 (stopped)"]);
    const wait = { status: "stopped", output: "step 8\nstep 9" } as const;
    expect(after(call("wait_job", { job_id: "eval-1" }, wait))).toEqual([
      "simulate() → step 1\n…\nstep 8\nstep 9 (stopped)",
    ]);
    // A wait for every job shows the output of any of them.
    expect(after(call("wait_job", {}, wait))).toEqual(["simulate() → step 1 (stopped)"]);
    const gone = "ERROR: there is no job `eval-1`. `list_jobs` shows the jobs.";
    expect(after(call("wait_job", { job_id: "eval-1" }, { output: gone, status: "error" }))).toEqual([
      "simulate() → step 1 (stopped)",
    ]);
    const kept =
      "Interrupted eval-1 (run_julia) after 3 min 0 s. Variables and loaded packages are intact." +
      "\n\nOutput before the interrupt:\nstep 1\nstep 2";
    expect(after(call("stop_job", { job_id: "eval-1" }, { output: kept }))).toEqual([
      "simulate() → step 1\nstep 2 (stopped)",
    ]);
  });

  it("marks where it began anew, once, and only after something ran", () => {
    expect(read([fresh("Julia"), julia("a"), fresh("Python"), julia("b")])).toEqual(["a →  (done)", "b →  (done)"]);
    // By name, or every one of them in a chat opened again from disk.
    for (const again of [fresh("Julia"), fresh(null)]) {
      expect(read([julia("a"), again, fresh("Julia"), julia("b")])).toEqual(["a →  (done)", "---", "b →  (done)"]);
    }
  });

  it("leaves out what a reply says to the agent", () => {
    const figure = "[figure saved at out/a.png: the user has it small beside this step]";
    const hint = "\n\n[harness] Run `Pkg.update()` and retry.";
    const output = (text: string) => read([julia("a", { output: text })])[0];
    expect(output(`1\n${figure}\n${figure}${hint}${hint}`)).toBe("a → 1 (done)");
    expect(output(figure)).toBe("a →  (done)");
    expect(output("[figure 1]\n[harness] x\n2")).toBe("a → [figure 1]\n[harness] x\n2 (done)");
    const lost = "\n\n[harness] Julia was restarted, since a call that was stopped would not end. It is gone.";
    expect(output(`1${lost}`)).toBe("a → 1 (done)");
  });

  it("ends a long call where the REPL began anew, whose jobs count from one again", () => {
    const other = julia("other()", { output: still("eval-1", "new") });
    const waited = call("wait_job", { job_id: "eval-1" }, { output: "7" });
    expect(read([long, fresh(null), other, waited])).toEqual([
      "simulate() → step 1 (stopped)",
      "---",
      "other() → 7 (done)",
    ]);
  });

  it("is the agent's own, or that of one subagent, never both", () => {
    const task = (id: string) => call("task", { description: `Case ${id}` }, { id, toolCallId: id });
    const items = [julia("x = 1", { output: "1" }), task("a"), task("b"), julia("x", { output: "1" })];
    const subagents = { a: [julia("x = 2", { task: "a", output: "2" })], b: [julia("x = 3", { task: "b" })] };
    expect(read(doneBy({ items, subagents }))).toEqual(["x = 1 → 1 (done)", "x → 1 (done)"]);
    expect(read(doneBy({ items, subagents }, "a"))).toEqual(["x = 2 → 2 (done)"]);
    expect(read(doneBy({ items, subagents }, "c"))).toEqual([]);
  });

  it("joins a call a subagent left running to the result the agent collected", () => {
    const task = call("task", { description: "Case a" }, { id: "a", toolCallId: "a" });
    const own = julia("mine()", { output: still("eval-2") });
    const waited = call("wait_job", { job_id: "eval-1" }, { output: "42" });
    const subagents = { a: [long] };
    const items = [own, task, waited];
    expect(read(doneBy({ items, subagents }, "a"))).toEqual(["simulate() → 42 (done)"]);
    expect(read(doneBy({ items, subagents }))).toEqual(["mine() →  (running)"]);
    // In a chat opened again the jobs count from one: that is another call's result.
    const later = [task, fresh(null), julia("other()", { output: still("eval-1") }), waited];
    expect(read(doneBy({ items: later, subagents }, "a"))).toEqual(["simulate() → step 1 (running)"]);
  });
});

describe("a REPL in the side panel", () => {
  afterEach(() => vi.restoreAllMocks());

  let state: () => SessionStore;
  const send = (...messages: ServerMessage[]) =>
    act(() => messages.forEach((message) => state().handle(message)));
  const ran = (event: string, extra: Record<string, unknown> = {}, name = "run_julia") =>
    ({ type: "tool", event, name, label: name, tool_call_id: "c1", ...extra }) as unknown as ServerMessage;
  const calls = () => [...document.querySelectorAll<HTMLElement>(".repl-call")];
  const job = (stands: string): JobInfo =>
    ({ id: "eval-1", kind: "eval", title: "run_julia", state: stands, elapsed: "2 min", cores: 1, repl: "Julia" }) as JobInfo;

  function page() {
    const { store } = renderWithStore(
      <>
        <SessionPanel />
        <Canvas />
      </>,
    );
    state = () => store.getState();
    const repls = ["Julia", "Python"].map((name) => ({ name, environment: null, running: name === "Julia" }));
    act(() => {
      store.setState({ panelOpen: true, sessionId: "s1", plugins: { plugins: [], problems: [], repls } as never });
      state().startTurn("Run the case");
    });
  }

  it("opens from its row, with what ran there as it prints", () => {
    page();
    send(ran("started", { args: { code: "simulate()", description: "Run the base case" } }));
    fireEvent.click(screen.getByRole("button", { name: /^Julia/ }));
    expect(state().activeView).toBe("repl:Julia");
    expect(calls()).toHaveLength(1);
    expect(calls()[0].textContent).toContain("Run the base case");
    expect(calls()[0].querySelector(".spinner")).toBeTruthy();
    send(ran("delta", { content: "step 1" }));
    expect(calls()[0].querySelector(".tool-output")?.textContent).toBe("step 1");
    send(ran("error", { content: "ERROR: diverged" }));
    expect(calls()[0].textContent).toContain("Failed");
    expect(calls()[0].querySelector(".spinner")).toBeNull();
  });

  it("marks where Julia began anew, live and in a chat opened again, and not in the thread", () => {
    page();
    act(() => state().openRepl("Julia"));
    const first = ran("started", { args: { code: "x = 1" } });
    const marks = () => screen.queryAllByText("New Julia session: the variables above are gone");
    send(first, ran("finished", { content: "1" }));
    expect(marks()).toHaveLength(0);
    act(() => state().setConfig({ working: true }));
    send({ type: "repl_start", name: "Julia" });
    expect(marks()).toHaveLength(1);
    // Nobody waits for it: a turn goes on.
    expect(state().working).toBe(true);
    const steps = groupSteps(state().items).at(-1);
    expect(steps).toMatchObject({ kind: "group", steps: [{ toolCallId: "c1" }] });

    const messages = [ran("requested", { args: { code: "x = 1" }, at: 5 }), { type: "repl_start", name: null, at: 9 }];
    send({ type: "snapshot", messages, turn: [], busy: false, model: null } as unknown as ServerMessage);
    act(() => state().openRepl("Julia"));
    expect(calls()).toHaveLength(1);
    expect(marks()).toHaveLength(1);
  });

  it("shows a subagent's own from the subagent's view, beside the agent's", () => {
    page();
    const by = (message: ServerMessage) => ({ type: "subagent", task: "t1", message }) as ServerMessage;
    const args = { description: "Case a\nRun it." };
    send(
      ran("started", { args: { code: "x = 1" } }),
      ran("finished", { content: "1" }),
      { ...ran("started", { args }, "task"), tool_call_id: "t1" } as ServerMessage,
      by({ ...ran("started", { args: { code: "x = 2" } }) }),
    );
    act(() => state().openRepl("Julia"));
    expect(calls().map((each) => each.querySelector("code")?.textContent)).toEqual(["x = 1"]);
    // Its row in the overview says nothing of a subagent's.
    expect(screen.getByTitle("Show what ran in Julia").textContent).toBe("JuliaRunning");
    act(() => {
      state().removeView("repl:Julia");
      state().openSubagent("t1");
    });
    fireEvent.click(screen.getByTitle("Show what ran in this subagent's Julia"));
    expect(state().views[state().activeView!]).toMatchObject({ title: "Julia: Case a", task: "t1", repl: "Julia" });
    expect(calls().map((each) => each.querySelector("code")?.textContent)).toEqual(["x = 2"]);
    expect(calls()[0].querySelector(".spinner")).toBeTruthy();
    // Started again by itself, it says so there, and not in the agent's.
    send(by(ran("finished", { content: "2" })), by({ type: "repl_start", name: "Julia" }));
    expect(screen.getAllByText(/^New Julia session/)).toHaveLength(1);
    expect(replHistory(state().items, "Julia")).toHaveLength(1);
  });

  it("says so where nothing has run", () => {
    page();
    fireEvent.click(screen.getByRole("button", { name: /^Python/ }));
    expect(screen.getByText("Nothing has run in Python yet.")).toBeTruthy();
    // It is this page's own, with no address to read again or open in a window.
    expect(screen.queryByTitle("Back to this view")).toBeNull();
    expect(screen.queryByTitle("Open in its own window")).toBeNull();
  });

  it("follows a long call by its job, until its result is in", async () => {
    page();
    const read = vi.spyOn(api, "job").mockResolvedValue({ ...job("running"), output: "step 1\nstep 9" } as never);
    act(() => state().openRepl("Julia"));
    send(ran("started", { args: { code: "simulate()" } }), ran("finished", { content: still("eval-1", "step 1") }));
    const shown = () => calls()[0].querySelector(".tool-output")?.textContent;
    expect(shown()).toBe("step 1");
    act(() => state().setConfig({ jobs: { enabled: true, jobs: [job("running")] } }));
    await waitFor(() => expect(shown()).toBe("step 1\nstep 9"));
    expect(read).toHaveBeenCalledWith("s1", "eval-1");
    expect(calls()[0].querySelector(".spinner")).toBeTruthy();
    // Its job is off the list a moment before its result is in: nothing goes back.
    act(() => state().setConfig({ jobs: { enabled: true, jobs: [] } }));
    expect(shown()).toBe("step 1\nstep 9");
    expect(calls()[0].querySelector(".spinner")).toBeTruthy();
    send(ran("started", { tool_call_id: "c2", args: { job_id: "eval-1" } }, "wait_job"));
    send(ran("finished", { tool_call_id: "c2", content: "step 1\nstep 10" }, "wait_job"));
    expect(calls()).toHaveLength(1);
    expect(shown()).toBe("step 1\nstep 10");
    expect(calls()[0].querySelector(".spinner")).toBeNull();
  });

  it("does not leave a call running whose job is gone", () => {
    page();
    act(() => state().openRepl("Julia"));
    send(ran("started", { args: { code: "simulate()" } }), ran("finished", { content: still("eval-1") }));
    act(() => state().setConfig({ busy: false, jobs: { enabled: true, jobs: [] } }));
    expect(calls()[0].textContent).toContain("Stopped");
  });
});
