// The canvas renderer registry: the extension seam. A pinned view has a `kind`
// ("plot", "report", "image", …); the canvas looks up a panel component for that
// kind and mounts it. Built-in kinds render in an <iframe> (live/HTML views) or an
// <img> (static images, and a resumed plot's poster). A plugin adds a new
// surface — e.g. a MapLibre map to place geothermal wells — by calling
// `registerPanel("map", MapPanel)`; no change to the canvas core is needed.

import { useEffect, useRef, useState } from "react";

import { ReplPanel } from "../components/Repl";
import { SubagentPanel } from "../components/Subagent";
import { CodeBlock } from "../components/messages";
import { useSel } from "../context";
import { decoded } from "../format";
import { languageOf } from "../highlight";
import { Markdown } from "../markdown";
import type { View, ViewMode } from "../store";
import { FilesPanel } from "./files";
import { framePool } from "./framePool";
import { framePage, pageOpened, withFrameScript } from "./pages";
import { SitePanel } from "./SitePanel";

export interface PanelProps {
  view: View;
  active: boolean;
  /** Changes when the view should reload (a same-slot refresh, or "back"). */
  reloadToken: number;
  /** Call when the panel's content has finished loading (clears the spinner). */
  onLoaded: () => void;
}

export type Panel = (props: PanelProps) => React.ReactElement | null;

const registry: Record<string, Panel> = {};

export function registerPanel(kind: string, panel: Panel): void {
  registry[kind] = panel;
}

/** A view renders as an image when it is a true image OR its URL points at one —
 *  on resume a live plot falls back to its PNG poster, which must not sit in an
 *  iframe (that shows the browser's bare, mis-sized image viewer). */
