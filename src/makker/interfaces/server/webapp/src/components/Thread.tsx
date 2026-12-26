// The conversation pane: the welcome screen when empty, otherwise the thread (the
// agent's steps condensed into groups), the plan and status line while a turn runs,
// and any pending approval. Keeps the view pinned to the bottom while streaming
// unless the user has scrolled up to read.

import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { useController, useSel } from "../context";
import { currentPlan, groupSteps, isRunning, lastDone, openGroup, type Block, type Step } from "../steps";
import { chatStarted, type ThreadItem } from "../store";
import { Approval } from "./Approval";
import { ErrorBoundary } from "./ErrorBoundary";
import {
  ArtifactFileCard,
  ArtifactImageCard,
  ArtifactVideoCard,
  AssistantMessage,
  ErrorCard,
  HelpCard,
  Plan,
  Status,
  StepGroup,
  SysNote,
  UiNote,
  UserBubble,
  VizChip,
} from "./messages";

const NO_STEPS: Step[] = [];

// What the server offers in a folder with no plugins, for when it offers none.
const DEFAULT_EXAMPLES = [
  "Look at the files in this folder and tell me what is here.",
  "Fit a curve to noisy data and show the fit with its residuals.",
  "Solve the 1D heat equation numerically and plot how the temperature evolves.",
];

const DEFAULT_TAGLINE =
  "Ask a question or describe a task. The agent runs your simulators and tools, writes and runs code, and shows results here.";

function Welcome() {
  const welcome = useSel((s) => s.welcome);
  const branding = useSel((s) => s.branding);
  const busy = useSel((s) => s.busy);
  const controller = useController();
  // An installed application speaks for the whole session, so it names the
  // screen and sets its starter prompts ahead of the project's plugins.
  const display = branding?.display_name || welcome?.display_name;
  const tagline = branding?.tagline || DEFAULT_TAGLINE;
  const prompts =
    (branding?.examples?.length && branding.examples) ||
    (welcome?.examples?.length && welcome.examples) ||
    DEFAULT_EXAMPLES;
  return (
    <div className="welcome">
      <h1>{display ? `What would you like to explore with ${display}?` : "What would you like to explore?"}</h1>
      <p>{tagline}</p>
      <div className="examples">
        {prompts.map((t) => (
          <button key={t} className="example" disabled={busy} onClick={() => controller.send(t)}>
            {t}
          </button>
        ))}
      </div>
    </div>
  );
}

type Item = Extract<Block, { kind: "item" }>["item"];

const ThreadItemView = memo(function ThreadItemView({ item }: { item: Item }) {
  switch (item.kind) {
    case "user":
      return <UserBubble text={item.text} />;
    case "assistant":
      return <AssistantMessage id={item.id} text={item.text} />;
    case "viz-chip":
      return <VizChip viewId={item.viewId} title={item.title} viewKind={item.viewKind} />;
    case "artifact-image":
      return <ArtifactImageCard url={item.url} title={item.title} />;
    case "artifact-video":
      return <ArtifactVideoCard url={item.url} title={item.title} />;
    case "artifact-file":
      return <ArtifactFileCard url={item.url} caption={item.caption} />;
    case "sys-note":
      return <SysNote text={item.text} level={item.level} ask={item.ask} />;
    case "ui-note":
      return <UiNote action={item.action} payload={item.payload} />;
    case "error":
      return <ErrorCard message={item.message} retry={item.retry} />;
    case "help":
      return <HelpCard />;
  }
});

// How long a reply's text may rest before the status line comes back under it.
const STILL_MS = 3000;

/** Whether the reply is arriving: the newest thing in the thread is text still
 *  growing, which shows its own progress. And when text last arrived, which the
 *  status line is timed from once the text rests. A thread laid down anew (a
 *  reconnect, or another chat) brings its text at once: that is not when it came. */
function useWriting(items: ThreadItem[], liveId: string | null): { writing: boolean; at: number | null } {
  const last = items[items.length - 1];
  const text = last?.kind === "assistant" && last.id === liveId ? last.text : null;
  // Items keep their ids as a thread grows; one laid down anew has new ones.
  const thread = items[0]?.id ?? null;
  const shown = useRef(thread);
  const [at, setAt] = useState<number | null>(null);
  const [resting, setResting] = useState(false);
  useEffect(() => {
    if (shown.current !== thread) {
      shown.current = thread;
      setAt(null);
      setResting(true);
      return;
    }
    if (text === null) return;
    setAt(Date.now());
    setResting(false);
    const timer = window.setTimeout(() => setResting(true), STILL_MS);
    return () => window.clearTimeout(timer);
  }, [text, thread]);
  return { writing: text !== null && !resting, at };
}

