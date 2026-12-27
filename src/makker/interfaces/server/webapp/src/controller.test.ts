import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, api } from "./api";
import { framePool } from "./canvas/framePool";
import { Controller } from "./controller";
import { preparePopoutDocument } from "./plots";
import { createSessionStore } from "./store";
import { FakeSocket, IDLE } from "./test/util";

describe("plot popout placeholder", () => {
  it("treats a model-provided title as text, never markup", () => {
    const doc = document.implementation.createHTMLDocument();
    preparePopoutDocument(doc, '<script data-test="payload">boom()</script>');

    expect(doc.title).toBe('<script data-test="payload">boom()</script>');
    expect(doc.querySelector("script")).toBeNull();
    expect(doc.body.textContent).toBe("Preparing an independent view…");
  });
});

describe("model catalog refresh", () => {
  it("adds API-listed models to the picker after startup", async () => {
    const staticModel = { id: "openai:gpt-5.4-mini", label: "gpt-5.4-mini", provider: "openai" };
    const liveModel = {
      id: "openai:gpt-6-luna",
      label: "gpt-6-luna",
      provider: "openai",
      note: "API-listed · tool support unverified",
    };
    const spies = [
      vi.spyOn(api, "start").mockResolvedValue({}),
      vi.spyOn(api, "models").mockResolvedValue({
        default: staticModel.id, providers: ["openai"], models: [staticModel],
      }),
      vi.spyOn(api, "credentials").mockResolvedValue([]),
      vi.spyOn(api, "liveModels").mockResolvedValue({ models: [staticModel, liveModel] }),
    ];
    const store = createSessionStore();
    const controller = new Controller(store);
    const start = vi.spyOn(controller, "startSession").mockResolvedValue();
    const history = vi.spyOn(controller, "refreshHistory").mockResolvedValue();

    try {
      await controller.init();
      await vi.waitFor(() => expect(store.getState().models).toContainEqual(liveModel));
    } finally {
      for (const spy of [...spies, start, history]) spy.mockRestore();
    }
  });
});

describe("a project's sessions", () => {
  it("start with the project's list and model, whatever the open chat runs", async () => {
    const spies = [
      vi.spyOn(api, "start").mockResolvedValue({
        welcome: { display_name: "OPM Flow", examples: [] },
      }),
      vi.spyOn(api, "models").mockResolvedValue({ default: "ollama:qwen", providers: [], models: [] }),
      vi.spyOn(api, "credentials").mockResolvedValue([]),
      vi.spyOn(api, "liveModels").mockResolvedValue({ models: [] }),
    ];
    const create = vi.spyOn(api, "createSession").mockRejectedValue(new ApiError(409, "stop"));
    const store = createSessionStore();
    const controller = new Controller(store);
    const history = vi.spyOn(controller, "refreshHistory").mockResolvedValue();

    try {
      await controller.init();
      expect(store.getState().welcome?.display_name).toBe("OPM Flow");
      expect(create.mock.calls[0][0].plugins).toBeUndefined();

      store.setState({ model: "openai:gpt-6" }); // an earlier chat was opened
      await controller.newChat();
      expect(create.mock.lastCall![0].model).toBe("ollama:qwen");
    } finally {
      for (const spy of [...spies, create, history]) spy.mockRestore();
    }
  });
});

describe("an overview left on", () => {
  it("stands aside at load where the chat has no room beside it", async () => {
    localStorage.setItem("makker.panel", "open");
    vi.spyOn(api, "start").mockResolvedValue({});
    vi.spyOn(api, "models").mockResolvedValue({ default: null, providers: [], models: [] });
    vi.spyOn(api, "credentials").mockResolvedValue([]);
    vi.spyOn(api, "liveModels").mockResolvedValue({ models: [] });
    vi.spyOn(api, "createSession").mockRejectedValue(new ApiError(409, "stop"));
    const store = createSessionStore();
    const controller = new Controller(store);
    vi.spyOn(controller, "refreshHistory").mockResolvedValue();

    try {
      controller.overview.fitPanel(false);
      await controller.init();
      expect(store.getState().panelOpen).toBe(false);
      controller.overview.fitPanel(true);
      expect(store.getState().panelOpen).toBe(true);
    } finally {
      vi.restoreAllMocks();
      localStorage.clear();
    }
  });
});

