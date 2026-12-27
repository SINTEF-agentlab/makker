import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type JobInfo, type McpServerInfo, type PluginInfo, type SkillInfo } from "./api";
import { SessionPanel } from "./components/SessionPanel";
import type { ContextReport } from "./protocol";
import type { ThreadItem } from "./store";
import { renderWithStore } from "./test/util";

const plugin = (label: string, extra: Partial<PluginInfo> = {}): PluginInfo => ({
  name: label.toLowerCase(),
  label,
  description: "",
  origin: "user",
  on: true,
  note: "",
  needs: [],
  servers: [],
  ...extra,
});

const server = (name: string, state: string, tools: string[] = []) =>
  ({ name, enabled: true, state, tools }) as McpServerInfo;

const skill = (name: string, extra: Partial<SkillInfo> = {}) =>
  ({
    name,
    enabled: true,
    error: null,
    replaced_by: null,
    source: "Built-in",
    description: `What ${name} is for`,
    path: `/skills/${name}/SKILL.md`,
    ...extra,
  }) as SkillInfo;

const report: ContextReport = {
  meter: { window: 200000, used: 52000, compact_at: 160000, model: "openai:x" },
  breakdown: [
    { key: "system", label: "System prompt", tokens: 12000 },
    { key: "memory", label: "Memory", tokens: 0 },
    { key: "tool_results", label: "Tool results", tokens: 40000 },
  ],
  largest: [],
  moved: { results: 0, compactions: 0 },
} as never;

function panel() {
  const rendered = renderWithStore(<SessionPanel />);
  const read = vi.spyOn(rendered.controller, "refreshContext").mockImplementation(async () => {
    rendered.store.getState().setContextView({ report });
  });
  act(() =>
    rendered.store.setState({
      panelOpen: true,
      sessionId: "s1",
      projects: [{ path: "/work/here", name: "here", launch: true }],
      project: "/work/here",
      context: { window: 200000, used: 52000, compact_at: 160000 },
      plugins: {
        plugins: [
          plugin("FlowSim"),
          plugin("Tides", {
            needs: [
              {
                what: "tidetool",
                ready: false,
                optional: false,
                detail: "not on PATH; set its path with `makker plugins set tidetool <path>`",
              },
            ],
          }),
          plugin("Currents", { on: false }),
        ],
        problems: [],
        repls: [
          { name: "Julia", environment: null, running: true },
          { name: "Python", environment: null, running: false },
        ],
      },
      mcp: {
        servers: [
          server("charts", "connected", ["draw", "read"]),
          server("tides", "failed"),
          { ...server("old", "off"), enabled: false },
        ],
        off: false,
        problem: null,
        files: { user: "", project: "" },
      },
      skills: {
        folders: [],
        skills: [skill("a"), skill("b"), skill("c", { enabled: false }), skill("d", { error: "bad" })],
      },
    }),
  );
  return { ...rendered, read };
}

