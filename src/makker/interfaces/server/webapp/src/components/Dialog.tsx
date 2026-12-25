// The frame of a modal dialog, and what it owes the keyboard: focus moves into it
// when it opens and back where it was when it closes, Tab stays inside it, and
// Escape closes it the way a click on the backdrop does.

import { useEffect, useRef, type ReactNode } from "react";

import { isTouch } from "../screen";

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

// The dialogs that are open, the newest last. One opened from another lies over
// it, and is the only one the keyboard reaches.
const stack: HTMLElement[] = [];

export function Dialog({
  className,
  label,
  onClose,
  children,
}: {
  className: string;
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const before = document.activeElement as HTMLElement | null;
    const focusable = () => [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const first = focusable()[0];
    // A field would have a phone raise its keyboard over the dialog.
    if (isTouch() && first?.matches("input, textarea")) dialog.focus();
    else first?.focus();
    stack.push(dialog);
    const onKey = (e: KeyboardEvent) => {
      if (stack.at(-1) !== dialog) return;
      if (e.key === "Escape") {
        e.preventDefault();
        close.current();
      } else if (e.key === "Tab") {
        const items = focusable();
        if (!items.length) return;
        const [first, last] = [items[0], items[items.length - 1]];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      stack.splice(stack.indexOf(dialog), 1);
      before?.focus?.();
    };
  }, []);

  return (
    <div className="modal-backdrop" onClick={() => close.current()}>
      <div
        ref={ref}
        className={`modal ${className}`}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        {children}
      </div>
    </div>
  );
}