describe("session startup failures", () => {
  it("shows the server refusal and leaves the composer idle", async () => {
    const create = vi
      .spyOn(api, "createSession")
      .mockRejectedValue(new ApiError(409, "Rebuild it with: makker sysimage build"));
    const store = createSessionStore();
    store.setState({ busy: true, working: true });
    const controller = new Controller(store);

    await controller.startSession();

    const state = store.getState();
    expect(state.busy).toBe(false);
    expect(state.working).toBe(false);
    expect(state.items.at(-1)).toMatchObject({
      kind: "sys-note",
      text: "Rebuild it with: makker sysimage build",
      level: "warn",
    });
    create.mockRestore();
  });

  it("retries session creation for a prompt sent after startup failed", async () => {
    const create = vi
      .spyOn(api, "createSession")
      .mockRejectedValue(new ApiError(409, "The system image is stale."));
    const store = createSessionStore();
    const controller = new Controller(store);
    vi.spyOn(controller.plots, "sendCanvasHint").mockImplementation(() => undefined);

    await controller.startSession();
    const returned = vi.fn();
    controller.setComposerSink(null, returned);
    controller.send("Run the model");
    controller.send("then plot it");
    expect(store.getState().queue).toMatchObject([{ text: "then plot it" }]);
    await vi.waitFor(() => expect(create).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(store.getState().busy).toBe(false));

    // Neither was sent: both are back in the message box, and only there.
    expect(store.getState()).toMatchObject({ working: false, queue: [] });
    expect(store.getState().items.filter((item) => item.kind === "user")).toEqual([]);
    expect(returned.mock.calls).toEqual([[{ text: "Run the model\n\nthen plot it", pastes: [] }]]);
    create.mockRestore();
  });
});

