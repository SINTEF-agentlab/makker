// The MCP servers dialog: the servers this session can use, grouped by where their
// entry lives, each with its state in a word and a switch to turn it off. A click
// opens a server: why it failed, its tools, and whether they run without asking.
// Add puts a new one in your servers or this folder's .mcp.json. A change starts the
// servers again, so it waits for a turn in progress to end.

import { useEffect, useRef, useState } from "react";

import { api, type McpListing, type McpServerInfo } from "../api";
import { useController, useSel } from "../context";
import { AddForm, Empty, Group, ListDialog, ListHead, Row, Switch, type Scope } from "./Listing";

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
  const close = () => controller.setup.closeMcp();

  // Make a change; true when it went through. One at a time: the server restarts
  // the servers for each, and refuses a second meanwhile.
  const run = async (change: Change) => {
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    const failed = await controller.setup.changeMcp(change);
    inFlight.current = false;
    setBusy(false);
    setError(failed);
    return !failed;
  };

  return (
    <ListDialog label="MCP servers" onClose={close}>
      {adding ? (
        <AddServer
          busy={busy}
          error={error}
          onBack={() => {
            setError(null);
            setAdding(false);
          }}
          onClose={close}
          onAdd={async (server) => {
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
    </ListDialog>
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
      <ListHead title="MCP servers" onAdd={onAdd} onClose={onClose} />
      {listing?.off ? (
        <p className="mcp-note">
          This session started without MCP servers. Changes count from the next one.
        </p>
      ) : null}
      <div className="skills-list">
        {groups.map((group) => (
          <Group title={group.title} key={group.origin}>
            {group.servers.map((server) => (
              <ServerRow
                key={server.name}
                server={server}
                open={opened === server.name}
                onOpen={() => setOpened(opened === server.name ? null : server.name)}
                run={run}
              />
            ))}
          </Group>
        ))}
        {listing && !groups.length ? <Empty>No MCP servers yet.</Empty> : null}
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
  const [note, warn] = status(server);
  const own = server.origin === "user" || server.origin === "project";

  return (
    <Row
      name={server.name}
      summary={server.target}
      off={!server.enabled || !server.trusted}
      note={note ? { text: note, warn } : null}
      open={open}
      onOpen={onOpen}
      remove={
        own
          ? {
              verb: "Remove",
              ask: "Remove this server?",
              run: () =>
                void run((id) => api.removeMcpServer(id, server.name, server.origin as Scope)),
            }
          : undefined
      }
      toggle={{
        checked: server.enabled,
        onChange: (enabled) => void run((id) => api.changeMcpServer(id, server.name, { enabled })),
      }}
    >
      <ServerDetail server={server} run={run} />
    </Row>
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
    <>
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
    </>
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

interface NewServer {
  name: string;
  config: Record<string, unknown>;
  scope: Scope;
}

function AddServer({
  busy,
  error,
  onBack,
  onClose,
  onAdd,
}: {
  busy: boolean;
  error: string | null;
  onBack: () => void;
  onClose: () => void;
  onAdd: (server: NewServer) => void;
}) {
  const [name, setName] = useState("");
  const [target, setTarget] = useState("");
  const [scope, setScope] = useState<Scope>("user");
  const parsed = parseServer(name, target);

  return (
    <AddForm
      title="New MCP server"
      scope={scope}
      setScope={setScope}
      ready={!("error" in parsed)}
      busy={busy}
      onBack={onBack}
      onClose={onClose}
      onAdd={() => {
        if (!("error" in parsed)) onAdd({ ...parsed, scope });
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
    </AddForm>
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
