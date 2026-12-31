import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError, type HistoryEntry } from "./api";
import { registerPanel } from "./canvas/registry";
import { Canvas } from "./components/Canvas";
import { Composer } from "./components/Composer";
import { MoreModels } from "./components/Models";
import { Sidebar } from "./components/Sidebar";
import { SIDEBAR_W_KEY, SidebarGrip } from "./components/SidebarGrip";
import { Thread } from "./components/Thread";
import type { Desktop } from "./desktop";
import type { ServerMessage } from "./protocol";
import { renderWithStore, settingsListing } from "./test/util";

function drive(store: { getState: () => { handle: (m: ServerMessage) => void } }, ...msgs: ServerMessage[]) {
  act(() => {
    for (const m of msgs) store.getState().handle(m);
  });
}

describe("message box", () => {
  it("leaves the keys of a word being composed to the input method", () => {
    const { controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller, "send").mockReturnValue(true);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "こんにちは" } });
    fireEvent.keyDown(box, { key: "Enter", isComposing: true });
    fireEvent.keyDown(box, { key: "Enter", keyCode: 229 }); // Safari, as the word ends
    expect(send).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(send).toHaveBeenCalledWith("こんにちは", [], false);
  });
});

describe("model control", () => {
  const luna = { id: "openai:gpt-6-luna", label: "GPT-6 Luna", provider: "openai", window: 1_050_000 };
  const sol = { id: "openai:gpt-6.2-sol", label: "GPT-6.2 Sol", provider: "openai", window: 1_050_000 };
  const qwen = { id: "ollama:qwen3.8:27b", label: "qwen3.8:27b", provider: "ollama", local: true };
  const menu = {
    sections: [
      { title: "Recent", models: [luna, qwen] },
      { title: "OpenAI", models: [sol] },
    ],
    pinned: [],
  };

  it("shows the current model and switches from the short list", async () => {
    vi.spyOn(api, "modelMenu").mockResolvedValue(menu);
    const { store, controller } = renderWithStore(<Composer />);
    const setModel = vi.spyOn(controller, "setModel");
    act(() => store.setState({ models: [luna, sol, qwen], model: luna.id }));

    fireEvent.click(screen.getByRole("button", { name: "GPT-6 Luna" }));
    const current = await screen.findByRole("menuitemradio", { name: /GPT-6 Luna/ });
    expect(current).toHaveAttribute("aria-checked", "true");
    expect(current).toHaveTextContent(/^GPT-6 Luna$/); // the name alone, no window


    fireEvent.click(screen.getByRole("menuitemradio", { name: /GPT-6.2 Sol/ }));
    expect(setModel).toHaveBeenCalledWith(sol.id);
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("opens the API keys from the menu", async () => {
    vi.spyOn(api, "modelMenu").mockResolvedValue(menu);
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ models: [luna], model: luna.id }));

    fireEvent.click(screen.getByRole("button", { name: "GPT-6 Luna" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "API keys…" }));
    expect(store.getState().settingsView).toEqual({ page: "models" });
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("shows the effort and changes it from a row at the foot of the menu", async () => {
    const settings = {
      settings: { effort: null, output: null, context: null },
      effort: { levels: ["low", "medium", "xhigh"], default: "medium", current: "medium" },
      output: { choices: [8_192, 128_000], default: 128_000 },
      context: null,
    };
    vi.spyOn(api, "modelMenu").mockResolvedValue(menu);
    vi.spyOn(api, "modelSettings").mockResolvedValue(settings);
    const save = vi.spyOn(api, "saveModelSettings").mockResolvedValue({
      ...settings,
      settings: { ...settings.settings, effort: "xhigh" },
      effort: { ...settings.effort, current: "xhigh" },
    });
    const { store, controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller.transport, "send").mockReturnValue(true);
    vi.spyOn(controller.transport, "isOpen").mockReturnValue(true);
    act(() => store.setState({ sessionId: "s1", models: [luna], model: luna.id }));

    fireEvent.click(await screen.findByRole("button", { name: "GPT-6 Luna Medium" }));
    const effortRow = await screen.findByRole("menuitem", { name: /Effort\s*Medium/ });
    // The output length is in the config file only.
    expect(screen.queryByRole("menuitem", { name: /Output length/ })).toBeNull();
    // Passing over a row opens nothing; a click does.
    fireEvent.mouseEnter(effortRow);
    expect(screen.queryByRole("menu", { name: "Effort" })).toBeNull();
    fireEvent.click(effortRow);
    fireEvent.click(within(screen.getByRole("menu", { name: "Effort" })).getByRole("menuitemradio", { name: "Extra high" }));
    // Only the list closes; the menu stays, its row showing the new level.
    expect(screen.queryByRole("menu", { name: "Effort" })).toBeNull();
    expect(screen.getByRole("menu", { name: "Model" })).toBeInTheDocument();
    expect(await screen.findByRole("menuitem", { name: /Effort\s*Extra high/ })).toHaveFocus();
    await waitFor(() => expect(screen.getByRole("button", { name: "GPT-6 Luna Extra high" })).toBeInTheDocument());
    expect(save).toHaveBeenCalledWith(luna.id, { effort: "xhigh", output: null, context: null });
    // The running session rebuilds on the model it has to pick it up.
    expect(send).toHaveBeenCalledWith({ type: "command", command: "set_model", arg: "" });
  });

  it("tells the server at the first letter of a message, which starts a reopened chat's Julia", () => {
    const { controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller.transport, "send").mockReturnValue(true);
    const box = screen.getByLabelText("Message");
    fireEvent.change(box, { target: { value: "R" } });
    fireEvent.change(box, { target: { value: "Run" } });
    expect(send.mock.calls).toEqual([[{ type: "typing" }]]);
  });

  it("lists a local model's context sizes with their memory, and takes a typed size", async () => {
    const unmeasured = {
      settings: { effort: null, output: null, context: null },
      effort: null,
      output: null,
      context: {
        local: true,
        choices: [{ tokens: 32_768, memory: null, on_gpu: null }],
        auto: 32_768,
        min: 16_384,
        max: 262_144,
        measured: false,
      },
    };
    vi.spyOn(api, "modelMenu").mockResolvedValue(menu);
    vi.spyOn(api, "modelSettings").mockResolvedValue(unmeasured);
    const measure = vi.spyOn(api, "measureModel").mockResolvedValue({
      ...unmeasured,
      context: {
        ...unmeasured.context,
        choices: [
          { tokens: 32_768, memory: 16.4 * 2 ** 30, on_gpu: true },
          { tokens: 131_072, memory: 31 * 2 ** 30, on_gpu: false },
          { tokens: 262_144, memory: null, on_gpu: null, too_large: true },
        ],
        measured: true,
      },
    });
    const save = vi.spyOn(api, "saveModelSettings").mockResolvedValue(unmeasured);
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ models: [qwen], model: qwen.id }));
    await waitFor(() => expect(store.getState().modelSettings?.model).toBe(qwen.id));

    fireEvent.click(screen.getByRole("button", { name: "qwen3.8:27b" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Context size\s*Auto/ }));
    expect(await screen.findByText("16.4 GB")).toBeInTheDocument();
    // The note goes once the figures are in.
    await waitFor(() => expect(screen.queryByText("Measuring memory…")).toBeNull());
    expect(screen.getByText("31.0 GB · partly on CPU")).toBeInTheDocument();
    // A size Ollama refused can't be chosen.
    expect(screen.getByRole("menuitemradio", { name: /^256k/ })).toBeDisabled();
    expect(screen.getByText("too large")).toBeInTheDocument();
    expect(screen.getByRole("menuitemradio", { name: /^Auto/ })).toHaveAttribute("aria-checked", "true");
    expect(measure).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("menuitemradio", { name: "Custom…" }));
    const input = screen.getByRole("textbox", { name: "Context size in tokens" });
    expect(screen.getByRole("menu", { name: "Model" })).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "8k" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByText("Between 16k and 256k")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "100k" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(save).toHaveBeenCalledWith(qwen.id, { effort: null, output: null, context: 100_000 });
  });

  it("opens the menu from /model", async () => {
    vi.spyOn(api, "modelMenu").mockResolvedValue(menu);
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ models: [luna], model: luna.id }));

    const composer = screen.getByRole("textbox", { name: "Message" });
    fireEvent.change(composer, { target: { value: "/model" } });
    fireEvent.keyDown(composer, { key: "Enter" });
    expect(await screen.findByRole("menu", { name: "Model" })).toBeInTheDocument();
  });

  it("searches the full list, pins, and takes a typed provider:model", async () => {
    vi.spyOn(api, "liveModels").mockResolvedValue({ models: [luna, sol, qwen] });
    const pin = vi.spyOn(api, "pinModel").mockResolvedValue({ pinned: [sol.id] });
    const { store, controller } = renderWithStore(<MoreModels />);
    const setModel = vi.spyOn(controller, "setModel");
    act(() => {
      store.setState({ models: [luna, sol, qwen], model: luna.id });
      controller.openMoreModels();
    });

    const search = screen.getByRole("searchbox", { name: "Search models" });
    fireEvent.change(search, { target: { value: "sol" } });
    expect(screen.queryByText("GPT-6 Luna")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Pin GPT-6.2 Sol" }));
    await waitFor(() => expect(pin).toHaveBeenCalledWith(sol.id, true));
    expect(screen.getByRole("button", { name: "Pin GPT-6.2 Sol" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.change(search, { target: { value: "openrouter:some/model" } });
    fireEvent.click(screen.getByRole("button", { name: "Use openrouter:some/model" }));
    expect(setModel).toHaveBeenCalledWith("openrouter:some/model");
  });
});

describe("composer", () => {
  it("shows what is sent during a turn as waiting, where it can be changed", () => {
    const { store, controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller.transport, "send").mockReturnValue(true);
    vi.spyOn(controller.transport, "isOpen").mockReturnValue(true);
    act(() => store.setState({ busy: true }));

    const composer = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    const type = (text: string, key: object) => {
      fireEvent.change(composer, { target: { value: text } });
      fireEvent.keyDown(composer, { key: "Enter", ...key });
    };
    type("use metres", {});
    type("then plot it", { ctrlKey: true });
    expect(composer.value).toBe("");
    const rows = () => within(screen.getByRole("list", { name: "Waiting for the agent" })).getAllByRole("listitem");
    expect(rows().map((row) => row.textContent)).toEqual([
      "use metresNext stepSend now",
      "then plot itAfter this turnSend now",
    ]);

    const [first, second] = store.getState().queue;
    const last = () => send.mock.calls.at(-1)?.[0];
    fireEvent.click(within(rows()[1]).getByRole("button", { name: "Send now" }));
    expect(last()).toEqual({ type: "queued", id: second.id, action: "now" });
    fireEvent.click(within(rows()[0]).getByRole("button", { name: "Cancel and edit" }));
    expect(last()).toEqual({ type: "queued", id: first.id, action: "edit" });
    // Up in an empty box takes back the newest.
    fireEvent.keyDown(composer, { key: "ArrowUp" });
    expect(last()).toEqual({ type: "queued", id: second.id, action: "edit" });
  });

  it.each([
    ["MacIntel", "⌘+Enter"],
    ["Win32", "Ctrl+Enter"],
  ])("names the ways to send to a mouse on the button, with the keys of %s", async (platform, keys) => {
    vi.spyOn(navigator, "platform", "get").mockReturnValue(platform);
    const { store, controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller, "send").mockReturnValue(true);
    act(() => store.setState({ busy: true }));
    const composer = screen.getByRole("textbox", { name: "Message" });
    const rest = () => fireEvent.pointerEnter(screen.getByRole("button", { name: "Send" }), { pointerType: "mouse" });

    // A command has its own time.
    fireEvent.change(composer, { target: { value: "/compact" } });
    rest();
    await new Promise((done) => setTimeout(done, 400));
    expect(screen.queryByRole("menu")).toBeNull();

    fireEvent.change(composer, { target: { value: "then plot it" } });
    rest();
    const menu = await screen.findByRole("menu", { name: "When to send" });
    expect(within(menu).getAllByRole("menuitem").map((row) => row.textContent)).toEqual([
      "Send at the next stepEnter",
      `Send after this turn${keys}`,
    ]);
    fireEvent.click(within(menu).getAllByRole("menuitem")[1]);
    expect(send).toHaveBeenCalledWith("then plot it", [], true);
  });

  it("puts a message that comes back unsent ahead of the draft", () => {
    const { controller } = renderWithStore(<Composer />);
    const composer = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    fireEvent.change(composer, { target: { value: "a draft" } });
    act(() => controller["effects"]({ type: "returned", text: "use metres" }));
    expect(composer.value).toBe("use metres\n\na draft");
  });

  it("lets a waiting command only be removed", () => {
    const { store } = renderWithStore(<Composer />);
    const item = { id: "c", text: "/compact", after: true, command: true };
    act(() => store.setState({ busy: true, queue: [item] }));
    const row = screen.getByRole("listitem");
    expect(row.textContent).toBe("/compactAfter this turn");
    expect(within(row).getAllByRole("button").map((b) => b.title)).toEqual(["Remove"]);
    act(() => store.setState({ queue: [{ ...item, running: true }] }));
    expect(row.textContent).toBe("/compactRunning…");
    expect(within(row).queryByRole("button")).toBeNull();
    act(() => store.setState({ busy: false, queue: [{ ...item, after: false }] }));
    expect(row.textContent).toBe("/compactWhen the chat is ready");
  });

  it("shows the send key only with text, and a stop button while a turn runs", () => {
    const { store, controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller, "send").mockReturnValue(true);
    const stop = vi.spyOn(controller, "stop").mockImplementation(() => {});
    const composer = screen.getByRole("textbox", { name: "Message" });
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();

    fireEvent.change(composer, { target: { value: "plot the pressure" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(send).toHaveBeenCalledWith("plot the pressure", [], false);

    act(() => store.setState({ busy: true }));
    fireEvent.change(composer, { target: { value: "in metres" } });
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(stop).toHaveBeenCalled();
  });

  it("says at once that a turn is stopping, until it has stopped", () => {
    const { store, controller } = renderWithStore(
      <>
        <Thread />
        <Composer />
      </>,
    );
    const send = vi.spyOn(controller["transport"], "send").mockReturnValue(true);
    const call = { type: "tool", name: "run_julia", label: "Ran Julia", tool_call_id: "c1" } as const;
    act(() => store.getState().startTurn("simulate"));
    drive(store, { ...call, event: "started", args: { code: "solve()" } });
    expect(screen.queryByText("Stopping")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(send).toHaveBeenCalledWith({ type: "cancel" });
    expect(screen.getByText("Stopping")).toBeTruthy();
    // A stop that got no answer can be asked for again.
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(send).toHaveBeenCalledTimes(2);

    drive(store, { type: "turn_end", text: "", cancelled: true });
    // A command that waited runs now, and a stop does not end it.
    const compact = { id: "q1", text: "/compact", after: true, command: true, running: true };
    drive(store, { type: "queue", items: [compact] });
    expect(screen.queryByText("Stopping")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(screen.queryByText("Stopping")).toBeNull();
  });

  it("shows the approval mode, and changes it from its menu", () => {
    const { store, controller } = renderWithStore(<Composer />);
    const change = vi.spyOn(controller, "setApproval").mockImplementation(() => {});
    expect(screen.queryByRole("button", { name: /^Approval/ })).toBeNull(); // no session says yet

    act(() => store.setState({ approvalMode: "ask" }));
    fireEvent.click(screen.getByRole("button", { name: "Approval: Ask" }));
    const items = within(screen.getByRole("menu", { name: "Approval" })).getAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "AskAsks before edits and shell commands",
      "Accept editsEdits files in the project without asking",
      "AutoNever asks",
    ]);
    expect(items.map((item) => item.querySelectorAll("svg").length)).toEqual([1, 0, 0]);

    fireEvent.click(items[0]); // the mode it is in: nothing to change
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Approval: Ask" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /^Auto/ }));
    expect(change).toHaveBeenCalledExactlyOnceWith("auto");
    expect(screen.queryByRole("menu")).toBeNull();

    act(() => store.setState({ approvalMode: "auto" }));
    expect(screen.getByRole("button", { name: "Approval: Auto" })).toHaveTextContent("Auto");
  });
});

describe("context ring and view", () => {
  const meter = {
    model: "openai:gpt-6",
    window: 200_000,
    window_source: "provider" as const,
    compact_at: 170_000,
    offload_at: 119_000,
    used: 52_000,
    estimated: false,
  };

  it("opens the view from the ring, with the tool results expandable", async () => {
    const report = vi.spyOn(api, "context").mockResolvedValue({
      meter,
      breakdown: [
        { key: "system", label: "System prompt", tokens: 12_000 },
        { key: "tool_results", label: "Tool results", tokens: 40_000 },
      ],
      largest: [{ label: "Read · src/model.jl", tokens: 9_000 }],
      moved: { results: 4, compactions: 0 },
    });
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ sessionId: "s1", context: meter }));

    const ring = screen.getByRole("button", { name: "Context: 52k of 200k tokens (26%)" });
    fireEvent.click(ring);
    await waitFor(() => expect(screen.getByText("System prompt")).toBeInTheDocument());
    expect(screen.getByText("Free space")).toBeInTheDocument();
    expect(screen.getByText("Moved out: 4 tool results to files.")).toBeInTheDocument();
    expect(report).toHaveBeenCalledWith("s1");

    // The largest results show only when asked for.
    expect(screen.queryByText("Read · src/model.jl")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Tool results" }));
    // A path wraps after its slashes, not inside a name.
    expect(screen.getByText("Read · src/model.jl").querySelectorAll("wbr")).toHaveLength(1);

    // The ring, or a click anywhere else, closes it.
    fireEvent.click(ring);
    expect(store.getState().contextView.open).toBe(false);
    fireEvent.click(ring);
    expect(screen.getByRole("dialog", { name: "Context" })).toBeInTheDocument();
    fireEvent.click(document.body);
    expect(screen.queryByRole("dialog", { name: "Context" })).toBeNull();
    report.mockRestore();
  });

  it("closes on Escape in the message box without stopping the turn", () => {
    const { store, controller } = renderWithStore(<Composer />);
    const stop = vi.spyOn(controller, "stop").mockImplementation(() => {});
    act(() => store.setState({ sessionId: "s1", context: meter, busy: true }));
    act(() => store.getState().setContextView({ open: true }));

    const box = screen.getByRole("textbox", { name: "Message" });
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Context" })).toBeNull();
    expect(stop).not.toHaveBeenCalled();

    // With the view closed, Escape stops the turn as before.
    fireEvent.keyDown(box, { key: "Escape" });
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it("stays open when the click that opened it came from a button now gone", () => {
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ sessionId: "s1", context: meter }));
    act(() => store.getState().setContextView({ open: true }));

    // As with /context sent from the Send button: the button leaves the page
    // before its click reaches the document.
    const gone = document.createElement("button");
    document.body.append(gone);
    gone.addEventListener("click", () => gone.remove());
    fireEvent.click(gone);
    expect(screen.getByRole("dialog", { name: "Context" })).toBeInTheDocument();
  });

  it("changes where auto-compaction runs from the foot of the view", async () => {
    vi.spyOn(api, "context").mockResolvedValue({
      meter,
      breakdown: [{ key: "system", label: "System prompt", tokens: 12_000 }],
      largest: [],
      moved: { results: 0, compactions: 0 },
      compact_percent: 85,
    });
    const save = vi.spyOn(api, "saveSettings").mockResolvedValue(
      settingsListing({ compact_at: { value: 70, default: 85, set_by: null } }),
    );
    const { store, controller } = renderWithStore(<Composer />);
    const send = vi.spyOn(controller.transport, "send").mockReturnValue(true);
    vi.spyOn(controller.transport, "isOpen").mockReturnValue(true);
    act(() => store.setState({ sessionId: "s1", context: meter, model: "openai:gpt-6" }));

    fireEvent.click(screen.getByRole("button", { name: /^Context:/ }));
    const setting = await screen.findByRole("button", { name: "85%" });
    // The choices show only when asked for.
    expect(screen.queryByRole("radiogroup", { name: "Auto-compact at" })).toBeNull();
    fireEvent.click(setting);
    const choice = within(screen.getByRole("radiogroup", { name: "Auto-compact at" })).getByRole("radio", { name: "70%" });
    // In a browser React removes the list before the click reaches the document;
    // the view must not take that for a click outside it.
    document.body.addEventListener("click", () => choice.remove(), { once: true });
    fireEvent.click(choice);

    await waitFor(() => expect(save).toHaveBeenCalledWith({ compact_at: 70 }, undefined));
    expect(await screen.findByRole("button", { name: "70%" })).toBeInTheDocument();
    // The view stays open, and the session rebuilds on the model it has to pick it up.
    expect(screen.getByRole("dialog", { name: "Context" })).toBeInTheDocument();
    expect(send).toHaveBeenCalledWith({ type: "command", command: "set_model", arg: "" });
  });

  it("shows an empty ring before the first model call", () => {
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ context: { ...meter, used: null } }));
    expect(screen.getByRole("button", { name: "Context: No model calls yet" })).toBeInTheDocument();
  });
});

