// A subagent in the side panel: its task, what it says and does as it comes, and
// its report. A conversation of its own, shown as the chat's is.

import { useEffect, useMemo } from "react";

import type { PanelProps } from "../canvas/registry";
import { useSel } from "../context";
import { ReplIcon } from "../icons";
import { replsUsed } from "../repl";
import { groupSteps, isRunning, lastDone, openGroup, taskText, type ToolStep } from "../steps";
import type { ThreadItem } from "../store";
import { Blocks } from "./Thread";
import { Prose, Status } from "./messages";
import { useFollow } from "./useFollow";

const NOTHING: ThreadItem[] = [];

/** Whether a subagent's call is under way. While an approval waits, the turn
 *  does too, and with it every subagent that has not ended. */
export function useSubagentState(step: ToolStep | undefined): "running" | "waiting" | "ended" {
  const busy = useSel((s) => s.busy);
  const pending = useSel((s) => s.pending !== null);
  if (!step || !isRunning(step)) return "ended";
  return pending ? "waiting" : busy ? "running" : "ended";
}

export function SubagentPanel({ view, active, onLoaded }: PanelProps) {
  const step = useSel((s) =>
    s.items.find((item): item is ToolStep => item.kind === "tool" && item.toolCallId === view.task),
  );
  const items = useSel((s) => s.subagents[view.task ?? ""] ?? NOTHING);
  const state = useSubagentState(step);
  const blocks = useMemo(() => groupSteps(items), [items]);
  const repls = useMemo(() => replsUsed(items), [items]);
  const openRepl = useSel((s) => s.openRepl);
  const { scrolls } = useFollow([items, state, active], { follow: state !== "ended" });
  useEffect(onLoaded, []);
  if (!step) return null;
  const open = state !== "ended" ? openGroup(blocks) : undefined;
  // Its last reply is its report. One that recorded none has it on its call.
  const said = items.some((item) => item.kind === "assistant");
  const report = step.output && (step.status === "error" || !said) ? step.output : null;
  return (
    <div className="canvas-file" hidden={!active} {...scrolls}>
      <div className="thread">
        <Prose className="markdown subagent-task" text={taskText(step)} />
        {repls.length ? (
          <div className="subagent-repls">
            {repls.map((name) => (
              <button
                key={name}
                className="btn"
                title={`Show what ran in this subagent's ${name}`}
                onClick={() => openRepl(name, view.task)}
              >
                <ReplIcon /> {name}
              </button>
            ))}
          </div>
        ) : null}
        <Blocks blocks={blocks} open={open} />
        {report ? <Prose text={report} /> : null}
        {state === "running" ? (
          <Status steps={open?.steps ?? []} since={lastDone(items) ?? step.startedAt ?? null} />
        ) : null}
        {state === "waiting" ? <div className="sys-note">Waiting for your approval</div> : null}
        {state === "ended" && (step.status === "stopped" || isRunning(step)) ? (
          <div className="sys-note">Stopped before it was done</div>
        ) : null}
      </div>
    </div>
  );
}
