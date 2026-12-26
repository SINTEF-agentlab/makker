// What ran in a REPL, in the order it ran there: the agent's, or one of a subagent's,
// which has its own. Read from the chat's own calls. Pure functions, unit-tested.

import type { ToolStep } from "./steps";
import type { SessionState, ThreadItem } from "./store";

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

/** What ran, and where the REPL began anew: the variables before that are gone. */
export type ReplEntry = ReplCall | Extract<ThreadItem, { kind: "repl-start" }>;

// What `agent/job_tools.py` says of a call that became a job, and of one it stopped.
const STILL_RUNNING =
  /Still running after [^\n]*? \((eval-\d+): \w+\)\.(?:\n\nOutput so far:\n([\s\S]*?))?\n\nThe code keeps running in the session[^\n]*/g;
const NO_JOB = /^ERROR: there is no job /;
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

/** What ran in the REPL called `name`, oldest first, with where it began anew. A
 *  long call that became a job is one entry, with the result a later call collected. */
export function replHistory(items: ThreadItem[], name: string): ReplEntry[] {
  const history: ReplEntry[] = [];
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
  return history;
}