describe("session lifecycle", () => {
  beforeEach(() => {
    FakeSocket.all = [];
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.spyOn(api, "history").mockResolvedValue([]);
    vi.spyOn(api, "version").mockResolvedValue({ makker: null, update: null });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function setup() {
    const store = createSessionStore();
    const controller = new Controller(store);
    vi.spyOn(controller.plots, "sendCanvasHint").mockImplementation(() => undefined);
    return { store, controller };
  }

  /** A page on session "s1", its socket open. */
  async function connected() {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const page = setup();
    await page.controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);
    return { ...page, socket };
  }

  const missingKey = new ApiError(400, {
    error: "credential_required",
    provider: "openai",
    label: "OpenAI",
    env_var: "OPENAI_API_KEY",
  });

  it("starts on another model chosen while the first waits for a key", async () => {
    const create = vi
      .spyOn(api, "createSession")
      .mockRejectedValueOnce(missingKey)
      .mockResolvedValueOnce({ session_id: "s1" });
    const choose = vi.spyOn(api, "chooseModel").mockResolvedValue({ model: "lab:small" });
    const { store, controller } = setup();
    store.setState({ model: "openai:gpt-6.2-sol" });

    await controller.startSession();
    expect(store.getState().apiKeys).toMatchObject({ open: true });
    controller.useAnotherModel();
    expect(store.getState().apiKeys.open).toBe(false);
    expect(store.getState().modelMenu).toBe("menu");
    controller.setModel("lab:small");

    // Saved for the folder, shown, and the session starts on it.
    await vi.waitFor(() => expect(store.getState().sessionId).toBe("s1"));
    expect(choose).toHaveBeenCalledWith("lab:small", undefined);
    expect(store.getState().model).toBe("lab:small");
    expect(create).toHaveBeenLastCalledWith(expect.objectContaining({ model: "lab:small" }));
  });

  it("sends a prompt typed while connecting after the snapshot, and keeps it shown", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();

    controller.send("Run the model");
    await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(1));
    const socket = FakeSocket.all[0];
    socket.connect();
    expect(socket.sent).toEqual([]); // held until the page shows the session

    socket.receive(IDLE);
    expect(socket.sent).toEqual([{ type: "prompt", text: "Run the model", id: expect.any(String) }]);
    expect(store.getState().items).toContainEqual(
      expect.objectContaining({ kind: "user", text: "Run the model" }),
    );
    expect(store.getState().busy).toBe(true);
  });

  it("changes what is typed while connecting on the page, where it still is", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    const returned = vi.fn();
    controller.setComposerSink(null, returned);
    for (const text of ["simulate", "dropped", "changed"]) controller.send(text);
    controller.send("then plot it", [], true);
    controller.send("use metres", [], true);
    const [dropped, changed, later, now] = store.getState().queue;

    controller.changeQueued(dropped.id, "remove");
    controller.changeQueued(changed.id, "edit");
    controller.changeQueued(now.id, "now");
    expect(returned.mock.calls).toEqual([[{ text: "changed", pastes: [] }]]);
    expect(store.getState().queue).toEqual([later, { ...now, after: false }]);

    await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(1));
    const [socket] = FakeSocket.all;
    socket.connect();
    socket.receive(IDLE);
    expect(socket.sent.map((m) => [m.text, m.after])).toEqual([
      ["simulate", undefined],
      ["then plot it", true],
      ["use metres", false],
    ]);
    expect(store.getState().queue).toMatchObject([{ text: "then plot it" }, { text: "use metres" }]);
  });

  it("holds commands with the messages until the chat is there, in order", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    void controller.startSession();
    controller.send("/approval-mode ask");
    controller.send("/model openai:b");
    controller.send("/add-dir /data");
    controller.send("Run the model");
    controller.send("/compact");
    const waiting = store.getState().queue;
    expect(waiting.map(({ text, command }) => [text, command])).toEqual([
      ["/approval-mode ask", true],
      ["/model openai:b", true],
      ["/add-dir /data", true],
      ["/compact", true],
    ]);
    controller.changeQueued(waiting[2].id, "remove");
    expect(store.getState().queue).toHaveLength(3);
    expect(store.getState().items.some((it) => it.kind === "sys-note")).toBe(false);

    await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(1));
    const [socket] = FakeSocket.all;
    socket.connect();
    expect(socket.sent).toEqual([]);
    socket.receive({ ...IDLE, approval_mode: "auto" });
    expect(socket.sent).toEqual([
      { type: "command", command: "set_approval", arg: "ask" },
      { type: "command", command: "set_model", arg: "openai:b" },
      { type: "prompt", text: "Run the model", id: expect.any(String) },
      { type: "command", command: "compact", arg: "" },
    ]);
    // From here on the server says what waits.
    expect(store.getState().queue).toEqual([]);
    expect(store.getState().items).toMatchObject([
      { kind: "sys-note", text: "Approval policy set to ask." },
      { kind: "user", text: "Run the model" },
    ]);
  });

  it("keeps a held command for the next try when the chat could not start", async () => {
    const create = vi
      .spyOn(api, "createSession")
      .mockRejectedValueOnce(new ApiError(409, "The system image is stale."))
      .mockResolvedValueOnce({ session_id: "s1" });
    const { store, controller } = setup();
    const returned = vi.fn();
    controller.setComposerSink(null, returned);
    const first = controller.startSession();
    controller.setApproval("ask");
    controller.send("Run the model");
    await first;
    expect(returned.mock.calls).toEqual([[{ text: "Run the model", pastes: [] }]]);
    expect(store.getState().queue).toMatchObject([{ text: "/approval-mode ask" }]);

    controller.send("Run the model");
    await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(1));
    expect(create).toHaveBeenCalledTimes(2);
    const [socket] = FakeSocket.all;
    socket.connect();
    socket.receive(IDLE);
    expect(socket.sent.map((m) => m.command ?? m.text)).toEqual(["set_approval", "Run the model"]);
  });

  it("takes nothing meant for one chat into another", async () => {
    let start = (_: { session_id: string }) => {};
    vi.spyOn(api, "createSession").mockReturnValue(new Promise((r) => (start = r)));
    vi.spyOn(api, "stopSession").mockResolvedValue({ ok: true });
    vi.spyOn(api, "resumeSession").mockResolvedValue({ session_id: "s2", kernel_restarted: false });
    const { store, controller } = setup();
    const returned = vi.fn();
    controller.setComposerSink(null, returned);
    const started = controller.startSession();
    controller.setApproval("auto");
    controller.send("Delete the results");

    await controller.resume("s2");
    start({ session_id: "s1" });
    await started;
    const [socket] = FakeSocket.all;
    socket.connect();
    socket.receive(IDLE);
    expect(socket.sent).toEqual([]);
    expect(store.getState()).toMatchObject({ sessionId: "s2", queue: [], items: [] });
    expect(returned.mock.calls).toEqual([[{ text: "Delete the results", pastes: [] }]]);
  });

  it("tells how a command went that ended while the page was elsewhere", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const [socket] = FakeSocket.all;
    socket.connect();
    socket.receive({
      ...IDLE,
      busy: true,
      missed: [
        { type: "error", message: "no such model" },
        { type: "credential_required", provider: "openai", label: "OpenAI", env_var: "K" },
      ],
    });
    // Said in the thread, or asked for; the turn that runs is not taken for ended.
    expect(store.getState().items).toMatchObject([{ kind: "error", message: "no such model" }]);
    expect(store.getState()).toMatchObject({ busy: true, apiKeys: { open: true } });
  });

  it("stays on its session, socket and all, when a switch is refused", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    vi.spyOn(api, "resumeSession").mockRejectedValue(
      new ApiError(409, "session is already open in another connection"),
    );
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);

    await controller.resume("s2");

    expect(socket.readyState).toBe(FakeSocket.OPEN);
    expect(FakeSocket.all).toHaveLength(1);
    expect(store.getState().sessionId).toBe("s1");
    expect(controller.transport.isOpen()).toBe(true);
    expect(store.getState().items.at(-1)).toMatchObject({ kind: "sys-note", level: "warn" });
  });

  it("sends a reply typed during an approval as a reject with the reason", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);
    const card = { type: "interrupt", actions: [{ name: "execute" }], allowlist: [] };

    socket.receive({ ...card, interrupt_id: "a", allowed_decisions: ["approve", "reject"] });
    expect(controller.send("use a safer command")).toBe(true);
    expect(socket.sent.at(-1)).toEqual({
      type: "decision",
      decision: "reject",
      message: "use a safer command",
    });

    socket.receive({ ...card, interrupt_id: "b", allowed_decisions: ["approve"] });
    expect(controller.send("no")).toBe(false); // the card takes no reply: keep the draft
  });

  it("shows a model switch only once the server confirms it", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    store.setState({ model: "openai:a" });
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive({ ...IDLE, model: "openai:a" });

    controller.setModel("openai:b");
    expect(socket.sent.at(-1)).toEqual({ type: "command", command: "set_model", arg: "openai:b" });
    expect(store.getState().model).toBe("openai:a");
    socket.receive({ type: "error", message: "could not apply set_model: no such model" });
    expect(store.getState().model).toBe("openai:a"); // refused: nothing to roll back

    controller.setModel("openai:c");
    const shown = store.getState().items.length;
    socket.receive({ type: "model", model: "openai:c" });
    expect(store.getState().model).toBe("openai:c");
    expect(store.getState().items).toHaveLength(shown); // the control shows it; no note
  });

  it("reads the REPLs again once one got ready, or the agent starts one on another environment", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);
    const refresh = vi.spyOn(controller.setup, "refreshPlugins").mockResolvedValue(true);
    const ready = { type: "repl_setup", name: "Julia", task: null, at: 1, ran: 1, step: "", done: 0, total: 0, log: "" };
    socket.receive({ ...ready, status: "running" });
    expect(refresh).not.toHaveBeenCalled();
    socket.receive({ ...ready, status: "done" });
    expect(refresh).toHaveBeenCalledTimes(1);
    socket.receive({ type: "tool", event: "finished", name: "reset_julia" });
    expect(refresh).toHaveBeenCalledTimes(2);
    // A plot starts Julia too.
    socket.receive({ type: "tool", event: "finished", name: "plot_julia" });
    expect(refresh).toHaveBeenCalledTimes(3);
    // A package a plugin needs may be installed in the shell.
    socket.receive({ type: "tool", event: "finished", name: "execute" });
    expect(refresh).toHaveBeenCalledTimes(4);
    // And a subagent may do any of it.
    socket.receive({
      type: "subagent", task: "t1", message: { type: "tool", event: "finished", name: "run_python" },
    });
    expect(refresh).toHaveBeenCalledTimes(5);
  });

  it("reads the plugins, skills and servers again when a change that waited is applied", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);
    const plugins = vi.spyOn(controller.setup, "refreshPlugins").mockResolvedValue(true);
    const skills = vi.spyOn(controller.setup, "refreshSkills").mockResolvedValue();
    const mcp = vi.spyOn(controller.setup, "refreshMcp").mockResolvedValue();
    store.setState({ mcp: { servers: [], off: false, problem: null, files: { user: "", project: "" } } });

    socket.receive({ type: "plugins_changed" });
    expect([plugins, skills, mcp].map((spy) => spy.mock.calls.length)).toEqual([1, 1, 1]);
  });

  it("is busy while a REPL restarts, so a message waits for its answer", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);
    vi.spyOn(controller.setup, "refreshPlugins").mockResolvedValue(true);

    controller.restartRepl("Julia");
    expect(socket.sent.at(-1)).toEqual({ type: "command", command: "restart_repl", arg: "julia" });
    expect(store.getState().busy).toBe(true);
    controller.send("go on");
    expect(store.getState().queue).toMatchObject([{ text: "go on", after: false }]);
    // Refused, as while a call of it runs on as a job: said, and the page is free.
    socket.receive({ type: "notice", text: "Julia is still running eval-1." });
    expect(store.getState().busy).toBe(false);
    expect(store.getState().items.at(-1)).toMatchObject({ kind: "sys-note", text: "Julia is still running eval-1." });
  });

  it("sends what is typed during a turn, which waits until the server says it joined", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);
    const returned: string[] = [];
    controller.setComposerSink(null, ({ text }) => returned.push(text));
    const users = () => store.getState().items.flatMap((it) => (it.kind === "user" ? [it.text] : []));

    controller.send("simulate");
    socket.receive({ type: "turn_start", text: "simulate", id: socket.sent[0].id });
    controller.send("use metres");
    controller.send("then plot it", [], true);
    expect(users()).toEqual(["simulate"]);
    const [first, second] = store.getState().queue;
    expect([first, second]).toMatchObject([
      { text: "use metres", after: false },
      { text: "then plot it", after: true },
    ]);
    expect(socket.sent.slice(1)).toEqual([
      { type: "prompt", text: "use metres", id: first.id },
      { type: "prompt", text: "then plot it", id: second.id, after: true },
    ]);

    socket.receive({ type: "queue", items: [second] });
    socket.receive({ type: "user", text: "use metres", id: first.id });
    expect(users()).toEqual(["simulate", "use metres"]);
    expect(store.getState()).toMatchObject({ busy: true, queue: [second] });

    // The turn ends, and the one that waited for that begins the next.
    socket.receive({ type: "turn_end", text: "" });
    socket.receive({ type: "queue", items: [] });
    socket.receive({ type: "turn_start", text: "then plot it", id: second.id });
    expect(users()).toEqual(["simulate", "use metres", "then plot it"]);
    expect(store.getState()).toMatchObject({ busy: true, queue: [], lastPrompt: "then plot it" });

    controller.send("and save it");
    expect(controller.editLastQueued()).toBe(true);
    expect(socket.sent.at(-1)).toEqual({
      type: "queued", id: store.getState().queue[0].id, action: "edit",
    });
    socket.receive({ type: "queue", items: [] });
    socket.receive({ type: "returned", text: "and save it" });
    expect(returned).toEqual(["and save it"]);
    expect(controller.editLastQueued()).toBe(false);
  });

  it("shows a message as waiting after all when the server has a turn under way", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive(IDLE);

    controller.send("go on"); // the page did not know of the turn
    const item = { id: String(socket.sent[0].id), text: "go on", after: false };
    socket.receive({ type: "queue", items: [item] });
    expect(store.getState().items.filter((it) => it.kind === "user")).toEqual([]);
    expect(store.getState().queue).toEqual([item]);
  });

  it("is busy while a command that waited is carried out", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive({ ...IDLE, busy: true, turn: [], queue: [] });
    controller.compact();
    expect(socket.sent.at(-1)).toEqual({ type: "command", command: "compact", arg: "" });

    const item = { id: "c", text: "/compact", after: true, command: true };
    socket.receive({ type: "queue", items: [item] });
    socket.receive({ type: "turn_end", text: "" });
    expect(store.getState().busy).toBe(false);
    socket.receive({ type: "queue", items: [{ ...item, running: true }] });
    expect(store.getState().busy).toBe(true);
    socket.receive({ type: "queue", items: [] });
    expect(store.getState().busy).toBe(false);
  });

  it("changes the approval mode under a running turn, and shows it once confirmed", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive({ ...IDLE, approval_mode: "ask" });
    store.setState({ busy: true });
    const shown = store.getState().items.length;

    controller.setApproval("auto");
    expect(socket.sent.at(-1)).toEqual({ type: "command", command: "set_approval", arg: "auto" });
    expect(store.getState().approvalMode).toBe("ask");
    socket.receive({ type: "approval_mode", mode: "auto" });
    expect(store.getState().approvalMode).toBe("auto");
    expect(store.getState().items).toHaveLength(shown); // the control shows it; no note

    controller.setApproval("workspace", true); // typed as a command: said in the thread
    expect(store.getState().items.at(-1)).toMatchObject({ kind: "sys-note" });
    controller.setApproval("bogus");
    expect(socket.sent.at(-1)).toEqual({ type: "command", command: "set_approval", arg: "workspace" });
  });

  it("shows the model a reattached session runs", async () => {
    vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
    const { store, controller } = setup();
    store.setState({ model: "openai:a" });
    await controller.startSession();
    const socket = FakeSocket.all[0];
    socket.connect();
    socket.receive({ ...IDLE, model: "anthropic:z" });
    expect(store.getState().model).toBe("anthropic:z");
  });

  it("gives back what a lost connection kept, and goes on once the server answers", async () => {
    vi.useFakeTimers();
    const { store, controller, socket } = await connected();
    const resume = vi.spyOn(api, "resumeSession").mockRejectedValue(new TypeError("Failed to fetch"));
    const returned = vi.fn();
    controller.setComposerSink(null, returned);
    const notes = () => store.getState().items.filter((it) => it.kind === "sys-note");

    socket.drop();
    controller.send("Run the model");
    await vi.runAllTimersAsync();
    expect(store.getState()).toMatchObject({ reconnecting: false, busy: false, meta: "" });
    expect(returned.mock.calls).toEqual([[{ text: "Run the model", pastes: [] }]]);
    expect(notes()).toHaveLength(1);

    // Still away when the tab is looked at: tried again, and not said again.
    const tries = resume.mock.calls.length;
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.runAllTimersAsync();
    expect(resume.mock.calls.length).toBeGreaterThan(tries);
    expect(notes()).toHaveLength(1);

    controller.send("Run the model");
    resume.mockResolvedValue({ session_id: "s1", kernel_restarted: false });
    await vi.runAllTimersAsync();
    window.dispatchEvent(new Event("online"));
    await vi.runAllTimersAsync();
    const back = FakeSocket.all.at(-1)!;
    back.connect();
    back.receive(IDLE);
    expect(back.sent).toMatchObject([{ type: "prompt", text: "Run the model" }]);
    expect(FakeSocket.all).toHaveLength(2); // one socket, however many events asked
  });

  it("says that it is not connected rather than drop a decision", async () => {
    const { store, controller, socket } = await connected();
    vi.spyOn(api, "resumeSession").mockReturnValue(new Promise(() => {}));
    const card = { type: "interrupt", actions: [{ name: "execute" }], allowlist: [] };
    socket.receive({ ...card, interrupt_id: "a", allowed_decisions: ["approve", "reject"] });
    socket.drop();
    controller.sendDecision("approve");
    expect(controller.send("no, use the other file")).toBe(false); // the draft stays
    const said = store.getState().items.filter((it) => it.kind === "sys-note");
    expect(said.map(({ text }) => text)).toEqual(
      Array(2).fill("Not connected to the session. Try again in a moment."),
    );
    expect(store.getState().pending).not.toBeNull();
    expect(store.getState().busy).toBe(false);
  });

  it("says why a file was not taken in the server's own words", async () => {
    const { store, controller } = await connected();
    const refusal = JSON.stringify({ detail: "upload too large (max 100 MB)" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(refusal, { status: 413 })));
    await controller.upload(new File(["x"], "big.csv"));
    expect(store.getState().items.at(-1)).toMatchObject({ text: "Upload too large (max 100 MB)" });
  });

  it("asks for the key a reopened chat's model lacks, and goes on once it is saved", async () => {
    const { store, controller, socket } = await connected();
    const resume = vi.spyOn(api, "resumeSession").mockRejectedValueOnce(missingKey);

    await controller.resume("old");
    expect(store.getState().apiKeys).toMatchObject({ open: true, required: { provider: "openai" } });
    expect(store.getState().sessionId).toBe("s1");
    expect(socket.readyState).toBe(FakeSocket.OPEN);

    resume.mockResolvedValueOnce({ session_id: "old", kernel_restarted: false });
    controller.closeKeys(true);
    await vi.waitFor(() => expect(store.getState().sessionId).toBe("old"));

    // The same for the open chat, when its connection dropped. Another model will do.
    resume.mockClear().mockRejectedValueOnce(missingKey);
    const reopened = FakeSocket.all.at(-1)!;
    reopened.connect();
    reopened.receive(IDLE);
    reopened.drop();
    await vi.waitFor(() => expect(store.getState().apiKeys.open).toBe(true));
    expect(resume).toHaveBeenCalledTimes(1);
    expect(store.getState().reconnecting).toBe(false);
    resume.mockResolvedValueOnce({ session_id: "old", kernel_restarted: true });
    controller.useAnotherModel();
    controller.setModel("lab:small");
    expect(resume).toHaveBeenLastCalledWith("old", expect.objectContaining({ model: "lab:small" }));
  });

  it("lets a past chat clicked while a new one starts win", async () => {
    let created!: (value: { session_id: string }) => void;
    vi.spyOn(api, "createSession").mockReturnValue(new Promise((r) => (created = r)));
    vi.spyOn(api, "resumeSession").mockResolvedValue({ session_id: "old", kernel_restarted: false });
    const { store, controller } = setup();

    const starting = controller.startSession();
    await controller.resume("old");
    created({ session_id: "new" });
    await starting;

    expect(store.getState().sessionId).toBe("old");
    expect(FakeSocket.all.map((s) => s.url)).toEqual([
      expect.stringContaining("/sessions/old/stream"),
    ]);
  });

  it("starts a new chat when the past one clicked while one was starting is refused", async () => {
    let refuse!: () => void;
    const create = vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "new" });
    vi.spyOn(api, "resumeSession").mockReturnValue(
      new Promise((_, reject) => (refuse = () => reject(new TypeError("no")))),
    );
    const { store, controller } = setup();

    const resumed = controller.resume("old");
    controller.send("Run the model");
    expect(create).not.toHaveBeenCalled(); // not while the other may still open
    refuse();
    await resumed;
    await vi.waitFor(() => expect(store.getState().sessionId).toBe("new"));
    const socket = FakeSocket.all.at(-1)!;
    socket.connect();
    socket.receive(IDLE);
    expect(socket.sent).toContainEqual(expect.objectContaining({ text: "Run the model" }));
  });

  /** A page on "s1" whose other chats open or are refused when the test says so. */
  async function choosing() {
    const page = await connected();
    const answers = new Map<string, (opens: boolean) => void>();
    vi.spyOn(api, "resumeSession").mockImplementation(
      (id) =>
        new Promise((resolve, reject) => {
          answers.set(id, (opens) =>
            opens ? resolve({ session_id: id, kernel_restarted: false }) : reject(new TypeError("no")),
          );
        }),
    );
    const returned: string[] = [];
    page.controller.setComposerSink(null, (draft) => returned.push(draft.text));
    return { ...page, answers, returned };
  }

  it.each([true, false])(
    "gives up a chat that still opens when a new one is started (it opens: %s)",
    async (opens) => {
      const { store, controller, answers } = await choosing();
      vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "new" });
      const old = controller.resume("old");
      await controller.newChat();
      const fresh = FakeSocket.all.at(-1)!;
      fresh.connect();
      fresh.receive(IDLE);
      answers.get("old")!(opens);
      await old;
      controller.send("Run the model");
      expect(FakeSocket.all.at(-1)).toBe(fresh);
      expect(fresh.sent).toContainEqual(expect.objectContaining({ text: "Run the model" }));
      expect(store.getState()).toMatchObject({ sessionId: "new", busy: true });
      expect(store.getState().items.filter((it) => it.kind === "sys-note")).toEqual([]);
    },
  );

  it.each([
    ["is left for the other", true, "a", ["For s1"]],
    ["is gone back to when the other is refused", false, "s1", []],
  ])("a chat that lost its connection while another opens %s", async (_what, opens, ends, back) => {
    const { store, controller, socket, answers, returned } = await choosing();
    const first = controller.resume("b");
    const second = controller.resume("a");
    socket.drop();
    controller.send("For s1");
    expect(store.getState().reconnecting).toBe(false);
    answers.get("b")!(false); // given up for the other: it changes nothing
    await first;
    expect([...answers.keys()]).toEqual(["b", "a"]);
    answers.get("a")!(opens);
    await second;
    if (!opens) await vi.waitFor(() => answers.get("s1")!(true));
    await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(2));
    const now = FakeSocket.all.at(-1)!;
    expect(now.url).toContain(`/sessions/${ends}/`);
    now.connect();
    now.receive(IDLE);
    expect(returned).toEqual(back);
    const sent = now.sent.filter((m) => m.type === "prompt").map((m) => m.text);
    expect(sent).toEqual(opens ? [] : ["For s1"]);
  });
});

