# Makker web UI

The browser UI that `makker` serves: a React + TypeScript app built with Vite. It
talks to the FastAPI server in `../` over REST and one WebSocket per session (the
wire protocol is `../protocol.py`, mirrored in `src/protocol.ts`).

## How it ships

The server serves the build in `../web_dist` (`app.py:_ui_dir`). Building the package
builds it (`hatch_build.py` at the repository root), so end users install with
`pip`/`uv` and never need Node. Git ignores it: in a checkout, build it yourself, and
again after a change in `src/`.

```sh
npm ci             # first time, and when package-lock.json changed
npm run build      # tsc typecheck + vite build -> ../web_dist
```

## Develop

Use Node 22.22.2+, 24.15.0+, or 26+ for the current build and test dependencies.

```sh
npm run dev          # Vite dev server with HMR, proxying the API/WebSocket
npm test             # vitest (unit + component tests)
npm run typecheck    # tsc --noEmit
```

`npm run dev` proxies `/sessions`, `/models`, `/start` (and the WebSocket) to a
backend at `http://127.0.0.1:8181` — run `makker --port 8181` (or set
`MAKKER_DEV_BACKEND`) alongside it to drive a real session.

## Layout

- `src/protocol.ts` — the typed wire contract (mirror of `protocol.py`).
- `src/store.ts` — the render model: a pure, unit-tested store that turns wire
  messages into thread items, canvas views, approvals, and status. No React/DOM.
- `src/transport.ts` — the WebSocket client; coalesces streaming deltas per frame.
- `src/controller.ts` — imperative glue (REST + transport + store); the commands
  components call (send, resume, slash commands, upload, …).
  Its parts: `src/setup.ts` (plugins, MCP servers, skills), `src/plots.ts` (popout,
  regenerate, refit), `src/overview.ts` (the overview and the jobs in it) and
  `src/updates.ts`. `src/slash.ts` has the slash commands.
- `src/api.ts` — typed REST calls.
- `src/draft.ts` — the unsent message: its text, the long pastes kept beside it, and
  the copy that survives a reload.
- `src/markdown.tsx` — assistant prose via `react-markdown` + `rehype-sanitize`
  (no raw HTML, so model/tool output can't inject markup).
- `src/math.ts` — math in that prose: maps `$…$`, `$$…$$`, `\(…\)` and `\[…\]` to
  what `remark-math` reads (prices and code stay text), and renders it with KaTeX.
- `src/steps.ts` — how the thread condenses the agent's work: the steps between
  two messages as one group, its summary, and what the status line says.
- `src/ask.ts` — the questions a turn waits at, and the answers the user has given so far.
- `src/study.ts` — the study a chat is: when it is read and brought up to date, and how its
  questions hang together (`src/components/Study.tsx` draws them).
- `src/repl.ts` — what ran in a REPL, from the chat's calls, the agent's or one subagent's:
  a long call joined to its result, where the REPL started again, and each time it got
  ready.
- `src/ansi.ts`, `src/julia.ts`, `src/toolPolicy.ts` — terminal-output rendering,
  Julia highlighting, and how one tool call reads on its line (all pure, all tested).
- `src/screen.ts`, `src/styles/mobile.css` — phones and tablets: whether the screen
  is narrow or worked by touch, the room an on-screen keyboard leaves, and every
  rule for them, after the other styles. Touch on a live plot is not here but in
  `julia_runtime/Makker/src/touch.js`, in the figure's own page, as is what a hidden
  plot gives up (`rest.js`).
- `src/components/` — the UI (Thread, Composer, Canvas, Sidebar, Topbar, SessionPanel, …).
- `src/canvas/registry.tsx` — **the extension seam.** A pinned view has a `kind`;
  the canvas looks up a panel for it. Built-ins render in an iframe or an image.
  A new surface (e.g. a MapLibre map to place wells) registers a panel:
  `registerPanel("map", MapPanel)` — no change to the canvas core.
- `src/canvas/pages.ts` — what the agent does with a page in the canvas (`use_page`).
  `pageScript.js` runs in the page: the pointer, the clicks and the picture, which
  snapDOM draws from the page. `pageFrame.js` takes the script into the closed-off
  frame of an HTML file; `SitePanel.tsx` is a website, a `<webview>` of the desktop app.
