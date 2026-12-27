// The app shell: creates the store + controller, runs startup once, and lays out
// the panes (sidebar · conversation · overview · canvas). Drag-a-file anywhere
// over the conversation uploads it into the session.

import { useEffect, useMemo, useRef, useState } from "react";

import { ApiKeys } from "./components/ApiKeys";
import { MoreModels } from "./components/Models";
import { McpServers } from "./components/McpServers";
import { PictureViewer } from "./components/Pictures";
import { Plugins } from "./components/Plugins";
import { Skills } from "./components/Skills";
import { Canvas } from "./components/Canvas";
import { Composer } from "./components/Composer";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { PanelToggle, SessionPanel } from "./components/SessionPanel";
import { Settings } from "./components/Settings";
import { Sidebar } from "./components/Sidebar";
import { SidebarGrip } from "./components/SidebarGrip";
import { Thread } from "./components/Thread";
import { Topbar } from "./components/Topbar";
import { UpdateDialog } from "./components/UpdateDialog";
import { Controller } from "./controller";
import { SessionProvider, useController, useSel } from "./context";
import { desktop } from "./desktop";
import { installDebug } from "./debug";
import { SidebarIcon } from "./icons";
import { fitToKeyboard, useNarrow } from "./screen";
import { readStored, writeStored } from "./storage";
import { createSessionStore } from "./store";

// Mirrors layout.css: the least the chat keeps beside the overview, and the
// overview's width (in rem).
const CHAT_MIN = 320;
const OVERVIEW_REM = 18;

/** Whether the chat keeps its room beside the overview, in the workspace as it
 *  is: what lies in the row besides them takes its width, a side panel the
 *  least it can be narrowed to. */
function overviewFits(main: HTMLElement): boolean {
  const workspace = main.parentElement;
  if (!workspace) return true;
  let room = workspace.clientWidth;
  for (const el of Array.from(workspace.children)) {
    if (el === main) continue;
    const style = getComputedStyle(el);
    if (style.display === "none" || style.position === "absolute" || style.position === "fixed") continue;
    room -= el.classList.contains("canvas") ? parseFloat(style.minWidth) || 0 : el.getBoundingClientRect().width;
  }
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  return room >= CHAT_MIN + OVERVIEW_REM * rem;
}

function ReconnectingBar() {
  const reconnecting = useSel((s) => s.reconnecting);
  if (!reconnecting) return null;
  return (
    <div className="reconnecting" role="status">
      <span className="spinner" /> Reconnecting…
    </div>
  );
}

/** On a narrow screen the sidebar and the overview lie over the chat, one at a
 *  time: what is behind them is dimmed, and a tap there closes them. */
function Scrim({ sidebar, closeSidebar }: { sidebar: boolean; closeSidebar: () => void }) {
  const controller = useController();
  const overview = useSel((s) => s.panelOpen && s.panelOver);
  // A row of the overview that opens a view leads to it.
  const view = useSel((s) => (s.canvasOpen ? s.activeView : null));
  useEffect(() => {
    if (view && overview) controller.overview.setPanel(false);
    // Only when a view opens, not when the overview does.
  }, [view]);
  if (!sidebar && !overview) return null;
  return (
    <div
      className="scrim"
      onClick={() => {
        closeSidebar();
        if (overview) controller.overview.setPanel(false);
      }}
    />
  );
}

export function App() {
  const ctx = useMemo(() => {
    const store = createSessionStore();
    return { store, controller: new Controller(store) };
  }, []);

  const started = useRef(false);
  useEffect(() => {
    if (started.current) return; // guard against a double-invoke in dev
    started.current = true;
    installDebug(ctx.store, ctx.controller);
    void ctx.controller.init();
    desktop()?.onSite?.((url) => ctx.store.getState().openSite(url));
    return () => ctx.controller.transport.close();
  }, [ctx]);

  useEffect(fitToKeyboard, []);

  // Beside the chat the sidebar stays as it was left. Over it, on a narrow
  // screen, it is there to choose from and gone again.
  const narrow = useNarrow();
  const [folded, setFolded] = useState(() => readStored("local", "ja_sidebar") === "collapsed");
  const [over, setOver] = useState(false);
  const collapsed = narrow ? !over : folded;
  const toggleSidebar = () => {
    if (narrow) return setOver(!over);
    writeStored("local", "ja_sidebar", folded ? "open" : "collapsed");
    setFolded(!folded);
  };
  const closeOver = () => setOver(false);

  const [dropping, setDropping] = useState(false);
  const dragDepth = useRef(0);

  // The room beside the chat changes with the window, the sidebar and the canvas.
  const main = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = main.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() => ctx.controller.overview.fitPanel(overviewFits(el)));
    watch.observe(el);
    if (el.parentElement) watch.observe(el.parentElement);
    return () => watch.disconnect();
  }, [ctx]);

  return (
    <SessionProvider value={ctx}>
      <div className={`workspace${collapsed ? " sidebar-closed" : ""}`}>
        <div className="window-bar" />
        {/* Outside both panes, so it stays put whether the sidebar is open or not. */}
        <button
          className={`icon-btn sidebar-toggle${collapsed ? "" : " on"}`}
          title={collapsed ? "Show chats" : "Hide chats"}
          aria-label="Toggle sidebar"
          aria-expanded={!collapsed}
          onClick={toggleSidebar}
        >
          <SidebarIcon />
        </button>
        <Sidebar collapsed={collapsed} onLeave={closeOver} />
        {!collapsed && <SidebarGrip />}
        <div className="main" ref={main}>
          <PanelToggle />
          <div
            className={`app${dropping ? " dropping" : ""}`}
            onDragEnter={(e) => {
              if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) {
                dragDepth.current++;
                setDropping(true);
              }
            }}
            onDragOver={(e) => {
              if (dropping) e.preventDefault();
            }}
            onDragLeave={() => {
              if (--dragDepth.current <= 0) {
                dragDepth.current = 0;
                setDropping(false);
              }
            }}
            onDrop={(e) => {
              e.preventDefault();
              dragDepth.current = 0;
              setDropping(false);
              for (const f of Array.from(e.dataTransfer.files)) void ctx.controller.upload(f);
            }}
          >
            <Topbar />
            <ReconnectingBar />
            <Thread />
            <Composer />
          </div>
          <SessionPanel />
        </div>
        {narrow ? <Scrim sidebar={over} closeSidebar={closeOver} /> : null}
        <ErrorBoundary what="panel">
          <Canvas />
        </ErrorBoundary>
        <PictureViewer />
        <Skills />
        <Plugins />
        <McpServers />
        <Settings />
        <MoreModels />
        <UpdateDialog />
        {/* Last, so that it lies over the dialog whose change asks for a key. */}
        <ApiKeys />
      </div>
    </SessionProvider>
  );
}
