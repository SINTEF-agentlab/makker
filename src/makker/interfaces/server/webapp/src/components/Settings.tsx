// The Settings dialog: a page of settings for this browser and the user, one for
// models and their providers, one for what computations run on, and one for the open
// project. A change is saved as it is made (`Controller.changeSettings`). What a
// flag or a variable fixed when Makker was started is shown, and cannot be changed.

import { Fragment, useEffect, useState, type ReactNode } from "react";

import {
  api,
  type EndpointInfo,
  type ModelMenu,
  type OllamaInfo,
  type ProgramInfo,
  type Setting,
  type SettingsListing,
} from "../api";
import { useController, useSel } from "../context";
import { desktop } from "../desktop";
import { capitalize } from "../format";
import { ChipIcon, FolderIcon, LayersIcon, PlusIcon, SlidersIcon } from "../icons";
import type { SettingsView } from "../store";
import { readTheme, setTheme } from "../theme";
import { keyStatus } from "./ApiKeys";
import { MODES } from "./ApprovalMode";
import { COMPACT_CHOICES } from "./Context";
import { Dialog } from "./Dialog";
import { Empty, ListHead, Row, SaveField, Switch } from "./Listing";
import { ModelSearch, modelLabel } from "./Models";
import { ProviderForm } from "./Providers";

type Page = SettingsView["page"];

const PAGES: { page: Page; name: string; icon: ReactNode }[] = [
  { page: "general", name: "General", icon: <SlidersIcon /> },
  { page: "models", name: "Models", icon: <LayersIcon /> },
  { page: "compute", name: "Compute", icon: <ChipIcon /> },
];

/** What a page is given: the settings, and how it saves (a refusal is shown under
 *  the page). */
interface PageProps {
  settings: SettingsListing;
  view: SettingsView;
  save: (request: Promise<string | null>) => void;
}

export function Settings() {
  const view = useSel((s) => s.settingsView);
  const settings = useSel((s) => s.settings);
  const controller = useController();
  const [error, setError] = useState<string | null>(null);

  const open = view !== null;
  useEffect(() => {
    if (open) void controller.refreshSettings().then(setError);
  }, [open, controller]);
  useEffect(() => setError(null), [view]);

  if (!view) return null;
  const save = (request: Promise<string | null>) => void request.then(setError);
  const form = view.provider !== undefined;
  const project = settings?.project?.folder.split(/[\\/]/).pop();
  const title = form
    ? view.provider || "Add provider"
    : (PAGES.find((p) => p.page === view.page)?.name ?? project ?? "Project");
  const props = settings && { settings, view, save };
  const link = (page: Page, name: string, icon: ReactNode) => (
    <button
      key={page}
      aria-current={page === view.page ? "page" : undefined}
      onClick={() => controller.openSettings({ page })}
    >
      {icon}
      <span>{name}</span>
    </button>
  );

  return (
    <Dialog className="settings-dialog" label="Settings" onClose={() => controller.closeSettings()}>
      <nav className="settings-nav" aria-label="Settings">
        <div className="settings-title">Settings</div>
        {PAGES.map(({ page, name, icon }) => link(page, name, icon))}
        {project ? (
          <>
            <div className="settings-title">Project</div>
            {link("project", project, <FolderIcon />)}
          </>
        ) : null}
      </nav>
      <div className="settings-page">
        <ListHead
          title={title}
          onBack={form ? () => controller.openSettings({ page: "models" }) : undefined}
          onClose={() => controller.closeSettings()}
        />
        <div className="settings-body" key={`${view.page} ${view.provider}`}>
          {!props ? (
            error ? null : <Empty>Reading…</Empty>
          ) : view.page === "general" ? (
            <General {...props} />
          ) : view.page === "models" ? (
            <Models {...props} />
          ) : view.page === "compute" ? (
            <Compute {...props} />
          ) : (
            <Project {...props} />
          )}
        </div>
        {error ? <p className="skills-error">{error}</p> : null}
      </div>
    </Dialog>
  );
}

