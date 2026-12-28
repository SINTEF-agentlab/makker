// The study a chat is, as the server tells it (`makker.study`), and how what was tried is
// laid out: each question hangs from the one it grew out of.

import type { StoreApi } from "zustand/vanilla";

import { api, ApiError } from "./api";
import { failureMessage } from "./requests";
import { atWork, type SessionStore } from "./store";

export interface Measure {
  name: string;
  unit: string;
  better: "lower" | "higher" | null;
}

export type Outcome = "kept" | "dropped" | "open" | "failed" | "shown";

export interface Try {
  id: string;
  name: string;
  from: string | null;
  /** A number for each measure of its question, and those numbers as they are shown. */
  values: (number | null)[];
  numbers: string[];
  outcome: Outcome;
  why: string;
  picture: number | null;
  steps: number[];
}

export interface Question {
  id: string;
  question: string;
  from: string | null;
  measures: Measure[];
  tries: Try[];
  /** Those of its tries that no question before it shows. */
  pictures: number[];
  answer: string;
}

export interface Assumption {
  id: string;
  what: string;
  by: "user" | "agent" | "default";
  why: string;
  effect: string;
  steps: number[];
}

/** A question that is left, and who can settle it: the agent with more work, or the user with
 *  a measurement, a fact of their case or a decision. */
export interface OpenQuestion {
  question: string;
  by: "agent" | "user";
}

/** A step something rests on: a message, or the call with that id. */
export interface StudyStep {
  kind: string;
  call: string | null;
  task: string | null;
  said: string;
}

export interface Study {
  question: string;
  answer: string;
  parts: Question[];
  assumptions: Assumption[];
  open: OpenQuestion[];
  steps: Record<number, StudyStep>;
  pictures: Record<number, { url: string; title: string }>;
}

export interface StudyListing {
  /** As it was last written, or as far as one that is being written has come. */
  study: Study | null;
  /** The chat went on since it was written. */
  behind: boolean;
  /** It is being written now. */
  writing: boolean;
  /** Why it could not be written the last time. */
  problem: string | null;
  /** The chat's model runs on this computer: writing takes minutes, and the chat waits for it. */
  local: boolean;
}

/** Reads the open chat's study, and has the server write it when somebody looks. */
export class StudyKeeper {
  constructor(
    private store: StoreApi<SessionStore>,
    private connected: () => boolean,
  ) {}

  /** Read it, and have it brought up to date with the chat. While a turn is under way that
   *  waits for its end, and with a model on this computer for the user to ask for it, unless
   *  there is nothing to show yet. Where it failed, the user says when to try again. A page
   *  that has lost the chat hears of no turn's end. */
  async catchUp(): Promise<void> {
    const read = await this.hear((id) => api.study(id), "The study could not be read.");
    if (!read?.behind || read.writing || read.problem) return;
    if (read.study && (read.local || !this.connected() || atWork(this.store.getState()))) return;
    await this.write();
  }

  /** Have it brought up to date with the chat as it is now, or written `anew` from the start. */
  async write(anew = false): Promise<void> {
    await this.hear((id) => api.writeStudy(id, anew), "The study could not be written.");
  }

  /** What the server answers, shown unless the page has gone to another chat meanwhile. */
  private async hear(ask: (id: string) => Promise<StudyListing>, failed: string): Promise<StudyListing | null> {
    const id = this.store.getState().sessionId;
    if (!id) return null;
    let told: StudyListing | null = null;
    let problem: string | null = null;
    try {
      told = await ask(id);
    } catch (e) {
      const stopped = e instanceof ApiError && e.status === 404;
      problem = stopped ? "The session is not running. Send a message to resume it." : failureMessage(e, failed);
    }
    const { sessionId, setStudy } = this.store.getState();
    if (sessionId !== id) return null;
    setStudy(told ?? { writing: false, problem });
    return told;
  }
}

/** A question, its place in the order they came, and the questions that grew out of it. */
export interface Grown {
  part: Question;
  number: number;
  led: Grown[];
}

/** The questions as they grew out of each other. One that names nothing, or nothing that
 *  came before it, stands by itself. */
export function tree(parts: Question[]): Grown[] {
  const first: Grown[] = [];
  const known = new Map<string, Grown>(); // by its own id, and by those of its tries
  parts.forEach((part, i) => {
    const grown: Grown = { part, number: i + 1, led: [] };
    (known.get(part.from ?? "")?.led ?? first).push(grown);
    for (const id of [part.id, ...part.tries.map((t) => t.id)]) if (!known.has(id)) known.set(id, grown);
  });
  return first;
}

/** Up to `most` of `tries`, in their order: what was kept, or led to one of `led`, before
 *  the rest. */
export function fewer(tries: Try[], most: number, led: Grown[]): Try[] {
  const tells = (t: Try) => t.outcome === "kept" || led.some(({ part }) => part.from === t.id);
  let room = most - tries.filter(tells).length;
  return tries.length <= most ? tries : tries.filter((t) => tells(t) || room-- > 0);
}

/** The first of a question's measures that tells its tries apart, by its place. */
export function tellsApart({ measures, tries }: Question): number {
  const apart = (at: number) => new Set(tries.map((t) => t.numbers[at]).filter(Boolean)).size > 1;
  return Math.max(0, measures.findIndex((_, at) => apart(at)));
}

/** What `tries` are sorted by: the measure in that place, its numbers rising or falling. */
export interface Order {
  at: number;
  rising: boolean;
}

/** `tries` in the order they came, or by the numbers of a measure, those without one last. */
export function ordered(tries: Try[], order: Order | null): Try[] {
  if (!order) return tries;
  const known = (t: Try) => t.values[order.at] ?? null;
  const sign = order.rising ? 1 : -1;
  return [...tries].sort((a, b) => {
    const [x, y] = [known(a), known(b)];
    return x === null || y === null ? Number(x === null) - Number(y === null) : sign * (x - y);
  });
}

/** The order after a click on the measure in place `at`: the best first, then the worst, and
 *  then as they came. */
export function nextOrder(now: Order | null, at: number, lowerIsBetter: boolean): Order | null {
  if (now?.at !== at) return { at, rising: lowerIsBetter };
  return now.rising === lowerIsBetter ? { at, rising: !lowerIsBetter } : null;
}
