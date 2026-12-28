import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, type HistoryEntry, type ProjectInfo } from "./api";
import { OpenFolder, ProjectChip, parentFolder } from "./components/Projects";
import { Sidebar } from "./components/Sidebar";
import { Controller } from "./controller";
import { createSessionStore } from "./store";
import { FakeSocket, IDLE, renderWithStore } from "./test/util";

const here: ProjectInfo = { path: "/work/here", name: "here", launch: true };
const other: ProjectInfo = { path: "/work/other", name: "other", launch: false };

const chat = (id: string, project?: string): HistoryEntry => ({
  id,
  title: `Chat ${id}`,
  started: "2026-01-01T00:00:00Z",
  last_active: "2026-01-01T00:00:00Z",
  plugins: [],
  project,
});

/** The prompts a page's only connection sent once the session was there. */
async function sentOnArrival(): Promise<object[]> {
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  FakeSocket.all[0].connect();
  FakeSocket.all[0].receive(IDLE);
  return FakeSocket.all[0].sent.filter((msg) => msg.type === "prompt");
}

beforeEach(() => {
  FakeSocket.all = [];
  vi.stubGlobal("WebSocket", FakeSocket);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

/** What a tab remembers across a reload. */
function leftTab(launch: string | null, project: string, session: string) {
  sessionStorage.setItem("makker.tab", JSON.stringify({ launch, project, session }));
}

/** A page started against the server `server` stands in for. */
async function start() {
  const store = createSessionStore();
  const controller = new Controller(store);
  await controller.init();
  return { store, controller };
}

/** The server as the controller meets it at startup. */
function server(projects: ProjectInfo[], needs_folder = false) {
  return {
    projects: vi.spyOn(api, "projects").mockResolvedValue({ projects, needs_folder }),
    start: vi.spyOn(api, "start").mockImplementation(async (workspace) => ({
      welcome: { display_name: workspace ? "OPM Flow" : "JutulDarcy", examples: [] },
    })),
    models: vi.spyOn(api, "models").mockImplementation(async (workspace) => ({
      default: workspace ? "theirs" : "mine",
      providers: [],
      models: [],
    })),
    credentials: vi.spyOn(api, "credentials").mockResolvedValue([]),
    liveModels: vi.spyOn(api, "liveModels").mockResolvedValue({ models: [] }),
    // One chat in the server's folder, another in the other project.
    history: vi
      .spyOn(api, "history")
      .mockImplementation(async (_limit, workspace) => [chat(workspace ? "b" : "a")]),
    create: vi.spyOn(api, "createSession").mockRejectedValue(new ApiError(409, "stop")),
  };
}

describe("the open project", () => {
  it("is the server's own folder at first, and a chat starts there", async () => {
    const calls = server([here, other]);
    const { store } = await start();

    expect(store.getState().project).toBe("/work/here");
    expect(store.getState().welcome?.display_name).toBe("JutulDarcy");
    expect(calls.create.mock.calls[0][0].workspace).toBeUndefined();
  });

  it("keeps the chat a message has opened while the page started up", async () => {
    const calls = server([here]);
    const store = createSessionStore();
    const controller = new Controller(store);
    calls.projects.mockImplementation(async () => {
      store.getState().setSession("sent-early", "");
      return { projects: [here], needs_folder: false };
    });
    await controller.init();

    expect(calls.create).not.toHaveBeenCalled();
    expect(store.getState().sessionId).toBe("sent-early");
    expect(JSON.parse(sessionStorage.getItem("makker.tab")!).session).toBe("sent-early");
  });

  it("does not decide whose chats are listed: every project's are", async () => {
    server([here, other]);
    const { store } = await start();
    await waitFor(() =>
      expect(store.getState().history).toEqual([chat("a", "/work/here"), chat("b", "/work/other")]),
    );
  });

  it("is the one this tab was in before a reload, with its own plugins and model", async () => {
    leftTab("/work/here", "/work/other", "b");
    const calls = server([here, other]);
    vi.spyOn(api, "resumeSession").mockRejectedValue(new ApiError(404, "no such session"));
    const { store } = await start();

    expect(store.getState().project).toBe("/work/other");
    expect(store.getState().welcome?.display_name).toBe("OPM Flow");
    expect(store.getState().model).toBe("theirs");
    // The chat it showed is gone: a new one starts in that project.
    expect(calls.create.mock.calls[0][0].workspace).toBe("/work/other");
  });

  it("is the server's folder, not the one used last, when the server runs from a project", async () => {
    localStorage.setItem("makker.project", "/work/other");
    const calls = server([here, other]);
    const { store } = await start();
    expect(store.getState().project).toBe("/work/here");
    expect(calls.create.mock.calls[0][0].workspace).toBeUndefined();
  });

  it("is the server's folder when the tab was there under a server started elsewhere", async () => {
    leftTab("/work/elsewhere", "/work/other", "b");
    const resume = vi.spyOn(api, "resumeSession");
    server([here, other]);
    const { store } = await start();
    expect(store.getState().project).toBe("/work/here");
    expect(resume).not.toHaveBeenCalled();
  });

  it("is the one used last when the server runs outside a project", async () => {
    localStorage.setItem("makker.project", "/work/other");
    const first: ProjectInfo = { path: "/work/first", name: "first", launch: false };
    server([first, other], true);
    const { store } = await start();
    expect(store.getState().project).toBe("/work/other");
    expect(store.getState().needsFolder).toBe(false);
  });

  it("falls back to the server's folder when the remembered one is off the list", async () => {
    leftTab("/work/here", "/work/gone", "b");
    server([here, other]);
    const { store } = await start();
    expect(store.getState().project).toBe("/work/here");
  });

  it("comes back to the chat a reload left, running turn and all, rather than start one", async () => {
    leftTab("/work/here", "/work/other", "b");
    const calls = server([here, other]);
    const resume = vi
      .spyOn(api, "resumeSession")
      .mockRejectedValueOnce(new ApiError(409, "session is already open in another connection"))
      .mockResolvedValue({ session_id: "b", kernel_restarted: false });
    const store = createSessionStore();
    const controller = new Controller(store);
    const open = vi.spyOn(controller.transport, "open").mockImplementation(() => {});
    await controller.init();

    // Once more after the server let go of the old page's socket.
    expect(resume).toHaveBeenCalledTimes(2);
    expect(calls.create).not.toHaveBeenCalled();
    expect(open).toHaveBeenCalledWith("b");
    expect(store.getState().sessionId).toBe("b");
    expect(store.getState().project).toBe("/work/other");
  });

  it("asks for the key that chat's model lacks, and comes back to it once it is saved", async () => {
    leftTab("/work/here", "/work/here", "a");
    const calls = server([here, other]);
    const required = { provider: "openai", label: "OpenAI", env_var: "OPENAI_API_KEY" };
    vi.spyOn(api, "resumeSession")
      .mockRejectedValueOnce(new ApiError(400, { error: "credential_required", ...required }))
      .mockResolvedValue({ session_id: "a", kernel_restarted: false });
    const store = createSessionStore();
    const controller = new Controller(store);
    vi.spyOn(controller.transport, "open").mockImplementation(() => {});
    await controller.init();
    expect(store.getState().apiKeys).toEqual({ open: true, required });

    controller.closeKeys(true);
    await waitFor(() => expect(store.getState().sessionId).toBe("a"));
    expect(calls.create).not.toHaveBeenCalled();
  });

  it("sends a message typed while it comes back to that chat, not to a new one", async () => {
    leftTab("/work/here", "/work/here", "a");
    const calls = server([here, other]);
    let resumed = (_: { session_id: string; kernel_restarted: boolean }) => {};
    const resume = vi.spyOn(api, "resumeSession").mockReturnValue(new Promise((r) => (resumed = r)));
    const store = createSessionStore();
    const controller = new Controller(store);
    const started = controller.init();
    await waitFor(() => expect(resume).toHaveBeenCalled());

    controller.send("carry on");
    resumed({ session_id: "a", kernel_restarted: true });
    await started;

    expect(calls.create).not.toHaveBeenCalled();
    expect(store.getState().sessionId).toBe("a");
    expect(await sentOnArrival()).toEqual([
      { type: "prompt", text: "carry on", id: expect.any(String) },
    ]);
  });

  it.each([
    ["the one chat it starts", null, "new"],
    ["the chat it showed before a reload", "a", "a"],
  ])("sends a message typed while the page loads to %s", async (_, before, opened) => {
    if (before) leftTab("/work/here", "/work/here", before);
    const calls = server([here, other]);
    calls.create.mockResolvedValue({ session_id: "new" });
    vi.spyOn(api, "resumeSession").mockResolvedValue({ session_id: "a", kernel_restarted: false });
    let read = (_: object) => {};
    calls.start.mockReturnValue(new Promise((r) => (read = r)));
    const store = createSessionStore();
    const controller = new Controller(store);
    const started = controller.init();
    await waitFor(() => expect(calls.start).toHaveBeenCalled());

    controller.send("Run the model");
    await new Promise((r) => setTimeout(r)); // time enough to have started one for it
    read({});
    await started;

    expect(await sentOnArrival()).toEqual([
      { type: "prompt", text: "Run the model", id: expect.any(String) },
    ]);
    expect(FakeSocket.all[0].url).toContain(`/sessions/${opened}/`);
  });

  it("starts a chat for a message typed while the page failed to load", async () => {
    const calls = server([here]);
    calls.create.mockResolvedValue({ session_id: "new" });
    calls.projects.mockRejectedValue(new Error("offline"));
    const controller = new Controller(createSessionStore());
    const started = controller.init();
    controller.send("Run the model");
    await expect(started).rejects.toThrow("offline");
    expect(await sentOnArrival()).toMatchObject([{ text: "Run the model" }]);
  });

  it("changes with a new chat in another project", async () => {
    const calls = server([here, other]);
    const { store, controller } = await start();

    await controller.newChatIn("/work/other");

    expect(localStorage.getItem("makker.project")).toBe("/work/other");
    expect(store.getState().model).toBe("theirs");
    expect(calls.create.mock.lastCall?.[0].workspace).toBe("/work/other");
  });

  it("starts the chat in a project chosen while one was still starting elsewhere", async () => {
    const calls = server([here, other]);
    let answer = (_: { session_id: string }) => {};
    calls.create.mockImplementation(({ workspace }) =>
      workspace ? Promise.resolve({ session_id: "there" }) : new Promise((r) => (answer = r)),
    );
    const stop = vi.spyOn(api, "stopSession").mockResolvedValue({ ok: true });
    const store = createSessionStore();
    const controller = new Controller(store);
    const open = vi.spyOn(controller.transport, "open").mockImplementation(() => {});
    const started = controller.init();
    await waitFor(() => expect(calls.create).toHaveBeenCalledTimes(1));

    await controller.newChatIn("/work/other");
    expect(calls.create.mock.lastCall?.[0].workspace).toBe("/work/other");
    expect(store.getState().sessionId).toBe("there");

    // The first folder's session answers late: nobody uses it.
    answer({ session_id: "here" });
    await started;
    expect(store.getState().project).toBe("/work/other");
    expect(store.getState().sessionId).toBe("there");
    expect(open.mock.calls).toEqual([["there"]]);
    expect(stop).toHaveBeenCalledWith("here");
  });

  it("says nothing of a start that fails after another project was chosen", async () => {
    const calls = server([here, other]);
    let refuse = (_: Error) => {};
    calls.create.mockImplementation(({ workspace }) =>
      workspace ? new Promise(() => {}) : new Promise((_, r) => (refuse = r)),
    );
    const store = createSessionStore();
    const controller = new Controller(store);
    const started = controller.init();
    await waitFor(() => expect(calls.create).toHaveBeenCalledTimes(1));

    void controller.newChatIn("/work/other");
    await waitFor(() => expect(calls.create).toHaveBeenCalledTimes(2));
    refuse(new ApiError(409, "stop"));
    await started;

    // The chat for the other project is still starting, and a prompt waits for it.
    expect(store.getState().meta).toBe("starting the session…");
    expect(store.getState().items.some((item) => item.kind === "sys-note")).toBe(false);
    controller.send("Run the model");
    expect(calls.create).toHaveBeenCalledTimes(2);
  });

  it("keeps to the project chosen last when an earlier choice answers late", async () => {
    const b: ProjectInfo = { path: "/work/b", name: "b", launch: false };
    const c: ProjectInfo = { path: "/work/c", name: "c", launch: false };
    const calls = server([here, b, c]);
    const menu = (model: string) => ({ default: model, providers: [], models: [] });
    let late = (_: ReturnType<typeof menu>) => {};
    calls.models.mockImplementation((workspace) =>
      workspace === "/work/b"
        ? new Promise((r) => (late = r))
        : Promise.resolve(menu(workspace ? "model-c" : "mine")),
    );
    const { store, controller } = await start();

    const first = controller.newChatIn("/work/b");
    await controller.newChatIn("/work/c");
    late(menu("model-b"));
    await first;

    expect(store.getState().project).toBe("/work/c");
    expect(store.getState().model).toBe("model-c");
    // One chat was started after the first: in the open project, on its model.
    expect(calls.create.mock.calls.slice(1).map(([body]) => [body.workspace, body.model])).toEqual(
      [["/work/c", "model-c"]],
    );
  });

  it("stays, model and all, when a chat in another project cannot be reopened", async () => {
    server([here, other]);
    const { store, controller } = await start();
    // The open session runs a model that was picked for it, not the folder's.
    store.setState({ sessionId: "a", model: "picked" });
    const resume = vi.spyOn(api, "resumeSession").mockRejectedValue(new ApiError(409, "in use"));

    await controller.resume("b", "/work/other");

    expect(resume).toHaveBeenCalled();
    expect(store.getState().sessionId).toBe("a");
    expect(store.getState().project).toBe("/work/here");
    expect(store.getState().model).toBe("picked");
    expect(store.getState().welcome?.display_name).toBe("JutulDarcy");
    expect(localStorage.getItem("makker.project")).toBeNull();
  });

  it("follows a chat that is reopened, once it has been", async () => {
    server([here, other]);
    const { store, controller } = await start();
    store.setState({ sessionId: "a", model: "picked" });
    let answer = (_: { session_id: string; kernel_restarted: boolean }) => {};
    vi.spyOn(api, "resumeSession").mockReturnValue(new Promise((r) => (answer = r)));
    const open = vi.spyOn(controller.transport, "open").mockImplementation(() => {});

    const resumed = controller.resume("b", "/work/other");
    // A resume can take minutes: until it answers the page is where it was.
    await new Promise((r) => setTimeout(r, 20));
    expect(store.getState().project).toBe("/work/here");
    expect(store.getState().model).toBe("picked");

    answer({ session_id: "b", kernel_restarted: true });
    await resumed;
    expect(store.getState().project).toBe("/work/other");
    expect(store.getState().sessionId).toBe("b");
    expect(store.getState().welcome?.display_name).toBe("OPM Flow");
    expect(localStorage.getItem("makker.project")).toBe("/work/other");
    expect(open).toHaveBeenCalledWith("b");
  });

  it("is a folder as soon as it is opened, while its first chat still starts", async () => {
    const calls = server([here]);
    const { store, controller } = await start();
    vi.spyOn(api, "openProject").mockResolvedValue(other);
    calls.projects.mockResolvedValue({ projects: [here, other] });
    // A new project's first session makes its environment, which takes minutes.
    calls.create.mockReturnValue(new Promise(() => {}));

    const waiting = new Promise((r) => setTimeout(() => r("still waiting"), 100));
    expect(await Promise.race([controller.addProject("/work/other"), waiting])).toBeNull();
    expect(store.getState().project).toBe("/work/other");
    await waitFor(() => expect(calls.create.mock.lastCall?.[0].workspace).toBe("/work/other"));
  });

  it("gives way to the server's folder when it is taken off the list", async () => {
    const calls = server([here, other]);
    const { store, controller } = await start();
    await controller.newChatIn("/work/other");
    const close = vi.spyOn(api, "closeProject").mockResolvedValue({ ok: true });
    calls.projects.mockResolvedValue({ projects: [here] });

    await controller.closeProject("/work/other");

    expect(close).toHaveBeenCalledWith("/work/other");
    expect(store.getState().projects).toEqual([here]);
    expect(store.getState().project).toBe("/work/here");
  });
});

describe("a server started outside a project", () => {
  it("opens the project used last", async () => {
    const calls = server([other], true);
    const { store } = await start();
    expect(store.getState().project).toBe("/work/other");
    expect(store.getState().needsFolder).toBe(false);
    expect(calls.create.mock.calls[0][0].workspace).toBe("/work/other");
  });

  it("asks for a folder again when its last project is taken off the list", async () => {
    const calls = server([other], true);
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "/home/me" });
    const { store, controller } = renderWithStore(<Sidebar collapsed={false} />);
    await act(() => controller.init());
    vi.spyOn(api, "closeProject").mockResolvedValue({ ok: true });
    calls.projects.mockResolvedValue({ projects: [], needs_folder: true });

    await act(() => controller.closeProject("/work/other"));

    expect(store.getState().project).toBeNull();
    expect(store.getState().needsFolder).toBe(true);
    expect(screen.getByRole("button", { name: "Open folder" })).toBeTruthy();
    expect(await screen.findByRole("textbox", { name: "Folder path" })).toBeTruthy();
  });

  it("starts no chat without a folder, and asks for one", async () => {
    const calls = server([], true);
    vi.spyOn(api, "folders").mockResolvedValue({ folders: ["/home/me/work"], home: "/home/me" });
    const { store, controller } = renderWithStore(<Sidebar collapsed={false} />);
    await act(() => controller.init());

    expect(calls.create).not.toHaveBeenCalled();
    expect(store.getState().needsFolder).toBe(true);
    // The dialog is up, starting from the home folder.
    const field = (await screen.findByRole("textbox", { name: "Folder path" })) as HTMLInputElement;
    await waitFor(() => expect(field.value).toBe("/home/me/"));

    // A folder is opened: it is the project, and its chat starts.
    vi.spyOn(api, "openProject").mockResolvedValue(other);
    calls.projects.mockResolvedValue({ projects: [other], needs_folder: true });
    fireEvent.change(field, { target: { value: "/work/other" } });
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    await waitFor(() => expect(store.getState().project).toBe("/work/other"));
    expect(store.getState().needsFolder).toBe(false);
    await waitFor(() => expect(calls.create.mock.lastCall?.[0].workspace).toBe("/work/other"));
  });
});