function General({ settings: { user, file }, save }: PageProps) {
  const controller = useController();
  const [theme, chooseTheme] = useState(readTheme);
  const [notifies, setNotifies] = useState(() => controller.notifies());
  const mode = MODES.find((m) => m.mode === (user.approval_mode.value ?? user.approval_mode.default));
  return (
    <>
      <Section title={desktop() ? "This app" : "This browser"}>
        <Line label="Appearance">
          <select
            aria-label="Appearance"
            value={theme}
            onChange={(e) => {
              setTheme(e.target.value);
              chooseTheme(e.target.value);
            }}
          >
            <option value="">System</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </Line>
        <Line
          label="Notifications"
          note={
            notifies === null
              ? "The browser does not allow them for this page"
              : "When a chat finishes while you are elsewhere"
          }
        >
          <Switch
            label="Notifications"
            checked={!!notifies}
            disabled={notifies === null}
            onChange={(on) => {
              setNotifies(on);
              void controller.setNotifies(on).then(() => setNotifies(controller.notifies()));
            }}
          />
        </Line>
      </Section>
      <Section title="All projects">
        <Choice
          label="Approval mode for new chats"
          note={mode?.does}
          setting={user.approval_mode}
          choices={MODES.map((m) => m.mode)}
          name={(id) => MODES.find((m) => m.mode === id)?.name ?? id}
          onChange={(approval_mode) => save(controller.saveSettings({ approval_mode }))}
        />
        <Toggle
          label="Next steps"
          note="Where the work stands and what could follow, written after a turn by the chat's model"
          setting={user.next_steps}
          onChange={(next_steps) => save(controller.saveSettings({ next_steps }))}
        />
        {user.computer_use ? (
          <Toggle
            label="Computer use"
            note="The agent can see and use the programs open on this computer"
            setting={user.computer_use}
            onChange={(computer_use) => save(controller.saveSettings({ computer_use }))}
          />
        ) : null}
        <Toggle
          label="Check for updates"
          note="Looks for a new version once a day"
          setting={user.update_check}
          onChange={(update_check) => save(controller.saveSettings({ update_check }))}
        />
        <ConfigFile path={file} />
      </Section>
    </>
  );
}

function Models({ settings: { user }, view, save }: PageProps) {
  const controller = useController();
  const credentials = useSel((s) => s.credentials);
  const [endpoints, setEndpoints] = useState<EndpointInfo[] | null>(null);
  const [ollama, setOllama] = useState<OllamaInfo | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const open = (name: string) => setOpened(opened === name ? null : name);
  useEffect(() => {
    let live = true;
    void api.providers().then((found) => live && setEndpoints(found));
    void api.ollama().then((found) => live && setOllama(found));
    return () => {
      live = false;
    };
  }, [credentials]);

  if (view.provider !== undefined) {
    const endpoint = endpoints?.find((e) => e.name === view.provider);
    if (view.provider && !endpoint) return null;
    return (
      <ProviderForm endpoint={endpoint} onDone={() => controller.openSettings({ page: "models" })} />
    );
  }
  return (
    <>
      <Section>
        <ModelChoice
          label="Default model"
          note="For projects without a model of their own"
          setting={user.model}
          onChange={(model) => save(controller.saveSettings({ model }))}
        />
        <Choice
          label="Auto-compact at"
          note="Older messages are summarized when the context is this full"
          setting={user.compact_at}
          choices={COMPACT_CHOICES}
          name={(percent) => `${percent}%`}
          onChange={(compact_at) => save(controller.saveSettings({ compact_at }))}
        />
      </Section>
      {endpoints ? (
        <Section
          title="Providers"
          note="Keys are stored on the computer Makker runs on"
          action={
            <button
              className="ghost"
              onClick={() => controller.openSettings({ page: "models", provider: "" })}
            >
              <PlusIcon /> Add provider
            </button>
          }
        >
          {credentials
            .filter((c) => !endpoints.some((e) => e.name === c.provider))
            .map((c) => (
              <Row
                // Anew once the key is there or gone, with nothing left open or asked.
                key={`${c.provider} ${c.masked}`}
                name={c.label}
                summary={c.is_set ? `Key ${keyStatus(c)}` : "No key"}
                off={!c.is_set}
                open={opened === c.provider}
                onOpen={() => open(c.provider)}
                action={{
                  label: opened === c.provider ? "Cancel" : c.is_set ? "Change" : "Add key",
                  run: () => open(c.provider),
                }}
                remove={
                  c.source === "file"
                    ? {
                        verb: "Remove",
                        ask: "Remove the saved key?",
                        run: () => save(controller.submitCredential(c.provider, null)),
                      }
                    : undefined
                }
              >
                <SaveField
                  secret
                  autoFocus
                  label={`API key for ${c.label}`}
                  placeholder={c.is_set ? "Paste another key" : `Paste ${c.env_var}`}
                  onSave={(key) => controller.submitCredential(c.provider, key)}
                  onSaved={() => setOpened(null)}
                />
              </Row>
            ))}
          {ollama ? (
            <OllamaRow
              key={`ollama ${ollama.saved}`}
              ollama={ollama}
              open={opened === "ollama"}
              onOpen={() => open("ollama")}
              save={save}
            />
          ) : null}
          {endpoints.map((e) => {
            const edit = () => controller.openSettings({ page: "models", provider: e.name });
            return (
              <Row
                key={e.name}
                name={capitalize(e.label)}
                summary={e.key_set ? e.base_url : `No key · ${e.base_url}`}
                off={!e.key_set}
                onOpen={edit}
                action={{ label: "Change", run: edit }}
                remove={{
                  verb: "Remove",
                  ask: "Remove it, its models and its key?",
                  run: () => save(controller.removeProvider(e.name)),
                }}
              />
            );
          })}
        </Section>
      ) : null}
    </>
  );
}

