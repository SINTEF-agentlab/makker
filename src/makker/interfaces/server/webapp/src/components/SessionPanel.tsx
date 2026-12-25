// The overview, at the right of the chat and left of the side panel: what the
// open chat works in and with, how full its context is, its jobs as they run,
// what it made and the skills it used. A row leads to where its thing is. It
// stays beside the chat, so a job can be watched while the conversation goes
// on, and steps aside where the window leaves the chat no room for it.

import { useEffect, useMemo, useState, type ReactNode } from "react";

import { api, type JobInfo, type PluginInfo, type SkillInfo } from "../api";
import { useController, useSel } from "../context";
import { formatElapsed, formatTokens } from "../format";
import {
  DownloadIcon,
  FolderIcon,
  KindIcon,
  PlugIcon,
  PluginIcon,
  RegenerateIcon,
  ReportIcon,
  SessionIcon,
  SkillsIcon,
} from "../icons";
import { madePicture, subagentNow, subagentTasks, taskTitle, withSubagents, type ToolStep } from "../steps";
import type { Picture, SessionActions, ThreadItem, ViewKind } from "../store";
import { PICTURE, fileAddress, isFile } from "../markdown";
import type { ContextReport } from "../protocol";
import { status } from "./McpServers";
import { lacks } from "./Plugins";
import { useSubagentState } from "./Subagent";
import { useElapsed } from "./messages";
import { Bar, breakAfterSlashes, describe, fraction, level, pct } from "./Context";

const GOING = new Set(["running", "queued"]);
const STATES: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  done: "Done",
  failed: "Failed",
  stopped: "Stopped",
  timed_out: "Timed out",
  lost: "Lost",
};
// The jobs and subagents that ended are a record: the newest few, until asked
// for the rest.
const ENDED_SHOWN = 3;
// The outputs, newest first: a few, until asked for the rest.
const OUTPUTS_SHOWN = 5;
const BUSY = "Available when the turn has finished";

const counted = (n: number, what: string) => (n ? `${n} ${what}${n === 1 ? "" : "s"}` : "");

/** The panel's button, at the right end of the top row: whether the panel
 *  shows, lit while it does. Hidden, it counts the jobs and subagents that are
 *  going. */
export function PanelToggle() {
  const open = useSel((s) => s.panelOpen);
  const jobs = useSel(
    (s) => s.jobs?.jobs.filter((job) => GOING.has(job.state)).length ?? 0,
  );
  const subagents = useSel((s) =>
    s.busy || s.pending ? subagentTasks(s.items).filter((step) => step.status === "running").length : 0,
  );
  const going = jobs + subagents;
  const controller = useController();
  const parts = [counted(jobs, "job"), counted(subagents, "subagent")].filter(Boolean);
  const what = going && !open ? ` (${parts.join(" and ")} going)` : "";
  return (
    <button
      className={`icon-btn panel-toggle${open ? " on" : ""}`}
      title={(open ? "Hide the overview" : "Show the overview") + what}
      aria-label="Overview"
      aria-pressed={open}
      onClick={() => controller.overview.setPanel(!open)}
    >
      <SessionIcon />
      {going && !open ? <span className="count">{going}</span> : null}
    </button>
  );
}

export function SessionPanel() {
  const open = useSel((s) => s.panelOpen);
  const over = useSel((s) => s.panelOver);
  const sessionId = useSel((s) => s.sessionId);
  if (!open) return null;
  return (
    <aside className={`session-panel${over ? " over" : ""}`} aria-label="Overview">
      <div className="panel-head">
        <h2>Overview</h2>
      </div>
      {/* Another chat's parts start over: what was opened, shown or said. */}
      <div className="panel-body" key={sessionId}>
        <EnvironmentPart />
        {sessionId ? (
          <>
            <ContextPart />
            <SubagentsPart />
            <JobsPart />
            <OutputsPart />
            <SkillsPart />
          </>
        ) : null}
      </div>
    </aside>
  );
}

function Part({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="panel-part" aria-label={title}>
      <div className="panel-part-head">
        <h3>{title}</h3>
        {aside ? <span className="panel-aside">{aside}</span> : null}
      </div>
      {children}
    </section>
  );
}

/** One row: an icon, a name, and a quiet word on it at the right; under the
 *  name, where it is, when that matters. With `onClick` or `href` the row leads
 *  to the thing (or, with `expanded`, opens in place); `action` is a button that
 *  shows when the row is pointed at. */
