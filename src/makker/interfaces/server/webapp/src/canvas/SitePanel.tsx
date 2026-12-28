// A website in the side panel, in the desktop app: the user's to use, and the agent's
// (`use_page`). The app holds what is in it apart from Makker (desktop/src/main.js):
// it reaches nothing here, may ask for nothing, and forgets its sign-ins with the app.

import { useEffect, useRef, useState } from "react";

import { useSel } from "../context";
import { ChevronLeft, ChevronRight, PopoutIcon, RegenerateIcon } from "../icons";
import { sleep } from "../requests";
import { pageOpened, type OpenPage } from "./pages";
import type { PanelProps } from "./registry";

/** Electron's element for a page of its own (https://www.electronjs.org/docs/latest/api/webview-tag). */
type Webview = HTMLWebViewElement & {
  getURL(): string;
  getTitle(): string;
  loadURL(url: string): Promise<void>;
  isLoading(): boolean;
  canGoBack(): boolean;
  canGoForward(): boolean;
  goBack(): void;
  goForward(): void;
  reload(): void;
  executeJavaScript(code: string, userGesture?: boolean): Promise<unknown>;
  capturePage(): Promise<{
    isEmpty(): boolean;
    resize(size: { width: number }): { toDataURL(): string };
  }>;
};

const LOAD_MS = 15_000;
const EMPTY = "about:blank";

/** Wait for what it loads, but not for a page that never ends. */
async function loaded(webview: Webview): Promise<void> {
  await sleep(100); // a press may only be about to load something
  for (const until = Date.now() + LOAD_MS; webview.isLoading() && Date.now() < until; ) await sleep(50);
}

/** The address a user means by what they typed. */
export function asAddress(typed: string): string {
  const text = typed.trim();
  if (/^https?:\/\//i.test(text)) return text;
  return (/^(localhost|[\d.]+|\[.*\])(:\d+)?(\/|$)/i.test(text) ? "http://" : "https://") + text;
}

/** The website as the agent uses it. */
function sitePage(webview: Webview, reported: string[]): OpenPage {
  return {
    evaluate: async (code) => {
      // A page that goes elsewhere takes the script's answer with it.
      let left = false;
      let leave = () => {};
      const gone = new Promise<object>((resolve) => (leave = () => resolve((left = true) && {})));
      webview.addEventListener("did-navigate", leave);
      try {
        return await Promise.race([webview.executeJavaScript(code, true), gone]);
      } catch (e) {
        await loaded(webview);
        if (left) return {};
        throw e;
      } finally {
        await loaded(webview);
        webview.removeEventListener("did-navigate", leave);
      }
    },
    picture: async () => {
      const picture = await webview.capturePage();
      if (picture.isEmpty()) throw new Error("it is not on the screen");
      // As large as the page's hand takes it to be, whatever the screen's pixels.
      const { clientWidth, clientHeight } = webview;
      const shrink = Math.min(1, 1024 / Math.max(clientWidth, clientHeight));
      return picture.resize({ width: Math.round(clientWidth * shrink) }).toDataURL();
    },
    reported: () => reported.splice(0),
    at: () => webview.getURL(),
  };
}

export function SitePanel({ view, active, onLoaded }: PanelProps) {
  const ref = useRef<Webview>(null);
  const [start] = useState(view.url || EMPTY);
  const shown = useRef(view.url);
  const go = useRef((_url: string) => {});
  const siteAt = useSel((s) => s.siteAt);
  const [address, setAddress] = useState(view.url);
  const [failed, setFailed] = useState<string | null>(null);
  const [ways, setWays] = useState({ back: false, forward: false });
  const latest = useRef({ url: view.url, onLoaded });
  latest.current = { url: view.url, onLoaded };

  useEffect(() => {
    const webview = ref.current!;
    const reported: string[] = [];
    const page = sitePage(webview, reported);
    let close = () => {};
    let opened: string | undefined;
    const open = () => {
      const { url } = latest.current;
      if (opened === url) return; // where it goes from there, it is the same page to use
      close();
      close = pageOpened(view.id, (opened = url), page);
    };
    const moved = () => {
      const at = webview.getURL();
      setAddress(at === EMPTY ? "" : at);
      setWays({ back: webview.canGoBack(), forward: webview.canGoForward() });
      siteAt(view.id, at, webview.getTitle());
    };
    const listeners: Record<string, (event: Event) => void> = {
      "did-start-loading": () => setFailed(null),
      "did-stop-loading": () => {
        moved();
        latest.current.onLoaded();
        open();
      },
      "did-navigate-in-page": moved,
      "page-title-updated": moved,
      "did-fail-load": (event) => {
        const { isMainFrame, errorCode, errorDescription } = event as Event & Record<string, unknown>;
        if (!isMainFrame || errorCode === -3) return; // given up for the next one
        reported.push(`it could not be loaded: ${errorDescription}`);
        setFailed(String(errorDescription));
      },
      "console-message": (event) => {
        const { level, message } = event as Event & Record<string, unknown>;
        if ((level === 3 || level === "error") && reported.length < 5) reported.push(String(message).slice(0, 300));
      },
    };
    for (const [name, listener] of Object.entries(listeners)) webview.addEventListener(name, listener);
    // Another address of the site is asked for; it may be there already.
    go.current = (url) => (url === webview.getURL() ? open() : void webview.loadURL(url).catch(() => {}));
    return () => {
      close();
      for (const [name, listener] of Object.entries(listeners)) webview.removeEventListener(name, listener);
    };
  }, [view.id]);

  useEffect(() => {
    if (view.url !== shown.current) go.current(view.url);
    shown.current = view.url;
  }, [view.url]);

  const button = (title: string, icon: React.ReactNode, does: (webview: Webview) => void, disabled = false) => (
    <button
      type="button"
      className="icon-btn"
      title={title}
      disabled={disabled}
      onClick={() => ref.current && does(ref.current)}
    >
      {icon}
    </button>
  );
  return (
    <div className={`canvas-stage site${active ? " active" : ""}`}>
      <form
        className="site-bar"
        onSubmit={(e) => {
          e.preventDefault();
          if (address.trim()) ref.current?.loadURL(asAddress(address)).catch(() => {}); // the panel says so
          (document.activeElement as HTMLElement).blur();
        }}
      >
        {button("Back", <ChevronLeft />, (webview) => webview.goBack(), !ways.back)}
        {button("Forward", <ChevronRight />, (webview) => webview.goForward(), !ways.forward)}
        {button("Reload", <RegenerateIcon />, (webview) => webview.reload())}
        <input
          aria-label="Address"
          placeholder="Address"
          value={address}
          spellCheck={false}
          autoFocus={!view.url}
          onChange={(e) => setAddress(e.target.value)}
          onFocus={(e) => e.target.select()}
        />
        {button("Open in your browser", <PopoutIcon />, () => window.open(asAddress(address)), !address)}
      </form>
      <div className="site-page">
        {/* A window it opens is opened here instead, by the app. */}
        <webview ref={ref} src={start} partition="sites" allowpopups={"true" as never} />
        {failed ? (
          <div className="canvas-empty">
            <span>
              {address} could not be loaded ({failed}).
            </span>
          </div>
        ) : null}
      </div>
    </div>
  );
}