describe("the sidebar's projects", () => {
  function sidebar(history = [chat("a", "/work/here"), chat("b", "/work/other")]) {
    const rendered = renderWithStore(<Sidebar collapsed={false} />);
    act(() =>
      rendered.store.setState({
        projects: [here, other],
        project: "/work/here",
        sessionId: "a",
        history,
      }),
    );
    return rendered;
  }

  it("lists each folder with its chats under it", () => {
    const { container } = sidebar();
    const rows = [...container.querySelectorAll(".project-row")];
    expect(rows.map((r) => r.textContent)).toEqual(["here", "other"]);
    expect(rows[0].classList.contains("current")).toBe(true);
    expect(rows[0].nextElementSibling?.textContent).toContain("Chat a");
    expect(rows[1].nextElementSibling?.textContent).toContain("Chat b");
  });

  it("reopens a chat in the project it belongs to", () => {
    const { controller } = sidebar();
    const resume = vi.spyOn(controller, "resume").mockResolvedValue();
    fireEvent.click(screen.getByTitle("Chat b"));
    expect(resume).toHaveBeenCalledWith("b", "/work/other");
  });

  it("shows a chat that has not started under its project", () => {
    const { container, store } = sidebar();
    expect(screen.queryByText("New chat", { selector: ".history-open" })).toBeNull();
    act(() => store.setState({ sessionId: "new", project: "/work/other" }));
    const rows = [...container.querySelectorAll(".project-row")];
    expect(rows[1].nextElementSibling?.firstElementChild?.textContent).toBe("New chat");
  });

  it("folds a project's chats away, and remembers it", () => {
    sidebar();
    fireEvent.click(screen.getByRole("button", { name: "other" }));
    expect(screen.queryByText("Chat b")).toBeNull();
    expect(screen.getByText("Chat a")).toBeTruthy();
    expect(JSON.parse(localStorage.getItem("makker.projects.closed") ?? "")).toEqual([
      "/work/other",
    ]);
    fireEvent.click(screen.getByRole("button", { name: "other" }));
    expect(screen.getByText("Chat b")).toBeTruthy();
  });

  it("shows a project's first chats until asked for the rest", () => {
    const many = Array.from({ length: 8 }, (_, i) => chat(`m${i}`, "/work/other"));
    const { container } = sidebar([chat("a", "/work/here"), ...many]);
    const chats = () => container.querySelectorAll(".project-chats")[1].querySelectorAll(".history-item");
    expect(chats().length).toBe(6);
    fireEvent.click(screen.getByRole("button", { name: "Show 2 more" }));
    expect(chats().length).toBe(8);
  });

  it("starts a chat from a project's plus, and removes one from its menu", () => {
    const { controller } = sidebar();
    const start = vi.spyOn(controller, "newChatIn").mockResolvedValue();
    const close = vi.spyOn(controller, "closeProject").mockResolvedValue();

    fireEvent.click(screen.getByRole("button", { name: "New chat in other" }));
    expect(start).toHaveBeenCalledWith("/work/other");

    fireEvent.click(screen.getByRole("button", { name: "Options for other" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Remove from list" }));
    expect(close).toHaveBeenCalledWith("/work/other");

    // Every project downloads; the one Makker was started in stays on the list.
    fireEvent.click(screen.getByRole("button", { name: "Options for here" }));
    expect(screen.getByRole("menuitem", { name: "Download" })).toBeTruthy();
    expect(screen.queryByRole("menuitem", { name: "Remove from list" })).toBeNull();
  });

  it("is the plain list of chats for a server that names no projects", () => {
    const { container, store } = renderWithStore(<Sidebar collapsed={false} />);
    act(() => store.getState().setHistory([chat("a")]));
    expect(container.querySelector(".sidebar-section")?.textContent).toBe("Chats");
    expect(container.querySelector(".project-row")).toBeNull();
    expect(screen.queryByText("Open folder")).toBeNull();
  });

  it("offers Open folder, starting from where the open project lies", async () => {
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "/home/me" });
    sidebar();
    fireEvent.click(screen.getByRole("button", { name: "Open folder" }));
    const field = await screen.findByRole("textbox", { name: "Folder path" });
    expect((field as HTMLInputElement).value).toBe("/work/");
  });
});

describe("Open folder", () => {
  it("lists the folders a typed path can go on to, and a click goes on to one", async () => {
    const folders = vi
      .spyOn(api, "folders")
      .mockImplementation(async (prefix) => ({
        folders: prefix === "/work/" ? ["/work/here", "/work/other"] : [],
        home: "/home/me",
      }));
    renderWithStore(<OpenFolder from="/work/" onClose={() => {}} />);

    fireEvent.click(await screen.findByRole("option", { name: "other" }));
    const field = screen.getByRole("textbox", { name: "Folder path" }) as HTMLInputElement;
    expect(field.value).toBe("/work/other/");
    await waitFor(() => expect(folders).toHaveBeenLastCalledWith("/work/other/"));
  });

  it("completes with Tab when one folder is left", async () => {
    vi.spyOn(api, "folders").mockResolvedValue({ folders: ["/work/other"], home: "" });
    renderWithStore(<OpenFolder from="/work/o" onClose={() => {}} />);
    await screen.findByRole("option", { name: "other" });
    const field = screen.getByRole("textbox", { name: "Folder path" }) as HTMLInputElement;
    fireEvent.keyDown(field, { key: "Tab" });
    expect(field.value).toBe("/work/other/");
  });

  it("opens the folder, or says why the server would not", async () => {
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "" });
    const onClose = vi.fn();
    const { controller } = renderWithStore(<OpenFolder from="/work/none" onClose={onClose} />);
    const add = vi
      .spyOn(controller, "addProject")
      .mockResolvedValueOnce({ text: "There is no folder /work/none.", missing: true })
      .mockResolvedValueOnce(null);

    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(await screen.findByText("There is no folder /work/none.")).toBeTruthy();
    expect(onClose).not.toHaveBeenCalled();

    const field = screen.getByRole("textbox", { name: "Folder path" });
    fireEvent.change(field, { target: { value: "/work/other" } });
    expect(screen.queryByText("There is no folder /work/none.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(add).toHaveBeenLastCalledWith("/work/other", false);
  });

  it("offers to make a folder that is not there", async () => {
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "" });
    const onClose = vi.fn();
    const { controller } = renderWithStore(<OpenFolder from="/work/new" onClose={onClose} />);
    const add = vi
      .spyOn(controller, "addProject")
      .mockResolvedValueOnce({ text: "There is no folder /work/new.", missing: true })
      .mockResolvedValueOnce(null);

    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    fireEvent.click(await screen.findByRole("button", { name: "Create" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(add).toHaveBeenLastCalledWith("/work/new", true);
  });

  describe("New folder", () => {
    const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
    const pathField = () => screen.getByRole("textbox", { name: "Folder path" }) as HTMLInputElement;
    const nameField = () =>
      screen.queryByRole("textbox", { name: "New folder name" }) as HTMLInputElement | null;

    beforeEach(() => {
      vi.spyOn(api, "folders").mockResolvedValue({ folders: ["/work/other"], home: "" });
    });

    it("makes a named folder in the one shown, and opens it", async () => {
      const onClose = vi.fn();
      const { controller } = renderWithStore(<OpenFolder from="/work/" onClose={onClose} />);
      const add = vi.spyOn(controller, "addProject").mockResolvedValue(null);

      fireEvent.click(button("New folder"));
      expect(document.activeElement).toBe(nameField());
      expect(button("Create").disabled).toBe(true);
      fireEvent.change(nameField()!, { target: { value: "co2 study " } });
      fireEvent.click(button("Create"));
      await waitFor(() => expect(onClose).toHaveBeenCalled());
      expect(add.mock.calls).toEqual([["/work/co2 study", true]]);
    });

    it("takes the start of a name from the path, but goes into a folder that is there", async () => {
      renderWithStore(<OpenFolder from="/work/co2" onClose={() => {}} />);
      await screen.findByRole("option", { name: "other" });
      fireEvent.click(button("New folder"));
      expect([pathField().value, nameField()!.value]).toEqual(["/work/", "co2"]);

      fireEvent.change(pathField(), { target: { value: "/work/other" } });
      fireEvent.click(button("New folder"));
      expect([pathField().value, nameField()!.value]).toEqual(["/work/other/", ""]);
    });

    it("is left by Escape, the button, or going to another folder, with the dialog open", async () => {
      const onClose = vi.fn();
      renderWithStore(<OpenFolder from="/work/" onClose={onClose} />);
      const leave = [
        () => fireEvent.keyDown(nameField()!, { key: "Escape" }),
        () => fireEvent.click(button("New folder")),
        () => fireEvent.click(screen.getByRole("option", { name: "other" })),
      ];
      await screen.findByRole("option", { name: "other" });
      for (const act of leave) {
        fireEvent.click(button("New folder"));
        expect(nameField()).toBeTruthy();
        act();
        expect(nameField()).toBeNull();
        expect(button("Open").disabled).toBe(false);
      }
      expect(onClose).not.toHaveBeenCalled();
    });

    it("says when the name is taken, and takes another", async () => {
      const { controller } = renderWithStore(<OpenFolder from="/work/" onClose={() => {}} />);
      vi.spyOn(controller, "addProject").mockResolvedValue({
        text: "/work/other is already there.",
        missing: false,
      });
      fireEvent.click(button("New folder"));
      fireEvent.change(nameField()!, { target: { value: "other" } });
      fireEvent.click(button("Create"));
      expect(await screen.findByText("/work/other is already there.")).toBeTruthy();
      fireEvent.change(nameField()!, { target: { value: "other2" } });
      expect(screen.queryByText("/work/other is already there.")).toBeNull();
      expect(button("Create").disabled).toBe(false);
    });
  });

  it("makes the folder only when told to, and opens it", async () => {
    server([here]);
    const { controller } = await start();
    const open = vi.spyOn(api, "openProject").mockResolvedValue(other);
    vi.spyOn(controller, "newChatIn").mockResolvedValue();
    open.mockRejectedValueOnce(new ApiError(404, "There is no folder /work/other."));

    expect(await controller.addProject("/work/other")).toEqual({
      text: "There is no folder /work/other.",
      missing: true,
    });
    expect(await controller.addProject("/work/other", true)).toBeNull();
    expect(open).toHaveBeenLastCalledWith("/work/other", true);
  });

  it("asks with the system's dialog in the desktop app", async () => {
    const pickFolder = vi.fn().mockResolvedValue("/work/new");
    vi.stubGlobal("makkerDesktop", { pickFolder });
    const add = vi.spyOn(Controller.prototype, "addProject").mockResolvedValue(null);
    const onClose = vi.fn();
    const view = renderWithStore(<OpenFolder from="/work/" onClose={onClose} />);
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(pickFolder).toHaveBeenCalledWith("Choose a folder for Makker to work in", "Open", "/work/");
    expect(add).toHaveBeenCalledWith("/work/new", false);
    expect(screen.queryByRole("dialog")).toBeNull();
    view.unmount();

    // Closed without a folder: nothing is opened.
    pickFolder.mockResolvedValue(null);
    add.mockClear();
    onClose.mockClear();
    renderWithStore(<OpenFolder from="/work/" onClose={onClose} />).unmount();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(add).not.toHaveBeenCalled();
  });

  it("says why the server would not open a folder picked in the desktop app", async () => {
    vi.stubGlobal("makkerDesktop", { pickFolder: async () => "/home/me" });
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "/home/me" });
    vi.spyOn(Controller.prototype, "addProject").mockResolvedValue({
      text: "Not a project folder.",
      missing: false,
    });
    renderWithStore(<OpenFolder from="/work/" onClose={() => {}} />);
    expect(await screen.findByText("Not a project folder.")).toBeInTheDocument();
    expect(screen.getByLabelText("Folder path")).toHaveValue("/home/me");
  });

  it("starts from the folder above, whichever way the path is written", () => {
    expect(parentFolder("/work/here")).toBe("/work/");
    expect(parentFolder("/work/here/")).toBe("/work/");
    expect(parentFolder("C:\\work\\here")).toBe("C:\\work\\");
    expect(parentFolder("")).toBe("");
  });
});

describe("the project under the message box", () => {
  function chip() {
    const rendered = renderWithStore(<ProjectChip />);
    act(() => rendered.store.setState({ projects: [here, other], project: "/work/here" }));
    return rendered;
  }

  it("moves a chat that has not started to another project", () => {
    const { controller } = chip();
    const start = vi.spyOn(controller, "newChatIn").mockResolvedValue();
    fireEvent.click(screen.getByRole("button", { name: "Project: /work/here" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "here",
      "other",
      "Open folder…",
    ]);
    fireEvent.click(screen.getByRole("menuitem", { name: "here" }));
    expect(start).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Project: /work/here" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "other" }));
    expect(start).toHaveBeenCalledWith("/work/other");
  });

  it("shows the project's files once the chat has started", () => {
    const { store } = chip();
    act(() => store.setState({ sessionId: "s1" }));
    act(() => store.getState().addUser("hello"));
    const button = screen.getByRole("button", { name: /here/ });
    expect(button.title).toBe("Show the project's files\n/work/here");
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.click(button);
    expect(store.getState().activeView).toBe("files");
  });
});