function Row({
  icon,
  name,
  detail,
  warn,
  sub,
  wrap,
  title,
  expanded,
  onClick,
  href,
  action,
}: {
  icon: ReactNode;
  name: ReactNode;
  detail?: ReactNode;
  warn?: boolean;
  sub?: ReactNode;
  /** The name runs on over lines instead of being cut short. */
  wrap?: boolean;
  title?: string;
  expanded?: boolean;
  onClick?: () => void;
  href?: string;
  action?: ReactNode;
}) {
  const body = (
    <>
      <span className="panel-icon" aria-hidden="true">
        {icon}
      </span>
      <span className="panel-text">
        <span className={`panel-name${wrap ? " wrap" : ""}`}>{name}</span>
        {sub ? <span className="panel-sub">{sub}</span> : null}
      </span>
      {detail ? <span className={`panel-detail${warn ? " warn" : ""}`}>{detail}</span> : null}
    </>
  );
  return (
    <div className="panel-row">
      {onClick ? (
        <button className="panel-row-main" title={title} aria-expanded={expanded} onClick={onClick}>
          {body}
        </button>
      ) : href ? (
        <a className="panel-row-main" href={href} target="_blank" rel="noopener noreferrer" title={title}>
          {body}
        </a>
      ) : (
        <div className="panel-row-main" title={title}>
          {body}
        </div>
      )}
      {action}
    </div>
  );
}

/** The rest of a list held back, as a count that shows it. */
function More({ hidden, onClick }: { hidden: number; onClick: () => void }) {
  return hidden > 0 ? (
    <button className="panel-more" onClick={onClick}>
      {hidden} more
    </button>
  ) : null;
}

/** A folder as it reads best: the home folder as `~`. */
function homeless(path: string): string {
  return path
    .replace(/^(\/Users|\/home)\/[^/]+(?=\/|$)/, "~")
    .replace(/^[A-Za-z]:\\Users\\[^\\]+(?=\\|$)/, "~");
}

/** The project, the plugins, the REPLs and the MCP servers. */
function EnvironmentPart() {
  const projects = useSel((s) => s.projects);
  const project = useSel((s) => s.project);
  const sessionId = useSel((s) => s.sessionId);
  const openFiles = useSel((s) => s.openFiles);
  const here = projects.find((p) => p.path === project);
  if (!here && !sessionId) return null;
  return (
    <Part title="Environment">
      {here ? (
        <Row
          icon={<FolderIcon />}
          name={here.name}
          sub={breakAfterSlashes(homeless(here.path))}
          title={sessionId ? "Show the project's files" : undefined}
          onClick={sessionId ? openFiles : undefined}
        />
      ) : null}
      {sessionId ? (
        <>
          <PluginsRow />
          <ReplRows />
          <McpRow />
        </>
      ) : null}
    </Part>
  );
}

/** What a plugin lacks, short: a program by name, the packages (which the
 *  agent installs) counted when there are several: "flow and 4 packages". */
function needed(needs: PluginInfo["needs"]): string {
  const packages = needs.filter((need) => need.kind === "package");
  const named = needs.filter((need) => need.kind !== "package").map((need) => need.what);
  if (packages.length === 1) named.push(packages[0].what);
  else if (packages.length) named.push(`${packages.length} packages`);
  return named.length > 1 ? `${named.slice(0, -1).join(", ")} and ${named[named.length - 1]}` : named[0];
}

function PluginsRow() {
  const listing = useSel((s) => s.plugins);
  const controller = useController();
  if (!listing) return null;
  const on = listing.plugins.filter((p) => p.on);
  const missing = on.filter((p) => lacks(p).length).map((p) => `${p.label} needs ${needed(lacks(p))}`);
  const how = on.flatMap((p) => lacks(p).map((need) => (need.detail ? `${need.what}: ${need.detail}` : "")));
  return (
    <Row
      icon={<PluginIcon />}
      name={on.length ? on.map((p) => p.label).join(", ") : "No plugins"}
      wrap
      sub={missing.length ? <span className="warn">{missing.join("; ")}</span> : undefined}
      title={
        [...how, ...on.filter((p) => p.note).map((p) => `${p.label}: ${p.note}`)]
          .filter(Boolean)
          .map((line) => line.replaceAll("`", ""))
          .join("\n") || undefined
      }
      onClick={() => controller.setup.openPlugins()}
    />
  );
}

