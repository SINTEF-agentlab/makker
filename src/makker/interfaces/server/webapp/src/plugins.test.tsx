import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { api, ApiError, type PluginInfo, type PluginsListing } from "./api";
import { SysNote } from "./components/messages";
import { Plugins } from "./components/Plugins";
import { Topbar } from "./components/Topbar";
import { renderWithStore } from "./test/util";

function plugin(name: string, label: string, extra: Partial<PluginInfo> = {}): PluginInfo {
  return {
    name,
    label,
    description: `${label} for the session.`,
    origin: "user",
    on: false,
    note: "",
    needs: [],
    servers: [],
    ...extra,
  };
}

const listing: PluginsListing = {
  plugins: [
    plugin("flowsim", "FlowSim"),
    plugin("heatsim", "HeatSim", { on: true, note: "From the next session" }),
    plugin("tides", "Tides", {
      on: true,
      servers: ["tide-server"],
      needs: [
        { what: "tidetool", ready: true, optional: false, detail: "/usr/bin/tidetool" },
        {
          what: "Python package tidepackage",
          ready: false,
          optional: false,
          detail: "`%pip install tidepackage` in the Python REPL installs it",
        },
      ],
    }),
    plugin("currents", "Currents"),
  ],
  problems: ["there is no plugin named `gone`"],
};

function open(plugins: PluginsListing = listing) {
  const utils = renderWithStore(<Plugins />);
  vi.spyOn(api, "plugins").mockResolvedValue(plugins);
  act(() => utils.store.setState({ sessionId: "s1", plugins, pluginsOpen: true }));
  return utils;
}

const row = (label: string) => screen.getByText(label).closest(".mcp-server") as HTMLElement;

