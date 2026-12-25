// The button that sends. While the agent works there are two times to send for, which
// a menu over the button offers: to a mouse that rests on the button, and to a finger
// that holds it. A click or a tap sends at the agent's next step, as Enter does.

import { useEffect, useRef, useState } from "react";

import { ReturnIcon, SendIcon } from "../icons";
import { isTouch, modKey } from "../screen";

const REST_MS = 350;

export function SendButton({
  choose,
  now,
  send,
}: {
  /** Whether there is a choice of when. */
  choose: boolean;
  /** What a click does, as the menu says it. */
  now: string;
  send: (after: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  // The tap that ends a hold: it opened the menu, and sends nothing.
  const held = useRef(false);

  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      if (!box.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);

  // A finger enters as it touches and leaves as it lifts.
  const enter = (e: React.PointerEvent) => {
    held.current = false;
    if (!choose) return;
    const touch = e.pointerType === "touch";
    timer.current = setTimeout(() => {
      held.current = touch;
      setOpen(true);
    }, REST_MS);
  };
  const leave = (e: React.PointerEvent) => {
    clearTimeout(timer.current);
    if (e.pointerType !== "touch") setOpen(false);
  };

  const row = (label: string, keys: string, after: boolean) => (
    <button
      type="button"
      role="menuitem"
      className="model-row"
      onClick={() => {
        setOpen(false);
        send(after);
      }}
    >
      <span className="model-name">{label}</span>
      {isTouch() ? null : <span className="model-detail">{keys}</span>}
    </button>
  );

  return (
    <div
      ref={box}
      className="send-box"
      onPointerEnter={enter}
      onPointerLeave={leave}
      onContextMenu={(e) => choose && e.preventDefault()}
    >
      <button className="send" aria-label="Send" onClick={() => held.current || send(false)}>
        {isTouch() ? <SendIcon /> : <ReturnIcon />}
      </button>
      {open ? (
        <div className="send-menu">
          <div className="model-menu" role="menu" aria-label="When to send">
            {row(now, "Enter", false)}
            {row("Send after this turn", `${modKey()}+Enter`, true)}
          </div>
        </div>
      ) : null}
    </div>
  );
}
