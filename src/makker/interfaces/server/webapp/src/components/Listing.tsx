// What the Skills, Plugins and MCP servers dialogs are made of, so they read
// as one: a frame, a head, grouped rows that open in place and are taken away the
// same way, one empty state, and one form behind "Add".

import { Children, useState, type ReactNode, type Ref } from "react";

import { ChevronLeft, CloseIcon, PlusIcon, TrashIcon } from "../icons";
import { Dialog } from "./Dialog";

/** Where something added is kept: with the user, or in this folder. */
export type Scope = "user" | "project";
const SCOPE_NAMES: Record<Scope, string> = { user: "Yours", project: "This folder" };

export function ListDialog({
  label,
  onClose,
  children,
}: {
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog className="skills-dialog" label={label} onClose={onClose}>
      <div className="skills-frame">{children}</div>
    </Dialog>
  );
}

/** The head: the title (after Back, inside a form), Add where the list takes one, Close. */
export function ListHead({
  title,
  onBack,
  onAdd,
  onClose,
}: {
  title: string;
  onBack?: () => void;
  onAdd?: () => void;
  onClose: () => void;
}) {
  return (
    <div className="modal-head">
      {onBack ? (
        <div className="modal-head-title">
          <button className="icon-btn" aria-label="Back" onClick={onBack}>
            <ChevronLeft />
          </button>
          <h2>{title}</h2>
        </div>
      ) : (
        <h2>{title}</h2>
      )}
      <div className="modal-head-actions">
        {onAdd ? (
          <button className="skills-add-btn" onClick={onAdd}>
            <PlusIcon /> Add
          </button>
        ) : null}
        <button className="icon-btn" aria-label="Close" onClick={onClose}>
          <CloseIcon />
        </button>
      </div>
    </div>
  );
}

export function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={title}>
      <div className="model-menu-title">{title}</div>
      {children}
    </div>
  );
}

/** One thing in a list: its name over a line about it, then its state in a word,
 *  the button that takes it away, and its switch. A click opens it: the line in
 *  full, and its details under it. */
export function Row({
  name,
  summary,
  off = false,
  isNew = false,
  rowRef,
  note,
  open = false,
  onOpen,
  action,
  remove,
  toggle,
  children,
}: {
  name: string;
  summary: string;
  /** Not in use: shown quieter. */
  off?: boolean;
  /** Just added: shown lit for a moment. */
  isNew?: boolean;
  rowRef?: Ref<HTMLDivElement>;
  note?: { text: string; warn?: boolean; title?: string } | null;
  /** Leave `onOpen` out for a row with nothing more to show. */
  open?: boolean;
  onOpen?: () => void;
  /** One thing to do with it now, as a word. */
  action?: { label: string; run: () => void };
  /** "Remove" takes it off a list; "Delete" where its files go with it. The row
   *  asks first. */
  remove?: { verb: "Remove" | "Delete"; ask: string; run: () => void };
  toggle?: { checked: boolean; onChange: (checked: boolean) => void; disabled?: boolean };
  /** The details. */
  children?: ReactNode;
}) {
  const [confirming, setConfirming] = useState(false);
  const shown = open && !!onOpen && !confirming;

  return (
    <div ref={rowRef} className={`mcp-server${shown ? " open" : ""}`}>
      <div className={`skill-row${off ? " off" : ""}${isNew ? " new" : ""}`}>
        <button
          className="skill-open"
          aria-expanded={onOpen ? shown : undefined}
          onClick={onOpen}
          disabled={!onOpen || confirming}
        >
          <span className="skill-name">{name}</span>
          <span className="skill-desc">{confirming && remove ? remove.ask : summary}</span>
        </button>
        {confirming && remove ? (
          // Cancel last, where the button that asked was: the second click of a
          // double click must not be the answer.
          <>
            <button className="skill-text-btn danger" onClick={remove.run}>
              {remove.verb}
            </button>
            <button className="skill-text-btn" onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </>
        ) : (
          <>
            {note ? (
              <span className={`skill-note${note.warn ? " warn" : ""}`} title={note.title}>
                {note.text}
              </span>
            ) : null}
            {action ? (
              <button className="skill-text-btn" onClick={action.run}>
                {action.label}
              </button>
            ) : null}
            {remove ? (
              <button
                className="skill-delete"
                aria-label={`${remove.verb} ${name}`}
                title={remove.verb}
                onClick={() => setConfirming(true)}
              >
                <TrashIcon />
              </button>
            ) : null}
            {toggle ? (
              <Switch
                checked={toggle.checked}
                label={`Use ${name}`}
                onChange={toggle.onChange}
                disabled={toggle.disabled}
              />
            ) : null}
          </>
        )}
      </div>
      {shown && Children.toArray(children).length ? (
        <div className="mcp-detail">{children}</div>
      ) : null}
    </div>
  );
}

/** What a list says when it has nothing to show. */
export function Empty({ children }: { children: ReactNode }) {
  return <p className="more-empty">{children}</p>;
}

export function Switch({
  checked,
  label,
  onChange,
  disabled = false,
}: {
  checked: boolean;
  label: string;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <button
      role="switch"
      aria-checked={checked}
      aria-label={label}
      className={`switch${checked ? " on" : ""}`}
      disabled={disabled}
      onClick={() => onChange(!checked)}
    >
      <span className="knob" />
    </button>
  );
}

/** One value, typed or pasted, and its Save. A refusal is said under it. */
export function SaveField({
  label,
  placeholder,
  initial = "",
  secret = false,
  autoFocus = false,
  inputRef,
  onSave,
  onSaved,
}: {
  label: string;
  placeholder: string;
  initial?: string;
  secret?: boolean;
  autoFocus?: boolean;
  inputRef?: Ref<HTMLInputElement>;
  /** Resolves to why it was not saved, else null. */
  onSave: (value: string) => Promise<string | null>;
  onSaved?: () => void;
}) {
  const [value, setValue] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = !saving && !!value.trim() && value !== initial;

  const save = async () => {
    if (!ready) return;
    setSaving(true);
    const problem = await onSave(value.trim());
    setSaving(false);
    setError(problem);
    if (problem) return;
    if (secret) setValue("");
    onSaved?.();
  };

  return (
    <>
      <div className="api-keys-entry">
        <input
          ref={inputRef}
          type={secret ? "password" : "text"}
          autoComplete="off"
          spellCheck={false}
          autoFocus={autoFocus}
          aria-label={label}
          placeholder={placeholder}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void save();
          }}
        />
        <button className="btn" disabled={!ready} onClick={() => void save()}>
          {saving ? "Saving…" : "Save"}
        </button>
      </div>
      {error ? <p className="api-keys-error">{error}</p> : null}
    </>
  );
}

/** The form behind Add: its fields, then where it is saved, Cancel and Add. */
export function AddForm({
  title,
  scope,
  setScope,
  ready,
  busy,
  onBack,
  onClose,
  onAdd,
  children,
}: {
  title: string;
  scope: Scope;
  setScope: (scope: Scope) => void;
  /** The fields say enough to add it. */
  ready: boolean;
  busy: boolean;
  onBack: () => void;
  onClose: () => void;
  onAdd: () => void;
  children: ReactNode;
}) {
  return (
    <>
      <ListHead title={title} onBack={onBack} onClose={onClose} />
      <form
        className="skill-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready && !busy) onAdd();
        }}
      >
        {children}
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
          <button className="btn primary" type="submit" disabled={!ready || busy}>
            {busy ? "Adding…" : "Add"}
          </button>
        </div>
      </form>
    </>
  );
}
