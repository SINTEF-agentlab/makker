// A button that opens a small menu. The menu is laid over the page, at the end
// of the document, so a scrolling list or a narrow panel around the button does
// not cut it off and nothing around the button moves where it lands. Escape
// or a click elsewhere closes it, and the arrow keys move through its items.

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

type Place = { right?: number; left?: number; top?: number; bottom?: number; maxHeight: number };

const EDGE = 8; // kept free at the window's edges
const GAP = 4; // between the button and its menu

/** Below the button, or above it near the foot of the window; a menu longer than
 *  the room there scrolls. */
function placeAt(button: HTMLElement, align: "left" | "right"): Place {
  const at = button.getBoundingClientRect();
  const side =
    align === "left"
      ? { left: Math.max(EDGE, at.left) }
      : { right: Math.max(EDGE, window.innerWidth - at.right) };
  const below = window.innerHeight - at.bottom;
  return below < 200 && at.top > below
    ? { ...side, bottom: window.innerHeight - at.top + GAP, maxHeight: at.top - GAP - EDGE }
    : { ...side, top: at.bottom + GAP, maxHeight: below - GAP - EDGE };
}

export function MenuButton({
  className,
  label,
  menuLabel,
  children,
  items,
  align = "right",
}: {
  className: string;
  /** Names a button that shows only an icon. */
  label?: string;
  menuLabel: string;
  children: ReactNode;
  /** The menu's items, given what closes the menu. */
  items: (close: () => void) => ReactNode;
  /** The edge of the button the menu lines up with. */
  align?: "left" | "right";
}) {
  const [place, setPlace] = useState<Place | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const open = place !== null;

  const close = () => setPlace(null);
  const toggle = () =>
    open || !button.current ? close() : setPlace(placeAt(button.current, align));

  useLayoutEffect(() => {
    if (open) menu.current?.querySelector<HTMLElement>("[role^=menuitem]")?.focus();
  }, [open]);

  // Lined up with one edge of its button, it can reach past the window's other.
  useLayoutEffect(() => {
    const box = menu.current?.getBoundingClientRect();
    if (!place || !box) return;
    if (box.left < EDGE && place.left !== EDGE) setPlace({ ...place, right: undefined, left: EDGE });
    else if (box.right > window.innerWidth && place.right !== EDGE) setPlace({ ...place, left: undefined, right: EDGE });
  }, [place]);

  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      const target = e.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target)) close();
    };
    // The menu does not follow its button when what holds the button scrolls.
    // A scroll elsewhere (a thread that follows a reply) leaves it open.
    const scrolled = (e: Event) => {
      if ((e.target as Node).contains(button.current)) close();
    };
    document.addEventListener("mousedown", away);
    // A keyboard that goes as the menu opens makes the window taller.
    const again = () => button.current && setPlace(placeAt(button.current, align));
    document.addEventListener("scroll", scrolled, true);
    window.addEventListener("resize", again);
    window.visualViewport?.addEventListener("resize", again);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("scroll", scrolled, true);
      window.removeEventListener("resize", again);
      window.visualViewport?.removeEventListener("resize", again);
    };
  }, [open, align]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      // Closes the menu, not a dialog around it.
      e.stopPropagation();
      close();
      button.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const all = [...(menu.current?.querySelectorAll<HTMLElement>("[role^=menuitem]") ?? [])];
      const at = all.indexOf(document.activeElement as HTMLElement);
      const step = e.key === "ArrowDown" ? 1 : -1;
      all[(at + step + all.length) % all.length]?.focus();
    }
  };

  return (
    <>
      <button
        ref={button}
        type="button"
        className={className}
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggle}
      >
        {children}
      </button>
      {place
        ? createPortal(
            <div
              ref={menu}
              className="model-menu menu-over"
              role="menu"
              aria-label={menuLabel}
              style={place}
              onKeyDown={onKeyDown}
            >
              {items(() => {
                close();
                button.current?.focus();
              })}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

export function MenuItem({
  onClick,
  title,
  danger,
  disabled,
  children,
}: {
  onClick: () => void;
  title?: string;
  danger?: boolean;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      className={`model-row${danger ? " danger" : ""}`}
      title={title}
      disabled={disabled}
      onClick={onClick}
    >
      {children}
    </button>
  );
}