/** Ollama, which needs no key: whether it answers, and where it is looked for. */
function OllamaRow({
  ollama: { address, default: own, saved, set_by, running, models },
  open,
  onOpen,
  save,
}: {
  ollama: OllamaInfo;
  open: boolean;
  onOpen: () => void;
  save: PageProps["save"];
}) {
  const controller = useController();
  const count = models === 1 ? "1 model" : `${models || "No"} models`;
  return (
    <Row
      name="Ollama"
      summary={running ? `${count} at ${address}` : `Not running at ${address}`}
      off={!running}
      open={open}
      onOpen={onOpen}
      action={set_by ? undefined : { label: open ? "Cancel" : "Change", run: onOpen }}
      remove={
        saved && !set_by
          ? {
              verb: "Remove",
              ask: "Forget this address?",
              run: () => save(controller.saveOllama(null)),
            }
          : undefined
      }
    >
      {set_by ? (
        <p>Set by {set_by} at launch.</p>
      ) : (
        <SaveField
          autoFocus
          label="Address of Ollama"
          placeholder={own}
          initial={saved ?? ""}
          onSave={(chosen) => controller.saveOllama(chosen)}
          onSaved={onOpen}
        />
      )}
    </Row>
  );
}

function Compute({ settings: { user, cores, programs }, view, save }: PageProps) {
  const controller = useController();
  const [opened, setOpened] = useState<string | null>(null);
  // Not at the first render: the dialog takes the focus as it opens, and the field
  // of the program asked for has it after that.
  useEffect(() => setOpened(view.program ?? null), [view.program]);
  const all = `All ${cores} cores`;
  return (
    <>
      <Section>
        <Choice
          label="Julia threads"
          note="For Julia code in new chats"
          setting={user.julia_threads}
          choices={[...counts(cores - 1), "auto"]}
          name={(count) => (count === "auto" ? all : String(count))}
          onChange={(julia_threads) => save(controller.saveSettings({ julia_threads }))}
        />
        <Choice
          label="Cores for jobs"
          note="Shared by a new chat's jobs; the rest wait their turn"
          setting={user.job_cores}
          choices={counts(cores)}
          name={(count) => (count === cores ? all : String(count))}
          onChange={(job_cores) => save(controller.saveSettings({ job_cores }))}
        />
        <Choice
          label="Chats kept open"
          note="Each holds its variables in memory; the oldest closes first"
          setting={user.max_live_sessions}
          choices={[1, 2, 3, 4, 6, 8, 12, 16]}
          onChange={(max_live_sessions) => save(controller.saveSettings({ max_live_sessions }))}
        />
      </Section>
      {programs.length ? (
        <Section title="Programs" note="Installed programs that plugins run">
          {programs.map((program) => (
            <ProgramRow
              key={`${program.name} ${program.saved}`}
              program={program}
              open={opened === program.name}
              setOpen={(open) => setOpened(open ? program.name : null)}
              save={save}
            />
          ))}
        </Section>
      ) : null}
    </>
  );
}

