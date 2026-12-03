// The Skills dialog: the skills the agent can use in this folder, grouped by where
// they live, each with a switch to turn it off; a click opens one. Add puts a new
// one in your skills or this folder's: upload a .zip or a SKILL.md (or drop it on
// the dialog), write one, or ask the agent to write one from the chat. Changes
// count from the agent's next message.

import { useEffect, useRef, useState } from "react";

import { api, type SkillInfo, type SkillsListing } from "../api";
import { useController, useSel } from "../context";
import { CheckIcon, ChevronLeft, CloseIcon, PlusIcon, TrashIcon } from "../icons";
import { Dialog } from "./Dialog";

type Scope = "user" | "project";

const GROUP_TITLES: Record<string, string> = {
  project: "This folder",
  user: "Yours",
  agents: "Shared with other agents",
};

const SCOPE_NAMES: Record<Scope, string> = { user: "Yours", project: "This folder" };

// Who a replaced skill gives way to, for its tooltip.
const OWNERS: Record<string, string> = {
  Project: "This folder's",
  User: "Yours",
  Agents: "The shared one",
};

// How "Overrides …" names the folder whose skill a row hides.
const OVERRIDDEN: Record<string, string> = {
  "Built-in": "built-in",
  Agents: "shared",
  User: "yours",
};

const NAME_RULE = /^[a-z0-9]+(-[a-z0-9]+)*$/;

