// The agent's questions to the user (`agent/ask.py` on the server): the answers a paused
// turn has so far, and what an answered call says of question and answer.

import type { ToolStep } from "./steps";

export interface Question {
  question: string;
  options: { label: string; description?: string }[];
  /** More than one option can be chosen. */
  several?: boolean;
}

/** A question on its card, with what the user has said to it: null for one they skipped, and
 *  nothing yet for one that is not settled. Until then `ticked` and `written` are what they
 *  have chosen and typed. */
export interface Put extends Question {
  answer?: string | null;
  ticked: string[];
  written: string;
}

/** The questions a turn waits at. `at` is the one shown. */
export interface Asking {
  questions: Put[];
  at: number;
}

/** `questions` as they are put, each with what the user has said to it already, by `known`. */
export function asking(questions: (Question | Put)[], known: Put[] = []): Asking {
  const put = questions.map(
    (q): Put => ({ ticked: [], written: "", ...known.find((k) => k.question === q.question), ...q }),
  );
  return { questions: put, at: Math.max(put.findIndex(isOpen), 0) };
}

const isOpen = ({ answer }: Put): boolean => answer === undefined;

/** The questions while one of them waits for the user, null once none does. */
export const unanswered = (asking?: Asking | null): Asking | null =>
  asking?.questions.some(isOpen) ? asking : null;

/** With what the user has ticked, written or answered to the question shown. */
export const withSaid = (asking: Asking, said: Partial<Put>): Asking => ({
  ...asking,
  questions: asking.questions.map((q, i) => (i === asking.at ? { ...q, ...said } : q)),
});

/** With the question shown answered, or skipped (null), the next that is not settled is shown. */
export function withAnswer(asking: Asking, answer: string | null): Asking {
  const now = withSaid(asking, { answer });
  const open = (from: number) => now.questions.findIndex((q, i) => i >= from && isOpen(q));
  const next = [open(asking.at), open(0)].find((i) => i >= 0);
  return { ...now, at: next ?? asking.at };
}

/** With every question that is not settled left unanswered. */
export const withNoMore = (asking: Asking): Asking => ({
  ...asking,
  questions: asking.questions.map((q) => ({ ...q, answer: q.answer ?? null })),
});

/** The answers by question, as the server takes them. One skipped is not among them. */
export const answersOf = ({ questions }: Asking): Record<string, string> =>
  Object.fromEntries(questions.flatMap(({ question, answer }) => (answer ? [[question, answer]] : [])));

const RECOMMENDED = /\s*\(recommended\)\s*$/i;
export const isRecommended = (label: string): boolean => RECOMMENDED.test(label);
export const plainLabel = (label: string): string => label.replace(RECOMMENDED, "");

export const letterOf = (i: number): string => String.fromCharCode(65 + i);

/** What the user says to a question: what is ticked and written on its card. "" for nothing. */
export function answerTo({ several, ticked, written }: Put): string {
  const said = [...(several ? ticked : []), written.trim()];
  return [...new Set(said)].filter(Boolean).join(", ");
}

/** The questions a call puts, as the model wrote them. */
export function questionsIn(args: Record<string, unknown> | null | undefined): string[] {
  const asked = Array.isArray(args?.questions) ? (args.questions as (Partial<Question> | null)[]) : [];
  return asked.map((q) => String(q?.question ?? ""));
}

/** What a call asked and what the user answered: null for a question skipped, or left with
 *  a turn that was stopped. No pairs where nobody was asked (it failed, nobody was there). */
export function askedOf(step: ToolStep): { question: string; answer: string | null }[] {
  const questions = questionsIn(step.args);
  if (step.status === "stopped") return questions.map((question) => ({ question, answer: null }));
  if (step.status !== "done" || !step.output.startsWith("The user answered.")) return [];
  // Each question stands on lines of its own, its answer after an arrow.
  let rest = step.output;
  return questions.map((question, i) => {
    rest = rest.slice(rest.indexOf(`\n${question}\n→ `) + question.length + 4);
    const next = i + 1 < questions.length ? rest.indexOf(`\n${questions[i + 1]}\n→ `) : -1;
    const answer = next < 0 ? rest : rest.slice(0, next);
    return { question, answer: answer.startsWith("(skipped:") ? null : answer };
  });
}