describe("the Plugins dialog", () => {
  it("says so when there are none", () => {
    open({ plugins: [], problems: [] });
    expect(screen.getByText("No plugins yet.")).toBeTruthy();
  });

  it("says that it reads the list, and that a session that is not running has none", async () => {
    const { store } = renderWithStore(<Plugins />);
    let answer = (_: PluginsListing | null) => {};
    vi.spyOn(api, "plugins").mockReturnValue(new Promise((r) => (answer = r)));
    act(() => store.setState({ sessionId: "s1", pluginsOpen: true }));
    expect(screen.getByText("Reading…")).toBeTruthy();

    await act(async () => answer(null));
    expect(screen.getByText("The session is not running. Send a message to resume it.")).toBeTruthy();
    expect(screen.queryByText("Reading…")).toBeNull();
  });

  it("lists what is on first, then what can be added", () => {
    open();
    const groups = screen.getAllByRole("group");
    expect(groups.map((g) => g.getAttribute("aria-label"))).toEqual([
      "In this session",
      "Can be added",
    ]);
    expect(within(groups[0]).getAllByRole("switch").map((s) => s.getAttribute("aria-label"))).toEqual([
      "Use HeatSim",
      "Use Tides",
    ]);
    expect(screen.getByRole("switch", { name: "Use Tides" }).getAttribute("aria-checked")).toBe(
      "true",
    );
    expect(
      screen.getByRole("switch", { name: "Use Currents" }).getAttribute("aria-checked"),
    ).toBe("false");
    expect(within(row("HeatSim")).getByText("From the next session")).toBeTruthy();
    expect(within(row("Tides")).getByText("Needs setup")).toBeTruthy();
    // An entry of the session's list that names nothing is said below the list.
    expect(screen.getByText("there is no plugin named `gone`")).toBeTruthy();
  });

  it("opens a plugin to show what it needs and the servers it starts", () => {
    open();
    // A plugin of the session that lacks something is open from the start.
    expect(within(row("Tides")).getByRole("button", { name: /^Tides/ }).getAttribute("aria-expanded")).toBe("true");
    const needs = within(screen.getByRole("list", { name: "What Tides needs" }));
    expect(needs.getAllByRole("listitem")).toHaveLength(2);
    expect(needs.getByText("Missing")).toBeTruthy();
    expect(needs.getByText("%pip install tidepackage").tagName).toBe("CODE");
    expect(screen.getByText("Starts the MCP server tide-server.")).toBeTruthy();
    // One with nothing more to say opens too, for its line in full.
    const currents = within(row("Currents")).getByRole("button", { name: /^Currents/ });
    fireEvent.click(currents);
    expect(currents.getAttribute("aria-expanded")).toBe("true");
    expect(screen.queryByRole("list", { name: "What Tides needs" })).toBeNull();
  });

  it("turns a plugin on, and says why a change was refused", async () => {
    open();
    const change = vi
      .spyOn(api, "changePlugin")
      .mockResolvedValueOnce(listing)
      .mockRejectedValueOnce(new Error("wait for the turn to end, then try again"));
    fireEvent.click(screen.getByRole("switch", { name: "Use Currents" }));
    await waitFor(() => expect(change).toHaveBeenCalledWith("s1", "currents", true));
    fireEvent.click(screen.getByRole("switch", { name: "Use Tides" }));
    await waitFor(() => expect(change).toHaveBeenLastCalledWith("s1", "tides", false));
    expect(await screen.findByText(/wait for the turn to end/)).toBeTruthy();
  });

  it("shows a change while it runs, and takes no other until it has answered", async () => {
    vi.useFakeTimers();
    try {
      const { store } = open();
      // A plugin with Julia packages is minutes in the making.
      let answer = (_: PluginsListing) => {};
      const change = vi
        .spyOn(api, "changePlugin")
        .mockReturnValue(new Promise((r) => (answer = r)));
      fireEvent.click(screen.getByRole("switch", { name: "Use Currents" }));
      expect(within(row("Currents")).getByText("Adding…")).toBeTruthy();
      for (const other of screen.getAllByRole("switch")) expect(other).toBeDisabled();
      fireEvent.click(screen.getByRole("switch", { name: "Use Tides" }));
      expect(change).toHaveBeenCalledTimes(1);
      // A long wait says what it is.
      act(() => void vi.advanceTimersByTime(5000));
      const note = within(row("Currents")).getByText("Preparing…");
      expect(note.getAttribute("title")).toMatch(/minutes the first time/);
      const setup = { name: "Julia", task: null, at: 1, startedAt: 1, status: "running" as const, step: "", log: "" };
      act(() => store.setState({ setups: [{ ...setup, done: 12, total: 40 }] }));
      expect(note.textContent).toBe("Preparing… 12 of 40");

      await act(async () => answer(listing));
      expect(screen.queryByText(/Adding…/)).toBeNull();
      expect(screen.getByRole("switch", { name: "Use Tides" })).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("says the server's refusal as a sentence", async () => {
    const { store, controller } = open();
    vi.spyOn(api, "changePlugin").mockRejectedValue(new ApiError(409, "answer the pending approval first"));
    act(() => store.setState({ pluginsOpen: false }));
    await act(async () => void (await controller.setup.changePlugin("currents", true)));
    expect(store.getState().items).toContainEqual(
      expect.objectContaining({ kind: "sys-note", text: "Answer the pending approval first" }),
    );
  });

  it("does not show again a refusal that came while it was closed", async () => {
    const { store } = open();
    let refuse = (_: unknown) => {};
    vi.spyOn(api, "changePlugin").mockReturnValue(new Promise((_, r) => (refuse = r)));
    fireEvent.click(screen.getByRole("switch", { name: "Use Currents" }));
    act(() => store.setState({ pluginsOpen: false }));
    await act(async () => refuse(new ApiError(409, "Answer the pending approval first.")));

    act(() => store.setState({ pluginsOpen: true }));
    expect(screen.queryByText("Answer the pending approval first.")).toBeNull();
    // It was said in the chat instead.
    expect(store.getState().items).toContainEqual(
      expect.objectContaining({ kind: "sys-note", text: "Answer the pending approval first." }),
    );
  });

  it("shows no refusal for the chat the page left in the next chat's dialog", async () => {
    const { store } = open();
    let refuse = (_: unknown) => {};
    vi.spyOn(api, "changePlugin").mockReturnValue(new Promise((_, r) => (refuse = r)));
    fireEvent.click(screen.getByRole("switch", { name: "Use Currents" }));
    act(() => store.getState().setSession("s2", ""));
    act(() => store.setState({ pluginsOpen: true }));
    await act(async () =>
      refuse(new ApiError(400, { message: "Currents needs other versions of packages.", agent: true })),
    );
    expect(screen.queryByText(/needs other versions/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Ask the agent" })).toBeNull();
  });
});

describe("a plugin folder", () => {
  it("is added by its path, and a refusal stays in the field's dialog", async () => {
    const { controller } = open();
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "/home/me" });
    const change = vi
      .spyOn(controller.setup, "changePlugin")
      .mockResolvedValueOnce({ text: "No plugin in that folder." })
      .mockResolvedValueOnce(null);
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    const field = await screen.findByRole("textbox", { name: "Folder path" });
    fireEvent.change(field, { target: { value: "/work/tides-plugin" } });
    // A plugin is a folder that is there: none is made here.
    expect(screen.queryByRole("button", { name: "New folder" })).toBeNull();
    fireEvent.click(within(screen.getByRole("dialog", { name: "Add a plugin folder" })).getByRole("button", { name: "Add" }));
    expect(await screen.findByText("No plugin in that folder.")).toBeTruthy();
    expect(change).toHaveBeenCalledWith("/work/tides-plugin", true, true);
    fireEvent.click(within(screen.getByRole("dialog", { name: "Add a plugin folder" })).getByRole("button", { name: "Add" }));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Folder path" })).toBeNull());
  });

  it("is left with Escape, which leaves the Plugins dialog open under it", async () => {
    const { store } = open();
    vi.spyOn(api, "folders").mockResolvedValue({ folders: [], home: "/home/me" });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    const field = await screen.findByRole("textbox", { name: "Folder path" });

    fireEvent.keyDown(field, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Add a plugin folder" })).toBeNull();
    expect(store.getState().pluginsOpen).toBe(true);
    // The next one closes the dialog that is now on top.
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(store.getState().pluginsOpen).toBe(false);
  });
});

describe("the session's plugins in the top bar", () => {
  function bar(plugins: PluginsListing | null = listing) {
    const rendered = renderWithStore(<Topbar />);
    act(() =>
      rendered.store.setState({
        sessionId: "s1",
        welcome: { display_name: "HeatSim", examples: [] },
        plugins,
      }),
    );
    return rendered;
  }
  const named = (container: HTMLElement) => container.querySelector(".works-with")?.textContent;

  it("names each one that is on, and the project's list until the session's is read", () => {
    expect(named(bar(null).container)).toBe("HeatSim");
    cleanup();
    expect(named(bar().container)).toBe("HeatSim · Tides");
  });

  it("counts the ones beyond the first three, and offers plugins when none is on", () => {
    const five = ["A", "B", "C", "D", "E"].map((n) => plugin(n.toLowerCase(), n, { on: true }));
    expect(named(bar({ plugins: five, problems: [] }).container)).toBe("A · B · C +2");
    cleanup();
    const none = { plugins: [plugin("tides", "Tides")], problems: [] };
    expect(named(bar(none).container)).toBe("Add plugins");
  });

  it("turns one on or off from its menu, and leads to the dialog", async () => {
    const { store } = bar();
    const change = vi.spyOn(api, "changePlugin").mockRejectedValue(new ApiError(409, "A turn is running."));
    fireEvent.click(screen.getByRole("button", { name: "What this session works with" }));
    // One list, every plugin of it a plugin like the others.
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "FlowSim",
      "HeatSim",
      "Tides",
      "Currents",
      "Manage plugins…",
    ]);
    fireEvent.click(screen.getByRole("menuitem", { name: "Currents" }));
    expect(change).toHaveBeenCalledWith("s1", "currents", true);
    // A refusal is said in the chat.
    await waitFor(() =>
      expect(store.getState().items.some((it) => "text" in it && it.text === "A turn is running.")).toBe(true),
    );
    await waitFor(() => expect(screen.getByRole("menuitem", { name: "Tides" })).toBeEnabled());
    fireEvent.click(screen.getByRole("menuitem", { name: "Tides" }));
    expect(change).toHaveBeenCalledWith("s1", "tides", false);
    fireEvent.click(screen.getByRole("menuitem", { name: "Manage plugins…" }));
    expect(store.getState().pluginsOpen).toBe(true);
  });

  it("shows a change from its menu while it runs, and sends no second one", () => {
    bar();
    const change = vi.spyOn(api, "changePlugin").mockReturnValue(new Promise(() => {}));
    fireEvent.click(screen.getByRole("button", { name: "What this session works with" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Tides" }));
    expect(screen.getByRole("menuitem", { name: /^Tides/ }).textContent).toBe("TidesRemoving…");
    // The button says so too, with the menu closed.
    expect(screen.getByRole("button", { name: "What this session works with" }).textContent).toBe("Removing Tides…");
    fireEvent.click(screen.getByRole("menuitem", { name: "Currents" }));
    expect(change).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("menuitem", { name: "Currents" })).toBeDisabled();
    expect(screen.getByRole("menuitem", { name: "Manage plugins…" })).toBeEnabled();
  });

  it("puts a refusal the agent can resolve in the chat, with a button that asks it", async () => {
    const { store } = bar();
    vi.spyOn(api, "changePlugin").mockRejectedValue(
      new ApiError(400, { message: "Currents needs other versions of packages.", agent: true }),
    );
    fireEvent.click(screen.getByRole("button", { name: "What this session works with" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Currents" }));
    await waitFor(() => expect(store.getState().items.length).toBe(1));
    const note = store.getState().items[0];
    expect(note).toMatchObject({ kind: "sys-note", text: "Currents needs other versions of packages.", ask: "Add the Currents plugin." });

    cleanup();
    const shown = renderWithStore(<SysNote text="Refused." level="warn" ask="Add the Currents plugin." />);
    const send = vi.spyOn(shown.controller, "send").mockReturnValue(true);
    fireEvent.click(within(shown.container).getByRole("button", { name: "Ask the agent" }));
    expect(send).toHaveBeenCalledWith("Add the Currents plugin.");
    expect(within(shown.container).getByRole("button", { name: "Ask the agent" })).toBeDisabled();
  });

  it("says nothing in the chat it went to of a refusal for the chat it left", async () => {
    const { store } = bar();
    let refuse = (_: unknown) => {};
    vi.spyOn(api, "changePlugin").mockReturnValue(new Promise((_, r) => (refuse = r)));
    fireEvent.click(screen.getByRole("button", { name: "What this session works with" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Currents" }));
    act(() => store.getState().setSession("s2", ""));
    await act(async () =>
      refuse(new ApiError(400, { message: "Currents needs other versions of packages.", agent: true })),
    );
    expect(store.getState().items).toEqual([]);
  });

  it("says a refusal in the chat when the Plugins dialog was opened meanwhile", async () => {
    const { store } = bar();
    let refuse = (_: unknown) => {};
    vi.spyOn(api, "changePlugin").mockReturnValue(new Promise((_, r) => (refuse = r)));
    fireEvent.click(screen.getByRole("button", { name: "What this session works with" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Currents" }));
    act(() => store.setState({ pluginsOpen: true }));
    await act(async () => refuse(new ApiError(409, "Answer the pending approval first.")));
    expect(store.getState().items).toContainEqual(
      expect.objectContaining({ kind: "sys-note", text: "Answer the pending approval first." }),
    );
  });

  it("shows a change the server says is under way, as after a reconnect, until it has ended", async () => {
    vi.useFakeTimers();
    try {
      const { controller, store } = bar();
      vi.spyOn(api, "changePlugin").mockReturnValue(new Promise(() => {}));
      const read = vi.spyOn(api, "plugins").mockResolvedValue({ ...listing, changing: null });
      const button = () => screen.getByRole("button", { name: "What this session works with" });
      fireEvent.click(button());
      fireEvent.click(screen.getByRole("menuitem", { name: "Tides" }));
      // Read before the server took it up: the page's own change stands.
      await act(() => controller.setup.refreshPlugins());
      expect(button().textContent).toBe("Removing Tides…");

      // A reconnect lays the chat down anew, and its list says what is under way.
      act(() => store.getState().handle({ type: "snapshot", messages: [], turn: [], busy: false, model: null }));
      read.mockResolvedValue({ ...listing, changing: { name: "tides", on: false } });
      await act(() => controller.setup.refreshPlugins());
      expect(button().textContent).toBe("Removing Tides…");
      fireEvent.click(button());
      expect(screen.getByRole("menuitem", { name: "Currents" })).toBeDisabled();

      // One no request of this page's waits for is read again until it ends.
      act(() => store.getState().setSession("s3", ""));
      read.mockResolvedValue({ ...listing, changing: { name: "currents", on: true } });
      await act(() => controller.setup.refreshPlugins());
      expect(button().textContent).toBe("Preparing Currents…");
      // The list shows it on before the change has ended: it is still being added.
      const added = listing.plugins.map((p) => (p.name === "currents" ? { ...p, on: true } : p));
      read.mockResolvedValue({ ...listing, plugins: added, changing: { name: "currents", on: true } });
      await act(() => controller.setup.refreshPlugins());
      expect(button().textContent).toBe("Preparing Currents…");
      read.mockResolvedValue({ ...listing, changing: null });
      await act(async () => void (await vi.advanceTimersByTimeAsync(3000)));
      expect(button().textContent).toBe("HeatSim · Tides");
      fireEvent.click(button());
      expect(screen.getByRole("menuitem", { name: "Currents" })).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("gives way to the name of an application", () => {
    const { container, store } = bar();
    act(() => store.setState({ branding: { display_name: "Tidewatch" } }));
    expect(named(container)).toBe("Tidewatch");
    expect(container.querySelector("button.works-with")).toBeNull();
  });
});
