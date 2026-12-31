// What ran in a REPL, in the order it ran there: the agent's, or one of a subagent's,
// which has its own. Read from the chat's own calls. Pure functions, unit-tested.

import type { ToolStep } from "./steps";
import type { ReplSetup, SessionState, ThreadItem } from "./store";

/** The REPL each call that runs in one runs in, by tool. */
export const REPL_OF = new Map([
  ["run_julia", "Julia"],
  ["plot_julia", "Julia"],
  ["recapture_julia_plot", "Julia"],
  ["recapture_plot", "Julia"],
  ["run_python", "Python"],
]);

export interface ReplCall {
  kind: "call";
  step: ToolStep;
  output: string;
  status: ToolStep["status"];
  endedAt?: number;
  /** The job a long call became, until its result is collected. */
  job?: string;
}

type ReplStart = Extract<ThreadItem, { kind: "repl-start" }>;

/** What ran, where the REPL began anew (the variables before that are gone), and each
 *  time it got ready. */
export type ReplEntry = ReplCall | ReplStart | { kind: "setup"; setup: ReplSetup };

/** The times the agent's REPL called `name` got ready, or that of the subagent that
 *  works for the call `task`. */
export const setupsOf = (setups: ReplSetup[], name: string, task?: string): ReplSetup[] =>
  setups.filter((setup) => setup.name === name && setup.task === (task ?? null));

/** What gets ready now of the agent's REPLs, or of the subagent's that works for the call
 *  `task`: the newest for the one called `name`, or for any. */
export const gettingReady = (setups: ReplSetup[], task?: string, name?: string): ReplSetup | undefined =>
  setups
    .filter((s) => s.status === "running" && s.task === (task ?? null) && (!name || s.name === name))
    .at(-1);

/** How far a step has come: "132 of 341", or nothing where nothing is counted. */
export const counted = (setup?: ReplSetup): string =>
  setup?.total ? `${setup.done} of ${setup.total}` : "";

/** What a REPL is at that gets ready: "Compiling Julia packages, 132 of 341". */
export const setupStep = (setup: ReplSetup): string =>
  [setup.step, counted(setup)].filter(Boolean).join(", ");

// What `agent/job_tools.py` says of a call that became a job, and of one it stopped.
const STILL_RUNNING =
  /Still running after [^\n]*? \((eval-\d+): \w+\)\.(?:\n\nOutput so far[^\n]*:\n([\s\S]*?))?(?:\n\nThe user moved it[^\n]*)?\n\n(?:The code keeps running|Its REPL has computed nothing)[^\n]*/g;
const NO_JOB = /^ERROR: there is no job /;
const INTERRUPTED = /^(eval-\d+) was interrupted, /m;
const AT_STOP = /\n\nOutput before the interrupt:\n([\s\S]*)$/;
// What `agent/tools.py` adds to a reply for the agent, after what the code printed.
const FOR_THE_AGENT = /(?:(?:^|\n+)\[(?:harness\] |figure (?:saved at|shown to the user)).*)+$/;

/** A reply without what it says to the agent. */
const printed = (reply: string): string => reply.replace(FOR_THE_AGENT, "");

/** The jobs a reply says still run, with the end of what each printed so far. */
const stillRunning = (reply: string): Map<string, string> =>
  new Map([...reply.matchAll(STILL_RUNNING)].map((match) => [match[1], match[2] ?? ""]));

/** What was done around the REPLs of the subagent that works for the call `task`, or
 *  without one around the agent's. A job a subagent left running is the agent's to
 *  collect, until the chat is opened again: its jobs count from one then. */
export function doneBy(
  { items, subagents }: Pick<SessionState, "items" | "subagents">,
  task?: string,
): ThreadItem[] {
  if (!task) return items;
  const began = items.findIndex((item) => item.kind === "tool" && item.toolCallId === task);
  const after = items.slice(began + 1);
  const again = after.findIndex((item) => item.kind === "repl-start" && item.name === null);
  const collected = (again < 0 ? after : after.slice(0, again)).filter(collects);
  return [...(subagents[task] ?? []), ...collected];
}

const collects = (item: ThreadItem): item is ToolStep =>
  item.kind === "tool" && (item.name === "wait_job" || item.name === "stop_job");

