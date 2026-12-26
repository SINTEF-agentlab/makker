// A REPL in the side panel, the agent's or a subagent's own: the code that ran there and
// what it printed, in order, as it runs. To read, not to type in.

import { memo, useEffect, useMemo } from "react";

import type { PanelProps } from "../canvas/registry";
import { useSel } from "../context";
import { doneBy, replHistory, type ReplCall } from "../repl";
import { Thumbs } from "./Pictures";
import { useFollow } from "./Thread";
import { Clock, CodeBlock, STATUS_WORD, TerminalOutput, useElapsed } from "./messages";
import { useJobOutput } from "./useJobOutput";

export function ReplPanel({ view, active, onLoaded }: PanelProps) {
  const { repl: name = "", task } = view;
  const items = useSel((s) => s.items);
  const subagents = useSel((s) => s.subagents);
  const jobs = useSel((s) => s.jobs?.jobs);
  const busy = useSel((s) => s.busy);
  const history = useMemo(
    () => replHistory(doneBy({ items, subagents }, task), name),
    [items, subagents, task, name],
  );
  // A REPL runs one call at a time: of those that became jobs, the one whose output
  // still grows, else one that ended and was not collected yet.
  const jobOf = (id?: string) => (id ? jobs?.find((job) => job.id === id) : undefined);
  const kept = history.flatMap((entry) => (entry.kind === "call" ? (jobOf(entry.job) ?? []) : []));
  const job = kept.find((each) => each.state === "running") ?? kept[0];
  const read = useJobOutput(job);
  const { scrolls } = useFollow([history, read, active]);
  useEffect(onLoaded, []);

  /** How a call stands that became a job: as the job does. A job that is gone went
   *  with the session, or with the turn that waited for it. */
  const standing = (call: ReplCall): ReplCall["status"] => {
    if (!call.job) return call.status;
    const state = jobOf(call.job)?.state;
    if (state) return state === "running" || state === "done" ? state : "stopped";
    return busy || !jobs ? "running" : "stopped";
  };
  return (
    <div className="canvas-file" hidden={!active} {...scrolls}>
      <div className="thread repl">
        {history.length ? null : <p className="panel-note">Nothing has run in {name} yet.</p>}
        {history.map((entry) =>
          entry.kind === "repl-start" ? (
            <p className="repl-start" key={entry.id}>
              New {name} session: the variables above are gone
            </p>
          ) : (
            <Call
              key={entry.step.id}
              step={entry.step}
              output={(entry.job && entry.job === read?.id && read.output) || entry.output}
              status={standing(entry)}
              endedAt={entry.endedAt}
              python={name === "Python"}
            />
          ),
        )}
      </div>
    </div>
  );
}

type CallProps = Omit<ReplCall, "kind" | "job"> & { python: boolean };

const Call = memo(function Call({ step, output, status, endedAt, python }: CallProps) {
  const running = status === "running";
  const going = useElapsed(step.startedAt, running);
  const took = step.startedAt != null && endedAt != null ? endedAt - step.startedAt : null;
  const what = String(step.args?.caption || step.args?.description || "");
  const word = STATUS_WORD[status];
  return (
    <section className="repl-call">
      <div className="repl-head">
        {running ? <span className="spinner" /> : null}
        {what ? <span className="step-what">{what}</span> : null}
        {word ? <span className={`step-status ${status}`}>{word}</span> : null}
        <Clock ms={running ? going : took} />
        <Thumbs steps={[step]} />
      </div>
      <CodeBlock text={String(step.args?.code)} language={python ? "python" : "julia"} />
      {output ? <TerminalOutput raw={output} /> : null}
    </section>
  );
});