describe("Thread rendering", () => {
  it("shows the welcome screen when empty", () => {
    renderWithStore(<Thread />);
    expect(screen.getByText(/What would you like to explore/)).toBeInTheDocument();
  });

  it("keeps the welcome and its examples under a note until the first message", () => {
    const { store } = renderWithStore(<Thread />);
    act(() => store.getState().addSysNote("Change the model once the session has started.", "warn"));
    expect(screen.getByText(/What would you like to explore/)).toBeInTheDocument();
    expect(screen.getByText("Change the model once the session has started.")).toBeInTheDocument();

    act(() => store.getState().addUser("Plot the results."));
    expect(screen.queryByText(/What would you like to explore/)).toBeNull();
  });

  it("lets an installed plugin name the welcome screen and set its prompts", () => {
    const { store } = renderWithStore(<Thread />);
    act(() =>
      store.getState().setConfig({
        welcome: { display_name: "JutulDarcy", examples: ["Sim prompt."] },
        branding: { display_name: "MyApp", tagline: "Build a model.", examples: ["Build the model."] },
      }),
    );
    expect(screen.getByText(/explore with MyApp/)).toBeInTheDocument();
    expect(screen.getByText("Build a model.")).toBeInTheDocument();
    expect(screen.getByText("Build the model.")).toBeInTheDocument();
    expect(screen.queryByText("Sim prompt.")).toBeNull();
  });

  it("names the project's plugins when nothing is branded", () => {
    const { store } = renderWithStore(<Thread />);
    act(() =>
      store.getState().setConfig({
        welcome: { display_name: "JutulDarcy", examples: ["Sim prompt."] },
      }),
    );
    expect(screen.getByText(/explore with JutulDarcy/)).toBeInTheDocument();
    expect(screen.getByText("Sim prompt.")).toBeInTheDocument();
  });

  it("renders a streamed exchange: user, assistant, and the step as one line", () => {
    const { store, container } = renderWithStore(<Thread />);
    act(() => store.getState().addUser("run a sim"));
    drive(
      store,
      { type: "text", text: "On it." },
      { type: "tool", event: "requested", name: "run_julia", label: "Julia", tool_call_id: "1", args: { code: "1+1" } },
      { type: "tool", event: "finished", name: "run_julia", tool_call_id: "1", content: "2" },
    );
    expect(screen.getByText("run a sim")).toBeInTheDocument();
    expect(screen.getByText("On it.")).toBeInTheDocument();
    expect(screen.getByText("Julia")).toBeInTheDocument();
    expect(screen.getByText("1+1")).toBeInTheDocument();
    // Its code and output are behind the line, not on show.
    expect(container.querySelector(".tool-output")).toBeNull();
    fireEvent.click(screen.getByText("1+1"));
    expect(container.querySelector(".tool-output")?.textContent).toBe("2");
  });

  it("names the call itself when a stretch of work has one call and its thinking", () => {
    const { store, container } = renderWithStore(<Thread />);
    drive(
      store,
      { type: "reasoning", text: "Check the example." },
      { type: "tool", event: "requested", name: "read_file", label: "Read", tool_call_id: "1", args: { file_path: "/pkg/examples/wells.jl" } },
      { type: "tool", event: "finished", name: "read_file", tool_call_id: "1", content: "@@ lines 1-74 of 74 @@\nx" },
      { type: "text", text: "Read it." },
    );
    expect(container.querySelector(".group-line")?.textContent).toBe("Read…/examples/wells.jl74 lines");
  });

  it("folds the steps between two messages into one line that opens", () => {
    const { store, container } = renderWithStore(<Thread />);
    const call = (id: string, name: string, label: string, args: Record<string, unknown>, event: "finished" | "error" = "finished") => [
      { type: "tool", event: "requested", name, label, tool_call_id: id, args } as ServerMessage,
      { type: "tool", event, name, tool_call_id: id, content: "x" } as ServerMessage,
    ];
    drive(
      store,
      { type: "reasoning", text: "Look at the examples first." },
      ...call("1", "read_file", "Read", { file_path: "/pkg/examples/wells.jl" }),
      ...call("2", "read_file", "Read", { file_path: "/pkg/examples/forces.jl" }),
      ...call("3", "run_julia", "Julia", { code: "boom" }, "error"),
      { type: "text", text: "Done looking." },
    );
    expect(screen.getByText("Read 2 files, ran Julia")).toBeInTheDocument();
    expect(screen.getByText("1 failed")).toBeInTheDocument();
    expect(container.querySelectorAll(".steps .step")).toHaveLength(0);
    fireEvent.click(screen.getByText("Read 2 files, ran Julia"));
    expect(container.querySelectorAll(".steps .step")).toHaveLength(4);
    expect(screen.getByText("…/examples/wells.jl")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("Look at the examples first.")).toBeInTheDocument();
  });

  it("keeps a status line at the bottom for the whole turn, with a clock", () => {
    vi.useFakeTimers();
    try {
      const { store, container } = renderWithStore(<Thread />);
      act(() => store.getState().startTurn("go"));
      expect(container.querySelector(".status")?.textContent).toContain("Working");
      // A reply arriving shows its own progress; the line is back once it rests.
      drive(store, { type: "text", text: "On it." });
      expect(container.querySelector(".status")).toBeNull();
      act(() => void vi.advanceTimersByTime(3000));
      expect(container.querySelector(".status")?.textContent).toContain("Working");
      drive(store, { type: "tool", event: "requested", name: "run_julia", label: "Julia", tool_call_id: "1", args: { code: "simulate()" } });
      // The step under way is the status line, not yet a line of the thread.
      expect(container.querySelector(".status")?.textContent).toContain("Juliasimulate()");
      expect(container.querySelector(".step-group")).toBeNull();
      expect(container.querySelector(".thread")?.lastElementChild).toBe(container.querySelector(".status"));
      act(() => void vi.advanceTimersByTime(65_000));
      expect(container.querySelector(".status .elapsed")?.textContent).toBe("1:05");
      drive(store, { type: "tool", event: "finished", name: "run_julia", tool_call_id: "1", content: "ok" });
      expect(container.querySelector(".step-group")?.textContent).toContain("simulate()");
      // The clock times what the agent does now, not the whole turn.
      expect(container.querySelector(".status .elapsed")).toBeNull();
      act(() => void vi.advanceTimersByTime(4000));
      expect(container.querySelector(".status .elapsed")?.textContent).toBe("4s");
      drive(store, { type: "turn_end", text: "" });
      expect(container.querySelector(".status")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("times the status line of a chat laid down anew from its record, not from when it arrived", () => {
    vi.useFakeTimers();
    try {
      const { store, container } = renderWithStore(<Thread />);
      act(() => store.getState().startTurn("go"));
      drive(store, { type: "text", text: "Looking." });
      act(() => void vi.advanceTimersByTime(60_000));
      // Another chat, whose turn began five minutes ago and whose last call
      // ended two minutes ago; it was writing when it was left.
      const now = Date.now();
      act(() => store.getState().setSession("s2", ""));
      drive(store, {
        type: "snapshot",
        messages: [{ type: "user", text: "simulate" }],
        busy: true,
        model: null,
        now,
        started_at: now - 300_000,
        turn: [
          { type: "tool", event: "requested", name: "run_julia", tool_call_id: "1", args: { code: "x" }, at: now - 290_000 },
          { type: "tool", event: "finished", name: "run_julia", tool_call_id: "1", content: "ok", at: now - 120_000 },
          { type: "text", text: "It ran; reading the results." },
        ],
      });
      expect(container.querySelector(".status .elapsed")?.textContent).toBe("2:00");
    } finally {
      vi.useRealTimers();
    }
  });

  it("puts the step under way right under the steps before it, and the plan below", () => {
    const { store, container } = renderWithStore(<Thread />);
    act(() => store.getState().startTurn("go"));
    drive(
      store,
      { type: "tool", event: "requested", name: "write_todos", tool_call_id: "p1", args: { todos: [{ content: "Run it", status: "in_progress" }] } },
      { type: "tool", event: "finished", name: "write_todos", tool_call_id: "p1", content: "ok" },
      { type: "tool", event: "requested", name: "read_file", label: "Read", tool_call_id: "1", args: { file_path: "/a.jl" } },
      { type: "tool", event: "finished", name: "read_file", tool_call_id: "1", content: "x" },
      { type: "tool", event: "requested", name: "run_julia", label: "Julia", tool_call_id: "2", args: { code: "simulate()" } },
    );
    const order = [...(container.querySelector(".thread")?.children ?? [])].map((el) => el.className.split(" ")[0]);
    expect(order.slice(-3)).toEqual(["step-group", "status", "plan"]);
  });

  it("shows what a long step prints while it runs, and all of it when opened", () => {
    vi.useFakeTimers();
    try {
      const { store, container } = renderWithStore(<Thread />);
      act(() => store.getState().startTurn("go"));
      drive(
        store,
        { type: "tool", event: "requested", name: "run_julia", label: "Julia", tool_call_id: "1", args: { code: "simulate()" } },
        { type: "tool", event: "delta", name: "run_julia", tool_call_id: "1", content: "Progress 10%" },
      );
      // Not at once: a quick step would only flash it.
      expect(container.querySelector(".live-tail")).toBeNull();
      act(() => void vi.advanceTimersByTime(3000));
      expect(container.querySelector(".live-tail")?.textContent).toBe("Progress 10%");
      fireEvent.click(screen.getByText("simulate()"));
      expect(container.querySelector(".live-tail")).toBeNull();
      expect(container.querySelector(".status .tool-code")?.textContent).toContain("simulate()");
    } finally {
      vi.useRealTimers();
    }
  });

  it("offers to stop a call that takes long, or to go on without it", () => {
    vi.useFakeTimers();
    try {
      const { store, controller } = renderWithStore(<Thread />);
      const changed = vi.spyOn(controller, "changeCall").mockImplementation(() => {});
      act(() => store.getState().startTurn("go"));
      const button = (name: string) => screen.queryByRole("button", { name });
      drive(store, { type: "tool", event: "requested", name: "run_julia", label: "Julia", tool_call_id: "1", args: { code: "simulate()" } });
      expect(button("Stop")).toBeNull(); // most calls end before anyone could want it
      act(() => void vi.advanceTimersByTime(6000));
      fireEvent.click(button("Run in background")!);
      expect(changed).toHaveBeenCalledWith("1", "background");
      expect(button("Stop")).toBeNull();
      drive(store, { type: "tool", event: "finished", name: "run_julia", tool_call_id: "1", content: "Still running" });

      // A shell command has no background to go to.
      drive(store, { type: "tool", event: "requested", name: "execute", label: "Shell", tool_call_id: "2", args: { command: "make" } });
      act(() => void vi.advanceTimersByTime(6000));
      expect(button("Run in background")).toBeNull();
      fireEvent.click(button("Stop")!);
      expect(changed).toHaveBeenLastCalledWith("2", "stop");
      drive(store, { type: "tool", event: "error", name: "execute", tool_call_id: "2", content: "The user stopped this call after 6 s." });
      expect(store.getState().items.at(-1)).toMatchObject({ status: "stopped" });
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a running step on the status line when a note comes after it, such as a compaction", () => {
    vi.useFakeTimers();
    try {
      const { store, container } = renderWithStore(<Thread />);
      act(() => store.getState().startTurn("go"));
      drive(store, { type: "tool", event: "requested", name: "run_julia", label: "Julia", tool_call_id: "1", args: { code: "simulate()" } });
      act(() => store.getState().addSysNote("Compacted the conversation."));
      drive(store, { type: "tool", event: "delta", name: "run_julia", tool_call_id: "1", content: "Progress 40%" });
      act(() => void vi.advanceTimersByTime(3000));
      expect(container.querySelector(".status .live-tail")?.textContent).toBe("Progress 40%");
      expect(container.querySelector(".step-group")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the plan once while the agent works, not as steps", () => {
    const { store, container } = renderWithStore(<Thread />);
    const todos = (first: string) => ({
      todos: [null, { content: "Write the script", status: first }, { content: "Run it", status: "pending" }],
    });
    act(() => store.getState().startTurn("go"));
    drive(
      store,
      { type: "tool", event: "requested", name: "write_todos", tool_call_id: "p1", args: todos("in_progress") },
      { type: "tool", event: "finished", name: "write_todos", tool_call_id: "p1", content: "ok" },
      { type: "tool", event: "requested", name: "write_todos", tool_call_id: "p2", args: todos("completed") },
      { type: "tool", event: "finished", name: "write_todos", tool_call_id: "p2", content: "ok" },
    );
    expect(container.querySelectorAll(".plan")).toHaveLength(1);
    expect(container.querySelectorAll(".plan .todo")).toHaveLength(2);
    expect(container.querySelector(".plan .todo.completed")?.textContent).toContain("Write the script");
    expect(container.querySelector(".step-group")).toBeNull();
    drive(store, { type: "turn_end", text: "" });
    expect(container.querySelector(".plan")).toBeNull();
  });
});

describe("canvas interaction", () => {
  it("mounts the panel a plugin registered for a view's kind", () => {
    registerPanel("test-map", ({ view }) => <div>map of {view.title}</div>);
    const { store } = renderWithStore(
      <>
        <Thread />
        <Canvas />
      </>,
    );
    drive(store, { type: "viz", url: "/wells.json", kind: "test-map", slot: "m", title: "Wells" });
    expect(screen.getByText("map of Wells")).toBeInTheDocument();
    expect(screen.getByText("View", { selector: ".viz-chip .s" })).toBeInTheDocument();
  });

  it("a view's tab has its own remove button", () => {
    const { store } = renderWithStore(<Canvas />);
    drive(store, { type: "viz", url: "/plot.html", kind: "plot", slot: "fig", title: "My figure" });
    fireEvent.click(screen.getByRole("button", { name: "Remove My figure" }));
    expect(store.getState().viewOrder).toEqual([]);
  });

  it("gives a file to keep, and opens it in its own app in the desktop app", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, text: async () => "", json: async () => ({ path: "/p/a b.csv" }) })));
    const openFile = vi.fn();
    const { store } = renderWithStore(<Canvas />);
    act(() => store.getState().setSession("s1", ""));
    act(() => store.getState().openFile("/sessions/s1/file?path=a%20b.csv", "a b.csv"));
    expect(screen.getByTitle("Download")).toHaveAttribute("href", "/sessions/s1/download?path=a%20b.csv");
    expect(screen.getByTitle("Open in its own window")).toBeInTheDocument();
    window.makkerDesktop = { openFile } as unknown as Desktop;
    act(() => store.getState().openFile("/sessions/s1/artifacts/fit.png", "fit.png"));
    expect(screen.getByTitle("Download")).toHaveAttribute("href", "/sessions/s1/download?path=artifacts%2Ffit.png");
    await act(async () => fireEvent.click(screen.getByTitle("Open in its own app")));
    expect(openFile).toHaveBeenCalledWith("/p/a b.csv");
    // A live figure is no file: there is its still to keep, and a window for it.
    drive(store, { type: "viz", url: "/live/fig", kind: "plot", slot: "fig", title: "Fig", live: true, poster: "/sessions/s1/artifacts/still.png" });
    expect(screen.getByTitle("Download")).toHaveAttribute("href", "/sessions/s1/download?path=artifacts%2Fstill.png");
    expect(screen.getByTitle("Open in its own window")).toBeInTheDocument();
    delete window.makkerDesktop;
    vi.unstubAllGlobals();
  });

  it("a viz chip opens the canvas to that view", () => {
    const { store } = renderWithStore(
      <>
        <Thread />
        <Canvas />
      </>,
    );
    drive(store, { type: "viz", url: "/plot.html", kind: "plot", slot: "fig", title: "My figure" });
    // Opening happens in the store on viz; closing then re-opening via the chip.
    act(() => store.getState().closeCanvas());
    expect(store.getState().canvasOpen).toBe(false);
    fireEvent.click(screen.getByText("My figure", { selector: ".viz-chip .t" }));
    expect(store.getState().canvasOpen).toBe(true);
    expect(store.getState().activeView).toBe("slot:fig");
  });

  it("a resumed session's poster clears the loader without looping", () => {
    // A session resumed from disk has no plot server, so its figure replays as
    // its PNG poster, and a poster the browser has already decoded reports its
    // load from the panel's mount check. Since that report re-renders the canvas,
    // the whole path has to settle rather than feed itself another report.
    const complete = vi.spyOn(HTMLImageElement.prototype, "complete", "get").mockReturnValue(true);
    const { store, container } = renderWithStore(<Canvas />);
    act(() => store.getState().setSession("s1", ""));
    act(() =>
      store.getState().replay([
        {
          type: "viz",
          url: "/sessions/s1/artifacts/fig.png",
          kind: "plot",
          slot: "fig",
          title: "My figure",
          live: false,
          poster: "/sessions/s1/artifacts/fig.png",
        },
      ]),
    );
    expect(container.querySelector("img")?.getAttribute("src")).toBe("/sessions/s1/artifacts/fig.png");
    expect(container.querySelector(".canvas-loading")).toBeNull();
    complete.mockRestore();
  });
});

describe("the panel with the window to itself", () => {
  const full = () => document.querySelector(".canvas")!.classList.contains("full");
  const maximise = () => fireEvent.click(screen.getByRole("button", { name: "Maximise the panel" }));
  const opened = () => {
    const made = renderWithStore(<Canvas />);
    const hint = vi.spyOn(made.controller.plots, "sendCanvasHint");
    act(() => made.store.getState().openStudy("investigation"));
    maximise();
    expect(full()).toBe(true);
    return { ...made, hint };
  };

  it("goes back beside the chat at a click or on Escape, and has plots made for its new size", () => {
    const { hint } = opened();
    expect(hint).toHaveBeenCalledTimes(1);
    maximise();
    expect(full()).toBe(false);
    maximise();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(full()).toBe(false);
    expect(hint).toHaveBeenCalledTimes(4);
  });

  it("lets Escape close a dialog over it first", () => {
    opened();
    const dialog = document.body.appendChild(document.createElement("div"));
    dialog.setAttribute("aria-modal", "true");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(full()).toBe(true);
    dialog.remove();
  });

  it("gives way to the chat when the user writes there, or is asked something", () => {
    const { store, controller } = opened();
    act(() => controller.write("What if"));
    expect(full()).toBe(false);
    maximise();
    act(() =>
      store.getState().handle({
        type: "interrupt",
        interrupt_id: "i",
        questions: [{ question: "How deep?", options: [] }],
        actions: [],
        allowed_decisions: ["approve"],
        allowlist: [],
      }),
    );
    expect(full()).toBe(false);
  });

  it("is beside the chat again when it is next opened", () => {
    const { store } = opened();
    fireEvent.click(screen.getByRole("button", { name: "Remove Study" }));
    act(() => store.getState().openStudy("investigation"));
    expect(full()).toBe(false);
  });
});

describe("a part that fails to render", () => {
  it("shows a note in its place and leaves the rest of the thread", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { store } = renderWithStore(<Thread />);
    act(() => store.getState().addUser("Before the bad part."));
    // A malformed message: the text of a reply has to be a string to render.
    drive(store, { type: "text", text: { not: "text" } as unknown as string }, { type: "turn_end", text: "" });
    expect(screen.getByText("Could not show this item.")).toBeInTheDocument();
    expect(screen.getByText("Before the bad part.")).toBeInTheDocument();
    error.mockRestore();
  });
});

describe("approval", () => {
  it("keeps the call that waits for approval off the summary until it has run", () => {
    const { store, container } = renderWithStore(<Thread />);
    act(() => store.getState().startTurn("go"));
    drive(
      store,
      { type: "tool", event: "requested", name: "read_file", label: "Read", tool_call_id: "1", args: { file_path: "a.jl" } },
      { type: "tool", event: "finished", name: "read_file", tool_call_id: "1", content: "x" },
      { type: "tool", event: "requested", name: "edit_file", label: "Edit", tool_call_id: "2", args: { file_path: "a.jl" } },
      { type: "interrupt", interrupt_id: "x", actions: [{ name: "edit_file", args: { file_path: "a.jl" } }], allowed_decisions: ["approve", "reject"], allowlist: [] },
    );
    expect(container.querySelector(".status")).toBeNull();
    expect(container.querySelector(".step-group")?.textContent).toContain("Read");
    expect(container.querySelector(".step-group")?.textContent).not.toContain("Edit");
    expect(container.querySelector(".approval")).toBeInTheDocument();
  });

  it("renders the request and clears it on approve", () => {
    const { store, controller } = renderWithStore(<Thread />);
    vi.spyOn(controller.transport, "isOpen").mockReturnValue(true);
    vi.spyOn(controller.transport, "send").mockReturnValue(true);
    drive(store, {
      type: "interrupt",
      interrupt_id: "x",
      actions: [{ name: "execute", label: "execute", args: { command: "ls" } }],
      allowed_decisions: ["approve", "reject"],
      allowlist: [],
    });
    expect(screen.getByRole("alert")).toHaveTextContent("Approve execute?");
    // The second click of a double click, on the question that stood there before.
    fireEvent.click(screen.getByRole("button", { name: "approve" }), { detail: 2 });
    expect(store.getState().pending).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "approve" }));
    expect(store.getState().pending).toBeNull();
    expect(screen.queryByText(/Approve execute\?/)).toBeNull();
  });
});