// The REPL each call that runs in one runs in, by tool.
const REPL_OF = new Map([
  ["run_julia", "Julia"],
  ["plot_julia", "Julia"],
  ["recapture_julia_plot", "Julia"],
  ["recapture_plot", "Julia"],
  ["run_python", "Python"],
]);

/** The REPLs a call of this turn is running in now: "Julia,Python". */
function replsInUse(items: ThreadItem[]): string {
  const names = new Set<string>();
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i];
    if (item.kind === "user") break;
    const repl = item.kind === "tool" && item.status === "running" ? REPL_OF.get(item.name ?? "") : undefined;
    if (repl) names.add(repl);
  }
  return [...names].sort().join(",");
}

// How often the REPLs are read again while a call starts one.
const STARTING_POLL_MS = 3000;

/** Each REPL and its state, with a restart while it runs. The environment shows
 *  only when the agent chose one other than the project's. A REPL that a call
 *  is starting reads "Starting", and is read again until it runs. */
function ReplRows() {
  const repls = useSel((s) => s.plugins?.repls);
  const warming = useSel((s) => s.warming);
  const busy = useSel((s) => s.busy);
  const inUse = useSel((s) => replsInUse(withSubagents(s.items, s.subagents)));
  const jobs = useSel((s) => s.jobs?.jobs);
  const controller = useController();
  // Not once the turn has ended, or the connection with it: nothing starts then.
  const called = (name: string) => busy && inUse.split(",").includes(name);
  const waiting = !!repls?.some((repl) => !repl.running && called(repl.name));
  // A call of the REPL that went on as a job, which a restart would end.
  const runs = (name: string) =>
    jobs?.find((job) => job.kind === "eval" && job.state === "running" && REPL_OF.get(job.title) === name);
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => void controller.setup.refreshPlugins(), STARTING_POLL_MS);
    return () => window.clearInterval(timer);
  }, [waiting, controller]);
  if (!repls?.length) return null;
  return (
    <>
      {repls.map((repl) => {
        const starting = (repl.name === "Julia" && warming) || (!repl.running && called(repl.name));
        const state = starting ? "starting" : repl.running ? "on" : "off";
        const job = runs(repl.name);
        return (
          <Row
            key={repl.name}
            icon={<span className={`panel-dot ${state}`} />}
            name={repl.name}
            sub={repl.environment ? breakAfterSlashes(homeless(repl.environment)) : undefined}
            detail={starting ? "Starting" : repl.running ? "Running" : "Not started"}
            action={
              repl.running && !starting ? (
                <button
                  className="panel-row-action"
                  aria-label={`Restart ${repl.name}`}
                  disabled={busy || !!job}
                  title={
                    busy
                      ? BUSY
                      : job
                        ? `${repl.name} is still running ${job.id}, which a restart would end`
                        : `Restart ${repl.name}: its variables and loaded packages go. The agent is told.`
                  }
                  onClick={() => controller.restartRepl(repl.name)}
                >
                  <RegenerateIcon />
                </button>
              ) : null
            }
          />
        );
      })}
    </>
  );
}

function McpRow() {
  const listing = useSel((s) => s.mcp);
  const controller = useController();
  if (!listing) return null;
  const servers = listing.servers.filter((server) => server.enabled);
  const states = servers.map((server) => [server.name, ...status(server)] as const);
  // The servers not connected, by what keeps them: one word when they share it.
  const off = servers.filter((server) => server.state !== "connected");
  const words = [...new Set(off.map((server) => status(server)[0] ?? "Not connected"))];
  const count = servers.length;
  return (
    <Row
      icon={<PlugIcon />}
      name={count ? `${count} MCP ${count === 1 ? "server" : "servers"}` : "No MCP servers"}
      detail={
        !off.length
          ? undefined
          : words.length > 1
            ? `${off.length} not connected`
            : count === 1
              ? words[0]
              : `${off.length} ${words[0].toLowerCase()}`
      }
      warn={states.some(([, , warn]) => warn)}
      title={states.map(([name, word]) => (word ? `${name}: ${word}` : name)).join("\n") || undefined}
      onClick={() => controller.setup.openMcp()}
    />
  );
}

