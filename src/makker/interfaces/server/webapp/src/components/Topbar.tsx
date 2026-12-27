// The top bar: the name, what the session works with (its plugins, which a
// click changes), the status line while a session starts, what a REPL is at that
// gets ready, and a "Views" button to reopen the canvas after it was closed.

import type { PluginInfo } from "../api";
import { useController, useSel } from "../context";
import { CheckIcon, ViewsIcon } from "../icons";
import { gettingReady, setupStep } from "../repl";
import { MenuButton, MenuItem } from "./Menu";
import { changeNote, changeTip } from "./Plugins";

// More plugins than this are counted, not named.
const NAMED = 3;

export function Topbar() {
  const welcome = useSel((s) => s.welcome);
  const meta = useSel((s) => s.meta);
  const setup = useSel((s) => gettingReady(s.setups));
  const openRepl = useSel((s) => s.openRepl);
  const viewCount = useSel((s) => s.viewOrder.length);
  const canvasOpen = useSel((s) => s.canvasOpen);
  const activeView = useSel((s) => s.activeView);
  const openView = useSel((s) => s.openView);

  const branding = useSel((s) => s.branding);
  const named = branding?.display_name || welcome?.display_name;
  const showViews = viewCount > 0 && !canvasOpen;
  const plugins = useSel((s) => s.plugins);

  return (
    <header className="topbar">
      <span className="brand">
        <span className="brand-mark" aria-hidden="true" /> Makker
      </span>
      {/* An application's own name stands alone. Until the session's list is
          read, what the project's list names stands in for it. */}
      {plugins && !branding?.display_name ? (
        <>
          <span className="brand-rule" aria-hidden="true" />
          <WorksWith plugins={plugins.plugins} />
        </>
      ) : named ? (
        <>
          <span className="brand-rule" aria-hidden="true" />
          <span className="works-with">{named}</span>
        </>
      ) : null}
      <div className="meta">{meta}</div>
      <div className="actions">
        {setup ? (
          <button
            className="getting-ready"
            title={`Show how ${setup.name} gets ready`}
            onClick={() => openRepl(setup.name)}
          >
            {setupStep(setup)}
          </button>
        ) : null}
        {showViews ? (
          <button className="ghost views-btn" onClick={() => activeView && openView(activeView)}>
            <ViewsIcon /> Views <span className="count">{viewCount}</span>
          </button>
        ) : null}
      </div>
    </header>
  );
}

/** What the session works with, as words after the name. A click lists what
 *  there is, each turned on or off for this session at once. */
function WorksWith({ plugins }: { plugins: PluginInfo[] }) {
  const controller = useController();
  // One change at a time: its row says so, and the others wait for it.
  const changing = useSel((s) => s.pluginChanging);
  // Said by where the change goes: the list shows a plugin on before it is done.
  const was = !useSel((s) => s.pluginChangeOn);
  const slow = useSel((s) => s.pluginChangeSlow);
  const on = plugins.filter((p) => p.on).map((p) => p.label);
  const more = on.length > NAMED ? ` +${on.length - NAMED}` : "";
  // A change under way names itself on the button, the menu closed or open.
  const moving = plugins.find((p) => p.name === changing);
  // A refusal is said in the conversation.
  const change = (plugin: PluginInfo) => void controller.setup.changePlugin(plugin.name, !plugin.on);
  return (
    <MenuButton
      className="works-with"
      label="What this session works with"
      menuLabel="Plugins"
      align="left"
      items={(close) => (
        <>
          {plugins.map((p) => (
            <MenuItem
              key={p.name}
              title={(changing === p.name && changeTip(was, slow)) || p.description}
              disabled={changing !== null}
              onClick={() => change(p)}
            >
              <span className="model-check">{p.on ? <CheckIcon /> : null}</span>
              <span className="model-name">{p.label}</span>
              {changing === p.name ? (
                <span className="model-detail">{changeNote(was, slow)}</span>
              ) : null}
            </MenuItem>
          ))}
          <MenuItem
            onClick={() => {
              close();
              controller.setup.openPlugins();
            }}
          >
            <span className="model-check" />
            Manage plugins…
          </MenuItem>
        </>
      )}
    >
      {moving
        ? changeNote(was, slow, moving.label)
        : on.length
          ? on.slice(0, NAMED).join(" · ") + more
          : "Add plugins"}
    </MenuButton>
  );
}
