import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { api, type McpListing, type McpServerInfo } from "./api";
import { McpServers, parseServer, splitCommand } from "./components/McpServers";
import { renderWithStore } from "./test/util";

function server(name: string, origin: string, extra: Partial<McpServerInfo> = {}): McpServerInfo {
  return {
    name,
    origin,
    transport: "stdio",
    target: `${name}-server --stdio`,
    enabled: true,
    trusted: true,
    allowed: false,
    state: "connected",
    detail: "",
    tools: ["one", "two"],
    config: { command: `${name}-server`, args: ["--stdio"] },
    digest: `${name}-digest`,
    ...extra,
  };
}

const listing: McpListing = {
  servers: [
    server("viewer", "user", { tools: ["render"] }),
    server("docs", "user", { transport: "http", target: "https://example.com/mcp" }),
    server("broken", "user", {
      state: "failed",
      detail: "exited at once: no such file",
      tools: [],
    }),
    server("quiet", "user", { enabled: false, state: "off", tools: [] }),
    server("folder-tool", "project", { trusted: false, state: "not trusted", tools: [] }),
    server("scratch", "launch"),
  ],
  off: false,
  problem: null,
  files: { user: "/state/mcp.json", project: "/ws/.mcp.json" },
};

function open(mcp: McpListing = listing) {
  const utils = renderWithStore(<McpServers />);
  vi.spyOn(api, "mcp").mockResolvedValue(mcp);
  act(() => utils.store.setState({ sessionId: "s1", mcp, mcpOpen: true }));
  return utils;
}

const row = (name: string) => screen.getByText(name).closest(".mcp-server") as HTMLElement;

