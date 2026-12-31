// The sidebar's projects: a row for each folder, which folds its chats away and
// starts a new chat there, and "Open folder", which adds one. A browser cannot
// hand over a folder's real path, so the folder is typed, and the server
// completes it. The desktop app asks with the system's own dialog.

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { api, type ProjectInfo } from "../api";
import { useController, useSel } from "../context";
import { desktop } from "../desktop";
import type { Refusal } from "../setup";
import { CheckIcon, ChevronRight, FolderIcon, MoreIcon, PlusIcon } from "../icons";
import { isTouch } from "../screen";
import { Dialog } from "./Dialog";
import { MenuButton, MenuItem } from "./Menu";

/** One project, its chats after it in the list. `current`: the open chat is in it. */
export function ProjectRow({
  project,
  current,
  closed,
  onToggle,
  onLeave,
}: {
  project: ProjectInfo;
  current: boolean;
  closed: boolean;
  onToggle: () => void;
  onLeave?: () => void;
}) {
  const controller = useController();
  return (
    <div className={`project-row${current ? " current" : ""}`}>
      <button
        className="project-open"
        title={project.path}
        aria-expanded={!closed}
        onClick={onToggle}
      >
        <ChevronRight />
        <span className="h-title-text">{project.name}</span>
      </button>
      <button
        className="icon-btn project-act"
        title="New chat in this project"
        aria-label={`New chat in ${project.name}`}
        onClick={() => {
          onLeave?.();
          void controller.newChatIn(project.path);
        }}
      >
        <PlusIcon />
      </button>
      <MenuButton
        className="icon-btn project-act"
        label={`Options for ${project.name}`}
        menuLabel="Project"
        items={(close) => (
          <>
            <MenuItem
              title="The folder's files as one zip."
              onClick={() => {
                close();
                window.location.assign(api.projectArchiveUrl(project.path));
              }}
            >
              Download
            </MenuItem>
            {/* The folder Makker was started in stays on the list. */}
            {project.launch ? null : (
              <MenuItem
                title="Its chats and files stay, and are back when the folder is opened again."
                onClick={() => {
                  close();
                  void controller.closeProject(project.path);
                }}
              >
                Remove from list
              </MenuItem>
            )}
          </>
        )}
      >
        <MoreIcon />
      </MenuButton>
    </div>
  );
}

/** Under the message box: the project the chat works in. A chat that has not
 *  started can still be moved to another, or to a folder that is opened; one
 *  that has shows the project's files. */
export function ProjectChip() {
  const projects = useSel((s) => s.projects);
  const project = useSel((s) => s.project);
  const started = useSel((s) => s.items.some((it) => it.kind === "user"));
  const openFiles = useSel((s) => s.openFiles);
  const controller = useController();
  const [opening, setOpening] = useState(false);
  const here = projects.find((p) => p.path === project);
  if (!here) return null;
  const chip = (
    <>
      <FolderIcon /> <span className="model-name">{here.name}</span>
    </>
  );
  return (
    <div className="project-chip">
      {started ? (
        // A chat stays in its project; the chip shows the project's files.
        <button
          type="button"
          className="model-btn project-chip-name"
          title={`Show the project's files\n${here.path}`}
          onClick={openFiles}
        >
          {chip}
        </button>
      ) : (
        <MenuButton
          className="model-btn project-chip-name"
          label={`Project: ${here.path}`}
          menuLabel="Project"
          align="left"
          items={(close) => (
            <>
              <div className="model-menu-title">Start this chat in</div>
              {projects.map((p) => (
                <MenuItem
                  key={p.path}
                  title={p.path}
                  onClick={() => {
                    close();
                    if (p.path !== project) void controller.newChatIn(p.path);
                  }}
                >
                  <span className="model-check">{p.path === project ? <CheckIcon /> : null}</span>
                  <span className="model-name">{p.name}</span>
                </MenuItem>
              ))}
              <MenuItem
                onClick={() => {
                  close();
                  setOpening(true);
                }}
              >
                <span className="model-check" />
                Open folder…
              </MenuItem>
            </>
          )}
        >
          {chip}
        </MenuButton>
      )}
      {opening &&
        createPortal(
          <OpenFolder from={parentFolder(here.path)} onClose={() => setOpening(false)} />,
          document.body,
        )}
    </div>
  );
}

/** The folder above `path`, with the separator the path uses, to start typing from. */
export function parentFolder(path: string): string {
  const sep = path.includes("\\") && !path.includes("/") ? "\\" : "/";
  const cut = path.replace(/[\\/]+$/, "").lastIndexOf(sep);
  return cut < 0 ? "" : path.slice(0, cut + 1);
}

/** "Open folder": the folder becomes a project, and a chat starts in it. */
export function OpenFolder({ from, onClose }: { from: string; onClose: () => void }) {
  const controller = useController();
  return (
    <FolderDialog
      title="Open folder"
      ask="Choose a folder for Makker to work in"
      action="Open"
      from={from}
      canMake
      onSubmit={(folder, create) => controller.addProject(folder, create)}
      onClose={onClose}
    />
  );
}

interface FolderAsk {
  title: string;
  action: string;
  from: string;
  /** Whether it has "New folder", to make one. */
  canMake?: boolean;
  /** Resolves to why the folder was refused, or null. `create` tells it to make the
   *  folder: one named with "New folder", or one that was refused because it is not
   *  there. */
  onSubmit: (folder: string, create: boolean) => Promise<Refusal | null>;
  onClose: () => void;
}