const part = (name: string) => screen.getByRole("region", { name });
const tool = (name: string, args: Record<string, unknown>, id = name): ThreadItem => ({
  kind: "tool",
  id,
  toolCallId: id,
  name,
  args,
  status: "done",
  output: "",
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the overview", () => {
  it("is not there until it is opened", () => {
    const { container } = renderWithStore(<SessionPanel />);
    expect(container.firstChild).toBeNull();
  });

  it("says what the chat works in and with, a line each", () => {
    panel();
    const environment = within(part("Environment"));
    expect(environment.getByText("here")).toBeTruthy();
    expect(part("Environment").textContent).toContain("/work/here");
    // The plugins that are on, and what one of them still needs, by name.
    expect(environment.getByText("FlowSim, Tides")).toBeTruthy();
    expect(environment.getByText("Tides needs tidetool").className).toContain("warn");
    expect(environment.getByText("Tides needs tidetool").closest("button")?.title).toBe(
      "tidetool: not on PATH; set its path with makker plugins set tidetool <path>",
    );
    // Each REPL and its state; the servers that are on, and which did not connect.
    expect(environment.getByText("Running")).toBeTruthy();
    expect(environment.getByText("Not started")).toBeTruthy();
    expect(environment.getByText("2 MCP servers")).toBeTruthy();
    expect(environment.getByText("1 failed").className).toContain("warn");
  });

  it("names what a plugin lacks in short, the packages counted", () => {
    const { store } = panel();
    const need = (what: string, kind: string) => ({ what, ready: false, optional: false, detail: "", kind });
    act(() =>
      store.setState({
        plugins: {
          plugins: [
            plugin("Flow", {
              needs: [need("flow", "program"), need("Python package resdata", "package"), need("Julia package Jutul", "package")],
            }),
            plugin("Fit", { needs: [need("Python package scipy", "package")] }),
          ],
          problems: [],
          repls: [],
        },
      }),
    );
    expect(part("Environment").textContent).toContain("Flow needs flow and 2 packages; Fit needs Python package scipy");
  });

  it("shows a REPL's environment only when it is not the project's", () => {
    const { store } = panel();
    expect(part("Environment").textContent).not.toContain("/work/study");
    act(() =>
      store.setState({
        plugins: {
          plugins: [],
          problems: [],
          repls: [{ name: "Julia", environment: "/work/study", running: true }],
        },
      }),
    );
    expect(part("Environment").textContent).toContain("Julia/work/study");
    expect(within(part("Environment")).getByText("No plugins")).toBeTruthy();
  });

  it("leads each row to where its thing is", () => {
    const { controller, store } = panel();
    const plugins = vi.spyOn(controller.setup, "openPlugins").mockImplementation(() => {});
    const mcp = vi.spyOn(controller.setup, "openMcp").mockImplementation(() => {});
    const skills = vi.spyOn(controller.setup, "openSkills").mockImplementation(() => {});
    fireEvent.click(within(part("Environment")).getByRole("button", { name: /FlowSim/ }));
    expect(plugins).toHaveBeenCalled();
    fireEvent.click(within(part("Environment")).getByRole("button", { name: /2 MCP servers/ }));
    expect(mcp).toHaveBeenCalled();
    fireEvent.click(within(part("Skills used")).getByRole("button", { name: /available/ }));
    expect(skills).toHaveBeenCalled();
    fireEvent.click(within(part("Environment")).getByRole("button", { name: /here/ }));
    expect(store.getState().canvasOpen).toBe(true);
  });

  it("splits the context into its parts, read at each model call", () => {
    const { controller, store, read } = panel();
    const context = part("Context");
    expect(read).toHaveBeenCalledWith(true);
    expect(context.textContent).toContain("26% of 200k");
    // The parts that hold something, each with its colour and its figure.
    expect(context.querySelector(".ctx-swatch.part-tool_results")).toBeTruthy();
    expect(context.textContent).toContain("Tool results40k");
    expect(context.textContent).not.toContain("Memory");
    expect(context.textContent).toContain("Auto-compacts in 108k");
    const compact = vi.spyOn(controller, "compact").mockImplementation(() => {});
    fireEvent.click(within(context).getByRole("button", { name: "Compact" }));
    expect(compact).toHaveBeenCalled();
    act(() => store.setState({ context: { window: 200000, used: 60000, compact_at: 160000 } }));
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("opens the parts of the context that can be looked into", () => {
    const { controller, store } = panel();
    const memory = vi.spyOn(controller, "memory").mockImplementation(() => {});
    act(() =>
      store.getState().setContextView({
        report: {
          ...report,
          breakdown: [...report.breakdown.filter((p) => p.key !== "memory"), { key: "memory", label: "Memory", tokens: 800 }],
          largest: [{ label: "read_file deck.DATA", tokens: 30000 }],
        },
      }),
    );
    const context = within(part("Context"));
    // The tool results open to the largest of them, as in the context view.
    expect(context.queryByText("read_file deck.DATA")).toBeNull();
    fireEvent.click(context.getByRole("button", { name: "Tool results" }));
    expect(context.getByText("read_file deck.DATA")).toBeTruthy();
    fireEvent.click(context.getByRole("button", { name: "Memory" }));
    expect(memory).toHaveBeenCalled();
    expect(context.queryByRole("button", { name: "System prompt" })).toBeNull();
  });

  it("says when no model has been called, with nothing to compact", () => {
    const { store } = panel();
    act(() =>
      store.setState({
        context: { window: 200000, used: null, compact_at: 160000 },
        contextView: { open: false, report: null },
      }),
    );
    expect(part("Context").textContent).toContain("No model calls yet");
    expect(within(part("Context")).queryByRole("button", { name: "Compact" })).toBeNull();
  });

  it("opens the transcript beside the chat, and downloads it", () => {
    const { controller, store } = panel();
    const download = vi.spyOn(controller, "downloadChat").mockImplementation(() => {});
    fireEvent.click(within(part("Outputs")).getByRole("button", { name: "Transcript" }));
    const view = Object.values(store.getState().views).find((v) => v.title === "Transcript");
    expect(view?.url).toContain("/sessions/s1/transcript?view=1");
    // Not a card in the conversation: it is read beside it.
    expect(store.getState().items.some((i) => i.kind === "viz-chip")).toBe(false);
    fireEvent.click(within(part("Outputs")).getByRole("button", { name: "Download the chat" }));
    expect(download).toHaveBeenCalled();
  });

  it("lists what the chat made, newest first, each thing once", () => {
    const { store } = panel();
    act(() =>
      store.setState({
        items: [
          { kind: "viz-chip", id: "v1", viewId: "slot:rate", title: "Oil rate", viewKind: "plot" },
          tool("run_python", {}, "call-1"),
          tool("write_file", { file_path: "/work/here/notes.md" }),
          {
            kind: "assistant",
            id: "a1",
            text: "See [the notes](notes.md) and ![fit](out/artifacts/fit-1a2b.png).",
          },
          { kind: "artifact-file", id: "f1", url: "/sessions/s1/artifacts/table.csv", caption: "Table" },
          { kind: "viz-chip", id: "v2", viewId: "slot:rate", title: "Oil rate", viewKind: "plot" },
        ],
        pictures: [{ url: "/sessions/s1/artifacts/fit-1a2b.png", title: "Damped fit", toolCallId: "call-1" }],
      }),
    );
    const names = [...part("Outputs").querySelectorAll(".panel-name")].map((n) => n.textContent);
    expect(names).toEqual(["Transcript", "Oil rate", "Table", "Damped fit", "notes.md"]);
  });

  it("opens the memory beside the chat, as no output of it", () => {
    const { controller, store } = panel();
    act(() => controller.memory());
    const view = Object.values(store.getState().views).find((v) => v.title === "Workspace memory");
    expect(view?.url).toContain("/sessions/s1/memory");
    expect(store.getState().items.some((i) => i.kind === "viz-chip")).toBe(false);
    const names = [...part("Outputs").querySelectorAll(".panel-name")].map((n) => n.textContent);
    expect(names).toEqual(["Transcript"]);
  });

  it("lists a Windows file once, however its path was spelled", () => {
    const { store } = panel();
    act(() =>
      store.setState({
        items: [
          tool("write_file", { file_path: "c:/work/notes.md" }, "w1"),
          tool("edit_file", { file_path: "C:\\work\\notes.md" }, "w2"),
        ],
      }),
    );
    const names = [...part("Outputs").querySelectorAll(".panel-name")].map((n) => n.textContent);
    expect(names).toEqual(["Transcript", "notes.md"]);
  });

  it("keeps the older outputs until asked for them", () => {
    const { store } = panel();
    const items: ThreadItem[] = Array.from({ length: 7 }, (_, i) => ({
      kind: "artifact-file",
      id: `f${i}`,
      url: `/sessions/s1/artifacts/t${i}.csv`,
      caption: `Table ${i}`,
    }));
    act(() => store.setState({ items }));
    const outputs = within(part("Outputs"));
    expect(outputs.queryByText("Table 1")).toBeNull();
    fireEvent.click(outputs.getByRole("button", { name: "2 more" }));
    expect(outputs.getByText("Table 1")).toBeTruthy();
  });

  it("names the skills the agent read or the user called up, in the order used", () => {
    const { store } = panel();
    expect(part("Skills used").textContent).toContain("None yet · 2 available");
    act(() =>
      store.setState({
        items: [
          { kind: "user", id: "u1", text: "/b with this deck" },
          tool("read_file", { file_path: "/skills/a/SKILL.md" }),
          tool("read_file", { file_path: "/skills/b/reference.md" }, "r2"),
          tool("read_file", { file_path: "/skills/d/SKILL.md" }, "r3"),
          tool("read_file", { file_path: "/work/here/a.txt" }, "r4"),
        ],
      }),
    );
    const names = [...part("Skills used").querySelectorAll(".panel-name")].map((n) => n.textContent);
    expect(names).toEqual(["b", "a"]);
    expect(part("Skills used").textContent).toContain("2 available");
    expect(part("Skills used").textContent).not.toContain("None yet");
    // A skill opens its file beside the chat.
    fireEvent.click(within(part("Skills used")).getByRole("button", { name: "b" }));
    const view = Object.values(store.getState().views).find((v) => v.title === "b");
    expect(view?.url).toBe("/sessions/s1/file?path=%2Fskills%2Fb%2FSKILL.md");
  });

  it("says what a REPL is at while it gets ready", () => {
    vi.useFakeTimers();
    try {
      const { store } = panel();
      const row = (name: string) =>
        within(part("Environment")).getByText(name).closest(".panel-row") as HTMLElement;
      const setup = {
        name: "Python", task: null, at: 1, startedAt: Date.now(), status: "running" as const,
        step: "Installing Python packages", done: 0, total: 0, log: "",
      };
      act(() => store.setState({ setups: [setup, { ...setup, name: "Julia", task: "t1" }] }));
      expect(row("Python").textContent).toBe("PythonInstalling Python packagesStarting");
      expect(row("Julia").textContent).toBe("JuliaRunning"); // a subagent's own is not the agent's
      act(() => void vi.advanceTimersByTime(65_000));
      expect(row("Python").textContent).toBe("PythonInstalling Python packages1:05");

      // A plugin's packages compile, and Julia starts meanwhile: the newest shows until it has.
      const compiling = { ...setup, name: "Julia", step: "Compiling Julia packages", done: 132, total: 341 };
      const starting = { ...compiling, at: 2, step: "Starting Julia", total: 0 };
      act(() => store.setState({ setups: [compiling, starting] }));
      expect(row("Julia").textContent).toBe("JuliaStarting Julia1:05");
      act(() => store.setState({ setups: [compiling, { ...starting, status: "done" as const }] }));
      expect(row("Julia").textContent).toBe("JuliaCompiling Julia packages132 of 341");
      expect(within(row("Julia")).queryByRole("button", { name: "Restart Julia" })).toBeNull();
      fireEvent.click(within(row("Julia")).getByRole("button"));
      expect(store.getState().activeView).toBe("repl:Julia");
    } finally {
      vi.useRealTimers();
    }
  });

  it("restarts a running REPL between turns", () => {
    const { controller, store } = panel();
    const restart = vi.spyOn(controller, "restartRepl").mockImplementation(() => {});
    const environment = within(part("Environment"));
    expect(environment.queryByRole("button", { name: "Restart Python" })).toBeNull();
    fireEvent.click(environment.getByRole("button", { name: "Restart Julia" }));
    expect(restart).toHaveBeenCalledWith("Julia");
    act(() => store.setState({ busy: true }));
    const button = environment.getByRole("button", { name: "Restart Julia" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });

  it("restarts no REPL while a call of it runs on as a job", () => {
    const { store } = panel();
    const job = (id: string, title: string, state: string): JobInfo =>
      ({ id, kind: "eval", title, command: null, state, elapsed: "", cores: 1, repl: "Julia" }) as JobInfo;
    act(() => store.setState({ jobs: { enabled: true, jobs: [job("eval-1", "run_julia", "running")] } }));
    const button = within(part("Environment")).getByRole("button", { name: "Restart Julia" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toContain("eval-1");
    act(() => store.setState({ jobs: { enabled: true, jobs: [job("eval-1", "run_julia", "done")] } }));
    expect(button.disabled).toBe(false);
  });

  it("starts over in another chat: no job opened, no list shown in full", async () => {
    const { store } = panel();
    vi.spyOn(api, "job").mockResolvedValue({ output: "step 3" } as never);
    const jobs = {
      enabled: true,
      jobs: [{ id: "eval-1", kind: "eval", title: "run_julia", command: null, state: "running", elapsed: "", cores: 1 } as JobInfo],
    };
    act(() => store.setState({ jobs }));
    const row = () => within(part("Jobs")).getByRole("button", { name: /run_julia/ });
    fireEvent.click(row());
    expect(row().getAttribute("aria-expanded")).toBe("true");
    act(() => store.setState({ sessionId: "s2", jobs }));
    expect(row().getAttribute("aria-expanded")).toBe("false");
  });

  it("lists two pictures of one name in two folders as two, and a shown one as the file it shows", () => {
    const { store } = panel();
    act(() =>
      store.setState({
        items: [
          {
            kind: "artifact-image",
            id: "s1",
            url: "/sessions/s1/artifacts/saturation-1a2b3c4d.png",
            title: "Saturation, case B",
            source: "/work/here/case_b/saturation.png",
          },
          {
            kind: "assistant",
            id: "a1",
            text: "![A](case_a/saturation.png) ![B](case_b/saturation.png)",
          },
        ],
      }),
    );
    const outputs = [...part("Outputs").querySelectorAll(".panel-row-main")].map((row) => [
      row.querySelector(".panel-name")?.textContent,
      row.getAttribute("title"),
    ]);
    expect(outputs).toEqual([
      ["Transcript", "Read the conversation beside the chat"],
      ["Saturation, case B", "Saturation, case B"],
      ["saturation.png", "case_a/saturation.png"],
    ]);
  });

  it("takes no output from code in a reply, nor from a write that did not run", () => {
    const { store } = panel();
    act(() =>
      store.setState({
        items: [
          { ...tool("write_file", { file_path: "declined.md" }, "w1"), status: "rejected" } as ThreadItem,
          { ...tool("write_file", { file_path: "failed.md" }, "w2"), status: "error" } as ThreadItem,
          { ...tool("edit_file", { file_path: "waiting.md" }, "w3"), status: "running" } as ThreadItem,
          {
            kind: "assistant",
            id: "a1",
            text: "Run:\n\n```julia\nsol[end](t)\n```\n\nor `fs[i](x)`; see [the notes](notes.md).",
          },
        ],
      }),
    );
    const names = [...part("Outputs").querySelectorAll(".panel-name")].map((n) => n.textContent);
    expect(names).toEqual(["Transcript", "notes.md"]);
  });
});