describe("live frames of a closed session", () => {
  afterEach(() => {
    framePool.clear();
    vi.restoreAllMocks();
  });

  const entry = (id: string, live: boolean) => ({
    id,
    title: id,
    started: "",
    last_active: "",
    plugins: [],
    live,
  });
  const frame = (sessionId: string, viewId: string) => ({
    sessionId,
    viewId,
    url: `/live/${sessionId}/${viewId}`,
    title: viewId,
    nonce: 0,
  });

  it("are let go when the chat list says the session is no longer live", async () => {
    vi.spyOn(api, "history").mockResolvedValue([
      entry("open", false),
      entry("gone", false),
      entry("kept", true),
    ]);
    const store = createSessionStore();
    const controller = new Controller(store);
    const view = { id: "v", kind: "plot", title: "v", url: "/live/open/v", live: true, poster: "/p.png" };
    store.setState({ sessionId: "open", views: { v: view } as never, viewOrder: ["v"] });
    framePool.register(frame("open", "v"));
    framePool.register(frame("gone", "w"));
    framePool.register(frame("kept", "x"));

    await controller.refreshHistory();

    expect(framePool.viewsOf("gone")).toEqual([]);
    expect(framePool.viewsOf("open")).toEqual([]);
    expect(framePool.viewsOf("kept")).toEqual(["x"]);
    // The open chat's view shows its poster instead.
    expect(store.getState().views.v).toMatchObject({ live: false, url: "/p.png" });
  });
});