/** The REPLs a call of these ran in, by name. */
export const replsUsed = (items: ThreadItem[]): string[] => [
  ...new Set(items.flatMap((item) => (item.kind === "tool" && REPL_OF.get(item.name ?? "")) || [])),
];

/** What ran in the REPL called `name`, oldest first, with where it began anew and the
 *  times it got ready. A long call that became a job is one entry, with the result a
 *  later call collected. */
export function replHistory(items: ThreadItem[], name: string, setups: ReplSetup[] = []): ReplEntry[] {
  const history: (ReplCall | ReplStart)[] = [];
  const waiting = new Map<string, ReplCall>(); // the calls that became jobs, by job

  const end = (job: string, how: Partial<ReplCall>) => {
    const call = waiting.get(job);
    if (call) Object.assign(call, how, { job: undefined });
    waiting.delete(job);
  };
  const collect = (step: ToolStep) => {
    if (step.status === "running" || step.status === "rejected") return;
    const still = stillRunning(step.output);
    const { endedAt } = step;
    for (const job of step.args?.job_id ? [String(step.args.job_id)] : [...waiting.keys()]) {
      const call = waiting.get(job);
      if (!call) continue;
      if (still.has(job)) call.output = still.get(job) || call.output;
      else if (step.status === "stopped") {
        if ((INTERRUPTED.exec(step.output)?.[1] ?? job) !== job) continue; // the others run on
        // Its turn was stopped, and the call with it. A wait for it alone shows what it
        // printed meanwhile; not what came between that and the last reply.
        const seen = step.args?.job_id ? step.output : "";
        end(job, { status: "stopped", endedAt, output: [call.output, seen].filter(Boolean).join("\n…\n") });
      } else if (NO_JOB.test(step.output)) end(job, { status: "stopped", endedAt });
      else if (step.name === "stop_job") {
        end(job, { status: "stopped", endedAt, output: AT_STOP.exec(step.output)?.[1] ?? call.output });
      } else {
        end(job, { status: step.status, endedAt, output: printed(step.output.replace(STILL_RUNNING, "").trim()) });
      }
    }
  };

  for (const item of items) {
    if (item.kind === "repl-start" && (item.name ?? name) === name) {
      for (const job of [...waiting.keys()]) end(job, { status: "stopped" });
      if (history[history.length - 1]?.kind === "call") history.push(item);
    }
    if (item.kind !== "tool") continue;
    if (collects(item)) collect(item);
    // A call still being written has no code yet, and one declined never ran.
    if (REPL_OF.get(item.name ?? "") !== name || item.args?.code == null || item.status === "rejected") continue;
    const { status, endedAt } = item;
    const output = printed(item.output);
    const call: ReplCall = { kind: "call", step: item, output, status, endedAt };
    history.push(call);
    const [job] = status === "done" ? stillRunning(output) : [];
    if (!job) continue;
    waiting.set(job[0], Object.assign(call, { job: job[0], output: job[1], status: "running", endedAt: undefined }));
  }
  return setups.reduce<ReplEntry[]>(withSetup, history).filter(worthShowing);
}

// A start with nothing to compile takes less.
const ROUTINE_MS = 60_000;

/** Not a start that went as they do when nothing ran before the next one: a chat that is
 *  opened again and again has many. */
function worthShowing(entry: ReplEntry, i: number, history: ReplEntry[]): boolean {
  if (entry.kind !== "setup" || history[i + 1]?.kind !== "setup") return true;
  const { status, startedAt, endedAt = Infinity } = entry.setup;
  return status !== "done" || endedAt - startedAt > ROUTINE_MS;
}

/** `history` with a time the REPL got ready after all that was over by then: before the
 *  call that waited for it, which had begun already. */
function withSetup(history: ReplEntry[], setup: ReplSetup): ReplEntry[] {
  let after = history.length;
  while (after && overAt(history[after - 1]) > setup.startedAt) after--;
  return [...history.slice(0, after), { kind: "setup", setup }, ...history.slice(after)];
}

function overAt(entry: ReplEntry): number {
  if (entry.kind === "setup") return entry.setup.startedAt;
  // It got ready right after this, which the page can have heard of a moment late.
  if (entry.kind === "repl-start") return entry.at - 1000;
  return entry.endedAt ?? (entry.status === "running" ? Infinity : (entry.step.startedAt ?? 0));
}
