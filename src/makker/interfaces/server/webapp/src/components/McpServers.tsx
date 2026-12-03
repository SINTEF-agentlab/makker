// The MCP servers dialog: the servers this session can use, grouped by where their
// entry lives, each with its state in a word and a switch to turn it off. A click
// opens a server: why it failed, its tools, and whether they run without asking.
// Add puts a new one in your servers or this folder's .mcp.json. A change starts the
// servers again, so it waits for a turn in progress to end.

import { useEffect, useRef, useState } from "react";

import { api, type McpListing, type McpServerInfo } from "../api";
import { useController, useSel } from "../context";
import { ChevronLeft, CloseIcon, PlusIcon, TrashIcon } from "../icons";
import { Dialog } from "./Dialog";
import { Switch } from "./Skills";

type Scope = "user" | "project";
type Change = (id: string) => Promise<McpListing>;

// Grouped like the skills, the entry that wins a name first.
const GROUPS: [string, string][] = [
  ["launch", "For this launch"],
  ["project", "This folder"],
  ["user", "Yours"],
];

export function McpServers() {
  const open = useSel((s) => s.mcpOpen);
  const controller = useController();
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false); // one change at a time: see `run`

  useEffect(() => {
    if (!open) {
      setAdding(false);
      setError(null);
    }
  }, [open]);

  if (!open) return null;
  const close = () => controller.closeMcp();

  // Make a change; true when it went through. One at a time: the server restarts
  // the servers for each, and refuses a second meanwhile.
  const run = async (change: Change) => {
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    const failed = await controller.changeMcp(change);
    inFlight.current = false;
    setBusy(false);
    setError(failed);
    return !failed;
  };

  return (
    <Dialog className="skills-dialog mcp-dialog" label="MCP servers" onClose={close}>
      <div className="skills-frame">
        {adding ? (
          <AddServer
            busy={busy}
            error={error}
            onBack={() => {
              setError(null);
              setAdding(false);
            }}
            onClose={close}
            onSave={async (server) => {
              if (await run((id) => api.addMcpServer(id, server))) setAdding(false);
            }}
          />
        ) : (
          <ServerList
            busy={busy}
            error={error}
            run={run}
            onAdd={() => {
              setError(null);
              setAdding(true);
            }}
            onClose={close}
          />
        )}
      </div>
    </Dialog>
  );
}

// --- the list ----------------------------------------------------------------

function ServerList({
  busy,
  error,
  run,
  onAdd,
  onClose,
}: {
  busy: boolean;
  error: string | null;
  run: (change: Change) => Promise<boolean>;
  onAdd: () => void;
  onClose: () => void;
}) {
  const listing = useSel((s) => s.mcp);
  const [opened, setOpened] = useState<string | null>(null);
  const groups = GROUPS.map(([origin, title]) => ({
    origin,
    title,
    servers: listing?.servers.filter((s) => s.origin === origin) ?? [],
  })).filter((g) => g.servers.length);
  const failed = listing?.servers.some((s) => s.state === "failed");

  return (
    <>
      <div className="modal-head">
        <h2>MCP servers</h2>
        <div className="modal-head-actions">
          <button className="skills-add-btn" onClick={onAdd}>
            <PlusIcon /> Add
          </button>
          <button className="icon-btn" aria-label="Close" onClick={onClose}>
            <CloseIcon />
          </button>
        </div>
      </div>
      {listing?.off ? (
        <p className="mcp-note">
          This session started without MCP servers. Changes count from the next one.
        </p>
      ) : null}
      <div className="skills-list">
        {groups.map((group) => (
          <div role="group" aria-label={group.title} key={group.origin}>
            <div className="model-menu-title">{group.title}</div>
            {group.servers.map((server) => (
              <ServerRow
                key={server.name}
                server={server}
                open={opened === server.name}
                onOpen={() => setOpened(opened === server.name ? null : server.name)}
                run={run}
              />
            ))}
          </div>
        ))}
        {listing && !groups.length ? (
          <p className="more-empty">
            No MCP servers yet. Add one to give Makker another program's tools.
          </p>
        ) : null}
      </div>
      {listing?.problem ? <p className="skills-error">{listing.problem}</p> : null}
      {error ? <p className="skills-error">{error}</p> : null}
      {busy ? (
        <p className="mcp-note">Starting the servers…</p>
      ) : failed ? (
        <div className="mcp-foot">
          <button className="skill-text-btn" onClick={() => void run((id) => api.restartMcp(id))}>
            Start again
          </button>
        </div>
      ) : null}
    </>
  );
}

