// The grip on the sidebar's right edge: drag it, or use the arrow keys on it, to
// set how wide the sidebar is. The width is a CSS variable, kept across reloads;
// a double click (or Enter) puts it back.

import { useEffect, useState } from "react";

import { useController } from "../context";
import { readStored, writeStored } from "../storage";

export const SIDEBAR_W_KEY = "makker.sidebar-w";
const SIDEBAR_W = { min: 200, max: 480, initial: 256 };
const STEP = 16;

const clampSidebar = (px: number) =>
  Math.round(Math.min(Math.max(px, SIDEBAR_W.min), SIDEBAR_W.max));

function storedWidth(): number {
  const saved = Number(readStored("local", SIDEBAR_W_KEY));
  return Number.isFinite(saved) && saved > 0 ? clampSidebar(saved) : SIDEBAR_W.initial;
}

const apply = (px: number) =>
  document.documentElement.style.setProperty("--sidebar-w", `${px}px`);

export function SidebarGrip() {
  const controller = useController();
  const [width, setWidth] = useState(storedWidth);
  useEffect(() => apply(width), [width]);

  const keep = (px: number) => {
    const next = clampSidebar(px);
    setWidth(next);
    writeStored("local", SIDEBAR_W_KEY, next === SIDEBAR_W.initial ? null : String(next));
    // The conversation and the canvas share what the sidebar leaves.
    controller.plots.sendCanvasHint();
  };

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const grip = e.currentTarget;
    // As for the canvas grip: capture, so a frame under the pointer cannot take the drag.
    grip.setPointerCapture(e.pointerId);
    grip.classList.add("dragging");
    document.body.classList.add("sidebar-resizing");
    let px = width;
    const move = (ev: PointerEvent) => {
      px = clampSidebar(ev.clientX);
      apply(px);
    };
    const up = () => {
      grip.classList.remove("dragging");
      document.body.classList.remove("sidebar-resizing");
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", up);
      grip.removeEventListener("pointercancel", up);
      keep(px);
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", up);
    grip.addEventListener("pointercancel", up);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const to: Record<string, number> = {
      ArrowLeft: width - STEP,
      ArrowRight: width + STEP,
      Home: SIDEBAR_W.min,
      End: SIDEBAR_W.max,
      Enter: SIDEBAR_W.initial,
    };
    if (!(e.key in to)) return;
    e.preventDefault();
    keep(to[e.key]);
  };

  return (
    <div
      className="sidebar-grip"
      role="separator"
      aria-orientation="vertical"
      aria-label="Sidebar width"
      aria-valuemin={SIDEBAR_W.min}
      aria-valuemax={SIDEBAR_W.max}
      aria-valuenow={width}
      tabIndex={0}
      title="Drag to resize"
      onPointerDown={onPointerDown}
      onDoubleClick={() => keep(SIDEBAR_W.initial)}
      onKeyDown={onKeyDown}
    />
  );
}