describe("the MCP servers dialog", () => {
  it("groups servers by where their entry lives, with their state in a word", () => {
    open();
    expect(screen.getAllByRole("group").map((g) => g.getAttribute("aria-label"))).toEqual([
      "For this launch",
      "This folder",
      "Yours",
    ]);
    expect(within(row("viewer")).getByText("1 tool")).toBeTruthy();
    expect(within(row("docs")).getByText("https://example.com/mcp")).toBeTruthy();
    expect(within(row("broken")).getByText("Failed")).toBeTruthy();
    expect(within(row("folder-tool")).getByText("Not trusted")).toBeTruthy();
    // One turned off says so with its switch alone.
    expect(within(row("quiet")).queryByText(/tool|Failed/)).toBeNull();
    // A launch server comes from a file named on the command line: nothing to remove.
    expect(within(row("scratch")).queryByRole("button", { name: /Remove/ })).toBeNull();
  });

  it("opens a server to show why it failed and its tools", () => {
    open();
    fireEvent.click(within(row("broken")).getByRole("button", { name: /^broken/ }));
    expect(screen.getByText("exited at once: no such file")).toBeTruthy();
    fireEvent.click(within(row("docs")).getByRole("button", { name: /^docs/ }));
    expect(
      within(screen.getByRole("list", { name: "docs tools" })).getAllByRole("listitem"),
    ).toHaveLength(2);
  });

  it("turns a server off, trusts a folder's one, and lets one run without asking", async () => {
    open();
    const change = vi.spyOn(api, "changeMcpServer").mockResolvedValue(listing);
    fireEvent.click(screen.getByRole("switch", { name: "Use viewer" }));
    await waitFor(() =>
      expect(change).toHaveBeenCalledWith("s1", "viewer", { enabled: false }),
    );
    // Trust is offered only beside the entry it agrees to.
    expect(within(row("folder-tool")).queryByRole("button", { name: "Trust" })).toBeNull();
    fireEvent.click(within(row("folder-tool")).getByRole("button", { name: /^folder-tool/ }));
    expect(within(row("folder-tool")).getByText(/"command"/)).toBeTruthy();
    // Running without asking means nothing until it may run at all.
    expect(within(row("folder-tool")).queryByRole("switch", { name: /without asking/ })).toBeNull();
    fireEvent.click(within(row("folder-tool")).getByRole("button", { name: "Trust" }));
    await waitFor(() =>
      expect(change).toHaveBeenCalledWith("s1", "folder-tool", {
        trusted: true,
        digest: "folder-tool-digest",
      }),
    );
    fireEvent.click(within(row("viewer")).getByRole("button", { name: /^viewer/ }));
    fireEvent.click(screen.getByRole("switch", { name: "Run viewer's tools without asking" }));
    await waitFor(() => expect(change).toHaveBeenCalledWith("s1", "viewer", { allowed: true }));
  });

  it("removes a server only after you confirm", async () => {
    open();
    const remove = vi.spyOn(api, "removeMcpServer").mockResolvedValue(listing);
    fireEvent.click(within(row("folder-tool")).getByRole("button", { name: "Remove folder-tool" }));
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(within(row("folder-tool")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("s1", "folder-tool", "project"));
  });

  it("starts the servers again when one failed, and shows a refusal", async () => {
    open();
    vi.spyOn(api, "restartMcp").mockRejectedValue(
      new Error("wait for the turn to end, then try again"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(await screen.findByText(/wait for the turn to end/)).toBeTruthy();
  });

  it("adds a server from a command line", async () => {
    open({ ...listing, servers: [] });
    expect(screen.getByText(/No MCP servers yet/)).toBeTruthy();
    const add = vi.spyOn(api, "addMcpServer").mockResolvedValue(listing);
    fireEvent.click(screen.getByRole("button", { name: /Add/ }));
    fireEvent.change(screen.getByRole("textbox", { name: "Name" }), {
      target: { value: "everything" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "Command, URL or JSON" }), {
      target: { value: "npx -y @modelcontextprotocol/server-everything" },
    });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "project" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() =>
      expect(add).toHaveBeenCalledWith("s1", {
        name: "everything",
        config: { command: "npx", args: ["-y", "@modelcontextprotocol/server-everything"] },
        scope: "project",
      }),
    );
    // Back on the list once it went through.
    expect(await screen.findByRole("group", { name: "Yours" })).toBeTruthy();
  });

  it("says when the session started without MCP servers", () => {
    open({ ...listing, off: true });
    expect(screen.getByText(/started without MCP servers/)).toBeTruthy();
  });

  it("says so when there are none", () => {
    open({ ...listing, servers: [] });
    expect(screen.getByText("No MCP servers yet.")).toBeTruthy();
  });
});

describe("reading a new server", () => {
  it("takes a URL, a command line, or JSON in the shapes READMEs give", () => {
    expect(parseServer("wiki", "https://example.com/mcp")).toEqual({
      name: "wiki",
      config: { url: "https://example.com/mcp" },
    });
    expect(parseServer("fs", "npx -y server-fs '/my files'")).toEqual({
      name: "fs",
      config: { command: "npx", args: ["-y", "server-fs", "/my files"] },
    });
    const entry = { command: "uvx", args: ["some-mcp-server"] };
    expect(parseServer("git", JSON.stringify(entry))).toEqual({ name: "git", config: entry });
    expect(parseServer("", JSON.stringify({ git: entry }))).toEqual({ name: "git", config: entry });
    expect(parseServer("mine", JSON.stringify({ mcpServers: { git: entry } }))).toEqual({
      name: "mine",
      config: entry,
    });
  });

  it("says what is missing", () => {
    expect(parseServer("x", "")).toEqual({ error: "Give a command, a URL or a JSON entry." });
    expect(parseServer("", "uvx thing")).toEqual({ error: "Give the server a name." });
    expect(parseServer("x", "{nope")).toEqual({ error: "That JSON does not parse." });
    expect(parseServer("", JSON.stringify({ a: {}, b: {} }))).toEqual({
      error: "Paste one server at a time.",
    });
    expect(parseServer("x", 'run "unclosed')).toEqual({ error: "A quote is not closed." });
  });

  it("splits a command line as a shell would", () => {
    expect(splitCommand(`a "b c" 'd "e"' f\\ g ""`)).toEqual(["a", "b c", 'd "e"', "f g", ""]);
    expect(splitCommand("  spaced   out ")).toEqual(["spaced", "out"]);
    expect(splitCommand(`C:\\tools\\viewer.exe "C:\\Program Files\\x" \\\\host\\share`)).toEqual([
      "C:\\tools\\viewer.exe",
      "C:\\Program Files\\x",
      "\\\\host\\share",
    ]);
  });
});