function ServerRow({
  server,
  open,
  onOpen,
  run,
}: {
  server: McpServerInfo;
  open: boolean;
  onOpen: () => void;
  run: (change: Change) => Promise<boolean>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [note, warn] = status(server);
  const own = server.origin === "user" || server.origin === "project";
  const off = !server.enabled || !server.trusted;

  return (
    <div className={`mcp-server${open ? " open" : ""}`}>
      <div className={`skill-row${off ? " off" : ""}${confirming ? " confirming" : ""}`}>
        <button className="skill-open" aria-expanded={open} onClick={onOpen} disabled={confirming}>
          <span className="skill-name">{server.name}</span>
          <span className="skill-desc">{confirming ? "Remove this server?" : server.target}</span>
        </button>
        {confirming ? (
          <>
            <button className="skill-text-btn" onClick={() => setConfirming(false)}>
              Cancel
            </button>
            <button
              className="skill-text-btn danger"
              onClick={() =>
                void run((id) => api.removeMcpServer(id, server.name, server.origin as Scope))
              }
            >
              Remove
            </button>
          </>
        ) : (
          <>
            {note ? <span className={`skill-note${warn ? " warn" : ""}`}>{note}</span> : null}
            {own ? (
              <button
                className="skill-delete"
                aria-label={`Remove ${server.name}`}
                title="Remove"
                onClick={() => setConfirming(true)}
              >
                <TrashIcon />
              </button>
            ) : null}
            <Switch
              checked={server.enabled}
              label={`Use ${server.name}`}
              onChange={(enabled) =>
                void run((id) => api.changeMcpServer(id, server.name, { enabled }))
              }
            />
          </>
        )}
      </div>
      {open ? <ServerDetail server={server} run={run} /> : null}
    </div>
  );
}

function ServerDetail({
  server,
  run,
}: {
  server: McpServerInfo;
  run: (change: Change) => Promise<boolean>;
}) {
  return (
    <div className="mcp-detail">
      {!server.trusted ? (
        <>
          <p>
            This folder's .mcp.json starts it. Trust it to let it run; a changed entry asks again.
          </p>
          <pre className="mcp-entry">{JSON.stringify(server.config, null, 2)}</pre>
          <div className="mcp-foot">
            <button
              className="skill-text-btn"
              title="Let this folder's .mcp.json start it, as shown"
              onClick={() =>
                void run((id) =>
                  api.changeMcpServer(id, server.name, { trusted: true, digest: server.digest }),
                )
              }
            >
              Trust
            </button>
          </div>
        </>
      ) : server.detail ? (
        <p className="mcp-reason">{server.detail}</p>
      ) : null}
      {server.tools.length ? (
        <ul className="mcp-tools" aria-label={`${server.name} tools`}>
          {server.tools.map((tool) => (
            <li key={tool}>{tool}</li>
          ))}
        </ul>
      ) : null}
      {server.trusted ? (
        <label className="mcp-allow">
          <span>
            {server.origin === "project"
              ? "Run its tools without asking, in this session"
              : "Run its tools without asking"}
          </span>
          <Switch
            checked={server.allowed}
            label={`Run ${server.name}'s tools without asking`}
            onChange={(allowed) =>
              void run((id) => api.changeMcpServer(id, server.name, { allowed }))
            }
          />
        </label>
      ) : null}
    </div>
  );
}

/** A row's state in a word, and whether it is a warning; nothing for one turned off. */
export function status(server: McpServerInfo): [string | null, boolean] {
  if (!server.enabled) return [null, false];
  switch (server.state) {
    case "connected": {
      const n = server.tools.length;
      return [`${n} tool${n === 1 ? "" : "s"}`, false];
    }
    case "failed":
      return ["Failed", true];
    case "not configured":
      return ["Not set up", true];
    case "not trusted":
      return ["Not trusted", false];
    case "":
      return ["Changed", false];
    default:
      return [null, false];
  }
}

// --- adding one ----------------------------------------------------------------

export interface NewServer {
  name: string;
  config: Record<string, unknown>;
  scope: Scope;
}

function AddServer({
  busy,
  error,
  onBack,
  onClose,
  onSave,
}: {
  busy: boolean;
  error: string | null;
  onBack: () => void;
  onClose: () => void;
  onSave: (server: NewServer) => void;
}) {
  const [name, setName] = useState("");
  const [target, setTarget] = useState("");
  const [scope, setScope] = useState<Scope>("user");
  const parsed = parseServer(name, target);
  const ready = !("error" in parsed) && !busy;

  return (
    <>
      <div className="modal-head">
        <div className="modal-head-title">
          <button className="icon-btn" aria-label="Back" onClick={onBack}>
            <ChevronLeft />
          </button>
          <h2>New MCP server</h2>
        </div>
        <button className="icon-btn" aria-label="Close" onClick={onClose}>
          <CloseIcon />
        </button>
      </div>
      <form
        className="skill-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!("error" in parsed) && !busy) onSave({ ...parsed, scope });
        }}
      >
        <label>
          <span>Name</span>
          <input
            value={name}
            placeholder="from the JSON, if you paste one"
            spellCheck={false}
            autoComplete="off"
            onChange={(e) => setName(e.target.value.trim())}
          />
        </label>
        <label className="grow">
          <span>Command, URL or JSON</span>
          <textarea
            className="mono"
            value={target}
            spellCheck={false}
            placeholder={
              "npx -y @modelcontextprotocol/server-everything\n" +
              "https://example.org/mcp\n" +
              '{"mcpServers": {"name": {"command": "…", "args": ["…"]}}}'
            }
            onChange={(e) => setTarget(e.target.value)}
          />
        </label>
        {error ? (
          <p className="skills-error">{error}</p>
        ) : target.trim() && "error" in parsed ? (
          <p className="mcp-note">{parsed.error}</p>
        ) : (
          <p className="mcp-note">A command runs as a program on the computer Makker runs on.</p>
        )}
        <div className="skill-form-foot">
          <label className="skill-where">
            Save to
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
              <option value="user">Yours</option>
              <option value="project">This folder</option>
            </select>
          </label>
          <button className="btn" type="button" onClick={onBack}>
            Cancel
          </button>
          <button className="btn primary" type="submit" disabled={!ready}>
            {busy ? "Starting…" : "Add"}
          </button>
        </div>
      </form>
    </>
  );
}