/** Asks for a folder: with the system's dialog where the desktop app has one, which shows
 *  `ask`, and else, or where that folder was refused, with a field to type its path in. */
export function FolderDialog({ ask, ...props }: FolderAsk & { ask: string }) {
  const { action, from, onSubmit, onClose } = props;
  const [picking, setPicking] = useState(() => Boolean(desktop()?.pickFolder));
  // The folder picked in the system's dialog, when it was refused.
  const [refused, setRefused] = useState<{ from: string; refused: Refusal } | null>(null);
  useEffect(() => {
    void desktop()?.pickFolder?.(ask, action, from).then(async (folder) => {
      const problem = folder && (await onSubmit(folder, false));
      if (!folder || !problem) return onClose();
      setRefused({ from: folder, refused: problem });
      setPicking(false);
    });
  }, []);
  return picking ? null : <TypedFolder {...props} {...refused} />;
}

/** A path field that lists the folders the path can go on to. */
function TypedFolder({
  title,
  action,
  from,
  canMake = false,
  refused = null,
  onSubmit,
  onClose,
}: FolderAsk & {
  /** Why the folder it starts with was refused. */
  refused?: Refusal | null;
}) {
  const [path, setPath] = useState(from);
  // The name of the folder to make in `path`; null when none is being made.
  const [name, setName] = useState<string | null>(null);
  const [found, setFound] = useState<string[]>([]);
  const [error, setError] = useState<Refusal | null>(refused);
  const [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const sep = path.includes("\\") && !path.includes("/") ? "\\" : "/";

  useEffect(() => {
    let stale = false;
    // Typing fast asks once, for the path as it stands.
    const wait = setTimeout(() => {
      void api.folders(path).then((answer) => {
        if (stale) return;
        setFound(answer.folders);
        // Nothing to start from: the home folder, as a file dialog would.
        if (!path && answer.home) setPath(answer.home + (answer.home.includes("\\") ? "\\" : "/"));
      });
    }, 120);
    return () => {
      stale = true;
      clearTimeout(wait);
    };
  }, [path]);

  // Not being typed in, the field shows a long path's end, where the list goes on.
  useEffect(() => {
    const el = field.current;
    if (el && el !== document.activeElement) el.scrollLeft = el.scrollWidth;
  }, [path]);

  const goTo = (next: string) => {
    setError(null);
    setName(null);
    setPath(next);
  };
  const pick = (folder: string) => {
    goTo(folder + sep);
    if (!isTouch()) field.current?.focus(); // a keyboard would cover the list
  };
  // In the folder the path names; what is typed past it is the start of a name.
  const nameNew = () => {
    const inside = found.includes(path) ? path + sep : path;
    const cut = inside.lastIndexOf(sep) + 1;
    goTo(inside.slice(0, cut));
    setName(inside.slice(cut));
  };
  const naming = name !== null;
  // A name alone says nothing until the home folder is known.
  const folder = naming ? path && name.trim() && path + name.trim() : path.trim();
  const create = naming || Boolean(error?.missing);
  const submit = async () => {
    if (!folder || busy) return;
    setBusy(true);
    const problem = await onSubmit(folder, create);
    setBusy(false);
    if (problem) setError(problem);
    else onClose();
  };

  return (
    <Dialog className="confirm-dialog open-folder" label={title} onClose={onClose}>
      <div className="modal-head">
        <h2>{title}</h2>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <input
          ref={field}
          className="open-folder-path"
          aria-label="Folder path"
          placeholder="The folder's full path"
          spellCheck={false}
          autoComplete="off"
          value={path}
          onChange={(e) => goTo(e.target.value)}
          onKeyDown={(e) => {
            // Tab goes on to the only folder left, as in a terminal.
            if (e.key === "Tab" && !e.shiftKey && found.length === 1 && found[0] + sep !== path) {
              e.preventDefault();
              pick(found[0]);
            }
          }}
        />
        <div className="open-folder-list">
          {naming ? (
            <div className="open-folder-item naming">
              <FolderIcon />
              <input
                aria-label="New folder name"
                placeholder="Folder name"
                autoFocus
                spellCheck={false}
                autoComplete="off"
                value={name}
                onChange={(e) => {
                  setError(null);
                  setName(e.target.value);
                }}
                onKeyDown={(e) => {
                  if (e.key !== "Escape") return;
                  e.stopPropagation(); // the dialog stays open
                  goTo(path);
                  field.current?.focus();
                }}
              />
            </div>
          ) : null}
          <div role="listbox" aria-label="Folders">
            {found.map((folder) => (
              <button
                type="button"
                role="option"
                aria-selected={false}
                key={folder}
                className="open-folder-item"
                title={folder}
                onClick={() => pick(folder)}
              >
                <FolderIcon /> {folder.slice(parentFolder(folder).length)}
              </button>
            ))}
          </div>
        </div>
        {error ? <p className="open-folder-error">{error.text}</p> : null}
        <div className="modal-foot">
          {canMake ? (
            <button
              className="btn open-folder-new"
              type="button"
              aria-pressed={naming}
              onClick={() => (naming ? goTo(path) : nameNew())}
            >
              New folder
            </button>
          ) : null}
          <button className="btn" type="button" onClick={onClose}>
            Cancel
          </button>
          <button className="btn primary" type="submit" disabled={!folder || busy}>
            {create ? "Create" : action}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