/** How full the context is, what fills it, and how much is left before it is
 *  compacted. Read again at every model call while the panel shows. */
function ContextPart() {
  const meter = useSel((s) => s.context);
  const report = useSel((s) => s.contextView.report);
  const controller = useController();
  const size = meter?.window ?? 0;
  useEffect(() => {
    if (size) void controller.refreshContext(true);
  }, [meter, size, controller]);
  if (!meter || !size) return null;
  const share = fraction(meter);
  const full = report?.meter;
  const split =
    meter.used != null && full && !full.estimated && full.used != null && report.breakdown.length > 0;
  const compactAt = meter.compact_at ?? 0;
  const left = compactAt && meter.used != null ? Math.max(0, compactAt - meter.used) : null;
  return (
    <Part
      title="Context"
      aside={share === null ? undefined : `${pct(share)} of ${formatTokens(size)}`}
    >
      {split ? (
        <>
          <Bar report={report} total={full.window ?? size} compactAt={full.compact_at ?? 0} />
          <ul className="panel-legend">
            {report.breakdown
              .filter((part) => part.tokens > 0)
              .map((part) => (
                <LegendLine key={part.key} part={part} largest={report.largest} />
              ))}
          </ul>
        </>
      ) : (
        <>
          <div className={`panel-meter ${level(meter)}`} role="img" aria-label={describe(meter)}>
            <span style={{ width: `${Math.round((share ?? 0) * 100)}%` }} />
          </div>
          <p className="panel-note">
            {meter.used == null ? "No model calls yet" : "The breakdown updates after the next model call."}
          </p>
        </>
      )}
      {meter.used == null ? null : (
        <div className="panel-foot">
          <span>{left === null ? null : `Auto-compacts in ${formatTokens(left)}`}</span>
          <button
            type="button"
            className="panel-text-btn"
            title="Summarise the conversation so far, to make room"
            onClick={() => controller.compact()}
          >
            Compact
          </button>
        </div>
      )}
    </Part>
  );
}

/** One part of the context and its size. The tool results open to the largest
 *  of them, as in the context view; the memory and the skills to where they are. */