export function isImageView(view: View): boolean {
  return view.kind === "image" || /\.(png|jpe?g|gif|svg|webp|bmp)(?:[?#]|$)/i.test(view.url || "");
}

const FILM = /\.(mp4|webm)$/i;

/** The file an address serves: the path a session's `?path=` names, else the address. */
function servedPath(url: string): string {
  const named = /[?&]path=([^&]*)/.exec(url)?.[1];
  return named === undefined ? url.split(/[?#]/)[0] : decoded(named);
}

/** The file a view shows, by the path the session knows it by: of a live figure, its
 *  still. Null for a view of something else. */
export function fileOf(view: View): string | null {
  if (view.file) return view.file;
  const url = (view.live ? view.poster : view.url) ?? "";
  const kept = /\/sessions\/[^/]+\/(artifacts\/[^?#]+)/.exec(url)?.[1];
  if (kept) return decoded(kept);
  return /\/sessions\/[^/]+\/(file|picture)\?/.test(url) ? servedPath(url) : null;
}

function withToken(url: string, token: number): string {
  if (token <= 0) return url;
  return url + (url.includes("?") ? "&" : "?") + "_=" + token;
}

export function ImagePanel({ view, active, reloadToken, onLoaded }: PanelProps) {
  // An image the browser has already decoded fires `load` as soon as `src` is set,
  // possibly before React attaches `onLoad`, so the canvas loader (which clears
  // only from this panel) needs a second route: check `complete` after mount. It
  // can only ever clear a loader for content the browser has finished, so an image
  // still arriving is untouched and reports through `onLoad` as before.
  //
  // The check belongs in an effect keyed on the src, so it runs once per image.
  // Reporting a load re-renders the canvas, so a check that ran on every render
  // (as a ref callback does, being reattached on each commit) would never settle.
  const img = useRef<HTMLImageElement | null>(null);
  const report = useRef(onLoaded);
  report.current = onLoaded;
  const src = withToken(view.url, reloadToken);
  useEffect(() => {
    if (img.current?.complete) report.current();
  }, [src]);
  // A film a reply links is opened here as a picture is, and plays.
  if (FILM.test(servedPath(view.url))) {
    return (
      <video
        className={active ? "active" : ""}
        src={src}
        controls
        preload="metadata"
        onLoadedMetadata={onLoaded}
        onError={onLoaded}
      />
    );
  }
  return (
    <img
      className={active ? "active" : ""}
      ref={img}
      src={src}
      alt={view.title}
      onLoad={onLoaded}
      onError={onLoaded}
    />
  );
}

// A fresh live plot's Bonito route can take a couple of seconds to start
// answering (the Julia kernel only pumps its event loop once something else
// runs it). That doesn't show up as an iframe `error` event: a failed
// navigation (refused/unreachable) still fires `load` (the browser loads its
// own error page as the frame's "content"), and browsers don't fire `error`
// for iframe navigation failures at all. So detect readiness by pinging the
// URL directly and retrying with backoff, instead of mounting the iframe and
// hoping a DOM event tells us it failed.
const LIVE_RETRY_DELAYS_MS = [400, 800, 1200, 2000, 3000];

function useLiveReady(url: string, enabled: boolean, resetKey: number): boolean {
  const [ready, setReady] = useState(!enabled);
  useEffect(() => {
    if (!enabled) {
      setReady(true);
      return;
    }
    setReady(false);
    let cancelled = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tryOnce = () => {
      fetch(url, { method: "HEAD", cache: "no-store" })
        .then((response) => {
          if (!response.ok) throw new Error(`plot server returned ${response.status}`);
          if (!cancelled) setReady(true);
        })
        .catch(() => {
          if (cancelled) return;
          if (attempt < LIVE_RETRY_DELAYS_MS.length) {
            const delay = LIVE_RETRY_DELAYS_MS[attempt];
            attempt += 1;
            timer = setTimeout(tryOnce, delay);
          } else {
            setReady(true); // give up; mount anyway so the loader clears
          }
        });
    };
    tryOnce();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [url, enabled, resetKey]);
  return ready;
}

/** How far "fill" squeezes a figure, as a share of the size it was made at. The
 *  reservoir explorer, made 1600 wide, keeps its controls apart down to 800. */
const FILL_FLOOR = 0.5;

/** The stage rectangle for a figure of design size ``w x h`` in a ``bw x bh``
 *  panel. "scale" fits the figure at its own layout, shrunk as needed (never
 *  upscaled: a canvas grown by CSS blurs) and centered; "fill" hands the figure
 *  the whole panel to reflow into, shrunk where the panel is under half its
 *  size: controls do not shrink with a figure, and would run off it. A stage
 *  grown past a *live* figure is not handled here but by a kernel-side re-fit
 *  (see the refit effect below), which resizes the served figure itself, and this
 *  geometry then sees matching sizes. */
export function stageGeometry(
  mode: ViewMode,
  w: number,
  h: number,
  bw: number,
  bh: number,
): { left: number; top: number; width: number; height: number; scale: number } {
  if (bw <= 0 || bh <= 0 || w <= 0 || h <= 0) {
    return { left: 0, top: 0, width: bw, height: bh, scale: 1 };
  }
  if (mode === "fill") {
    const scale = Math.min(bw / (w * FILL_FLOOR), bh / (h * FILL_FLOOR), 1);
    return { left: 0, top: 0, width: bw, height: bh, scale };
  }
  const scale = Math.min(bw / w, bh / h, 1);
  const width = Math.round(w * scale);
  const height = Math.round(h * scale);
  return {
    left: Math.round((bw - width) / 2),
    top: Math.round((bh - height) / 2),
    width,
    height,
    scale,
  };
}

export interface StagedFrameProps {
  url: string;
  title: string;
  /** The figure's design pixel size; without it the frame just fills. */
  width?: number | null;
  height?: number | null;
  /** The size its code made it at, where that is known to differ. */
  authored?: [number, number] | null;
  mode: ViewMode;
  active: boolean;
  /** Cache-busting token appended to the URL (a same-slot refresh). */
  token: number;
  /** Probe the URL before mounting (live routes take seconds to answer). */
  probe: boolean;
  /** Hold ms after `load` before reporting loaded (WebGL reflow flash). */
  hold: number;
  /** Put the frame on white instead of the theme colour, for a document
   *  whose page is a centered column with transparent margins, so the frame is
   *  the paper it sits on. Figures want the theme colour: their page is fully
   *  transparent, so the frame is what shows while a resize clears the canvas
   *  (see layout.css) and white there flashes on every re-fit. */
  paper?: boolean;
  onLoaded: () => void;
  /** Called (debounced) when the stage and the figure disagree on size (the
   *  panel grew, shrank, or changed shape) with the stage's settled size; the
   *  caller re-fits the live figure for it. */
  onMismatch?: (width: number, height: number) => void;
}

/** One figure frame inside its stage: the sizing core shared by static plot
 *  views and the pooled live frames. In "scale" mode the frame's inner viewport
 *  is the figure's own design size and a CSS transform shrinks it to fit — the
 *  served layout never reflows, so a panel resize only changes the transform.
 *  In "fill" the figure reflows to the whole stage. */
export function StagedFrame({
  url,
  title,
  width,
  height,
  authored,
  mode,
  active,
  token,
  probe,
  hold,
  paper,
  onLoaded,
  onMismatch,
}: StagedFrameProps) {
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  // Clear a pending hold-timer if the panel unmounts first (tab/canvas closed),
  // so a stale onLoaded can't fire against a view that is already gone.
  useEffect(() => () => clearTimeout(timer.current), []);
  const ready = useLiveReady(url, probe, token);

  // The stage's own size, tracked while visible (hidden it measures 0x0, so the
  // activation re-measure is what sizes a tab the user switches to).
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    // A hidden stage measures 0x0, so keep the last real size instead of
    // adopting it. The frame's geometry follows this box, and collapsing a
    // hidden frame to zero is not cosmetic: the served figure tracks its
    // parent's size, so a zeroed frame resizes the live figure itself while
    // its canvas is throttled, which is how a tab switched away during
    // resizes came back torn (axes moved, plot primitives stale).
    const measure = () => {
      if (el.clientWidth > 0 && el.clientHeight > 0) {
        setBox({ w: el.clientWidth, h: el.clientHeight });
      }
    };
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    measure();
    return () => ro.disconnect();
  }, [active, ready]);

  // A one-frame height nudge after load in fill mode: the served figure applies
  // its parent's width on mount but not always its height, and its own observer
  // only fires on a later resize — so cause one.
  const [nudge, setNudge] = useState(0);
  const sized = !!width && !!height;

  // A kernel re-fit re-lays the figure out, which lands as a second, visibly
  // later update after the instant CSS scale, so it must earn that jump: only
  // when the scaled figure leaves a good share of the panel unused (a shape
  // mismatch or real growth) is a re-fit requested, after the size settles. A
  // view already covering most of its panel is left exactly as it is, and the
  // one re-fit that fires converges to the server rule's optimum in a single
  // step (a full panel, or a gentle letterbox at the distortion bound, the
  // stage-size dedupe in refitView keeps that from re-firing forever).
  useEffect(() => {
    if (!onMismatch || !sized || !active || mode !== "scale") return;
    if (box.w < 100 || box.h < 100) return;
    const scale = Math.min(box.w / width!, box.h / height!, 1);
    const coverage = (width! * scale * (height! * scale)) / (box.w * box.h);
    if (coverage >= 0.75) return;
    const t = setTimeout(() => onMismatch(box.w, box.h), 1000);
    return () => clearTimeout(t);
  }, [onMismatch, sized, active, mode, box.w, box.h, width, height]);

  const handleLoad = () => {
    if (hold) timer.current = setTimeout(onLoaded, hold);
    else onLoaded();
    if (mode === "fill" && probe) {
      setNudge(1);
      setTimeout(() => setNudge(0), 80);
    }
  };

  // Never first-mount a frame hidden: the served figure measures its parent on
  // mount, and a hidden frame measures zero. Once shown it stays mounted, so tab
  // switches keep the frame's connection and camera.
  const wasActive = useRef(false);
  if (active) wasActive.current = true;
  if (!ready) return null; // keep the canvas's own loading spinner up while probing
  if (!active && !wasActive.current) return null;

  const design = mode === "fill" && authored ? authored : [width ?? 0, height ?? 0];
  const g = sized ? stageGeometry(mode, design[0], design[1], box.w, box.h) : null;
  // The frame's own viewport, which the transform shrinks to its place.
  const inner =
    g === null || g.scale >= 1
      ? null
      : mode === "scale"
        ? design
        : [Math.round(g.width / g.scale), Math.round(g.height / g.scale) - nudge];
  const frameStyle: React.CSSProperties =
    g && mode === "scale"
      ? { left: g.left, top: g.top, width: g.width, height: g.height }
      : { inset: 0, height: nudge ? `calc(100% - ${nudge}px)` : undefined };
  const src = withToken(url, token);
  return (
    <div ref={stageRef} className={`canvas-stage${active ? " active" : ""}`}>
      <div className={`stage-frame${paper ? " paper" : ""}`} style={frameStyle}>
        {/* A new address is a new frame. A frame whose page set itself apart
            (a CSP sandbox, as reports do) and is then pointed elsewhere stays
            blank: the browser never asks for the new page. */}
        <iframe
          key={src}
          title={title}
          loading="lazy"
          src={src}
          onLoad={handleLoad}
          onError={onLoaded}
          style={
            g && inner
              ? {
                  width: inner[0],
                  height: inner[1],
                  transform: `scale(${g.scale})`,
                  transformOrigin: "top left",
                }
              : undefined
          }
        />
      </div>
    </div>
  );
}

/** A file a reply names, shown as the rest of the app shows text: Markdown as a
 *  reply is, anything else as the code of a step is. */
export function FilePanel({ view, active, reloadToken, onLoaded }: PanelProps) {
  const sessionId = useSel((s) => s.sessionId);
  const openFile = useSel((s) => s.openFile);
  const [text, setText] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [source, setSource] = useState(false);
  const report = useRef(onLoaded);
  report.current = onLoaded;
  useEffect(() => {
    let gone = false;
    const show = (shown: string | null, wrong: string | null) => {
      if (gone) return;
      setText(shown);
      setProblem(wrong);
      report.current();
    };
    fetch(withToken(view.url, reloadToken))
      .then(async (reply) => {
        if (reply.ok) return show(await reply.text(), null);
        const said = await reply.json().catch(() => null);
        show(null, said?.detail || `The file could not be read (${reply.status}).`);
      })
      .catch(() => show(null, "The file could not be read."));
    return () => {
      gone = true;
    };
  }, [view.url, reloadToken]);
  if (!active) return null;
  if (problem !== null) {
    return (
      <div className="canvas-empty">
        <span>{problem}</span>
      </div>
    );
  }
  if (text === null) return null;
  const markdown = /\.(md|markdown)$/i.test(view.title);
  return (
    <div className="canvas-file">
      {markdown ? (
        <button className="ghost file-mode" onClick={() => setSource(!source)}>
          {source ? "Rendered" : "Source"}
        </button>
      ) : null}
      {markdown && !source ? (
        <Markdown text={text} sessionId={sessionId} onOpenFile={openFile} />
      ) : (
        <CodeBlock text={text} language={languageOf(view.title)} />
      )}
    </div>
  );
}

/** A page some program wrote, closed off: its scripts run, as a document of
 *  no origin that reaches neither this app nor the session, and its forms work but
 *  are sent nowhere. The page is read here and handed to the frame whole, so the
 *  frame itself asks the server for nothing. */
export function PagePanel({ view, active, reloadToken, onLoaded }: PanelProps) {
  const [html, setHtml] = useState<string | null>(null);
  // Counts the readings: each gets a frame of its own, so a page read again
  // loads again (and says so), also when its text is the same.
  const [reading, setReading] = useState(0);
  const [problem, setProblem] = useState(false);
  const report = useRef(onLoaded);
  report.current = onLoaded;
  const close = useRef<() => void>(undefined); // the page the agent can use
  useEffect(() => {
    let gone = false;
    fetch(withToken(view.url, reloadToken))
      .then((reply) => (reply.ok ? reply.text() : Promise.reject(new Error(String(reply.status)))))
      .then((text) => {
        if (gone) return;
        setHtml(withFrameScript(text));
        setReading((n) => n + 1);
        setProblem(false);
      })
      .catch(() => {
        if (gone) return;
        setProblem(true);
        report.current();
      });
    return () => {
      gone = true;
      close.current?.();
    };
  }, [view.url, reloadToken]);
  // As a figure's frame: first shown when its tab is, then kept, so the page
  // sizes itself to a real panel and keeps its state across a tab switch.
  const wasActive = useRef(false);
  if (active) wasActive.current = true;
  if (problem) {
    return active ? (
      <div className="canvas-empty">
        <span>{view.title} could not be read.</span>
      </div>
    ) : null;
  }
  if (html === null || !wasActive.current) return null;
  return (
    <div className={`canvas-stage${active ? " active" : ""}`}>
      <div className="stage-frame paper" style={{ inset: 0 }}>
        <iframe
          key={reading}
          title={view.title}
          sandbox="allow-scripts allow-forms"
          srcDoc={html}
          onLoad={(e) => {
            close.current?.();
            onLoaded();
            const page = framePage(e.currentTarget);
            // Where a link has led to another page, nothing answers.
            void page.evaluate("0").then(() => (close.current = pageOpened(view.id, view.url, page)));
          }}
        />
      </div>
    </div>
  );
}

/** A live view whose figure is gone and that has no poster to fall back on. */
export function ExpiredPanel({ view, active }: PanelProps) {
  if (!active) return null;
  return (
    <div className="canvas-empty">
      <span>
        {view.title} is no longer live.
        {view.record ? " Use the regenerate button above to re-run its code." : ""}
      </span>
    </div>
  );
}

export function IframePanel({ view, active, reloadToken, onLoaded }: PanelProps) {
  const sessionId = useSel((s) => s.sessionId);
  const downgradeView = useSel((s) => s.downgradeView);
  const live = !!view.live && view.kind === "plot";

  // A live figure supports exactly one frame ever, so its frame lives in the
  // pool (rendered by LiveFrames), which survives a session switch; this panel
  // only registers it. A frame released to stay under the pool cap downgrades
  // its view to the poster (when it is this session's view to downgrade).
  useEffect(() => {
    if (!live || !sessionId) return;
    const released = framePool.register({
      sessionId,
      viewId: view.id,
      url: view.url,
      title: view.title,
      width: view.width,
      height: view.height,
      authored: view.authored,
      nonce: view.nonce,
    });
    for (const f of released) {
      if (f.sessionId === sessionId) downgradeView(f.viewId);
    }
  }, [live, sessionId, view.id, view.url, view.title, view.width, view.height, view.authored, view.nonce, downgradeView]);

  if (live) return null;
  // A live WebGL figure reflows once right after `load` (WGLMakie sizes to its
  // parent only after mounting), so clearing the loader on `load` would flash a
  // mis-sized first frame; hold briefly for plots. Reports don't reflow.
  const sized = view.kind === "plot" && !!view.width && !!view.height;
  return (
    <StagedFrame
      url={view.url}
      title={view.title}
      width={view.width}
      height={view.height}
      authored={view.authored}
      mode={sized ? (view.mode ?? "scale") : "fill"}
      active={active}
      token={reloadToken}
      probe={view.kind === "plot"}
      hold={view.kind === "plot" ? 450 : 0}
      paper={view.kind !== "plot"}
      onLoaded={onLoaded}
    />
  );
}

export function panelFor(view: View): Panel {
  if (view.expired) return ExpiredPanel;
  if (isImageView(view)) return ImagePanel;
  if (view.kind === "file") return FilePanel;
  if (view.kind === "files") return FilesPanel;
  if (view.kind === "page") return PagePanel;
  if (view.kind === "site") return SitePanel;
  if (view.kind === "subagent") return SubagentPanel;
  if (view.kind === "repl") return ReplPanel;
  return registry[view.kind] ?? IframePanel;
}
