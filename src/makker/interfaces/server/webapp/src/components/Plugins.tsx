// The Plugins dialog: what this session works with, each plugin with a switch,
// what is on first. A click opens one: its line in full, what it needs on this
// machine and the MCP servers it starts. "Add" takes a plugin's folder by its
// path. A change rebuilds the session's agent, so it waits for a turn in
// progress to end, and it is where the folder's next session starts.

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";

import type { PluginInfo } from "../api";
import { useController, useSel } from "../context";
import { counted, gettingReady } from "../repl";
import type { Refusal } from "../setup";
import { Empty, Group, ListDialog, ListHead, Row } from "./Listing";
import { AskAgent } from "./messages";
import { FolderDialog } from "./Projects";

/** What a plugin's row says while it is turned on or off. Adding one whose
 *  packages are not prepared compiles them, so a long wait says so. */
export function changeNote(on: boolean, slow: boolean, label = ""): string {
  const verb = on ? "Removing" : slow ? "Preparing" : "Adding";
  return label ? `${verb} ${label}…` : `${verb}…`;
}

/** Why a change takes long, for a tooltip. */
export function changeTip(on: boolean, slow: boolean): string | undefined {
  return !on && slow
    ? "Preparing its packages, minutes the first time. The session goes on meanwhile."
    : undefined;
}

/** What a plugin needs and does not have here. */
export const lacks = (plugin: PluginInfo) => plugin.needs.filter((need) => !need.ready && !need.optional);

const GROUPS: [string, (plugin: PluginInfo) => boolean][] = [
  ["In this session", (p) => p.on],
  ["Can be added", (p) => !p.on],
];

export function Plugins() {
  const open = useSel((s) => s.pluginsOpen);
  const listing = useSel((s) => s.plugins);
  const controller = useController();
  const [opened, setOpened] = useState<string | null>(null);
  const [error, setError] = useState<Refusal | null>(null);
  const [adding, setAdding] = useState(false);
  // One change at a time: its row says so, and the switches wait for it.
  const changing = useSel((s) => s.pluginChanging);
  // The session did not answer when asked for its list.
  const [unread, setUnread] = useState(false);
  // Whether the dialog has chosen what to show open, once each time it opens.
  const [chosen, setChosen] = useState(false);

  useEffect(() => {
    if (!open) {
      setOpened(null);
      setError(null);
      setAdding(false);
      setUnread(false);
      setChosen(false);
      return;
    }
    // A refusal that came while it was closed was said in the conversation.
    setError(null);
    let current = true;
    void controller.setup.refreshPlugins().then((read) => current && setUnread(!read));
    return () => {
      current = false;
    };
  }, [open, controller]);

  // A plugin of the session that lacks something opens with it, so what is
  // missing, and how to get it, is in sight.
  useEffect(() => {
    if (!open || chosen || !listing) return;
    setChosen(true);
    const lacking = listing.plugins.find((p) => p.on && lacks(p).length);
    if (lacking) setOpened(lacking.name);
  }, [open, chosen, listing]);

  if (!open) return null;
  const close = () => controller.setup.closePlugins();

  const change = async (plugin: PluginInfo, on: boolean) => {
    setError(null);
    setError(await controller.setup.changePlugin(plugin.name, on, true));
  };

  const groups = GROUPS.map(([title, belongs]) => ({
    title,
    plugins: listing?.plugins.filter(belongs) ?? [],
  })).filter((g) => g.plugins.length);

  return (
    <ListDialog label="Plugins" onClose={close}>
      <ListHead title="Plugins" onAdd={() => setAdding(true)} onClose={close} />
      <div className="skills-list">
        {groups.map((group) => (
          <Group title={group.title} key={group.title}>
            {group.plugins.map((plugin) => (
              <PluginRow
                key={plugin.name}
                plugin={plugin}
                open={opened === plugin.name}
                onOpen={() => setOpened(opened === plugin.name ? null : plugin.name)}
                changing={changing}
                onChange={(on) => void change(plugin, on)}
              />
            ))}
          </Group>
        ))}
        {listing && !groups.length ? <Empty>No plugins yet.</Empty> : null}
        {unread ? (
          <Empty>The session is not running. Send a message to resume it.</Empty>
        ) : listing ? null : (
          <Empty>Reading…</Empty>
        )}
      </div>
      {listing?.problems.map((problem) => (
        <p className="skills-error" key={problem}>
          {problem}
        </p>
      ))}
      {error ? (
        <p className={`skills-error${error.ask ? " asks" : ""}`}>
          <span>{error.text}</span>
          {error.ask ? <AskAgent text={error.ask} onAsked={close} /> : null}
        </p>
      ) : null}
      {adding &&
        createPortal(
          <FolderDialog
            title="Add a plugin folder"
            ask="Choose a plugin's folder"
            action="Add"
            from=""
            onSubmit={(folder) => controller.setup.changePlugin(folder, true, true)}
            onClose={() => setAdding(false)}
          />,
          document.body,
        )}
    </ListDialog>
  );
}

function PluginRow({
  plugin,
  open,
  onOpen,
  changing,
  onChange,
}: {
  plugin: PluginInfo;
  open: boolean;
  onOpen: () => void;
  /** The plugin that is being turned on or off, if one is. */
  changing: string | null;
  onChange: (on: boolean) => void;
}) {
  const controller = useController();
  const setPath = (program: string) => {
    controller.setup.closePlugins();
    controller.openSettings({ page: "compute", program });
  };
  const slow = useSel((s) => s.pluginChangeSlow);
  const was = !useSel((s) => s.pluginChangeOn);
  // How many of its packages are compiled.
  const count = useSel((s) => counted(gettingReady(s.setups, undefined, "Julia")));
  const missing = lacks(plugin).length > 0;
  const note =
    changing === plugin.name
      ? { text: [changeNote(was, slow), count].filter(Boolean).join(" "), title: changeTip(was, slow) }
      : plugin.note
        ? { text: plugin.note }
        : missing
          ? { text: "Needs setup", warn: true }
          : null;

  return (
    <Row
      name={plugin.label}
      summary={plugin.description}
      off={!plugin.on}
      note={note}
      open={open}
      onOpen={onOpen}
      toggle={{ checked: plugin.on, onChange, disabled: changing !== null }}
    >
      {plugin.needs.length ? (
        <ul className="plugin-needs" aria-label={`What ${plugin.label} needs`}>
          {plugin.needs.map((need) => (
            <li key={need.what}>
              <span>{need.what}</span>
              {need.ready || need.optional ? null : <span className="skill-note warn">Missing</span>}
              {need.kind === "program" && !need.ready ? (
                <button className="skill-text-btn" onClick={() => setPath(need.what)}>
                  Set path
                </button>
              ) : null}
              {need.detail ? <span className="plugin-how">{inlineCode(need.detail)}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
      {plugin.servers.length ? (
        <p>
          Starts the MCP server{plugin.servers.length > 1 ? "s" : ""} {plugin.servers.join(", ")}.
        </p>
      ) : null}
    </Row>
  );
}

/** Text with its `code` spans set as code. */
function inlineCode(text: string) {
  return text
    .split("`")
    .map((part, i) => (i % 2 ? <code key={i}>{part}</code> : <span key={i}>{part}</span>));
}
