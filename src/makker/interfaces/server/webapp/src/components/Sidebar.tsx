// The collapsible left sidebar: a head row level with the top bar (the sidebar
// toggle sits over it), "New chat", the dialogs that choose what a session
// works with (skills, plugins, MCP servers), and the projects: each folder with its
// resumable sessions (most recently used first) under it, and "Open folder".
// Clicking a session resumes it; its menu renames it, stops its session, or
// deletes it.

import { Fragment, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { useController, useSel } from "../context";
import { desktop, type NewerApp } from "../desktop";
import { timeAgo } from "../format";
import { api, type HistoryEntry, type VersionInfo } from "../api";
import { GearIcon, MachineIcon, MoreIcon, PlugIcon, PluginIcon, PlusIcon, SkillsIcon } from "../icons";
import { Dialog } from "./Dialog";
import { MenuButton, MenuItem } from "./Menu";
import { OpenFolder, ProjectRow, parentFolder } from "./Projects";
import { readStored, writeStored } from "../storage";

const LIVE_LABEL = "Live: resumes with its variables intact";

/** What the dot before a chat's title says: for one the page has left, whether
 *  it works on, waits for an approval or finished meanwhile; else whether it is
 *  live. */
function chatState(chat: HistoryEntry, current: boolean): [string, string] | null {
  if (!current && chat.waiting) return ["waiting", "Waits for your approval"];
  if (!current && chat.working) return ["working", "Working"];
  if (!current && chat.unseen) return ["unseen", "Finished while you were away"];
  if (chat.live) return ["", LIVE_LABEL];
  return null;
}
// The projects whose chats are folded away.
const CLOSED_KEY = "makker.projects.closed";
// A project shows this many chats until asked for the rest.
const SHOWN = 6;

function storedClosed(): string[] {
  try {
    const closed: unknown = JSON.parse(readStored("local", CLOSED_KEY) ?? "[]");
    return Array.isArray(closed) ? closed.filter((p) => typeof p === "string") : [];
  } catch {
    return [];
  }
}

export function Sidebar({
  collapsed,
  onLeave,
}: {
  collapsed: boolean;
  /** Something was chosen that leads out of the sidebar. */
  onLeave?: () => void;
}) {
  const history = useSel((s) => s.history);
  const versions = useSel((s) => s.versions);
  const sessionId = useSel((s) => s.sessionId);
  const projects = useSel((s) => s.projects);
  const project = useSel((s) => s.project);
  const needsFolder = useSel((s) => s.needsFolder);
  const [opening, setOpening] = useState(false);
  // Started outside a project with none to open: ask for a folder at once.
  useEffect(() => {
    if (needsFolder) setOpening(true);
  }, [needsFolder]);
  const listed = projects.length > 0 || needsFolder;
  const controller = useController();

  const [closed, setClosed] = useState(storedClosed);
  const toggle = (path: string) =>
    setClosed((was) => {
      const next = was.includes(path) ? was.filter((p) => p !== path) : [...was, path];
      writeStored("local", CLOSED_KEY, JSON.stringify(next));
      return next;
    });
  // The project a chat was just opened or started in shows it.
  useEffect(() => {
    if (project) setClosed((was) => was.filter((p) => p !== project));
  }, [project, sessionId]);

  // A session earns a title from its first prompt; ones without are empty/abandoned
  // new-chats, so leave them out to keep the list to real conversations.
  const sessions = history.filter((s) => s.title);
  // The open chat has no title yet: its project shows where it is.
  const fresh = !sessions.some((s) => s.id === sessionId);

  const leave = (to: () => void) => () => {
    onLeave?.();
    to();
  };

  return (
    <aside className={`sidebar${collapsed ? " collapsed" : ""}`}>
      <div className="sidebar-head" />
      <button
        className="sidebar-new"
        title="Start a new chat"
        onClick={leave(() => void controller.newChat())}
      >
        <PlusIcon /> New chat
      </button>
      <button className="sidebar-new sidebar-row" onClick={leave(() => controller.setup.openSkills())}>
        <SkillsIcon /> Skills
      </button>
      <button className="sidebar-new sidebar-row" onClick={leave(() => controller.setup.openPlugins())}>
        <PluginIcon /> Plugins
      </button>
      <button className="sidebar-new sidebar-row" onClick={leave(() => controller.setup.openMcp())}>
        <PlugIcon /> MCP servers
      </button>
      <div className="sidebar-section">{listed ? "Projects" : "Chats"}</div>
      <div className="sidebar-list">
        {!listed ? (
          sessions.length === 0 ? (
            <div className="history-empty">No past sessions yet.</div>
          ) : (
            sessions.map((s) => (
              <ChatRow key={s.id} chat={s} current={s.id === sessionId} onLeave={onLeave} />
            ))
          )
        ) : (
          projects.map((p) => (
            <Fragment key={p.path}>
              <ProjectRow
                project={p}
                current={p.path === project}
                closed={closed.includes(p.path)}
                onToggle={() => toggle(p.path)}
                onLeave={onLeave}
              />
              {closed.includes(p.path) ? null : (
                <ProjectChats
                  chats={sessions.filter((s) => s.project === p.path)}
                  sessionId={sessionId}
                  fresh={fresh && p.path === project}
                  onLeave={onLeave}
                />
              )}
            </Fragment>
          ))
        )}
        {listed ? (
          <button
            className="project-add"
            title="Work in another folder"
            onClick={leave(() => setOpening(true))}
          >
            <PlusIcon /> Open folder
          </button>
        ) : null}
      </div>
      <Foot versions={versions} onLeave={onLeave} />
      {opening &&
        createPortal(
          <OpenFolder from={parentFolder(project ?? "")} onClose={() => setOpening(false)} />,
          document.body,
        )}
    </aside>
  );
}

/** A project's chats. The open chat is always among them. */
function ProjectChats({
  chats,
  sessionId,
  fresh,
  onLeave,
}: {
  chats: HistoryEntry[];
  sessionId: string | null;
  fresh: boolean;
  onLeave?: () => void;
}) {
  const [all, setAll] = useState(false);
  const shown =
    all || chats.findIndex((c) => c.id === sessionId) >= SHOWN ? chats : chats.slice(0, SHOWN);
  if (!fresh && chats.length === 0) return null;
  return (
    <div className="project-chats">
      {fresh ? (
        <div className="history-item current">
          <div className="history-open">New chat</div>
        </div>
      ) : null}
      {shown.map((c) => (
        <ChatRow key={c.id} chat={c} current={c.id === sessionId} onLeave={onLeave} />
      ))}
      {shown.length < chats.length ? (
        <button className="project-more" onClick={() => setAll(true)}>
          Show {chats.length - shown.length} more
        </button>
      ) : null}
    </div>
  );
}

function ChatRow({
  chat,
  current,
  onLeave,
}: {
  chat: HistoryEntry;
  current: boolean;
  onLeave?: () => void;
}) {
  const controller = useController();
  const [renaming, setRenaming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const open = useRef<HTMLButtonElement>(null);
  // After a rename ended from the keyboard, the row takes the focus back.
  const refocus = useRef(false);
  useEffect(() => {
    if (!renaming && refocus.current) open.current?.focus();
    refocus.current = false;
  }, [renaming]);

  const meta = (
    // Just the time. The plugins belong to the folder, not to the chat, and the
    // top bar already names them.
    <div className="h-meta">{timeAgo(chat.last_active || chat.started)}</div>
  );

  if (renaming) {
    return (
      <div className={`history-item renaming${current ? " current" : ""}`}>
        <div className="history-open">
          {/* The field lies over the title's line, so the row keeps its height. */}
          <div className="h-title">
            <span className="h-title-text">{chat.title}</span>
            <RenameInput
              title={chat.title}
              onDone={(title, byKey) => {
                refocus.current = byKey;
                setRenaming(false);
                if (title && title !== chat.title) void controller.renameSession(chat.id, title);
              }}
            />
          </div>
          {meta}
        </div>
      </div>
    );
  }

  const state = chatState(chat, current);
  return (
    <div className={`history-item${current ? " current" : ""}`}>
      <button
        ref={open}
        className="history-open"
        title={chat.title}
        onClick={() => {
          onLeave?.();
          void controller.resume(chat.id, chat.project);
        }}
      >
        <div className="h-title">
          {state && (
            <span className={`h-live ${state[0]}`} title={state[1]} aria-label={state[1]} role="img" />
          )}
          <span className="h-title-text">{chat.title}</span>
        </div>
        {meta}
      </button>
      <MenuButton
        className="icon-btn history-more"
        label={`Options for ${chat.title}`}
        menuLabel="Chat"
        items={(close) => (
          <>
            <MenuItem
              onClick={() => {
                close();
                setRenaming(true);
              }}
            >
              Rename
            </MenuItem>
            <MenuItem
              title="Its transcript, figures and reports as one zip."
              onClick={() => {
                close();
                window.location.assign(api.sessionArchiveUrl(chat.id));
              }}
            >
              Download
            </MenuItem>
            {chat.live && (
              <MenuItem
                title="End its session and free its memory. The chat stays."
                onClick={() => {
                  close();
                  void controller.stopSession(chat.id);
                }}
              >
                Stop
              </MenuItem>
            )}
            <MenuItem
              danger
              onClick={() => {
                close();
                setDeleting(true);
              }}
            >
              Delete
            </MenuItem>
          </>
        )}
      >
        <MoreIcon />
      </MenuButton>
      {deleting &&
        createPortal(
          <Dialog
            className="confirm-dialog"
            label="Delete chat"
            onClose={() => setDeleting(false)}
          >
            <div className="modal-head">
              <h2>Delete this chat?</h2>
            </div>
            <p className="confirm-text">
              “{chat.title}” is deleted for good. Files it wrote in the project folder stay.
            </p>
            <div className="modal-foot">
              <button className="btn" onClick={() => setDeleting(false)}>
                Cancel
              </button>
              <button
                className="btn danger"
                onClick={() => {
                  setDeleting(false);
                  void controller.deleteSession(chat.id);
                }}
              >
                Delete
              </button>
            </div>
          </Dialog>,
          document.body,
        )}
    </div>
  );
}

/** The title as a field: Enter or leaving it saves, Escape leaves it as it was. */
function RenameInput({
  title,
  onDone,
}: {
  title: string;
  onDone: (title: string | null, byKey: boolean) => void;
}) {
  const [value, setValue] = useState(title);
  // Enter unmounts the field, which blurs it: only the first of the two counts.
  const done = useRef(false);
  const finish = (next: string | null, byKey: boolean) => {
    if (done.current) return;
    done.current = true;
    onDone(next && next.trim(), byKey);
  };
  return (
    <input
      className="history-rename"
      aria-label="Chat title"
      autoFocus
      maxLength={80}
      value={value}
      onFocus={(e) => e.target.select()}
      onChange={(e) => setValue(e.target.value)}
      onKeyDown={(e) => {
        if (e.key !== "Enter" && e.key !== "Escape") return;
        // Not also a key for the page around the list, nor a press of the row,
        // which has the focus again before the key is done.
        e.stopPropagation();
        e.preventDefault();
        finish(e.key === "Enter" ? value : null, true);
      }}
      onBlur={() => finish(value, false)}
    />
  );
}

/** The settings, a quiet word on what the server runs, so an old install is easy to
 *  spot, and the way into an update when one is due. */
function Foot({ versions, onLeave }: { versions: VersionInfo | null; onLeave?: () => void }) {
  const controller = useController();
  const [app, setApp] = useState<NewerApp | null>(null);
  useEffect(() => desktop()?.onNewer?.(setApp), []);
  const action = versions?.update
    ? `Makker ${versions.update} available`
    : versions?.env_update
      ? "Update environment"
      : null;
  return (
    <div className="sidebar-foot">
      {desktop() && (
        <button className="sidebar-new" title="Work on another machine" onClick={() => desktop()?.showPlaces()}>
          <MachineIcon /> {desktop()?.machine ?? "This computer"}
        </button>
      )}
      <div className="sidebar-foot-row">
        <button
          className="sidebar-new"
          onClick={() => {
            onLeave?.();
            controller.openSettings();
          }}
        >
          <GearIcon /> Settings
        </button>
        {versions?.makker ? (
          <div className="sidebar-versions" title={`Makker ${versions.makker}`}>
            Makker {versions.makker}
          </div>
        ) : null}
      </div>
      {action && (
        <button className="sidebar-update" onClick={() => void controller.updates.open()}>
          {action}
        </button>
      )}
      {app && (
        <a className="sidebar-update" href={app.url} target="_blank" rel="noreferrer">
          Download app {app.version}
        </a>
      )}
    </div>
  );
}
