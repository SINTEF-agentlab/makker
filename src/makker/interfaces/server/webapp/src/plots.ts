// What the canvas asks of the session's plots: a window of their own, a new run of
// their code, and a figure of the panel's size.

import type { StoreApi } from "zustand/vanilla";

import { stageSize } from "./canvas/stageSize";
import type { SessionStore } from "./store";
import type { Transport } from "./transport";

/** Fill the synchronous placeholder shown while a live plot is replayed.
 *
 * Plot titles can originate in model-produced artifact metadata. Keep them in
 * DOM text properties rather than interpolating them into HTML, so a title is
 * always a title and can never become markup in the app's origin. */
export function preparePopoutDocument(doc: Document, title: string): void {
  doc.title = title;
  doc.body.style.cssText =
    "margin:0;display:grid;place-items:center;height:100vh;font:14px system-ui;color:#556";
  doc.body.textContent = "Preparing an independent view…";
}

export class Plots {
  // Popup windows waiting for their `popout_ready` answer, per plot record (a
  // popup must be opened synchronously in the click to beat popup blockers, so
  // it exists before the server has replayed the figure).
  private pendingPopouts = new Map<string, Window[]>();
  // The last stage size each view asked a refit for, so a request whose answer
  // could not match it exactly (the squash floor held the width) is not re-sent
  // forever for the same stage. A new stage size makes a new key.
  private sentRefits = new Map<string, string>();

  constructor(
    private store: StoreApi<SessionStore>,
    private transport: Transport,
    // Whether the session can be told something now; says so when it cannot.
    private connected: () => boolean,
  ) {
    // Keep the server's canvas-size hint fresh across window resizes, so a plot
    // made mid-turn is shaped for the panel as it is now, not as it was when
    // the turn started. Debounced: only the settled size matters. The listener
    // lives as long as the page does.
    let resizeTimer: ReturnType<typeof setTimeout> | undefined;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => this.sendCanvasHint(), 400);
    });
  }

  private get s() {
    return this.store.getState();
  }

  /** Pop a view into its own window. A live plot with recorded code gets an
   *  independent replayed figure (a live figure supports exactly one frame, so
   *  the popup must never load the inline view's own route); anything else
   *  opens its URL directly. */
  popout(viewId: string): void {
    const view = this.s.views[viewId];
    if (!view) return;
    if (!(view.kind === "plot" && view.live && view.record) || !this.transport.isOpen()) {
      window.open(view.url, "_blank", "noopener");
      return;
    }
    // Size the window for the figure's own shape, capped to the screen.
    const w = Math.min(view.width || 1200, (window.screen?.availWidth ?? 1600) - 60);
    const h = Math.min((view.height || 800) + 30, (window.screen?.availHeight ?? 1000) - 60);
    const popup = window.open("about:blank", "_blank", `width=${w},height=${h}`);
    if (!popup) {
      this.s.addSysNote("The popout window was blocked; allow popups for this site.", "warn");
      return;
    }
    preparePopoutDocument(popup.document, view.title);
    const queue = this.pendingPopouts.get(view.record) ?? [];
    queue.push(popup);
    this.pendingPopouts.set(view.record, queue);
    // The replay re-fits the figure to the window the browser actually gave us
    // (the requested size is a wish; the measured viewport is the fact).
    const inner = popup.innerWidth >= 100 && popup.innerHeight >= 100;
    this.transport.send({
      type: "replot",
      record: view.record,
      target: "popout",
      width: inner ? popup.innerWidth : w,
      height: inner ? popup.innerHeight : h,
    });
  }

  /** The server's answer to a popout replay: navigate the waiting popup to its
   *  independent live view (and release the figure when the window closes), or
   *  say why there is none. */
  resolvePopout(record: string, url: string | null, error: string | null): void {
    const queue = this.pendingPopouts.get(record);
    const popup = queue?.shift();
    if (queue && queue.length === 0) this.pendingPopouts.delete(record);
    if (!popup || popup.closed) return;
    if (!url) {
      popup.document.body.textContent = error || "The plot could not be replayed.";
      return;
    }
    popup.location.href = url;
    // The popup carries no script of ours (it hosts the served figure page), so
    // the opener polls for its close and tells the server to release the route.
    const timer = setInterval(() => {
      if (!popup.closed) return;
      clearInterval(timer);
      this.transport.send({ type: "popout_closed", url });
    }, 1000);
  }

  /** Re-run a dead view's recorded code so it comes back live, in place, and
   *  re-fitted: a fresh panel-size hint rides ahead on the same socket, and the
   *  server fits the replay to it exactly as it fits a new plot (full-size text
   *  at the panel's size, width floored against squashing a wide layout).
   *  Whether it began: a note in the chat says why it did not. */
  regenerate(viewId: string): boolean {
    const view = this.s.views[viewId];
    if (!view?.record) return false;
    if (this.s.busy) {
      this.s.addSysNote("Finish the current turn before regenerating a plot.", "warn");
      return false;
    }
    if (!this.connected()) return false;
    this.sendCanvasHint();
    this.transport.send({ type: "replot", record: view.record });
    this.s.beginWorking(); // the refreshed viz + turn_end (or an error) clears it
    return true;
  }

  /** A live view's stage and figure disagree on size: the panel grew, shrank,
   *  or changed shape: have the kernel re-fit the figure, in place. The
   *  reliable direction, since a kernel-side resize pushes the new layout through
   *  Bonito to the frame, while the served page noticing its own frame change
   *  is not dependable. The answer (`refit_done`) carries the real size to
   *  stage. Sent even mid-turn: the server queues the resize behind the
   *  kernel's current eval and it lands the moment the kernel frees. */
  refitView(viewId: string, width: number, height: number): void {
    const view = this.s.views[viewId];
    if (!view?.record || !view.live) return;
    const key = `${width}x${height}`;
    if (this.sentRefits.get(viewId) === key) return;
    if (!this.transport.send({ type: "refit", record: view.record, width, height })) return;
    this.sentRefits.set(viewId, key);
  }

  /** Tell the server how big the plot stage is (or will be), so a new figure
   *  is shaped for the panel it lands in. Sent with every prompt and after a
   *  window resize settles. Cheap, and only ever a hint. */
  sendCanvasHint(): void {
    const { width, height } = stageSize();
    if (width < 100 || height < 100) return;
    // `send` buffers while the socket is still connecting and answers false
    // with no socket at all; either way a missed hint is only a hint.
    this.transport.send({
      type: "ui_event",
      payload: { kind: "canvas_size", width, height },
    });
  }
}