/** The blocks of a conversation. `open` is the group still being added to: its
 *  steps under way are on the status line (or on the approval card, while one
 *  waits there), and a thought alone is not a line yet (the steps that follow
 *  it would replace it with their summary). */
export function Blocks({ blocks, open }: { blocks: Block[]; open?: Block }) {
  return blocks.map((block) => {
    if (block.kind === "item") {
      return (
        <ErrorBoundary key={block.item.id} what="item">
          <ThreadItemView item={block.item} />
        </ErrorBoundary>
      );
    }
    const adding = block === open;
    const steps = adding ? block.steps.filter((step) => !isRunning(step)) : block.steps;
    return steps.some((step) => !adding || step.kind === "tool") ? (
      <ErrorBoundary key={block.id} what="item">
        <StepGroup steps={steps} />
      </ErrorBoundary>
    ) : null;
  });
}

/** Keeps a scroller at its bottom as `content` or its own height changes, unless the
 *  user has scrolled up to read. `stick` says whether it follows, at first `follow`.
 *  Without `on` it is left alone. */
export function useFollow(content: unknown[], { follow = true, on = true } = {}) {
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(follow);
  const onScroll = () => {
    const el = scroller.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  };
  // Something opened by a click makes the text longer without a scroll: whether its end
  // is still in view is seen anew, or the next change would take the reader there.
  const onClick = () => requestAnimationFrame(onScroll);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && on && stick.current) el.scrollTop = el.scrollHeight;
  }, [...content, on]);
  // Its height changes as the message box below grows, a keyboard comes up, a phone is
  // turned.
  useEffect(() => {
    const el = scroller.current;
    if (!el || !on) return;
    const watch = new ResizeObserver(() => {
      if (stick.current) el.scrollTop = el.scrollHeight;
    });
    watch.observe(el);
    return () => watch.disconnect();
  }, [on]);
  return { stick, scrolls: { ref: scroller, onScroll, onClick } };
}

export function Thread() {
  const items = useSel((s) => s.items);
  const busy = useSel((s) => s.busy);
  const turnStartedAt = useSel((s) => s.turnStartedAt);
  const stopping = useSel((s) => s.stoppingSince);
  const liveAssistantId = useSel((s) => s.liveAssistantId);
  const pending = useSel((s) => s.pending);
  const bottomPin = useSel((s) => s.bottomPin);
  const blocks = useMemo(() => groupSteps(items), [items]);
  // A new chat keeps its welcome and examples until the first message; a note
  // (a model switch, a warning) shows beneath them instead of replacing them.
  const started = useSel(chatStarted);
  // While the turn runs, the steps still under way belong to the status line at
  // the bottom; a group shows them once they are done.
  const last = openGroup(blocks);
  const live = busy && last ? last.steps : NO_STEPS;
  const plan = useMemo(() => (busy ? currentPlan(items) : null), [busy, items]);
  const { writing, at } = useWriting(items, liveAssistantId);
  // The line says how long the agent has been at what it does now: since the
  // turn began, its last call ended, or its text last arrived, whichever is last.
  const done = useMemo(() => lastDone(items), [items]);
  const marks = [turnStartedAt, done, at].filter((t): t is number => t != null);
  const since = busy && marks.length ? Math.max(...marks) : null;

  // A new chat's welcome is read from its top.
  const { stick, scrolls } = useFollow([items, busy, pending], { on: started });
  // Force the view to the bottom when the user sends a message, even if they had
  // scrolled up, so their prompt and the incoming reply are visible.
  useLayoutEffect(() => {
    const el = scrolls.ref.current;
    stick.current = true;
    if (el && started) el.scrollTop = el.scrollHeight;
  }, [bottomPin]);

  return (
    <main className="conversation" {...scrolls}>
      <div className="thread">
        {started ? null : <Welcome />}
        <Blocks blocks={blocks} open={busy || pending !== null ? last : undefined} />
        {busy ? (
          <ErrorBoundary what="item">
            {/* Under the steps it continues; not under a reply still arriving. */}
            {writing && !stopping ? null : <Status steps={live} since={since} stopping={stopping} />}
            {plan ? <Plan todos={plan} /> : null}
          </ErrorBoundary>
        ) : null}
        {pending ? <Approval /> : null}
      </div>
    </main>
  );
}
