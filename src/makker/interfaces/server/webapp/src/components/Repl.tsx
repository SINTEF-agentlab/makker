// A REPL in the side panel, the agent's or a subagent's own: how it got ready, then the
// code that ran there and what it printed, in order, as it runs. To read, not to type in.

import { memo, useEffect, useMemo, useState } from "react";

import type { PanelProps } from "../canvas/registry";
import { useSel } from "../context";
import { doneBy, replHistory, setupStep, setupsOf, type ReplCall } from "../repl";
import type { ReplSetup } from "../store";
import { Thumbs } from "./Pictures";
import { Clock, CodeBlock, Line, STATUS_WORD, TerminalOutput, WORTH_TIMING, useElapsed } from "./messages";
import { useFollow } from "./useFollow";
import { useJobOutput } from "./useJobOutput";

export function ReplPanel({ view, active, onLoaded }: PanelProps) {
  const { repl: name = "", task } = view;
  const items = useSel((s) => s.items);
  const subagents = useSel((s) => s.subagents);
  const setups = useSel((s) => s.setups);
  const jobs = useSel((s) => s.jobs?.jobs);
  const busy = useSel((s) => s.busy);
  const history = useMemo(
    () => replHistory(doneBy({ items, subagents }, task), name, setupsOf(setups, name, task)),
    [items, subagents, setups, task, name],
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
        {history.map((entry) =>
          entry.kind === "repl-start" ? (
            <p className="repl-start" key={entry.id}>
              New {name} session: the variables above are gone
            </p>
          ) : entry.kind === "setup" ? (
            <Setup key={entry.setup.at} setup={entry.setup} />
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
        {history.some((entry) => entry.kind === "call") ? null : (
          <p className="panel-note">Nothing has run in {name} yet.</p>
        )}
      </div>
    </div>
  );
}

/** One time it got ready: open while it does, then a line that opens. One too short to
 *  notice is left out, unless it failed. */
const Setup = memo(function Setup({ setup }: { setup: ReplSetup }) {
  const { status, startedAt, endedAt, log } = setup;
  const [toggled, setToggled] = useState<boolean | null>(null);
  const running = status === "running";
  const going = useElapsed(startedAt, running);
  const ms = endedAt != null ? endedAt - startedAt : going;
  const word = status === "running" ? undefined : STATUS_WORD[status];
  if (!word && (ms ?? 0) < WORTH_TIMING) return null;
  const open = toggled ?? status !== "done";
  return (
    <section className="repl-call">
      <Line className="step-line" open={open} onToggle={() => setToggled(!open)}>
        {running ? <span className="spinner" /> : null}
        <span className="step-label">
          {running ? setupStep(setup) : word ? "Getting ready" : "Got ready"}
        </span>
        {word ? <span className={`step-status ${status}`}>{word}</span> : null}
        <Clock ms={ms} />
      </Line>
      {open && log ? <TerminalOutput raw={log} /> : null}
    </section>
  );
});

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
