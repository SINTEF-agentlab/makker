// A box that shows what grows at its end: a chat, a REPL, the output of a call.

import { useEffect, useLayoutEffect, useRef } from "react";

/** Keeps a scroller at its bottom as `content` or its own height changes, unless the
 *  user has scrolled up to read, further than `near` pixels. `stick` says whether it
 *  follows, at first `follow`. Without `on` it is left alone. */
export function useFollow<Box extends HTMLElement = HTMLDivElement>(
  content: unknown[],
  { follow = true, on = true, near = 120 } = {},
) {
  const scroller = useRef<Box>(null);
  const stick = useRef(follow);
  const onScroll = () => {
    const el = scroller.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < near;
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
