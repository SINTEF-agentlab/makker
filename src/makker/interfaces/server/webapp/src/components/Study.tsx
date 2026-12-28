// The study a chat is, in the side panel: what was tried and what came of it,
// question by question, and what the answer rests on. A line opens to why, its picture,
// and the steps of the chat that show it.

import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from "react";

import type { PanelProps } from "../canvas/registry";
import { useController, useSel } from "../context";
import { ChevronRight, MoreIcon } from "../icons";
import { snippet, type ToolStep } from "../steps";
import { atWork, type StudyState } from "../store";
import {
  fewer,
  nextOrder,
  ordered,
  tellsApart,
  tree,
  type Assumption,
  type Grown,
  type Order,
  type Study,
  type StudyStep,
  type Try,
} from "../study";
import { MenuButton, MenuItem } from "./Menu";
import { Line, Prose, StepGroup } from "./messages";

export function StudyPanel({ active, onLoaded }: PanelProps) {
  const state = useSel((s) => s.study);
  // The chat it is of. On the way to another chat, the page has that one's id first.
  const chat = useSel((s) => s.sessionId);
  const [mine] = useState(chat);
  const looked = useSel((s) => s.canvasOpen) && active && chat === mine;
  const busy = useSel(atWork);
  const { study: keeper } = useController();
  const { writing } = state;
  useEffect(onLoaded, []);
  // Brought up to date when it is looked at, and after each turn while it is. While it is
  // being written it is read again and again, to show how far it has come.
  useEffect(() => {
    if (!looked) return;
    let timer: number | undefined;
    let on = true;
    const look = async () => {
      await keeper.catchUp();
      if (on && writing) timer = window.setTimeout(look, 1200);
    };
    void look();
    return () => {
      on = false;
      clearTimeout(timer);
    };
  }, [looked, busy, writing, keeper]);
  return (
    <div className="canvas-file" hidden={!active}>
      <div className="study">
        {state.study ? <Whole {...state} study={state.study} busy={busy} /> : <Nothing {...state} busy={busy} />}
      </div>
    </div>
  );
}

const UNTRIED = "Nothing has been tried in this chat yet.";

function Nothing({ behind, writing, problem, local, busy }: StudyState & { busy: boolean }) {
  const { study: keeper } = useController();
  if (problem) {
    return (
      <div className="study-first">
        <p>{problem}</p>
        <button className="btn" onClick={() => void keeper.write()}>
          Try again
        </button>
      </div>
    );
  }
  if (!behind) return <p className="study-first">{busy ? "What this turn tries is shown when it ends." : UNTRIED}</p>;
  const wait = local ? "A local model takes minutes, and the chat waits for it." : "This can take a minute.";
  return (
    <p className="study-first">
      <span className="spinner" />
      {writing ? ` Going through the chat to see what was tried. ${wait}` : null}
    </p>
  );
}

function Whole({ study, tab, behind, writing, problem, local, busy }: StudyState & { study: Study; busy: boolean }) {
  const setStudy = useSel((s) => s.setStudy);
  const controller = useController();
  const { study: keeper } = controller;
  const tabs = [
    ["investigation", "Investigation", null],
    ["assumptions", "Assumptions", study.assumptions.length],
  ] as const;
  return (
    <>
      <header className="study-head">
        <h2>{study.question}</h2>
        {writing ? (
          <span className="study-state">
            <span className="spinner" /> Updating
          </span>
        ) : behind && (busy || local || problem) ? (
          // Otherwise it is brought up to date by itself.
          <button className="study-ask" title="Add what the chat has done since" onClick={() => void keeper.write()}>
            Update
          </button>
        ) : null}
        {writing ? null : (
          <MenuButton
            className="icon-btn"
            label="Download, or write it again"
            menuLabel="Study"
            items={(close) => (
              <>
                <MenuItem
                  title="One HTML file, with the pictures and the steps it rests on"
                  onClick={() => {
                    close();
                    controller.downloadStudy(study.question);
                  }}
                >
                  Download
                </MenuItem>
                <MenuItem
                  title="From the whole chat, in place of this one"
                  onClick={() => {
                    close();
                    void keeper.write(true);
                  }}
                >
                  Write it again
                </MenuItem>
              </>
            )}
          >
            <MoreIcon />
          </MenuButton>
        )}
        <p>{study.answer}</p>
      </header>
      <div className="study-tabs">
        {tabs.map(([name, label, count]) => (
          <button key={name} aria-pressed={tab === name} onClick={() => setStudy({ tab: name })}>
            {label}
            {count ? <span className="study-count">{count}</span> : null}
          </button>
        ))}
      </div>
      {problem ? <p className="study-problem">{problem}</p> : null}
      {tab === "assumptions" ? (
        <Assumptions study={study} />
      ) : study.parts.length || study.open.length || writing ? (
        <Investigation study={study} />
      ) : (
        <p className="study-first">{UNTRIED}</p>
      )}
    </>
  );
}