describe("session list live markers", () => {
  const entry = (id: string, extra: Partial<HistoryEntry> = {}): HistoryEntry => ({
    id,
    title: `Session ${id}`,
    started: "2026-01-01T00:00:00Z",
    last_active: "2026-01-01T00:00:00Z",
    plugins: ["jutuldarcy"],
    ...extra,
  });

  function renderList(history: HistoryEntry[]) {
    const rendered = renderWithStore(<Sidebar collapsed={false} />);
    act(() => rendered.store.getState().setHistory(history));
    return rendered;
  }

  it("marks only the sessions the server calls live", () => {
    const { container } = renderList([
      entry("a", { live: true }),
      entry("b"),
      entry("c", { live: false }),
    ]);
    const items = container.querySelectorAll(".history-item");
    expect(items.length).toBe(3);
    expect(items[0].querySelector(".h-live")).not.toBeNull();
    expect(items[1].querySelector(".h-live")).toBeNull();
    expect(items[2].querySelector(".h-live")).toBeNull();
  });

  it("labels the marker for screen readers and on hover", () => {
    const { container } = renderList([entry("a", { live: true })]);
    const dot = container.querySelector(".h-live");
    expect(dot?.getAttribute("aria-label")).toMatch(/variables intact/);
    expect(dot?.getAttribute("title")).toBe(dot?.getAttribute("aria-label"));
  });

  it("marks a chat the page left by whether it works, waits for approval or finished", () => {
    const { container, store } = renderList([
      entry("a", { live: true, working: true }),
      entry("b", { live: true, waiting: true }),
      entry("c", { live: true, unseen: true }),
      entry("d", { live: true, working: true }),
    ]);
    act(() => store.setState({ sessionId: "d" })); // the open chat shows its own turn
    const dots = [...container.querySelectorAll(".history-item")].map((item) =>
      item.querySelector(".h-live")?.getAttribute("class"),
    );
    expect(dots).toEqual(["h-live working", "h-live waiting", "h-live unseen", "h-live "]);
  });

  it("keeps the title truncatable next to the marker", () => {
    // The dot turned .h-title into a flex row, which cannot ellipsis a bare text
    // node, so the title has to keep its own element.
    const { container } = renderList([entry("a", { live: true })]);
    expect(container.querySelector(".h-title-text")?.textContent).toBe("Session a");
  });
});

