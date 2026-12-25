import { act, fireEvent, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, type CredentialInfo, type SettingsListing } from "./api";
import { Settings } from "./components/Settings";
import type { SettingsView } from "./store";
import { renderWithStore, settingsListing } from "./test/util";

const saved = <T,>(value: T, fallback: T) => ({ value, default: fallback, set_by: null });

beforeEach(() => {
  vi.spyOn(api, "providers").mockResolvedValue([]);
  vi.spyOn(api, "ollama").mockResolvedValue(null);
  vi.spyOn(api, "modelMenu").mockResolvedValue({
    current: null,
    sections: [
      {
        title: "Local",
        models: [{ id: "ollama:qwen", provider: "ollama", label: "qwen", name: "qwen" }],
      },
    ],
  } as never);
});

/** The dialog open at a page, once it has read `listing`. */
async function open(view: SettingsView, listing: SettingsListing = settingsListing()) {
  vi.spyOn(api, "settings").mockResolvedValue(listing);
  const utils = renderWithStore(<Settings />);
  await act(async () => utils.controller.openSettings(view));
  return utils;
}

const choose = (label: string, value: string) =>
  fireEvent.change(screen.getByRole("combobox", { name: label }), { target: { value } });

describe("the Settings dialog", () => {
  it("has a page per kind of setting, and the project's while one is open", async () => {
    const { store } = await open({ page: "general" });
    const pages = () => within(screen.getByRole("navigation")).getAllByRole("button");
    expect(pages().map((b) => b.textContent)).toEqual(["General", "Models", "Compute", "study"]);
    fireEvent.click(pages()[3]);
    expect(screen.getByRole("heading", { name: "study" })).toBeInTheDocument();

    act(() => store.setState({ settings: { ...settingsListing(), project: null } }));
    expect(pages()).toHaveLength(3);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows a change at once, saves the default as none, and says why it was refused", async () => {
    await open(
      { page: "compute" },
      settingsListing({ max_live_sessions: saved(8, 4) }),
    );
    const kept = () => screen.getByRole("combobox", { name: "Chats kept open" });
    expect(kept()).toHaveValue("8");

    const save = vi.spyOn(api, "saveSettings").mockResolvedValue(settingsListing());
    await act(async () => choose("Chats kept open", "4"));
    expect(save).toHaveBeenLastCalledWith({ max_live_sessions: null }, undefined);
    expect(kept()).toHaveValue("4");

    let refuse = (_: Error) => {};
    save.mockReturnValue(new Promise((_, reject) => (refuse = reject)));
    await act(async () => choose("Chats kept open", "2"));
    expect(kept()).toHaveValue("2");
    await act(async () => refuse(new Error("config.toml cannot be written.")));
    expect(kept()).toHaveValue("4");
    expect(screen.getByText("config.toml cannot be written.")).toBeInTheDocument();
  });

  it("saves quick changes one after the other, and goes on showing the last", async () => {
    await open({ page: "compute" });
    const answers: ((listing: SettingsListing) => void)[] = [];
    const save = vi
      .spyOn(api, "saveSettings")
      .mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
    const kept = () => screen.getByRole("combobox", { name: "Chats kept open" });

    await act(async () => choose("Chats kept open", "2"));
    await act(async () => choose("Chats kept open", "8"));
    expect(save).toHaveBeenCalledTimes(1);
    await act(async () => answers[0](settingsListing({ max_live_sessions: saved(2, 4) })));
    expect(save).toHaveBeenLastCalledWith({ max_live_sessions: 8 }, undefined);
    expect(kept()).toHaveValue("8");
    await act(async () => answers[1](settingsListing({ max_live_sessions: saved(8, 4) })));
    expect(kept()).toHaveValue("8");
  });

  it("only shows what was fixed at launch", async () => {
    await open(
      { page: "compute" },
      settingsListing({ julia_threads: { value: 2, default: 7, set_by: "--threads" } }),
    );
    expect(screen.getByRole("combobox", { name: "Julia threads" })).toBeDisabled();
    expect(screen.getByText("Set by --threads at launch")).toBeInTheDocument();
  });

  it("lists a value set by hand among the choices", async () => {
    await open({ page: "compute" }, settingsListing({ max_live_sessions: saved(5, 4) }));
    const kept = screen.getByRole("combobox", { name: "Chats kept open" });
    expect(kept).toHaveValue("5");
    const listed = within(kept).getAllByRole("option");
    expect(listed.map((o) => o.textContent)).toEqual(
      ["1", "2", "3", "4 (default)", "5", "6", "8", "12", "16"],
    );
  });

  it("adds and removes a provider's key", async () => {
    const openai: CredentialInfo = {
      provider: "openai",
      label: "OpenAI",
      env_var: "OPENAI_API_KEY",
      is_set: false,
      masked: null,
      source: "none",
      shadowed: false,
    };
    const { store, controller } = await open({ page: "models" });
    act(() => store.setState({ credentials: [openai] }));
    const submit = vi.spyOn(controller, "submitCredential").mockImplementation((_, value) => {
      const now = { ...openai, is_set: !!value, masked: value && "sk-***abcd", source: "file" };
      store.setState({ credentials: [now as CredentialInfo] });
      return Promise.resolve(null);
    });

    fireEvent.click(screen.getByRole("button", { name: "Add key" }));
    const field = screen.getByLabelText("API key for OpenAI");
    fireEvent.change(field, { target: { value: "sk-1" } });
    await act(async () => fireEvent.keyDown(field, { key: "Enter" }));
    expect(submit).toHaveBeenLastCalledWith("openai", "sk-1");
    expect(screen.getByText("Key saved (sk-***abcd)")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Remove OpenAI" }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Remove" })));
    expect(submit).toHaveBeenLastCalledWith("openai", null);
    expect(screen.getByText("No key")).toBeInTheDocument();
  });

  it("says whether Ollama answers, and takes another address for it", async () => {
    const own = "http://localhost:11434";
    const here = { address: own, default: own, saved: null, set_by: null, running: false, models: 0 };
    const there = { ...here, address: "http://gpu:11434", saved: "http://gpu:11434" };
    const ollama = vi.spyOn(api, "ollama").mockResolvedValue(here);
    const save = vi.spyOn(api, "saveOllama").mockResolvedValue(there);
    vi.spyOn(api, "credentials").mockImplementation(async () => []);
    await open({ page: "models" });
    expect(screen.getByText(`Not running at ${own}`)).toBeInTheDocument();

    ollama.mockResolvedValue({ ...there, running: true, models: 2 });
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    const field = screen.getByLabelText("Address of Ollama");
    fireEvent.change(field, { target: { value: "gpu" } });
    await act(async () => fireEvent.keyDown(field, { key: "Enter" }));
    expect(save).toHaveBeenLastCalledWith("gpu");
    expect(screen.getByText("2 models at http://gpu:11434")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Remove Ollama" }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Remove" })));
    expect(save).toHaveBeenLastCalledWith(null);
  });

  it("does not offer to change an Ollama address a variable sets", async () => {
    const address = "http://gpu:11434";
    vi.spyOn(api, "ollama").mockResolvedValue({
      address,
      default: "http://localhost:11434",
      saved: null,
      set_by: "OLLAMA_HOST",
      running: true,
      models: 1,
    });
    await open({ page: "models" });
    fireEvent.click(screen.getByText(`1 model at ${address}`));
    expect(screen.getByText("Set by OLLAMA_HOST at launch.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change" })).toBeNull();
  });

  it("offers every core by name, once", async () => {
    await open({ page: "compute" }, { ...settingsListing(), cores: 4 });
    const options = (label: string) =>
      within(screen.getByRole("combobox", { name: label }))
        .getAllByRole("option")
        .map((o) => o.textContent);
    expect(options("Julia threads")).toEqual(["1", "2", "3", "7 (default)", "All 4 cores"]);
    expect(options("Cores for jobs")).toEqual(["1", "2", "3", "All 4 cores", "8 (default)"]);
  });

  it("opens at the program asked for, ready for its path", async () => {
    await open({ page: "compute", program: "flow" });
    const field = screen.getByLabelText("Path to flow");
    expect(field).toHaveFocus();

    const save = vi.spyOn(api, "saveProgram");
    save.mockRejectedValueOnce(new Error("There is no file /opt/flow."));
    fireEvent.change(field, { target: { value: "/opt/flow" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save" })));
    expect(screen.getByText("There is no file /opt/flow.")).toBeInTheDocument();

    const now = settingsListing();
    now.programs[0] = { ...now.programs[0], path: "/opt/bin/flow", saved: "/opt/bin/flow" };
    save.mockResolvedValueOnce(now);
    fireEvent.change(field, { target: { value: "/opt/bin/flow" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save" })));
    expect(save).toHaveBeenLastCalledWith("flow", "/opt/bin/flow", undefined);
    expect(screen.queryByLabelText("Path to flow")).toBeNull();
    expect(screen.getByText("/opt/bin/flow")).toBeInTheDocument();
  });

  it("does not offer to turn off a REPL that a plugin needs", async () => {
    const listing = settingsListing();
    listing.project!.python_for = ["ERT"];
    await open({ page: "project" }, listing);
    expect(screen.getByRole("switch", { name: "Python REPL" })).toBeDisabled();
    expect(screen.getByText("Needed by ERT")).toBeInTheDocument();
  });

  it("gives a chat with no message yet the new defaults, and leaves a started one", async () => {
    const { store, controller } = await open({ page: "models" });
    act(() => store.setState({ sessionId: "s1" }));
    const setModel = vi.spyOn(controller, "setModel").mockImplementation(() => {});
    const setApproval = vi.spyOn(controller, "setApproval").mockImplementation(() => {});
    const now = settingsListing({
      model: saved("ollama:qwen", "openai:gpt-6"),
      approval_mode: saved("auto", "ask"),
    });
    now.project!.start_model = "ollama:qwen";
    const save = vi.spyOn(api, "saveSettings").mockResolvedValue(now);
    await screen.findByRole("option", { name: "qwen" });

    await act(async () => choose("Default model", "ollama:qwen"));
    expect(save).toHaveBeenLastCalledWith({ model: "ollama:qwen" }, undefined);
    expect(setModel).toHaveBeenCalledWith("ollama:qwen");
    expect(setApproval).toHaveBeenCalledWith("auto");

    setModel.mockClear();
    setApproval.mockClear();
    act(() => store.getState().addUser("hello"));
    save.mockResolvedValue(settingsListing());
    await act(async () => choose("Default model", "openai:gpt-6"));
    expect(setModel).not.toHaveBeenCalled();
    expect(setApproval).not.toHaveBeenCalled();
  });

  it("makes way for the model menu when another model is chosen in the key prompt", async () => {
    const { store, controller } = await open({ page: "models" });
    act(() => controller.useAnotherModel());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(store.getState().modelMenu).toBe("menu");
  });

  it("takes two quick changes from the context view, with the settings never read", async () => {
    const { controller } = renderWithStore(<Settings />);
    const answers: ((listing: SettingsListing) => void)[] = [];
    vi.spyOn(api, "saveSettings").mockImplementation(() => new Promise((r) => answers.push(r)));
    const both = Promise.all([controller.setCompactPercent(60), controller.setCompactPercent(70)]);
    await act(async () => {});
    await act(async () => answers[0](settingsListing({ compact_at: saved(60, 85) })));
    await act(async () => answers[1](settingsListing({ compact_at: saved(70, 85) })));
    await expect(both).resolves.toBeDefined();
  });

  it("turns notifications off, and says when the browser does not allow them", async () => {
    vi.stubGlobal("Notification", { permission: "granted" });
    const { controller, unmount } = await open({ page: "general" });
    fireEvent.click(screen.getByRole("switch", { name: "Notifications" }));
    expect(controller.notifies()).toBe(false);
    unmount();

    vi.stubGlobal("Notification", { permission: "denied" });
    await open({ page: "general" });
    expect(screen.getByRole("switch", { name: "Notifications" })).toBeDisabled();
    vi.unstubAllGlobals();
  });

  it("puts the chosen appearance on the page and remembers it", async () => {
    await open({ page: "general" });
    choose("Appearance", "dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem("makker.theme")).toBe("dark");
    choose("Appearance", "");
    expect(document.documentElement.dataset.theme).toBeUndefined();
    expect(localStorage.getItem("makker.theme")).toBeNull();
  });
});