/** What the form describes: a command line, a URL, or a JSON entry (bare, named,
 *  or a whole `mcpServers` block with one server). */
export function parseServer(
  name: string,
  target: string,
): { name: string; config: Record<string, unknown> } | { error: string } {
  const text = target.trim();
  if (!text) return { error: "Give a command, a URL or a JSON entry." };
  let config: Record<string, unknown>;
  if (text.startsWith("{")) {
    let value: unknown;
    try {
      value = JSON.parse(text);
    } catch {
      return { error: "That JSON does not parse." };
    }
    if (!isObject(value)) return { error: "The JSON must be an object." };
    const block = isObject(value.mcpServers) ? value.mcpServers : value;
    if (!("command" in block) && !("url" in block)) {
      const names = Object.keys(block);
      if (names.length !== 1) return { error: "Paste one server at a time." };
      if (!isObject(block[names[0]])) return { error: "The JSON must be an object." };
      name ||= names[0];
      config = block[names[0]] as Record<string, unknown>;
    } else {
      config = block;
    }
  } else if (/^https?:\/\//.test(text)) {
    config = { url: text };
  } else {
    const words = splitCommand(text);
    if (words === null) return { error: "A quote is not closed." };
    config = words.length > 1 ? { command: words[0], args: words.slice(1) } : { command: words[0] };
  }
  if (!name) return { error: "Give the server a name." };
  return { name, config };
}

/** Split a command line as a shell would: spaces, quotes and backslashes; null when a
 *  quote is not closed. */
export function splitCommand(text: string): string[] | null {
  const words: string[] = [];
  let word: string | null = null;
  let quote: string | null = null;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quote) {
      if (c === quote) quote = null;
      else if (c === "\\" && quote === '"' && text[i + 1] === '"') word += text[++i];
      else word += c;
    } else if (c === '"' || c === "'") {
      quote = c;
      word ??= "";
    } else if (c === "\\" && /[\s"']/.test(text[i + 1] ?? "")) {
      // Only before a space or a quote, so a Windows path keeps its backslashes.
      word = (word ?? "") + text[++i];
    } else if (/\s/.test(c)) {
      if (word !== null) words.push(word);
      word = null;
    } else {
      word = (word ?? "") + c;
    }
  }
  if (quote) return null;
  if (word !== null) words.push(word);
  return words;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
