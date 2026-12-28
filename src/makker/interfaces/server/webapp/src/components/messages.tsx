// Renderers for every kind of thread item. Presentational components driven by the
// store's render model; the streaming ones (assistant, steps) are memoized so only
// what changed re-renders during a turn.

import { Fragment, memo, useEffect, useState } from "react";

import { terminalSegments } from "../ansi";
import { useController, useSel } from "../context";
import { isLongMessage } from "../draft";
import { fmtNum, formatElapsed } from "../format";
import { KindIcon, ChevronRight } from "../icons";
import { languageOf, type Language } from "../highlight";
import { Code, Markdown } from "../markdown";
import { gettingReady, setupStep } from "../repl";
import { SLASH_COMMANDS, callableSkills, skillCalls } from "../slash";
import {
  failedCount,
  groupDuration,
  groupSummary,
  isRunning,
  liveActivity,
  snippet,
  subagentNow,
  taskText,
  type Step,
  type Todo,
  type ToolStep,
} from "../steps";
import { argPreview, asObject, summarizeArgs } from "../toolPolicy";
import { KIND_LABEL, type ViewKind } from "../store";
import { CopyablePre } from "./CopyablePre";
import { Thumbs } from "./Pictures";
import { useFollow } from "./useFollow";

// --- shared building blocks -------------------------------------------------

export function CodeBlock({ text, language }: { text: string; language?: Language }) {
  return (
    <CopyablePre className="tool-code">
      <code>
        <Code text={text} language={language} />
      </code>
    </CopyablePre>
  );
}

export function TerminalOutput({ raw }: { raw: string }) {
  // It opens at its newest line and follows it, like a terminal.
  const { scrolls } = useFollow<HTMLPreElement>([raw], { near: 24 });
  return (
    <pre className="tool-output" {...scrolls}>
      {terminalSegments(raw).map((seg, i) => (
        <span key={i} style={{ color: seg.color, fontWeight: seg.bold ? 600 : undefined }}>
          {seg.text}
        </span>
      ))}
    </pre>
  );
}

// --- simple items -----------------------------------------------------------