describe("session list freshness", () => {
  const listed = (id: string): HistoryEntry => ({
    id,
    title: `Session ${id}`,
    started: "2026-01-01T00:00:00Z",
    last_active: "2026-01-01T00:00:00Z",
    plugins: ["jutuldarcy"],
    live: true,
  });

  it("re-reads the list when a new chat replaces the current session", async () => {
    // newChat used to leave the sidebar showing whatever it had until the next
    // turn ended, so the session just left kept a stale place and marker.
    const { store, controller } = renderWithStore(<Sidebar collapsed={false} />);
    const history = vi.spyOn(api, "history").mockResolvedValue([listed("a")]);
    vi.spyOn(controller, "startSession").mockResolvedValue(undefined);
    await act(() => controller.newChat());
    expect(history).toHaveBeenCalled();
    expect(store.getState().history.map((h) => h.id)).toEqual(["a"]);
    vi.restoreAllMocks();
  });

  it("re-reads the list when the tab comes back to the front", async () => {
    // A host can be evicted while the tab is in the background, which clears a
    // live marker this client never hears about.
    renderWithStore(<Sidebar collapsed={false} />);
    const history = vi.spyOn(api, "history").mockResolvedValue([listed("a")]);
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => {});
    expect(history).toHaveBeenCalled();
    vi.restoreAllMocks();
  });
});

