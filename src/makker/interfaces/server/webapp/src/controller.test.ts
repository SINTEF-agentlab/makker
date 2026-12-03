import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, api } from "./api";
import { Controller, preparePopoutDocument } from "./controller";
import { createSessionStore } from "./store";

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
      vi.spyOn(api, "simulators").mockResolvedValue({
        simulators: ["jutuldarcy"], default: "jutuldarcy", details: {},
      }),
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

describe("a folder without a simulator", () => {
  it("starts its sessions with none, named after its plugins", async () => {
    const spies = [
      vi.spyOn(api, "simulators").mockResolvedValue({
        simulators: ["battmo", "jutuldarcy"], default: null, no_simulator: true, details: {},
        branding: { display_name: "OPM Flow" },
      }),
      vi.spyOn(api, "models").mockResolvedValue({ default: null, providers: [], models: [] }),
      vi.spyOn(api, "credentials").mockResolvedValue([]),
      vi.spyOn(api, "liveModels").mockResolvedValue({ models: [] }),
    ];
    const create = vi.spyOn(api, "createSession").mockRejectedValue(new ApiError(409, "stop"));
    const store = createSessionStore();
    const controller = new Controller(store);
    const history = vi.spyOn(controller, "refreshHistory").mockResolvedValue();

    try {
      await controller.init();
      expect(store.getState().sim).toBeNull();
      expect(create.mock.calls[0][0].sim).toBeUndefined();
    } finally {
      for (const spy of [...spies, create, history]) spy.mockRestore();
    }
  });
});

describe("session startup failures", () => {
  it("shows the server refusal and leaves the composer idle", async () => {
    const create = vi
      .spyOn(api, "createSession")
      .mockRejectedValue(new ApiError(409, "Rebuild it with: makker sysimage build"));
    const store = createSessionStore();
    store.setState({ sim: "jutuldarcy", busy: true, working: true });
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
    store.setState({ sim: "jutuldarcy" });
    const controller = new Controller(store);
    vi.spyOn(controller, "sendCanvasHint").mockImplementation(() => undefined);

    await controller.startSession();
    controller.send("Run the model");
    await vi.waitFor(() => expect(create).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(store.getState().busy).toBe(false));

    expect(store.getState().working).toBe(false);
    expect(store.getState().items).toContainEqual(
      expect.objectContaining({ kind: "user", text: "Run the model" }),
    );
    create.mockRestore();
  });
});

/** A WebSocket the test opens, feeds and reads by hand. */
class FakeSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;
  static all: FakeSocket[] = [];
  readyState = FakeSocket.CONNECTING;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;

  constructor(public url: string) {
    FakeSocket.all.push(this);
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }

  close(): void {
    this.readyState = FakeSocket.CLOSED;
  }

  connect(): void {
    this.readyState = FakeSocket.OPEN;
    this.onopen?.();
  }

  receive(msg: unknown): void {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }
}

const IDLE = { type: "snapshot", messages: [], turn: [], busy: false, model: null };

describe("session lifecycle", () => {
  beforeEach(() => {
    FakeSocket.all = [];
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.spyOn(api, "history").mockResolvedValue([]);
    vi.spyOn(api, "version").mockResolvedValue({ makker: null, update: null, simulator: null });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function setup() {
    const store = createSessionStore();
    store.setState({ sim: "jutuldarcy" });
    const controller = new Controller(store);
    vi.spyOn(controller, "sendCanvasHint").mockImplementation(() => undefined);
    return { store, controller };
  }

  it("starts on another model chosen while the first waits for a key", async () => {
    const missingKey = new ApiError(400, {
      error: "credential_required",
      provider: "openai",
      label: "OpenAI",
      env_var: "OPENAI_API_KEY",
    });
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
    expect(choose).toHaveBeenCalledWith("lab:small");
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
    expect(socket.sent).toEqual([{ type: "prompt", text: "Run the model" }]);
    expect(store.getState().items).toContainEqual(
      expect.objectContaining({ kind: "user", text: "Run the model" }),
    );
    expect(store.getState().busy).toBe(true);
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
});
