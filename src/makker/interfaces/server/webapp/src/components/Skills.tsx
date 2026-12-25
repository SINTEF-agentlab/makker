// The Skills dialog: the skills the agent can use in this folder, grouped by where
// they live, each with a switch to turn it off; a click opens one's details. Add
// puts a new one in your skills or this folder's: upload a .zip or a SKILL.md (or
// drop it on the dialog), ask the agent to write one from the chat, or write one.
// Changes count from the agent's next message.

import { useEffect, useRef, useState } from "react";

import { api, type SkillInfo, type SkillsListing } from "../api";
import { useController, useSel } from "../context";
import { capitalize } from "../format";
import { AddForm, Empty, Group, ListDialog, ListHead, Row, type Scope } from "./Listing";

const GROUP_TITLES: Record<string, string> = {
  project: "This folder",
  user: "Yours",
  agents: "Shared with other agents",
};

// Who a replaced skill gives way to, in its details.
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
  const close = () => controller.setup.closeSkills();

  // Make a change and mark what it added: the skills in the new list that weren't
  // in the old one. True when it went through.
  const run = async (change: (id: string) => Promise<SkillsListing>) => {
    const before = new Set(controller.setup.skillKeys());
    setBusy(true);
    setError(null);
    const failed = await controller.setup.changeSkills(change);
    setBusy(false);
    if (failed) {
      setError(failed);
      return false;
    }
    const keys = controller.setup.skillKeys().filter((key) => !before.has(key));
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
    <ListDialog label="Skills" onClose={close}>
      {writing ? (
        <WriteSkill
          scope={scope}
          setScope={setScope}
          busy={busy}
          error={error}
          onBack={() => setWriting(false)}
          onClose={close}
          onUpload={() => fileInput.current?.click()}
          onAsk={() => controller.setup.askForSkill(scope)}
          onAdd={async (skill) => {
            if (await run((id) => api.createSkill(id, { ...skill, scope }))) setWriting(false);
          }}
        />
      ) : (
        <SkillList
          added={added}
          error={error}
          onError={setError}
          onClose={close}
          onAdd={() => {
            setError(null);
            setWriting(true);
          }}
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
    </ListDialog>
  );
}

// --- the list ----------------------------------------------------------------

function SkillList({
  added,
  error,
  onError,
  onClose,
  onAdd,
}: {
  added: string[];
  error: string | null;
  onError: (error: string | null) => void;
  onClose: () => void;
  onAdd: () => void;
}) {
  const listing = useSel((s) => s.skills);
  const controller = useController();
  const [query, setQuery] = useState("");
  const [opened, setOpened] = useState<string | null>(null);
  const firstAdded = useRef<HTMLDivElement>(null);

  useEffect(() => {
    firstAdded.current?.scrollIntoView?.({ block: "nearest" });
  }, [added]);

  const groups = listing ? grouped(listing, query) : [];
  const change = async (run: (id: string) => Promise<SkillsListing>) => {
    onError(await controller.setup.changeSkills(run));
  };

  return (
    <>
      <ListHead title="Skills" onAdd={onAdd} onClose={onClose} />
      <input
        className="more-search"
        placeholder="Search skills"
        aria-label="Search skills"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="skills-list">
        {groups.map((group) => (
          <Group title={group.title} key={group.key}>
            {group.skills.map((skill) => {
              const isNew = added.includes(skill.name) && isOwn(skill);
              const inUse = !skill.error && !skill.replaced_by;
              const [note, why] = status(skill);
              return (
                <Row
                  key={skill.path}
                  name={skill.name}
                  summary={skill.error ? capitalize(skill.error) : skill.description}
                  off={!inUse || !skill.enabled}
                  isNew={isNew}
                  rowRef={isNew && skill.name === added[0] ? firstAdded : undefined}
                  note={note ? { text: note, warn: !!skill.error, title: why } : null}
                  open={opened === skill.path}
                  onOpen={() => setOpened(opened === skill.path ? null : skill.path)}
                  remove={
                    isOwn(skill)
                      ? {
                          verb: "Delete",
                          ask: "Delete this skill and its folder?",
                          run: () =>
                            void change((id) =>
                              api.removeSkill(id, skill.name, skill.scope as Scope),
                            ),
                        }
                      : undefined
                  }
                  toggle={
                    inUse
                      ? {
                          checked: skill.enabled,
                          onChange: (enabled) =>
                            void change((id) => api.setSkillEnabled(id, skill.name, enabled)),
                        }
                      : undefined
                  }
                >
                  {why ? <p>{why}</p> : null}
                  {skill.problems.map((problem) => (
                    <p key={problem}>{capitalize(problem)}</p>
                  ))}
                  <p className="mcp-reason">{skill.path}</p>
                  <div className="mcp-foot">
                    <button className="skill-text-btn" onClick={() => controller.setup.viewSkill(skill)}>
                      Open
                    </button>
                  </div>
                </Row>
              );
            })}
          </Group>
        ))}
        {listing && !groups.length ? (
          <Empty>{query.trim() ? "No skills match." : "No skills yet."}</Empty>
        ) : null}
      </div>
      {error ? <p className="skills-error">{error}</p> : null}
    </>
  );
}

/** A row's state in a word, and the sentence its details add; nothing for a skill
 *  simply in use. */
function status(skill: SkillInfo): [string | null, string | undefined] {
  if (skill.error) return ["Not loaded", undefined];
  if (skill.replaced_by)
    return ["Replaced", `${OWNERS[skill.replaced_by] ?? skill.replaced_by} is used instead.`];
  if (skill.replaces.length)
    return [`Overrides ${skill.replaces.map((l) => OVERRIDDEN[l] ?? l).join(", ")}`, undefined];
  if (!skill.model_invocable) return ["On request", `Used when you type /${skill.name}.`];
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

// --- adding one ----------------------------------------------------------------

function WriteSkill({
  scope,
  setScope,
  busy,
  error,
  onBack,
  onClose,
  onUpload,
  onAsk,
  onAdd,
}: {
  scope: Scope;
  setScope: (scope: Scope) => void;
  busy: boolean;
  error: string | null;
  onBack: () => void;
  onClose: () => void;
  onUpload: () => void;
  onAsk: () => void;
  onAdd: (skill: { name: string; description: string; body: string }) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [body, setBody] = useState("");

  return (
    <AddForm
      title="New skill"
      scope={scope}
      setScope={setScope}
      ready={NAME_RULE.test(name) && description.trim() !== ""}
      busy={busy}
      onBack={onBack}
      onClose={onClose}
      onAdd={() => onAdd({ name, description, body })}
    >
      <div className="add-ways">
        <button className="btn" type="button" onClick={onUpload}>
          Upload a .zip or SKILL.md…
        </button>
        <button className="btn" type="button" onClick={onAsk}>
          Ask Makker to write one
        </button>
        <span>or write one:</span>
      </div>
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
    </AddForm>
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