describe("switching sessions", () => {
  const chat = (id: string, extra: Partial<HistoryEntry> = {}): HistoryEntry => ({
    id,
    title: `Session ${id}`,
    started: "2026-01-01T00:00:00Z",
    last_active: "2026-01-01T00:00:00Z",
    plugins: [],
    live: true,
    ...extra,
  });

  it("follows a chat left while it works until it finishes, and marks it until it is opened", async () => {
    vi.useFakeTimers();
    try {
      const { store, controller } = renderWithStore(<Sidebar collapsed={false} />);
      store.setState({ sessionId: "here" });
      const history = vi
        .spyOn(api, "history")
        .mockResolvedValueOnce([chat("here"), chat("away", { working: true })])
        .mockResolvedValueOnce([chat("here"), chat("away", { working: true })])
        .mockResolvedValue([chat("here"), chat("away")]);
      await act(() => controller.refreshHistory());
      expect(history).toHaveBeenCalledTimes(1);
      // Looked at again while it works, and no more once it is done.
      await act(async () => void (await vi.advanceTimersByTimeAsync(4000)));
      await act(async () => void (await vi.advanceTimersByTimeAsync(4000)));
      expect(history).toHaveBeenCalledTimes(3);
      expect(store.getState().history.find((h) => h.id === "away")?.unseen).toBe(true);
      await act(async () => void (await vi.advanceTimersByTimeAsync(20000)));
      expect(history).toHaveBeenCalledTimes(3);

      // Opened, it is seen.
      vi.spyOn(api, "resumeSession").mockResolvedValue({ session_id: "away", kernel_restarted: false });
      vi.spyOn(controller.transport, "open").mockImplementation(() => {});
      await act(() => controller.resume("away"));
      await act(() => controller.refreshHistory());
      expect(store.getState().history.find((h) => h.id === "away")?.unseen).toBeUndefined();
      // A live chat comes back without a note: it is as it was left.
      expect((controller as unknown as { arrivalNote: string | null }).arrivalNote).toBeNull();
    } finally {
      vi.useRealTimers();
      vi.restoreAllMocks();
    }
  });

  it("marks the resumed session live without waiting for the replay", async () => {
    // The refresh used to run after the conversation had been re-fetched and laid
    // down, so on a long chat the dot appeared well after the click. Liveness is
    // already settled once the resume answers, before the socket brings the replay.
    const { controller } = renderWithStore(<Sidebar collapsed={false} />);
    vi.spyOn(api, "resumeSession").mockResolvedValue({
      session_id: "a",
      kernel_restarted: true,
    });
    const history = vi.spyOn(api, "history").mockResolvedValue([]);

    void controller.resume("a");
    await act(async () => {});

    expect(history).toHaveBeenCalled();
    vi.restoreAllMocks();
  });
});