export function Skills() {
  const open = useSel((s) => s.skillsOpen);
  const controller = useController();
  const [writing, setWriting] = useState(false);
  const [scope, setScope] = useState<Scope>("user");
  const [added, setAdded] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  // The latest upload, for the window's drop listener below.
  const onFile = useRef<(file: File | undefined) => void>(() => {});

  useEffect(() => {
    if (!open) {
      setWriting(false);
      setAdded([]);
      setError(null);
    }
  }, [open]);

  // While the dialog is open a file dropped anywhere is a skill: the backdrop
  // covers the page, and a drop it let through would open the file in the tab.
  useEffect(() => {
    if (!open) return;
    let depth = 0;
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files");
    const enter = (e: DragEvent) => {
      if (hasFiles(e) && ++depth === 1) setDragging(true);
    };
    const leave = (e: DragEvent) => {
      if (hasFiles(e) && --depth <= 0) {
        depth = 0;
        setDragging(false);
      }
    };
    const over = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      onFile.current(e.dataTransfer?.files[0]);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  }, [open]);

  if (!open) return null;
  const close = () => controller.closeSkills();

  // Make a change and mark what it added: the skills in the new list that weren't
  // in the old one. True when it went through.
  const run = async (change: (id: string) => Promise<SkillsListing>) => {
    const before = new Set(controller.skillKeys());
    setBusy(true);
    setError(null);
    const failed = await controller.changeSkills(change);
    setBusy(false);
    if (failed) {
      setError(failed);
      return false;
    }
    const keys = controller.skillKeys().filter((key) => !before.has(key));
    setAdded(keys.map((key) => key.slice(key.indexOf("/") + 1)));
    return true;
  };

  const upload = (file: File | undefined) => {
    if (!file) return;
    setWriting(false);
    void run((id) => api.uploadSkill(id, file, scope));
  };
  onFile.current = upload;

  return (
    <Dialog className="skills-dialog" label="Skills" onClose={close}>
      <div className="skills-frame">
        {writing ? (
          <WriteSkill
            scope={scope}
            setScope={setScope}
            busy={busy}
            error={error}
            onBack={() => setWriting(false)}
            onClose={close}
            onSave={async (skill) => {
              if (await run((id) => api.createSkill(id, { ...skill, scope }))) setWriting(false);
            }}
          />
        ) : (
          <SkillList
            added={added}
            error={error}
            onError={setError}
            onClose={close}
            menu={
              <AddMenu
                scope={scope}
                setScope={setScope}
                onUpload={() => fileInput.current?.click()}
                onWrite={() => {
                  setError(null);
                  setWriting(true);
                }}
                onAsk={() => controller.askForSkill(scope)}
              />
            }
          />
        )}
        {dragging ? (
          <div className="skills-drop">
            Drop to add to {scope === "user" ? "your skills" : "this folder"}
          </div>
        ) : null}
        <input
          ref={fileInput}
          type="file"
          accept=".zip,.md"
          hidden
          onChange={(e) => {
            upload(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
      </div>
    </Dialog>
  );
}

// --- the list ----------------------------------------------------------------

function SkillList({
  added,
  error,
  onError,
  onClose,
  menu,
}: {
  added: string[];
  error: string | null;
  onError: (error: string | null) => void;
  onClose: () => void;
  menu: React.ReactNode;
}) {
  const listing = useSel((s) => s.skills);
  const [query, setQuery] = useState("");
  const firstAdded = useRef<HTMLDivElement>(null);

  useEffect(() => {
    firstAdded.current?.scrollIntoView?.({ block: "nearest" });
  }, [added]);

  const groups = listing ? grouped(listing, query) : [];

  return (
    <>
      <div className="modal-head">
        <h2>Skills</h2>
        <div className="modal-head-actions">
          {menu}
          <button className="icon-btn" aria-label="Close" onClick={onClose}>
            <CloseIcon />
          </button>
        </div>
      </div>
      <input
        className="more-search"
        placeholder="Search skills"
        aria-label="Search skills"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="skills-list">
        {groups.map((group) => (
          <div role="group" aria-label={group.title} key={group.key}>
            <div className="model-menu-title">{group.title}</div>
            {group.skills.map((skill) => {
              const isNew = added.includes(skill.name) && isOwn(skill);
              return (
                <SkillRow
                  key={skill.path}
                  skill={skill}
                  isNew={isNew}
                  rowRef={isNew && skill.name === added[0] ? firstAdded : undefined}
                  onError={onError}
                />
              );
            })}
          </div>
        ))}
        {listing && !groups.length ? <p className="more-empty">No skills match.</p> : null}
      </div>
      {error ? <p className="skills-error">{error}</p> : null}
    </>
  );
}

function SkillRow({
  skill,
  isNew,
  rowRef,
  onError,
}: {
  skill: SkillInfo;
  isNew: boolean;
  rowRef?: React.Ref<HTMLDivElement>;
  onError: (error: string | null) => void;
}) {
  const controller = useController();
  const [confirming, setConfirming] = useState(false);
  const inUse = !skill.error && !skill.replaced_by;
  const off = !inUse || !skill.enabled;
  const [note, noteTitle] = status(skill);

  const change = async (run: (id: string) => Promise<SkillsListing>) => {
    onError(await controller.changeSkills(run));
  };

  return (
    <div
      ref={rowRef}
      className={`skill-row${off ? " off" : ""}${isNew ? " new" : ""}${confirming ? " confirming" : ""}`}
    >
      <button
        className="skill-open"
        title={skill.path}
        onClick={() => controller.viewSkill(skill)}
        disabled={confirming}
      >
        <span className="skill-name">{skill.name}</span>
        <span className="skill-desc">
          {confirming
            ? "Delete this skill and its folder?"
            : skill.error
              ? capitalize(skill.error)
              : skill.description}
        </span>
      </button>
      {confirming ? (
        <>
          <button className="skill-text-btn" onClick={() => setConfirming(false)}>
            Cancel
          </button>
          <button
            className="skill-text-btn danger"
            onClick={() =>
              void change((id) => api.removeSkill(id, skill.name, skill.scope as Scope))
            }
          >
            Delete
          </button>
        </>
      ) : (
        <>
          {note ? (
            <span className={`skill-note${skill.error ? " warn" : ""}`} title={noteTitle}>
              {note}
            </span>
          ) : null}
          {isOwn(skill) ? (
            <button
              className="skill-delete"
              aria-label={`Delete ${skill.name}`}
              title="Delete"
              onClick={() => setConfirming(true)}
            >
              <TrashIcon />
            </button>
          ) : null}
          {inUse ? (
            <Switch
              checked={skill.enabled}
              label={`Use ${skill.name}`}
              onChange={(enabled) =>
                void change((id) => api.setSkillEnabled(id, skill.name, enabled))
              }
            />
          ) : null}
        </>
      )}
    </div>
  );
}

export function Switch({
  checked,
  label,
  onChange,
}: {
  checked: boolean;
  label: string;
  onChange: (checked: boolean) => void;
}) {
  return (
    <button
      role="switch"
      aria-checked={checked}
      aria-label={label}
      className={`switch${checked ? " on" : ""}`}
      onClick={() => onChange(!checked)}
    >
      <span className="knob" />
    </button>
  );
}

/** A row's state in a word, with its tooltip, or nothing for a skill simply in use. */
function status(skill: SkillInfo): [string | null, string | undefined] {
  if (skill.error) return ["Not loaded", undefined];
  if (skill.replaced_by)
    return ["Replaced", `${OWNERS[skill.replaced_by] ?? skill.replaced_by} is used instead`];
  if (skill.replaces.length)
    return [`Overrides ${skill.replaces.map((l) => OVERRIDDEN[l] ?? l).join(", ")}`, undefined];
  if (!skill.model_invocable) return ["On request", `Used when you type /${skill.name}`];
  return [null, undefined];
}

/** The skills by folder, your own first, filtered by `query`; empty groups left out. */
function grouped(listing: SkillsListing, query: string) {
  const q = query.trim().toLowerCase();
  const matches = (s: SkillInfo) =>
    !q || s.name.includes(q) || s.description.toLowerCase().includes(q);
  return [...listing.folders]
    .reverse()
    .map((folder) => ({
      key: folder.label,
      title: GROUP_TITLES[folder.scope] ?? folder.label,
      skills: listing.skills.filter((s) => s.source === folder.label && matches(s)),
    }))
    .filter((group) => group.skills.length);
}

function isOwn(skill: SkillInfo): boolean {
  return skill.scope === "user" || skill.scope === "project";
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// --- adding one ----------------------------------------------------------------

function AddMenu({
  scope,
  setScope,
  onUpload,
  onWrite,
  onAsk,
}: {
  scope: Scope;
  setScope: (scope: Scope) => void;
  onUpload: () => void;
  onWrite: () => void;
  onAsk: () => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  const act = (then: () => void) => () => {
    setOpen(false);
    then();
  };

  return (
    <div
      className="skills-add"
      ref={ref}
      onKeyDown={(e) => {
        // Escape closes the menu, not the dialog around it.
        if (e.key === "Escape" && open) {
          e.stopPropagation();
          setOpen(false);
          ref.current?.querySelector<HTMLElement>(".skills-add-btn")?.focus();
        }
      }}
    >
      <button
        className="skills-add-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <PlusIcon /> Add
      </button>
      {open ? (
        <div className="model-menu skills-add-menu" role="menu" aria-label="Add a skill">
          <div className="model-menu-title">Add to</div>
          {(["user", "project"] as const).map((value) => (
            <button
              key={value}
              type="button"
              role="menuitemradio"
              aria-checked={scope === value}
              className="model-row"
              onClick={() => setScope(value)}
            >
              <span className="model-check">{scope === value ? <CheckIcon /> : null}</span>
              <span className="model-name">{SCOPE_NAMES[value]}</span>
            </button>
          ))}
          <div className="model-menu-tail">
            <MenuAction onClick={act(onUpload)}>Upload a .zip or SKILL.md…</MenuAction>
            <MenuAction onClick={act(onWrite)}>Write one…</MenuAction>
            <MenuAction onClick={act(onAsk)}>Ask Makker to write one</MenuAction>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function MenuAction({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" role="menuitem" className="model-row" onClick={onClick}>
      <span className="model-check" />
      <span className="model-name">{children}</span>
    </button>
  );
}

function WriteSkill({
  scope,
  setScope,
  busy,
  error,
  onBack,
  onClose,
  onSave,
}: {
  scope: Scope;
  setScope: (scope: Scope) => void;
  busy: boolean;
  error: string | null;
  onBack: () => void;
  onClose: () => void;
  onSave: (skill: { name: string; description: string; body: string }) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [body, setBody] = useState("");
  const ready = NAME_RULE.test(name) && description.trim() !== "" && !busy;

  return (
    <>
      <div className="modal-head">
        <div className="modal-head-title">
          <button className="icon-btn" aria-label="Back" onClick={onBack}>
            <ChevronLeft />
          </button>
          <h2>New skill</h2>
        </div>
        <button className="icon-btn" aria-label="Close" onClick={onClose}>
          <CloseIcon />
        </button>
      </div>
      <form
        className="skill-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready) onSave({ name, description, body });
        }}
      >
        <label>
          <span>Name</span>
          <input
            value={name}
            placeholder="calibrate-permeability"
            spellCheck={false}
            autoComplete="off"
            onChange={(e) => setName(slug(e.target.value))}
          />
        </label>
        <label>
          <span>Description</span>
          <textarea
            rows={2}
            value={description}
            placeholder="What it does and when to use it"
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        <label className="grow">
          <span>Instructions</span>
          <textarea
            className="mono"
            value={body}
            placeholder="Markdown"
            onChange={(e) => setBody(e.target.value)}
          />
        </label>
        {error ? <p className="skills-error">{error}</p> : null}
        <div className="skill-form-foot">
          <label className="skill-where">
            Save to
            <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
              <option value="user">{SCOPE_NAMES.user}</option>
              <option value="project">{SCOPE_NAMES.project}</option>
            </select>
          </label>
          <button className="btn" type="button" onClick={onBack}>
            Cancel
          </button>
          <button className="btn primary" type="submit" disabled={!ready}>
            {busy ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
    </>
  );
}

/** What a typed name becomes: lowercase, words joined by single hyphens. */
function slug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[\s_]+/g, "-")
    .replace(/[^a-z0-9-]/g, "")
    .replace(/-{2,}/g, "-")
    .replace(/^-/, "");
}