function LegendLine({
  part,
  largest,
}: {
  part: ContextReport["breakdown"][number];
  largest: ContextReport["largest"];
}) {
  const controller = useController();
  const [open, setOpen] = useState(false);
  const results = part.key === "tool_results" && largest.length > 0;
  const go =
    part.key === "memory" ? () => controller.memory() : part.key === "skills" ? () => controller.setup.openSkills() : null;
  const label = <span className="panel-name">{part.label}</span>;
  return (
    <li>
      <span className={`ctx-swatch part-${part.key}`} aria-hidden="true" />
      {results ? (
        <button type="button" className="panel-legend-btn" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          {label}
          <span className="ctx-chevron" aria-hidden="true" />
        </button>
      ) : go ? (
        <button type="button" className="panel-legend-btn" onClick={go}>
          {label}
        </button>
      ) : (
        label
      )}
      <span className="panel-num">{formatTokens(part.tokens)}</span>
      {results && open ? (
        <ul className="panel-largest">
          {largest.map((item, i) => (
            <li key={i}>
              <span className="panel-name" title={item.label}>
                {item.label}
              </span>
              <span className="panel-num">{formatTokens(item.tokens)}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

/** The chat's subagents: those at work, with what each does now, then the
 *  newest that ended. A row opens the subagent in the side panel. */
function SubagentsPart() {
  const items = useSel((s) => s.items);
  const [all, setAll] = useState(false);
  const tasks = useMemo(() => subagentTasks(items), [items]);
  if (!tasks.length) return null;
  const going = tasks.filter((step) => step.status === "running");
  const ended = tasks.filter((step) => step.status !== "running").reverse();
  const shown = [...going, ...(all ? ended : ended.slice(0, ENDED_SHOWN))];
  return (
    <Part title="Subagents">
      {shown.map((step) => (
        <SubagentRow key={step.id} step={step} />
      ))}
      <More hidden={tasks.length - shown.length} onClick={() => setAll(true)} />
    </Part>
  );
}

const ENDED: Record<string, string> = { done: "Done", error: "Failed" };

function SubagentRow({ step }: { step: ToolStep }) {
  const state = useSubagentState(step);
  const now = subagentNow(useSel((s) => s.subagents[step.toolCallId]));
  const openSubagent = useSel((s) => s.openSubagent);
  const going = useElapsed(step.startedAt, state === "running");
  const took = step.startedAt != null && step.endedAt != null ? step.endedAt - step.startedAt : null;
  const ms = state === "running" ? going : took;
  const word =
    state === "running" ? "Running" : state === "waiting" ? "Needs approval" : (ENDED[step.status] ?? "Stopped");
  const warn = state === "waiting" || step.status === "error";
  const title = taskTitle(step);
  return (
    <div className={`panel-job${state === "running" ? " going" : ""}`}>
      <Row
        icon={<span className={`panel-dot ${state === "running" ? "starting" : warn ? "warn" : "off"}`} />}
        name={title}
        sub={
          state === "running" ? (
            <span className="panel-now">{[now.label, now.what].filter(Boolean).join(": ")}</span>
          ) : undefined
        }
        detail={ms != null ? `${word} · ${formatElapsed(ms)}` : word}
        warn={warn}
        title={`${title}\n\nShow what it does in the side panel`}
        onClick={() => openSubagent(step.toolCallId)}
      />
    </div>
  );
}

function JobsPart() {
  const listing = useSel((s) => s.jobs);
  const controller = useController();
  const [opened, setOpened] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!listing?.enabled || !listing.jobs.length) return null;
  const going = listing.jobs.filter((job) => GOING.has(job.state));
  const ended = listing.jobs.filter((job) => !GOING.has(job.state));
  const shown = [...going, ...(all ? ended : ended.slice(0, ENDED_SHOWN))];
  return (
    <Part title="Jobs" aside={going.length ? `${going.length} going` : undefined}>
      {shown.map((job) => (
        <JobRow
          key={job.id}
          job={job}
          open={opened === job.id}
          onOpen={() => setOpened(opened === job.id ? null : job.id)}
          onStop={async () => setError(await controller.overview.stopJob(job.id))}
        />
      ))}
      <More hidden={listing.jobs.length - shown.length} onClick={() => setAll(true)} />
      {error ? <p className="skills-error">{error}</p> : null}
    </Part>
  );
}

function JobRow({
  job,
  open,
  onOpen,
  onStop,
}: {
  job: JobInfo;
  open: boolean;
  onOpen: () => void;
  onStop: () => void;
}) {
  const going = GOING.has(job.state);
  const state = STATES[job.state] ?? job.state;
  const warn = ["failed", "timed_out", "lost"].includes(job.state);
  return (
    <div className={`panel-job${going ? " going" : ""}${open ? " open" : ""}`}>
      <Row
        icon={<span className={`panel-dot ${going ? "starting" : warn ? "warn" : "off"}`} />}
        name={job.title || job.id}
        detail={job.elapsed ? `${state} · ${job.elapsed}` : state}
        warn={warn}
        expanded={open}
        onClick={onOpen}
        action={
          going && job.kind === "process" ? (
            <button className="panel-text-btn" onClick={onStop}>
              Stop
            </button>
          ) : null
        }
      />
      {open ? (
        <div className="panel-job-detail">
          <p className="panel-note panel-command" title={job.command ?? undefined}>
            {job.command ?? "A call in the session"}
          </p>
          <p className="panel-note">
            {job.id} · {job.cores} {job.cores === 1 ? "core" : "cores"}
          </p>
          <JobOutput job={job} going={going} />
        </div>
      ) : null}
    </div>
  );
}

/** The end of a job's output: read when the row opens, and at each new reading
 *  of the list while the job runs (each reading brings a new `job`). */
function JobOutput({ job, going }: { job: JobInfo; going: boolean }) {
  const sessionId = useSel((s) => s.sessionId);
  const [output, setOutput] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    if (sessionId)
      void api.job(sessionId, job.id).then((read) => {
        if (current && read) setOutput(read.output);
      });
    return () => {
      current = false;
    };
  }, [sessionId, job.id, job.state, going && job]);

  if (output === null) return null;
  if (!output) return <p className="panel-note">{going ? "No output yet." : "No output."}</p>;
  // The span is what keeps the newest lines in view (see `.job-log`).
  return (
    <pre className="job-log">
      <span>{output}</span>
    </pre>
  );
}

interface Output {
  key: string;
  title: string;
  /** Where it is, for its tooltip. */
  hint?: string;
  kind: ViewKind | "video";
  open?: () => void;
  href?: string;
}

// A link or a picture in a reply: `[text](target)` or `![text](target)`.
const LINK = /\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+["'][^)]*["'])?\s*\)/g;
// Code in a reply, a fenced block (to its end, if it has none yet) or a span,
// where `fs[i](x)` is a call and no link.
const FENCED = /^ {0,3}(`{3,}|~{3,})[\s\S]*?(?:^ {0,3}\1|(?![\s\S]))/gm;
const SPAN = /`[^`\n]*`/g;
// A picture the session keeps, which its name tells apart: `…/artifacts/<name>`.
const KEPT = /(?:^|[\\/])artifacts[\\/]([^\\/]+)$/;

/** What the chat made, in the order it came: its plots, reports and pages, the
 *  pictures its calls made, the files it handed over or wrote, and the files a
 *  reply links to. A thing shown again counts once, where it was last shown. */
function outputsOf(
  items: ThreadItem[],
  pictures: Picture[],
  sessionId: string,
  project: string | null,
  actions: OutputActions,
): Output[] {
  const found = new Map<string, Output>();
  const add = (output: Output) => {
    found.delete(output.key);
    found.set(output.key, output);
  };
  // One file however it is named: by its path, a relative one under the project.
  // A picture the session keeps by its name: the reply shows by its path what a
  // call made, which keeps the call's title.
  const fileKey = (path: string) => {
    const kept = PICTURE.test(path) && KEPT.exec(path);
    return kept ? `picture:${kept[1]}` : normal(path.replace(/^file:\/\//i, ""), project);
  };
  const urlKey = (url: string) => fileKey(url.split("?")[0]);
  // A file of the session by the path the agent names it, as a reply's link
  // opens it. A folder is not opened as a file.
  const addFile = (target: string) => {
    const path = target.replace(/#.*$/, "");
    if (!path || !isFile(path) || /[\\/]$/.test(path)) return;
    const name = path.split(/[\\/]/).pop() || path;
    const picture = PICTURE.test(path);
    const key = fileKey(path);
    const known = found.get(key);
    if (known) return add(known);
    const url = fileAddress(sessionId, path, picture);
    const kind = picture ? "image" : "file";
    add({ key, title: name, hint: path, kind, open: () => actions.openFile(url, name) });
  };
  for (const item of items) {
    if (item.kind === "assistant") {
      const prose = item.text.replace(FENCED, "").replace(SPAN, "");
      for (const link of prose.matchAll(LINK)) addFile(link[1]);
      continue;
    }
    // A write that ran: not one declined, failed or still waiting for approval.
    const wrote = item.kind === "tool" && item.status === "done" && (item.name === "write_file" || item.name === "edit_file");
    if (wrote && typeof item.args?.file_path === "string") {
      addFile(item.args.file_path);
    }
    if (item.kind === "viz-chip" && item.viewKind !== "files") {
      const open = () => actions.openView(item.viewId);
      add({ key: item.viewId, title: item.title, kind: item.viewKind, open });
    } else if (item.kind === "artifact-image") {
      // A picture shown from a file is that file, as a reply links it.
      const open = () => actions.openImage(item.url, item.title);
      add({ key: item.source ? fileKey(item.source) : urlKey(item.url), title: item.title, kind: "image", open });
    } else if (item.kind === "artifact-video") {
      add({ key: item.url, title: item.title, kind: "video", href: item.url });
    } else if (item.kind === "artifact-file") {
      const open = () => actions.openFile(item.url, item.caption);
      add({ key: item.url, title: item.caption, kind: "file", open });
    } else if (item.kind === "tool") {
      for (const picture of pictures) {
        if (!madePicture(item, picture) || picture.viewId) continue;
        const open = () => actions.openPicture(picture);
        add({ key: urlKey(picture.url), title: picture.title, kind: "image", open });
      }
    }
  }
  return [...found.values()].reverse();
}

type OutputActions = Pick<SessionActions, "openView" | "openImage" | "openFile" | "openPicture">;

/** The transcript first, then what the chat made, newest first. */
function OutputsPart() {
  const thread = useSel((s) => s.items);
  const subagents = useSel((s) => s.subagents);
  const items = useMemo(() => withSubagents(thread, subagents), [thread, subagents]);
  const pictures = useSel((s) => s.pictures);
  const openView = useSel((s) => s.openView);
  const openImage = useSel((s) => s.openImage);
  const openFile = useSel((s) => s.openFile);
  const openPicture = useSel((s) => s.openPicture);
  const sessionId = useSel((s) => s.sessionId) ?? "";
  const project = useSel((s) => s.project);
  const controller = useController();
  const [all, setAll] = useState(false);
  const outputs = useMemo(
    () => outputsOf(items, pictures, sessionId, project, { openView, openImage, openFile, openPicture }),
    [items, pictures, sessionId, project, openView, openImage, openFile, openPicture],
  );
  const shown = all ? outputs : outputs.slice(0, OUTPUTS_SHOWN);
  return (
    <Part title="Outputs">
      <Row
        icon={<ReportIcon />}
        name="Transcript"
        title="Read the conversation beside the chat"
        onClick={() => controller.openTranscript()}
        action={
          <button
            className="panel-row-action"
            aria-label="Download the chat"
            title="Download the chat with its figures and reports, as a page and as Markdown, in one zip"
            onClick={() => controller.downloadChat()}
          >
            <DownloadIcon />
          </button>
        }
      />
      {shown.map((output) => (
        <Row
          key={output.key}
          icon={<KindIcon kind={output.kind === "video" ? "file" : output.kind} />}
          name={output.title}
          title={output.hint ?? output.title}
          onClick={output.open}
          href={output.href}
        />
      ))}
      <More hidden={outputs.length - shown.length} onClick={() => setAll(true)} />
    </Part>
  );
}

/** A path as one form: forward slashes, and relative ones under the project. */
function normal(path: string, project: string | null): string {
  // One spelling of a Windows path: its slashes, and its drive letter's case.
  const slashed = path.replace(/\\/g, "/").replace(/^[A-Za-z]:/, (drive) => drive.toUpperCase());
  if (/^(\/|[A-Za-z]:\/)/.test(slashed) || !project) return slashed;
  return `${normal(project, null).replace(/\/$/, "")}/${slashed.replace(/^\.\//, "")}`;
}

/** The skills of this chat: those the agent read a file of (its SKILL.md, or
 *  one beside it), and those called up with `/name`, in the order first used. */
function skillsUsed(items: ThreadItem[], skills: SkillInfo[], project: string | null): SkillInfo[] {
  const live = skills.filter((skill) => !skill.error && !skill.replaced_by);
  const folders = live.map((skill) => [skill, normal(skill.path, project).replace(/\/[^/]*$/, "")] as const);
  const used: SkillInfo[] = [];
  const add = (skill: SkillInfo | undefined) => {
    if (skill && !used.includes(skill)) used.push(skill);
  };
  for (const item of items) {
    if (item.kind === "tool" && item.name === "read_file" && typeof item.args?.file_path === "string") {
      const path = normal(item.args.file_path, project);
      add(folders.find(([, folder]) => path.startsWith(`${folder}/`))?.[0]);
    } else if (item.kind === "user") {
      const called = /^\/([^\s/]+)/.exec(item.text);
      if (called) add(live.find((skill) => skill.name === called[1]));
    }
  }
  return used;
}

function SkillsPart() {
  const listing = useSel((s) => s.skills);
  const thread = useSel((s) => s.items);
  const subagents = useSel((s) => s.subagents);
  const items = useMemo(() => withSubagents(thread, subagents), [thread, subagents]);
  const project = useSel((s) => s.project);
  const sessionId = useSel((s) => s.sessionId);
  const openFile = useSel((s) => s.openFile);
  const controller = useController();
  const used = useMemo(
    () => (listing ? skillsUsed(items, listing.skills, project) : []),
    [items, listing, project],
  );
  if (!listing || !sessionId) return null;
  const available = listing.skills.filter((s) => s.enabled && !s.error && !s.replaced_by).length;
  return (
    <Part title="Skills used">
      {used.map((skill) => (
        <Row
          key={skill.path}
          icon={<SkillsIcon />}
          name={skill.name}
          title={`${skill.description}\n\nFrom ${skill.source}`}
          onClick={() => openFile(fileAddress(sessionId, skill.path), skill.name)}
        />
      ))}
      <button className="panel-more" onClick={() => controller.setup.openSkills()}>
        {used.length ? "" : "None yet · "}
        {available} available
      </button>
    </Part>
  );
}
