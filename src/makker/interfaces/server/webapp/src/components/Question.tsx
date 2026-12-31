// A question of the agent's, while the turn waits at it. It is answered here and nowhere
// else: a click on an answer sends it, and a line takes one in the user's own words. Of
// several questions one is shown at a time, and the answers go together. Once answered,
// question and answer stay in the thread.

import { useEffect, useLayoutEffect, useRef, type MouseEvent } from "react";

import { answerTo, askedOf, isRecommended, letterOf, plainLabel, withSaid, type Asking } from "../ask";
import { useController } from "../context";
import { CheckIcon, ChevronLeft, ChevronRight, SendIcon } from "../icons";
import { Markdown } from "../markdown";
import { isTouch } from "../screen";
import type { ToolStep } from "../steps";
import { composing } from "./Composer";

export function QuestionCard({ asking }: { asking: Asking }) {
  const { questions, at } = asking;
  const { question, options, several, answer, ticked, written } = questions[at];
  const controller = useController();
  const ref = useRef<HTMLDivElement>(null);
  const line = useRef<HTMLTextAreaElement>(null);

  const own = written.trim();
  const hint = options.length ? "Something else" : "Your answer";
  const said = answerTo(questions[at]);
  const send = () => said && controller.answer(said);
  // The second click of a double click is not for the question that has come in its place.
  const settle = (e: MouseEvent, answer: string | null) => e.detail < 2 && controller.answer(answer);
  const tick = (label: string) => {
    const now = ticked.includes(label) ? ticked.filter((l) => l !== label) : [...ticked, label];
    controller.keepQuestion(withSaid(asking, { ticked: now }));
  };
  const last = questions.every((q, i) => i === at || q.answer !== undefined);

  useEffect(() => {
    // Into view even when the user has scrolled up: the agent goes on only after it.
    ref.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
    // Where there is only a line to write on, typing goes there, unless the user is at
    // something else than this card or an empty message box, or it would bring up a keyboard.
    const on = document.activeElement;
    const message = on instanceof HTMLTextAreaElement && on.closest(".composer") ? on.value.trim() : null;
    const free = !on || on === document.body || ref.current?.contains(on) || message === "";
    if (!options.length && free && !isTouch()) line.current?.focus({ preventScroll: true });
    // The answer that was pressed is gone, and the focus with it: the next Tab is on this card.
    else if (at && on === document.body) ref.current?.focus({ preventScroll: true });
  }, [at]);
  useLayoutEffect(() => {
    const el = line.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [at, written]);

  return (
    <div className="question" ref={ref} tabIndex={-1} role="group" aria-label="Question">
      <div role="alert">
        <Markdown text={question} className="question-text markdown" />
      </div>
      {options.map(({ label, description }, i) => {
        const text = plainLabel(label);
        const on = several ? ticked.includes(text) : answer === text;
        return (
          <button
            key={`${at}-${i}`}
            className="option"
            aria-pressed={on}
            onClick={(e) => (several ? tick(text) : settle(e, text))}
          >
            <span className="option-mark">{several ? on && <CheckIcon /> : letterOf(i)}</span>
            <span className="option-text">
              <span className="option-label">
                {text}
                {isRecommended(label) ? <small>Recommended</small> : null}
              </span>
              {description ? <Markdown text={description} className="option-about markdown" /> : null}
            </span>
          </button>
        );
      })}
      <label className="option own" data-on={several && !!own} data-only={!options.length}>
        {options.length ? (
          <span className="option-mark">{several ? own && <CheckIcon /> : letterOf(options.length)}</span>
        ) : null}
        <textarea
          ref={line}
          rows={1}
          value={written}
          placeholder={hint}
          aria-label={hint}
          onChange={(e) => controller.keepQuestion(withSaid(asking, { written: e.target.value }))}
          onKeyDown={(e) => {
            if (e.key !== "Enter" || e.shiftKey || composing(e)) return;
            e.preventDefault();
            send();
          }}
        />
        {own && !several ? (
          <button className="send" aria-label="Send this answer" onClick={send}>
            <SendIcon />
          </button>
        ) : null}
      </label>
      <div className="question-foot">
        {questions.length > 1 ? (
          <span className="question-pages">
            <button
              className="icon-btn"
              aria-label="Previous question"
              disabled={!at}
              onClick={() => controller.keepQuestion({ ...asking, at: at - 1 })}
            >
              <ChevronLeft />
            </button>
            {at + 1} of {questions.length}
            <button
              className="icon-btn"
              aria-label="Next question"
              disabled={at + 1 === questions.length}
              onClick={() => controller.keepQuestion({ ...asking, at: at + 1 })}
            >
              <ChevronRight />
            </button>
          </span>
        ) : null}
        <button className="question-skip" onClick={(e) => settle(e, null)}>
          Skip
        </button>
        {several ? (
          <button className="btn primary" disabled={!said} onClick={send}>
            {last ? (questions.length > 1 ? "Send all" : "Send") : "Next"}
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** What the agent asked and the user answered, in the thread. */
export function Asked({ step }: { step: ToolStep }) {
  return (
    <div className="asked">
      {askedOf(step).map(({ question, answer }, i) => (
        <div key={i}>
          <Markdown text={question} className="asked-question markdown" />
          <div className={answer == null ? "asked-none" : "asked-answer"}>{answer ?? "No answer"}</div>
        </div>
      ))}
    </div>
  );
}