describe("chat list actions", () => {
  const chat = (id: string, live = false): HistoryEntry => ({
    id,
    title: `Session ${id}`,
    started: "2026-01-01T00:00:00Z",
    last_active: "2026-01-01T00:00:00Z",
    plugins: ["jutuldarcy"],
    live,
  });

  function renderList(history: HistoryEntry[], open?: string) {
    const rendered = renderWithStore(<Sidebar collapsed={false} />);
    vi.spyOn(api, "history").mockImplementation(async () => rendered.store.getState().history);
    act(() => {
      rendered.store.getState().setHistory(history);
      if (open) rendered.store.getState().setSession(open, "");
    });
    return rendered;
  }

  const openMenu = (id: string, title = `Session ${id}`) =>
    fireEvent.click(screen.getByRole("button", { name: `Options for ${title}` }));
  const menuItems = () => screen.getAllByRole("menuitem").map((item) => item.textContent);

  afterEach(() => vi.restoreAllMocks());

  it("offers Stop only for a chat whose session is live", () => {
    renderList([chat("a", true), chat("b")]);
    openMenu("a");
    expect(menuItems()).toEqual(["Rename", "Download", "Stop", "Delete"]);
    // Escape closes the menu and gives its button the focus back.
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Options for Session a" }));
    openMenu("b");
    expect(menuItems()).toEqual(["Rename", "Download", "Delete"]);
  });

  it("renames in the row: Enter saves, Escape leaves the title as it was", async () => {
    const rename = vi.spyOn(api, "renameSession").mockResolvedValue({ title: "Two wells" });
    renderList([chat("a")]);

    openMenu("a");
    fireEvent.click(screen.getByRole("menuitem", { name: "Rename" }));
    const field = screen.getByRole("textbox", { name: "Chat title" }) as HTMLInputElement;
    expect(field.value).toBe("Session a");
    fireEvent.change(field, { target: { value: "  Two wells " } });
    fireEvent.keyDown(field, { key: "Enter" });
    // The new title shows at once, before the server has answered.
    expect(screen.getByText("Two wells")).toBeTruthy();
    await act(async () => {});
    expect(rename).toHaveBeenCalledExactlyOnceWith("a", "Two wells");

    openMenu("a", "Two wells");
    fireEvent.click(screen.getByRole("menuitem", { name: "Rename" }));
    const again = screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.change(again, { target: { value: "Something else" } });
    fireEvent.keyDown(again, { key: "Escape" });
    expect(screen.getByText("Two wells")).toBeTruthy();
    expect(rename).toHaveBeenCalledTimes(1);
  });

  it("stopping the open chat leaves it on the page, to be resumed by a message", async () => {
    const stop = vi.spyOn(api, "stopSession").mockResolvedValue({ ok: true });
    vi.spyOn(api, "sessionMessages").mockResolvedValue({
      messages: [{ type: "user", text: "hi" }],
    });
    const { store, controller } = renderList([chat("a", true)], "a");
    const closed = vi.spyOn(controller.transport, "close");
    act(() => store.getState().startTurn("still running"));

    openMenu("a");
    fireEvent.click(screen.getByRole("menuitem", { name: "Stop" }));
    await act(async () => {});

    // The page's own connection goes first: the server stops what nothing holds.
    expect(closed.mock.invocationCallOrder[0]).toBeLessThan(stop.mock.invocationCallOrder[0]);
    const state = store.getState();
    expect(state.sessionId).toBe("a");
    expect(state.busy).toBe(false);
    expect(state.items.map((item) => item.kind)).toEqual(["user", "sys-note"]);
  });

  it("downloads a chat from its menu", () => {
    const go = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign: go });
    renderList([chat("a"), chat("b")], "a");
    openMenu("b");
    fireEvent.click(screen.getByRole("menuitem", { name: "Download" }));
    expect(go).toHaveBeenCalledWith(api.sessionArchiveUrl("b"));
    vi.unstubAllGlobals();
  });

  it("asks before deleting, and a deleted open chat gives way to a new one", async () => {
    const remove = vi.spyOn(api, "deleteSession").mockResolvedValue({ ok: true });
    const { controller } = renderList([chat("a"), chat("b")], "a");
    const fresh = vi.spyOn(controller, "startSession").mockResolvedValue(undefined);

    openMenu("b");
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete chat" });
    expect(dialog.textContent).toMatch(/Session b.*Files it wrote in the project folder stay/);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(remove).not.toHaveBeenCalled();

    openMenu("b");
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await act(async () => {});
    expect(remove).toHaveBeenCalledExactlyOnceWith("b");
    expect(fresh).not.toHaveBeenCalled(); // another chat than the open one

    openMenu("a");
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await act(async () => {});
    expect(remove).toHaveBeenLastCalledWith("a");
    expect(fresh).toHaveBeenCalled();
  });

  it("says why a chat could not be stopped, and goes back to it", async () => {
    vi.spyOn(api, "stopSession").mockRejectedValue(
      new ApiError(409, "This session is open in another window."),
    );
    const { store, controller } = renderList([chat("a", true)], "a");
    const back = vi
      .spyOn(controller as unknown as { reconnect: () => Promise<void> }, "reconnect")
      .mockResolvedValue(undefined);

    openMenu("a");
    fireEvent.click(screen.getByRole("menuitem", { name: "Stop" }));
    await act(async () => {});

    expect(store.getState().items.at(-1)).toMatchObject({
      kind: "sys-note",
      text: "This session is open in another window.",
    });
    expect(back).toHaveBeenCalled();
  });
});