export function UserBubble({ text }: { text: string }) {
  // The skills the message called up by name lead it as chips.
  const listing = useSel((s) => s.skills);
  const calls = skillCalls(text, callableSkills(listing));
  let rest = text.trim();
  for (const name of calls) rest = rest.slice(name.length + 1).trimStart();
  const long = isLongMessage(text);
  const [whole, setWhole] = useState(false);
  return (
    <div className="msg user">
      <div className="bubble">
        <div className={long && !whole ? "folded" : undefined}>
          {calls.map((name) => (
            <span className="skill-chip" key={name}>
              /{name}
            </span>
          ))}
          {calls.length ? rest : text}
        </div>
        {long ? (
          <button className="bubble-more" onClick={() => setWhole(!whole)}>
            {whole ? "Show less" : "Show all"}
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** What an agent wrote, with the session's files its links and pictures name. */
export function Prose({ text, live, className }: { text: string; live?: boolean; className?: string }) {
  const sessionId = useSel((s) => s.sessionId);
  const openFile = useSel((s) => s.openFile);
  return <Markdown text={text} className={className} live={live} sessionId={sessionId} onOpenFile={openFile} />;
}

export const AssistantMessage = memo(function AssistantMessage({ id, text }: { id: string; text: string }) {
  const live = useSel((s) => s.liveAssistantId === id);
  return (
    <div className="msg assistant">
      <Prose text={text} live={live} />
    </div>
  );
});

// --- what a step shows when opened -------------------------------------------

const TODO_MARK: Record<string, string> = { completed: "✓", in_progress: "▸", pending: "○" };

function Todos({ todos }: { todos: Todo[] }) {
  return (
    <ul className="todos">
      {todos.map((t, i) => {
        const status = t.status || "pending";
        return (
          <li key={i} className={`todo ${status}`}>
            <span className="todo-mark">{TODO_MARK[status] || "○"}</span>
            <span className="todo-text">{t.content || t.activeForm || ""}</span>
          </li>
        );
      })}
    </ul>
  );
}

function Diff({ oldStr, newStr }: { oldStr: string; newStr: string }) {
  return (
    <pre className="tool-diff">
      {oldStr && oldStr.split("\n").map((l, i) => <div key={`d${i}`} className="del">{"- " + l}</div>)}
      {newStr && newStr.split("\n").map((l, i) => <div key={`a${i}`} className="add">{"+ " + l}</div>)}
    </pre>
  );
}

function KV({ obj, label }: { obj: Record<string, unknown>; label?: string }) {
  return (
    <div className="tool-kv">
      {label && <div className="kv-label">{label}</div>}
      <div className="kv-grid">
        {Object.entries(obj).map(([k, v]) => (
          <Fragment key={k}>
            <span className="kv-key">{k}</span>
            <span className="kv-val">{Array.isArray(v) ? v.map(fmtNum).join(", ") : fmtNum(v)}</span>
          </Fragment>
        ))}
      </div>
    </div>
  );
}

function ToolBody({ name, args }: { name: string | null; args: Record<string, unknown> | null }) {
  if (!args) return null;
  if (name === "edit_file" && (args.old_string != null || args.new_string != null)) {
    return (
      <>
        {args.file_path ? <div className="tool-path">{String(args.file_path)}</div> : null}
        <Diff oldStr={String(args.old_string || "")} newStr={String(args.new_string || "")} />
      </>
    );
  }
  if (name === "write_file" && args.content != null) {
    return (
      <>
        {args.file_path ? <div className="tool-path">{String(args.file_path)}</div> : null}
        <CodeBlock text={String(args.content)} language={languageOf(String(args.file_path || ""))} />
      </>
    );
  }
  if (name === "record_attempt") {
    const metrics = asObject(args.metrics);
    const params = asObject(args.parameters_changed);
    return (
      <>
        {args.rationale ? <div className="attempt-rationale">{String(args.rationale)}</div> : null}
        {params ? <KV obj={params} label="changed" /> : null}
        {metrics ? <KV obj={metrics} label="metrics" /> : null}
        {args.notes ? <div className="attempt-notes">{String(args.notes)}</div> : null}
      </>
    );
  }
  if (args.code != null) {
    return <CodeBlock text={String(args.code)} language={name === "run_python" ? "python" : "julia"} />;
  }
  if (args.command != null) return <CodeBlock text={String(args.command)} />;
  if (Object.keys(args).length) return <div className="tool-args">{summarizeArgs(args)}</div>;
  return null;
}

// Tools whose arguments are the content: their reply only confirms it.
const CONFIRMS = new Set(["write_file", "edit_file", "record_attempt"]);

/** Milliseconds since `since`, re-rendered once a second while `active`.
 *
 * A step that takes minutes (the first plot of a session compiles most of the
 * plotting stack) otherwise shows a spinner and nothing else, which reads as a
 * hang. The clock is the difference between "stuck" and "still going".
 */
export function useElapsed(since: number | null | undefined, active: boolean): number | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active || since == null) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [active, since]);
  if (since == null || !active) return null;
  return now - since;
}

// --- steps: the agent's tool calls and reasoning, one line each ---------------

// Under this a duration is not worth showing: a number that flashes up is noise.
export const WORTH_TIMING = 2000;

export const STATUS_WORD: Partial<Record<ToolStep["status"], string>> = {
  error: "Failed",
  stopped: "Stopped",
  rejected: "Declined",
};

export function Line({
  open,
  onToggle,
  className,
  children,
}: {
  open: boolean;
  onToggle: () => void;
  className: string;
  children: React.ReactNode;
}) {
  return (
    <button type="button" className={`line ${className}`} aria-expanded={open} onClick={onToggle}>
      {children}
      <span className="line-chevron" aria-hidden="true">
        <ChevronRight />
      </span>
    </button>
  );
}

/** A subagent's task and its report; what it did in between is in the side panel. */
function TaskDetail({ step }: { step: ToolStep }) {
  const openSubagent = useSel((s) => s.openSubagent);
  return (
    <div className="step-detail">
      <Prose className="markdown subagent-task" text={taskText(step)} />
      {step.output ? <Prose text={step.output} /> : null}
      <button className="btn" onClick={() => openSubagent(step.toolCallId)}>
        Show its steps
      </button>
    </div>
  );
}

function StepDetail({ step }: { step: ToolStep }) {
  if (step.name === "task") return <TaskDetail step={step} />;
  return (
    <div className="step-detail">
      <ToolBody name={step.name} args={step.args ?? null} />
      {step.output && (step.status === "error" || !CONFIRMS.has(step.name ?? "")) ? (
        <TerminalOutput raw={step.output} />
      ) : null}
    </div>
  );
}

const StepRow = memo(function StepRow({ step }: { step: Step }) {
  const [open, setOpen] = useState(false);
  const toggle = () => setOpen((o) => !o);
  if (step.kind === "reasoning") {
    return (
      <div className="step">
        <Line className="step-line" open={open} onToggle={toggle}>
          <span className="step-label">Thought</span>
          <span className="step-what prose">{snippet(step.text)}</span>
        </Line>
        {open && <div className="step-detail reasoning-text">{step.text}</div>}
      </div>
    );
  }
  return (
    <div className="step">
      <div className="line-row">
        <Line className="step-line" open={open} onToggle={toggle}>
          <ToolSummary step={step} />
        </Line>
        <Thumbs steps={[step]} />
      </div>
      {open && <StepDetail step={step} />}
    </div>
  );
});

/** A call's line: its label, what it acted on, and how it went. */
function ToolSummary({ step }: { step: ToolStep }) {
  const took = step.startedAt != null && step.endedAt != null ? step.endedAt - step.startedAt : 0;
  const word = STATUS_WORD[step.status];
  const path = step.args?.file_path ?? step.args?.path;
  return (
    <>
      <span className="step-label">{step.label || step.name}</span>
      <span className="step-what" title={path ? String(path) : undefined}>
        {argPreview(step.args)}
      </span>
      {word && <span className={`step-status ${step.status}`}>{word}</span>}
      {step.note && <span className="step-note">{step.note}</span>}
      {took >= WORTH_TIMING && <span className="step-note elapsed">{formatElapsed(took)}</span>}
    </>
  );
}

const sameSteps = (a: Step[], b: Step[]) => a.length === b.length && a.every((s, i) => s === b[i]);

/** The agent's work between two things it says or shows: one line, with the
 *  steps behind it. A lone step is its own line. */
export const StepGroup = memo(
  function StepGroup({ steps }: { steps: Step[] }) {
    const [open, setOpen] = useState(false);
    const rows = steps.map((step) => <StepRow key={step.id} step={step} />);
    if (steps.length === 1) return <div className="step-group lone">{rows}</div>;
    const failed = failedCount(steps);
    const took = groupDuration(steps);
    const tools = steps.filter((step): step is ToolStep => step.kind === "tool");
    return (
      <div className="step-group">
        <div className="line-row">
          <Line className="group-line" open={open} onToggle={() => setOpen((o) => !o)}>
            {tools.length === 1 ? (
              // One call and the thinking around it: the call's own line says more.
              <ToolSummary step={tools[0]} />
            ) : (
              <>
                <span className="group-what">{groupSummary(steps)}</span>
                {failed > 0 && <span className="step-status error">{failed} failed</span>}
                {took != null && took >= WORTH_TIMING && <span className="step-note elapsed">{formatElapsed(took)}</span>}
              </>
            )}
          </Line>
          {/* Opened, each step's line has its own. */}
          {open ? null : <Thumbs steps={steps} />}
        </div>
        {open && <div className="steps">{rows}</div>}
      </div>
    );
  },
  (a, b) => sameSteps(a.steps, b.steps),
);

/** How long the line's activity has run, once that is worth saying. */
export function Clock({ ms }: { ms: number | null }) {
  return ms != null && ms >= WORTH_TIMING ? <span className="step-note elapsed">{formatElapsed(ms)}</span> : null;
}

/** What a subagent is doing now, in a line: a call that waits for its REPL to get
 *  ready says what that is at. */
export function useSubagentNow(task: string): { label: string; what: string } {
  const did = useSel((s) => s.subagents[task]);
  const setup = useSel((s) => gettingReady(s.setups, task));
  return setup ? { label: setupStep(setup), what: "" } : subagentNow(did);
}

/** What a running subagent is doing, under its line. */
function SubagentNow({ task }: { task: string }) {
  const { label, what } = useSubagentNow(task);
  return (
    <div className="line subagent-now">
      <span className="step-label">{label}</span>
      {what ? <span className="step-what">{what}</span> : null}
    </div>
  );
}

// How long a call runs before the user is offered to do something about it, and the
// calls that go on when the agent no longer waits for them.
const WORTH_STOPPING = 5000;
const IN_BACKGROUND = new Set(["run_julia", "run_python", "plot_julia", "wait_job"]);

/** What the user can do about a call that takes long. */
function CallControls({ step }: { step: ToolStep }) {
  const controller = useController();
  const [asked, setAsked] = useState("");
  if (asked) return <span className="step-note">{asked}</span>;
  const ask = (action: "stop" | "background", said: string) => () => {
    controller.changeCall(step.toolCallId, action);
    setAsked(said);
  };
  return (
    <span className="call-controls">
      {IN_BACKGROUND.has(step.name ?? "") ? (
        <button title="The agent goes on while this runs" onClick={ask("background", "Moving on…")}>
          Run in background
        </button>
      ) : null}
      <button title="Stop this call; the agent goes on" onClick={ask("stop", "Stopping…")}>
        Stop
      </button>
    </span>
  );
}

/** The running step on the status line, timed as its row will be once it ends.
 *  Opened, it shows what a finished step's row does; closed, the newest lines of
 *  what it prints once it has run a while, so a simulation's progress shows and
 *  a file read never gets far enough to. `since` stands in for a start not yet
 *  known (a call still being written). */
function RunningStep({ step, since }: { step: ToolStep; since: number | null }) {
  const [open, setOpen] = useState(false);
  const ran = useElapsed(step.startedAt ?? since, true);
  return (
    <>
      <div className="line-row">
        <Line className="status-line" open={open} onToggle={() => setOpen((o) => !o)}>
          <span className="spinner" />
          <span className="status-label">{step.label || step.name}</span>
          <span className="step-what">{argPreview(step.args)}</span>
          <Clock ms={ran} />
        </Line>
        {/* One still being written has no arguments yet, and a subagent's is not ours to change. */}
        {ran != null && ran >= WORTH_STOPPING && step.args && !step.task ? (
          <CallControls key={step.id} step={step} />
        ) : null}
      </div>
      {open ? (
        <StepDetail step={step} />
      ) : step.name === "task" ? (
        <SubagentNow task={step.toolCallId} />
      ) : step.output && ran != null && ran >= WORTH_TIMING ? (
        <div className="live-tail">
          <TerminalOutput raw={step.output} />
        </div>
      ) : null}
    </>
  );
}

/** The status line: what the agent is doing now, and for how long. It follows
 *  the steps it continues, and stays to the end of the turn, so a quiet stretch
 *  never reads as a hang. `steps` are the turn's newest group, if it ends in one;
 *  `since` is when the agent last finished something, which a line that says it
 *  is working or thinking is timed from, and `stopping` when the user asked it to stop. */
export const Status = memo(
  function Status({
    steps,
    since,
    stopping = null,
  }: {
    steps: Step[];
    since: number | null;
    stopping?: number | null;
  }) {
    const quiet = useElapsed(stopping ?? since, true);
    const { label, what, step } = stopping
      ? { label: "Stopping", what: "", step: undefined }
      : liveActivity(steps);
    // Subagents work side by side, each on something of its own: a line for each.
    const running = steps.filter((s): s is ToolStep => s.kind === "tool" && isRunning(s));
    return (
      <div className="status">
        {!stopping && running.some((s) => s.name === "task") ? (
          running.map((s) => <RunningStep key={s.id} step={s} since={since} />)
        ) : step ? (
          <RunningStep key={step.id} step={step} since={since} />
        ) : (
          <div className="line status-line">
            <span className="spinner" />
            <span className="status-label">{label}</span>
            {what && <span className="step-what prose">{what}</span>}
            <Clock ms={quiet} />
          </div>
        )}
      </div>
    );
  },
  (a, b) => a.since === b.since && a.stopping === b.stopping && sameSteps(a.steps, b.steps),
);

/** The agent's plan, shown once while it works and updated in place. */
export function Plan({ todos }: { todos: Todo[] }) {
  return (
    <div className="plan">
      <Todos todos={todos} />
    </div>
  );
}

// --- canvas references ------------------------------------------------------

export function VizChip({ viewId, title, viewKind }: { viewId: string; title: string; viewKind: ViewKind }) {
  const openView = useSel((s) => s.openView);
  const active = useSel((s) => s.canvasOpen && s.activeView === viewId);
  return (
    <button className={`viz-chip${active ? " active" : ""}`} onClick={() => openView(viewId)}>
      <span className={`ico ${viewKind}`}>
        <KindIcon kind={viewKind} />
      </span>
      <div className="info">
        <div className="t">{title}</div>
        <div className="s">{KIND_LABEL[viewKind] ?? "View"}</div>
      </div>
      <span className="go">
        Open <ChevronRight />
      </span>
    </button>
  );
}

export function ArtifactImageCard({ url, title }: { url: string; title: string }) {
  const openImage = useSel((s) => s.openImage);
  const view = useSel((s) => s.view);
  return (
    <div className="art-card">
      <div className="head">
        <span className="grow">{title}</span>
        <button className="ghost" onClick={() => openImage(url, title)}>Open</button>
      </div>
      <img src={url} alt={title} onClick={() => view(url)} />
    </div>
  );
}

export function ArtifactVideoCard({ url, title }: { url: string; title: string }) {
  return (
    <div className="art-card">
      <div className="head">{title}</div>
      <video src={url} controls preload="metadata" />
    </div>
  );
}

export function ArtifactFileCard({ url, caption }: { url: string; caption: string }) {
  return (
    <div className="art-card">
      <div className="head">{caption}</div>
      <a className="file" href={url} target="_blank" rel="noopener noreferrer">
        {url}
      </a>
    </div>
  );
}

export function SysNote({ text, level, ask }: { text: string; level?: "warn"; ask?: string }) {
  if (!ask) return <div className={`sys-note${level ? " " + level : ""}`}>{text}</div>;
  return (
    <div className={`sys-note asks${level ? " " + level : ""}`}>
      <span>{text}</span>
      <AskAgent text={ask} />
    </div>
  );
}

/** A button that sends `text` to the agent as the user's message, for what the
 *  agent can do and the user was refused. */
export function AskAgent({ text, onAsked }: { text: string; onAsked?: () => void }) {
  const controller = useController();
  const [asked, setAsked] = useState(false);
  return (
    <button
      className="btn"
      disabled={asked}
      title={asked ? undefined : `Sends “${text}”`}
      onClick={() => {
        if (!controller.send(text)) return;
        setAsked(true);
        onAsked?.();
      }}
    >
      Ask the agent
    </button>
  );
}

export function UiNote({ action, payload }: { action: string; payload: Record<string, unknown> }) {
  const json = payload && Object.keys(payload).length ? JSON.stringify(payload) : "";
  return (
    <div className="ui-note">
      <span className="ui-gear">⚙</span>
      <span className="ui-action">{action || "ui"}</span>
      {json && <span className="ui-payload">{json}</span>}
    </div>
  );
}

export function ErrorCard({ message, retry }: { message: string; retry: string | null }) {
  const controller = useController();
  return (
    <div className="error-card">
      <div className="err-msg">{message}</div>
      {retry ? (
        <button className="btn" onClick={() => controller.retry(retry)}>
          Retry
        </button>
      ) : null}
    </div>
  );
}

export function HelpCard() {
  return (
    <div className="help-card">
      <div className="help-title">Commands</div>
      {SLASH_COMMANDS.map((c) => (
        <div key={c.name} className="help-row">
          <span className="help-name">{c.name + (c.hint ? " " + c.hint : "")}</span>
          <span className="help-desc">{c.desc}</span>
        </div>
      ))}
    </div>
  );
}