function ProgramRow({
  program: { name, path, saved, project, used_by },
  open,
  setOpen,
  save,
}: {
  program: ProgramInfo;
  open: boolean;
  setOpen: (open: boolean) => void;
  save: PageProps["save"];
}) {
  const controller = useController();
  return (
    <Row
      name={name}
      summary={path ?? `Not found · used by ${used_by.join(", ")}`}
      off={!path}
      open={open}
      onOpen={() => setOpen(!open)}
      action={{ label: open ? "Cancel" : path ? "Change" : "Set path", run: () => setOpen(!open) }}
      remove={
        saved
          ? { verb: "Remove", ask: "Forget this path?", run: () => save(controller.saveProgram(name, null)) }
          : undefined
      }
    >
      <p>
        Used by {used_by.join(", ")}.
        {project ? " This project's own config names a path, which counts here." : null}
      </p>
      <SaveField
        autoFocus
        label={`Path to ${name}`}
        placeholder={`Path to ${name}`}
        initial={saved ?? ""}
        onSave={(chosen) => controller.saveProgram(name, chosen)}
        onSaved={() => setOpen(false)}
      />
    </Row>
  );
}

function Project({ settings: { project }, save }: PageProps) {
  const controller = useController();
  if (!project) return null;
  const { python, python_for, sysimage } = project;
  return (
    <Section>
      <ModelChoice
        label="Model"
        note="For new chats in this project"
        setting={project.model}
        onChange={(model) => save(controller.saveProjectSettings({ model }))}
      />
      <Toggle
        label="Python REPL"
        note={
          python_for.length
            ? `Needed by ${python_for.join(", ")}`
            : "Lets the agent run Python in new chats"
        }
        setting={python_for.length ? { ...python, value: true } : python}
        disabled={python_for.length > 0}
        onChange={(on) => save(controller.saveProjectSettings({ python: on }))}
      />
      {sysimage ? (
        <Toggle
          label="System image"
          note="Starts Julia faster, from the image built for this project"
          setting={sysimage}
          onChange={(on) => save(controller.saveProjectSettings({ sysimage: on }))}
        />
      ) : null}
      <ConfigFile path={project.file} />
    </Section>
  );
}

/** A card of settings, under its heading where the page has more than one kind. */
function Section({
  title,
  note,
  action,
  children,
}: {
  title?: string;
  note?: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="settings-section" role={title ? "group" : undefined} aria-label={title}>
      {title ? (
        <div className="settings-section-head">
          <div>
            <h3>{title}</h3>
            {note ? <div className="setting-note">{note}</div> : null}
          </div>
          {action}
        </div>
      ) : null}
      <div className="settings-card">{children}</div>
    </div>
  );
}

/** One setting: what it is, a line about it, and its control. */
function Line({ label, note, children }: { label: string; note?: ReactNode; children?: ReactNode }) {
  return (
    <div className="setting">
      <div className="setting-text">
        <div className="skill-name">{label}</div>
        {note ? <div className="setting-note">{note}</div> : null}
      </div>
      {children}
    </div>
  );
}

/** Where a page's settings are saved, in one piece up to a separator. */
function ConfigFile({ path }: { path: string }) {
  const parts = path.split(/(?<=[\\/])/);
  return (
    <Line
      label="Configuration file"
      note={
        <code>
          {parts.map((part, i) => (
            <Fragment key={i}>
              {part}
              <wbr />
            </Fragment>
          ))}
        </code>
      }
    />
  );
}