describe("version line", () => {
  it("names Makker quietly, and an available update", () => {
    const { store, container } = renderWithStore(<Sidebar collapsed={false} />);
    expect(container.querySelector(".sidebar-versions")).toBeNull();
    act(() =>
      store.setState({
        versions: { makker: "0.2.1", update: null },
      }),
    );
    expect(container.querySelector(".sidebar-versions")?.textContent).toBe("Makker 0.2.1");
    expect(container.querySelector(".sidebar-update")).toBeNull();
    act(() => store.setState({ versions: { makker: "0.2.1", update: "0.2.2" } }));
    const update = container.querySelector(".sidebar-update");
    expect(update?.textContent).toBe("Makker 0.2.2 available");
    expect(update?.tagName).toBe("BUTTON"); // opens the update dialog
  });

  it("offers the environment update when only that is due", () => {
    const { store, container } = renderWithStore(<Sidebar collapsed={false} />);
    act(() =>
      store.setState({
        versions: { makker: "0.2.1", update: null, env_update: true },
      }),
    );
    expect(container.querySelector(".sidebar-update")?.textContent).toBe("Update environment");
  });

  it("offers the installer of a newer desktop app", () => {
    const url = "https://example.org/Makker.dmg";
    vi.stubGlobal("makkerDesktop", { onNewer: (show: (app: object) => void) => show({ version: "0.3.0", url }) });
    renderWithStore(<Sidebar collapsed={false} />);
    expect(screen.getByRole("link", { name: "Download app 0.3.0" })).toHaveAttribute("href", url);
    vi.unstubAllGlobals();
  });
});