// --- what was tried ----------------------------------------------------------

// So wide, in px, the questions are a tree of cards, three beside each other: an outline in less.
const WIDE = 1040;
// With more tries than this, an outline has the questions with their answers only.
const MANY = 24;
// So many tries a card shows until it is opened.
const FEW = 6;
// What is left free between the cards, in px.
const [ACROSS, DOWN] = [52, 18];

interface Shown {
  study: Study;
  wide: boolean;
  /** An outline has the answers only, until a question is opened. */
  long: boolean;
}

function Investigation({ study }: { study: Study }) {
  const box = useRef<HTMLDivElement>(null);
  const { wide, wires } = useWires(box, study);
  const long = study.parts.flatMap((part) => part.tries).length > MANY;
  return (
    <>
      <div ref={box} className={`study-tree${wide ? " wide" : ""}`}>
        <svg className="study-wires" aria-hidden="true">
          <path d={wires} />
        </svg>
        <Questions of={tree(study.parts)} {...{ study, wide, long }} />
      </div>
      {study.open.length ? (
        <section className="study-open">
          <h3>Still open</h3>
          <ul>
            {study.open.map(({ question, by }) => (
              <li key={question}>
                {question}{" "}
                {by === "user" ? <Write text={question}>Answer</Write> : <Send text={question}>Ask</Send>}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
}

/** Whether there is room for the tree of cards, which are put in their places then, and the
 *  lines of the tree: each from the try that led on to the question it led to. */
function useWires(box: RefObject<HTMLDivElement | null>, study: Study): { wide: boolean; wires: string } {
  const [wide, setWide] = useState(false);
  const [wires, setWires] = useState("");
  useLayoutEffect(() => {
    const all = box.current!;
    const room = all.parentElement!;
    const draw = () => {
      if (!room.clientWidth) return; // another tab is shown
      setWide(study.parts.length > 1 && room.clientWidth >= WIDE);
      if (wide) place(all);
      else for (const el of [all, ...all.querySelectorAll<HTMLElement>(".study-part")]) el.removeAttribute("style");
      setWires(wiresIn(all));
    };
    const sized = new ResizeObserver(draw);
    [room, ...all.querySelectorAll(".study-part")].forEach((el) => sized.observe(el));
    const sorted = new MutationObserver(draw); // which leaves a card its size
    sorted.observe(all, { childList: true, subtree: true });
    draw();
    return () => {
      sized.disconnect();
      sorted.disconnect();
    };
  }, [box, study, wide]);
  return { wide, wires };
}

/** The question whose card `part` stands behind, in the tree. */
const parentOf = (part: HTMLElement) => part.closest(".study-led")?.previousElementSibling as HTMLElement | undefined;

/** Puts the cards in their places: each to the right of the one it grew out of and no
 *  higher, and otherwise as far up as there is room. What grew out of nothing starts anew
 *  beside what came before, or below it where the row is full. */
function place(all: HTMLElement) {
  let [x, y, below, right] = [0, 0, 0, 0];
  for (const tree of all.querySelectorAll(":scope > .study-branch")) {
    const cards = [...tree.querySelectorAll<HTMLElement>(".study-part")];
    const column = new Map<HTMLElement | undefined, number>([[undefined, -1]]);
    const widths: number[] = [];
    for (const card of cards) {
      const at = column.get(parentOf(card))! + 1;
      column.set(card, at);
      widths[at] = Math.max(widths[at] ?? 0, card.offsetWidth);
    }
    const width = widths.reduce((sum, w) => sum + ACROSS + w);
    if (x && x + width > all.parentElement!.clientWidth) [x, y] = [0, below];
    const ends = widths.map(() => y);
    for (const card of cards) {
      const at = column.get(card)!;
      const top = Math.max(ends[at], parentOf(card)?.offsetTop ?? 0);
      card.style.left = `${x + widths.slice(0, at).reduce((sum, w) => sum + w + ACROSS, 0)}px`;
      card.style.top = `${top}px`;
      ends[at] = top + card.offsetHeight + DOWN;
    }
    below = Math.max(below, ...ends);
    x += width + ACROSS;
    right = Math.max(right, x - ACROSS);
  }
  all.style.height = `${below - DOWN}px`;
  all.style.minWidth = `${right}px`;
}

function wiresIn(all: HTMLElement): string {
  const { left, top } = all.getBoundingClientRect();
  const at = (el: Element) => {
    const r = el.getBoundingClientRect();
    return { left: r.left - left, right: r.right - left, top: r.top - top, bottom: r.bottom - top, y: r.top - top + r.height / 2 };
  };
  const highest = new Map<HTMLElement, number>(); // of a card's lines so far, from the last one up
  const parts = [...all.querySelectorAll<HTMLElement>(".study-led > .study-branch > .study-part")];
  const lines = parts.reverse().map((part) => {
    const parent = parentOf(part)!;
    const [card, before] = [at(part), at(parent)];
    const [to, from] = [part, parent].map((el) => at(el.querySelector(".study-number")!));
    if (card.left > before.right) {
      const row = [...parent.querySelectorAll<HTMLElement>("[data-try]")].find((el) => el.dataset.try === part.dataset.from);
      let y = row ? at(row).y : from.y;
      if (y > (highest.get(parent) ?? y)) y = from.y; // it would cross a later one
      highest.set(parent, y);
      const half = (card.left - before.right) / 2;
      return `M${before.right} ${y}c${half} 0 ${half} ${to.y - y} ${2 * half} ${to.y - y}`;
    }
    const x = (from.left + from.right) / 2;
    if (to.left < x) return `M${x} ${from.bottom}V${to.top}`; // straight below
    return `M${x} ${from.bottom}V${to.y - 9}q0 9 9 9H${to.left}`;
  });
  return lines.join("");
}

function Questions({ of, ...shown }: Shown & { of: Grown[] }) {
  return of.map((grown) => (
    <div key={grown.part.id} className="study-branch">
      <Part grown={grown} {...shown} />
      {grown.led.length ? (
        <div className={`study-led${grown.led.length > 1 ? " several" : ""}`}>
          <Questions of={grown.led} {...shown} />
        </div>
      ) : null}
    </div>
  ));
}

function Part({ grown: { part, number, led }, study, wide, long }: Shown & { grown: Grown }) {
  const [said, setSaid] = useState<boolean | null>(null); // null until the user has said
  const [order, setOrder] = useState<Order | null>(null);
  const open = said ?? (!wide && !long);
  const all = ordered(part.tries, order);
  const tries = open ? all : wide ? fewer(all, FEW, led) : [];
  const left = part.tries.length - tries.length;
  const one = wide && !open; // a card has room for one number
  const first = one ? tellsApart(part) : 0;
  const cols = part.measures.slice(first, one ? first + 1 : undefined);
  const heads = cols.map(({ name, unit }) => (unit ? `${name} (${unit})` : name));
  return (
    <section className="study-part" data-from={part.from ?? undefined}>
      <h3>
        <span className="study-number">{number}</span>
        <button aria-expanded={open} onClick={() => setSaid(!open)}>
          {part.question}
        </button>
      </h3>
      {part.answer ? <p>{part.answer}</p> : null}
      {tries.length ? (
        <div
          className={`study-tries${cols.length ? " measured" : ""}${cols.length > 1 ? " many" : ""}`}
          style={{ "--numbers": cols.length } as CSSProperties}
        >
          {cols.length ? (
            <div className="study-cols">
              {cols.map(({ better }, i) => (
                <button
                  key={i}
                  title={`Sort by ${heads[i]}`}
                  onClick={() => setOrder(nextOrder(order, first + i, better === "lower"))}
                >
                  {heads[i]}
                  {order?.at === first + i ? (order.rising ? " ↑" : " ↓") : null}
                </button>
              ))}
            </div>
          ) : null}
          {tries.map((item) => (
            <TryRow
              key={item.id}
              {...{ item, study, heads }}
              numbers={item.numbers.slice(first)}
              question={part.question}
              grewFrom={part.tries.find((t) => t.id === item.from)?.name}
            />
          ))}
        </div>
      ) : null}
      {left ? (
        <button className="study-rest" onClick={() => setSaid(true)}>
          {tries.length ? `${left} more` : `${left} tried`}
          <ChevronRight />
        </button>
      ) : null}
      {part.pictures.length ? (
        <div className="study-shots">
          {part.pictures.slice(0, open ? undefined : wide ? 2 : 3).map((n) => (
            <Shot key={n} id={n} study={study} />
          ))}
        </div>
      ) : null}
    </section>
  );
}

const WORD = { kept: "Kept", dropped: "Dropped", open: "Not settled", failed: "Did not finish", shown: "" };
const MARK = { kept: "✓", dropped: "×", open: "?", failed: "!", shown: "·" };

interface RowProps {
  item: Try;
  /** The question it was tried for, and the try of it that it was made from. */
  question: string;
  grewFrom: string | undefined;
  /** The numbers shown of it, and what each is. */
  numbers: string[];
  heads: string[];
  study: Study;
}

function TryRow({ item, question, grewFrom, numbers, heads, study }: RowProps) {
  const [open, setOpen] = useState(false);
  const { why } = item;
  const word = WORD[item.outcome];
  return (
    <div className={`study-try ${item.outcome}`}>
      <button
        className="study-line"
        data-try={item.id}
        aria-expanded={open}
        title={open ? undefined : [word, why].filter(Boolean).join(". ")}
        onClick={() => setOpen(!open)}
      >
        <span className="study-name">
          <span className="study-mark" aria-hidden="true">
            {MARK[item.outcome]}
          </span>
          {item.name}
          {word ? <span className="visually-hidden">, {word.toLowerCase()}</span> : null}
        </span>
        <span className="study-why">
          <span>{open ? "" : why}</span>
        </span>
        {heads.map((head, i) => (
          <span key={i} className="study-value">
            {numbers[i] ? <span className="visually-hidden">{head} </span> : null}
            {numbers[i]}
          </span>
        ))}
      </button>
      {open ? (
        <div className="study-more">
          <p>
            {word ? <strong>{word}. </strong> : null}
            {why}
            {grewFrom ? ` Made from “${grewFrom}”.` : null}
          </p>
          {item.picture !== null ? <Shot id={item.picture} study={study} large /> : null}
          <Evidence steps={item.steps} study={study} />
          <div className="study-actions">
            <Write text={`Go on from “${item.name}” (${question}):`}>Go on from here</Write>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function Shot({ id, study, large }: { id: number; study: Study; large?: boolean }) {
  const { url, title } = study.pictures[id];
  const view = useSel((s) => s.view);
  const openImage = useSel((s) => s.openImage);
  // The viewer has the chat's pictures, of which a cleared chat shows none.
  const shown = useSel((s) => s.pictures.some((p) => p.url === url));
  const look = () => (shown ? view(url) : openImage(url, title));
  return (
    <button className={`study-shot${large ? " large" : ""}`} title={title} onClick={look}>
      <img src={url} alt={title} loading="lazy" />
    </button>
  );
}

/** The steps of the chat that show it, as the chat has them: a call opens to its code
 *  and what came out. */
function Evidence({ steps, study }: { steps: number[]; study: Study }) {
  const thread = useSel((s) => s.items);
  const subagents = useSel((s) => s.subagents);
  const rows = steps.flatMap((n) => {
    const step = study.steps[n];
    if (!step.call) return [<Said key={n} step={step} />];
    const made = step.task ? subagents[step.task] : thread;
    const call = made?.find((it): it is ToolStep => it.kind === "tool" && it.toolCallId === step.call);
    return call ? [<StepGroup key={n} steps={[call]} />] : [];
  });
  return rows.length ? <div className="study-evidence">{rows}</div> : null;
}

const WHO: Record<string, string> = { user: "You", subagent: "Subagent" };

/** A message: its first words, which open to all of it, as the chat shows it. */
function Said({ step }: { step: StudyStep }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="step-group lone">
      <div className="step">
        <Line className="step-line" open={open} onToggle={() => setOpen(!open)}>
          <span className="step-label">{WHO[step.kind] ?? "Makker"}</span>
          <span className="step-what">{snippet(step.said, 200)}</span>
        </Line>
        {open ? step.kind === "user" ? <div className="study-said">{step.said}</div> : <Prose text={step.said} /> : null}
      </div>
    </div>
  );
}

/** Sends `text` as the user's next message, once for a double click. */
function Send({ text, children }: { text: string; children: ReactNode }) {
  const controller = useController();
  return (
    <button className="study-ask" title={text} onClick={(e) => e.detail < 2 && controller.ask(text)}>
      {children}
    </button>
  );
}

/** Puts `text` in the message box, for the user to finish and send. */
function Write({ text, children }: { text: string; children: ReactNode }) {
  const controller = useController();
  return (
    <button className="study-ask" onClick={() => controller.write(text)}>
      {children}…
    </button>
  );
}

// --- what it rests on ---------------------------------------------------------

const CHOSE = [
  ["agent", "Chosen by the agent"],
  ["default", "Taken for granted"],
  ["user", "Given by you"],
] as const;

// Asked only how much it matters, a model often takes what stands there for what it is to use.
const testOne = (what: string) =>
  `Our answer rests on an assumption: ${what}. Test how much the answer changes when it is otherwise.`;
const TEST_EACH =
  "How much does each of these matter for the answer? " +
  "Test them one at a time over a plausible range, and rank them:";
// Without them, a ranking of the rest was silent on what had mattered most.
const TESTED = "\nThese are tested already, for the same ranking:";
// The list holds what shows in the chat. What a simulator takes for granted often does not.
const LOOK_FOR_MORE =
  "What else does our answer rest on that nobody has mentioned, such as defaults of the software? " +
  "Check the model itself, and tell me what could change the answer.";

const bare = (what: string) => what.replace(/[.\s]+$/, "");

function Assumptions({ study }: { study: Study }) {
  const groups = CHOSE.map(([by, title]) => ({ title, mine: study.assumptions.filter((a) => a.by === by) }));
  const untested = study.assumptions.filter((a) => !a.effect).map((a) => `- ${bare(a.what)}`);
  const tested = study.assumptions.filter((a) => a.effect).map((a) => `- ${bare(a.what)}: ${a.effect}`);
  return (
    <div className="study-assumptions">
      {study.assumptions.length ? null : (
        <p className="study-first">The chat names none that could change the answer.</p>
      )}
      {groups
        .filter(({ mine }) => mine.length)
        .map(({ title, mine }, i) => (
          <section key={title}>
            <h3>
              {title}
              {i ? null : <span aria-hidden="true">Effect on the answer</span>}
            </h3>
            {mine.map((a) => (
              <AssumptionRow key={a.id} item={a} study={study} />
            ))}
          </section>
        ))}
      <div className="study-actions">
        {untested.length > 1 ? (
          <Send text={[TEST_EACH, ...untested, ...(tested.length ? [TESTED, ...tested] : [])].join("\n")}>
            {tested.length ? "Test the rest" : "Test them all"}
          </Send>
        ) : null}
        <Send text={LOOK_FOR_MORE}>Look for more</Send>
      </div>
    </div>
  );
}

function AssumptionRow({ item, study }: { item: Assumption; study: Study }) {
  const [open, setOpen] = useState(false);
  const what = bare(item.what);
  return (
    <div className="study-assumption">
      <button aria-expanded={open} onClick={() => setOpen(!open)}>
        <span>
          <span className="what">{item.what}</span>
          {item.why ? <span className="why">{item.why}</span> : null}
        </span>
        <span className={`effect${item.effect ? "" : " none"}`}>{item.effect || "Not tested"}</span>
      </button>
      {open ? (
        <div className="study-more">
          <Evidence steps={item.steps} study={study} />
          <div className="study-actions">
            <Send text={testOne(what)}>Test how much it matters</Send>
            <Write text={`Change this, and update the results: ${what} →`}>Change it</Write>
          </div>
        </div>
      ) : null}
    </div>
  );
}