const fixedBy = (setting: Setting<unknown>, note?: string) =>
  setting.set_by ? `Set by ${setting.set_by} at launch` : note;

function Toggle({
  label,
  note,
  setting,
  disabled = false,
  onChange,
}: {
  label: string;
  note?: string;
  setting: Setting<boolean>;
  disabled?: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <Line label={label} note={fixedBy(setting, note)}>
      <Switch
        label={label}
        checked={setting.value ?? setting.default}
        disabled={disabled || !!setting.set_by}
        onChange={onChange}
      />
    </Line>
  );
}

/** A setting with a few values. The default is among them and saved as none, so it
 *  goes on following Makker's; so is a value set by hand. */
function Choice<T extends number | string>({
  label,
  note,
  setting,
  choices,
  name = String,
  onChange,
}: {
  label: string;
  note?: string;
  setting: Setting<T>;
  choices: T[];
  name?: (value: T) => string;
  onChange: (value: T | null) => void;
}) {
  const current = setting.value ?? setting.default;
  const all = [...new Set([...choices, setting.default, current])];
  const numbers = all.filter((c) => typeof c === "number").sort((a, b) => Number(a) - Number(b));
  const listed = [...numbers, ...all.filter((c) => typeof c !== "number")];
  return (
    <Line label={label} note={fixedBy(setting, note)}>
      <select
        aria-label={label}
        value={String(current)}
        disabled={!!setting.set_by}
        onChange={(e) => {
          const chosen = listed.find((c) => String(c) === e.target.value)!;
          onChange(chosen === setting.default ? null : chosen);
        }}
      >
        {listed.map((c) => (
          <option key={String(c)} value={String(c)}>
            {name(c)}
            {c === setting.default ? " (default)" : ""}
          </option>
        ))}
      </select>
    </Line>
  );
}

const SEARCH = "search";

/** A setting that is a model: the model menu's short list, and the rest by search. */
function ModelChoice({
  label,
  note,
  setting,
  onChange,
}: {
  label: string;
  note: string;
  setting: Setting<string>;
  onChange: (model: string | null) => void;
}) {
  const models = useSel((s) => s.models);
  const credentials = useSel((s) => s.credentials);
  const [sections, setSections] = useState<ModelMenu["sections"]>([]);
  const [searching, setSearching] = useState(false);
  // A key saved or removed changes which models are on the list.
  useEffect(() => {
    let live = true;
    void api.modelMenu(null).then((menu) => live && setSections(menu.sections));
    return () => {
      live = false;
    };
  }, [credentials]);

  const current = setting.value ?? setting.default;
  const choose = (id: string) => onChange(id === setting.default ? null : id);
  const listed = new Set(sections.flatMap((s) => s.models.map((m) => m.id)));
  const option = (id: string) => (
    <option key={id} value={id}>
      {modelLabel(models, id)}
      {id === setting.default ? " (default)" : ""}
    </option>
  );
  return (
    <Line label={label} note={fixedBy(setting, note)}>
      <select
        aria-label={label}
        value={current}
        disabled={!!setting.set_by}
        onChange={(e) => (e.target.value === SEARCH ? setSearching(true) : choose(e.target.value))}
      >
        {[...new Set([setting.default, current])].filter((id) => !listed.has(id)).map(option)}
        {sections.map((s) => (
          <optgroup key={s.title} label={s.title}>
            {s.models.map((m) => option(m.id))}
          </optgroup>
        ))}
        <option value={SEARCH}>More models…</option>
      </select>
      {searching ? (
        <ModelSearch
          current={current}
          onPick={(id) => {
            setSearching(false);
            choose(id);
          }}
          onClose={() => setSearching(false)}
        />
      ) : null}
    </Line>
  );
}

/** The counts to choose from: each up to 16, then in steps of 8, and the last. */
function counts(last: number): number[] {
  const all = Array.from({ length: Math.min(last, 16) }, (_, i) => i + 1);
  for (let n = 24; n < last; n += 8) all.push(n);
  return last > 16 ? [...all, last] : all;
}