describe("sidebar width", () => {
  const width = () => document.documentElement.style.getPropertyValue("--sidebar-w");

  it("follows the arrow keys within its limits, is remembered, and goes back on a double click", () => {
    localStorage.removeItem(SIDEBAR_W_KEY);
    renderWithStore(<SidebarGrip />);
    const grip = screen.getByRole("separator", { name: "Sidebar width" });
    expect(width()).toBe("256px");

    fireEvent.keyDown(grip, { key: "ArrowRight" });
    expect(width()).toBe("272px");
    expect(localStorage.getItem(SIDEBAR_W_KEY)).toBe("272");
    expect(grip).toHaveAttribute("aria-valuenow", "272");

    fireEvent.keyDown(grip, { key: "End" });
    fireEvent.keyDown(grip, { key: "ArrowRight" });
    expect(width()).toBe("480px");
    fireEvent.keyDown(grip, { key: "Home" });
    expect(width()).toBe("200px");

    fireEvent.doubleClick(grip);
    expect(width()).toBe("256px");
    expect(localStorage.getItem(SIDEBAR_W_KEY)).toBeNull();
  });

  it("comes back as it was left, and a width out of range is brought in", () => {
    localStorage.setItem(SIDEBAR_W_KEY, "9000");
    renderWithStore(<SidebarGrip />);
    expect(width()).toBe("480px");
    localStorage.removeItem(SIDEBAR_W_KEY);
  });
});
