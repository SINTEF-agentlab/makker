// Assistant prose and server-rendered panels, as Markdown via react-markdown. It
// never renders raw HTML, and rehype-sanitize is layered on as defence in depth, so
// model/tool output cannot inject markup. GFM adds tables and strikethrough. Math
// (see math.ts) is parsed by remark-math, survives the sanitizer as code tagged
// `language-math`, and renders here with KaTeX, whose output is trusted.

import "katex/dist/katex.min.css";
import "katex/contrib/copy-tex";
import { createContext, useContext, useMemo, useRef, type ReactNode } from "react";
import ReactMarkdown, { type Components, type ExtraProps, type Options } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

import { withBase } from "./basePath";
import { decoded } from "./format";
import { languageOf, tokenize, type Language } from "./highlight";
import { normalizeMath, renderTex } from "./math";

// KaTeX fetches a font only when a formula first uses it, and every formula on screen
// reflows as it arrives. Fetching them all at startup keeps an opened reply still.
if (typeof document !== "undefined" && document.fonts) {
  const loadAll = () =>
    document.fonts.forEach((f) => {
      if (f.family.includes("KaTeX")) f.load().catch(() => {});
    });
  window.addEventListener("load", loadAll, { once: true });
}

function CopyButton({ targetRef }: { targetRef: React.RefObject<HTMLElement | null> }) {
  const btn = useRef<HTMLButtonElement>(null);
  return (
    <button
      ref={btn}
      className="copy-btn"
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        const code = targetRef.current?.querySelector("code") ?? targetRef.current;
        navigator.clipboard.writeText(code?.textContent ?? "").then(() => {
          const el = btn.current;
          if (!el) return;
          el.textContent = "Copied";
          setTimeout(() => (el.textContent = "Copy"), 1200);
        });
      }}
    >
      Copy
    </button>
  );
}

function Pre({ children }: { children?: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  return (
    <pre ref={ref} style={{ position: "relative" }}>
      {children}
      <CopyButton targetRef={ref} />
    </pre>
  );
}

// Whether the text is still streaming in. A formula cut off mid-stream does not
// parse; it keeps showing its last complete form until more arrives.
const Live = createContext(false);

function Tex({ tex, display = false }: { tex: string; display?: boolean }) {
  const live = useContext(Live);
  const last = useRef<string | null>(null);
  const { html, ok } = renderTex(tex, display);
  if (ok) last.current = html;
  const shown = !ok && live && last.current !== null ? last.current : html;
  const Tag = display ? "div" : "span";
  return <Tag className="math" dangerouslySetInnerHTML={{ __html: shown }} />;
}

/** The source of a display-math block (`<pre><code class="language-math">`), or null. */
function mathBlock(node: ExtraProps["node"]): string | null {
  const code = node?.children[0];
  if (code?.type !== "element") return null;
  const cls = code.properties.className;
  if (!Array.isArray(cls) || !cls.includes("language-math")) return null;
  return code.children.map((c) => (c.type === "text" ? c.value : "")).join("");
}

/** Code as the steps, replies and the file view show it, coloured in a language we read. */
export function Code({ text, language }: { text: string; language?: Language }) {
  if (!language) return <>{text}</>;
  return (
    <>
      {tokenize(text, language).map((t, i) => (
        <span key={i} className={t.cls}>
          {t.text}
        </span>
      ))}
    </>
  );
}

// What opens a file of the session that a link names: its address there, and
// the file's name. Without one, the link opens that address in a new tab.
const OpenFile = createContext<((url: string, name: string) => void) | null>(null);

/** The path a session address serves (`…/file?path=…`), or null for any other
 *  link: an address on this server, as `fileAddress` writes it, not one on the
 *  web that ends the same way. */
function sessionFile(href: string | undefined): string | null {
  const sessions = withBase("/sessions/");
  if (!href?.startsWith(sessions)) return null;
  const found = /^[^/]+\/(?:file|picture)\?path=(.*)$/.exec(href.slice(sessions.length));
  return found ? decoded(found[1]) : null;
}

function Link({ href, children }: { href?: string; children?: ReactNode }) {
  const open = useContext(OpenFile);
  const path = sessionFile(href);
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => {
        // A plain click on a file opens it here; with a modifier it is the
        // browser's own new tab or window, at the same address.
        if (!open || !href || path === null || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        // The name as it reads: a link may spell a space as `%20`.
        open(href, decoded(path.split(/[\\/]/).pop() || path));
      }}
    >
      {children}
    </a>
  );
}

// Defined once: new component functions on each render would remount the whole
// rendered tree (every formula and code block) on every streamed delta.
const components: Components = {
  a: Link,
  pre: ({ node, children }) => {
    const tex = mathBlock(node);
    return tex === null ? <Pre>{children}</Pre> : <Tex tex={tex} display />;
  },
  code: ({ node: _node, className: cls, children, ...rest }) =>
    cls?.split(" ").includes("language-math") ? (
      <Tex tex={String(children)} />
    ) : (
      <code className={cls} {...rest}>
        {cls ? <Code text={String(children)} language={languageOf(/language-(\w+)/.exec(cls)?.[1] ?? "")} /> : children}
      </code>
    ),
};

interface MdNode {
  type: string;
  url?: string;
  children?: MdNode[];
}

// What a session serves as itself: a picture or a film.
export const PICTURE = /\.(png|jpe?g|gif|webp|svg|mp4|webm)$/i;
// A file on the server's machine, as the agent names files: a path, or a
// `file:` address. Not a web address, another scheme (`mailto:`) or a place on
// the page (`#…`). A drive letter (`C:\…`) is a path, not a scheme.
export const isFile = (url: string) => /^file:/i.test(url) || !/^([a-z][a-z0-9+.-]+:|\/\/|#)/i.test(url);

/** Where a session serves a file, by the path the agent names it: a picture or
    a film as itself, anything else as its text. */
export const fileAddress = (sessionId: string, path: string, picture = PICTURE.test(path)) =>
  withBase(`/sessions/${sessionId}/${picture ? "picture" : "file"}?path=${encodeURIComponent(path)}`);

/** Remark plugin: a file on the server's machine that the reply shows as a
    picture or names in a link is fetched through the session, by the path the
    agent wrote. A web address stays as it is. */
function sessionFiles(sessionId: string) {
  return function visit(node: MdNode): void {
    if (node.url && isFile(node.url)) {
      if (node.type === "image") node.url = fileAddress(sessionId, node.url, true);
      else if (node.type === "link") {
        const path = node.url.replace(/#.*$/, ""); // a place in the file is not part of its name
        if (path) node.url = fileAddress(sessionId, path);
      }
    }
    node.children?.forEach((child) => visit(child));
  };
}

const remarkPlugins: NonNullable<Options["remarkPlugins"]> = [
  remarkGfm,
  [remarkMath, { singleDollarTextMath: false }],
];
const rehypePlugins: Options["rehypePlugins"] = [rehypeSanitize];

export function Markdown({
  text,
  className = "markdown",
  live = false,
  sessionId = null,
  onOpenFile = null,
}: {
  text: string;
  className?: string;
  live?: boolean;
  /** The session whose files the text's pictures and links are. */
  sessionId?: string | null;
  /** Opens a file of that session a link names (its address, its name). */
  onOpenFile?: ((url: string, name: string) => void) | null;
}) {
  const remark = useMemo(
    () => (sessionId ? [...remarkPlugins, [sessionFiles, sessionId] as [typeof sessionFiles, string]] : remarkPlugins),
    [sessionId],
  );
  return (
    <div className={className}>
      <Live.Provider value={live}>
        <OpenFile.Provider value={onOpenFile}>
          <ReactMarkdown remarkPlugins={remark} rehypePlugins={rehypePlugins} components={components}>
            {normalizeMath(text)}
          </ReactMarkdown>
        </OpenFile.Provider>
      </Live.Provider>
    </div>
  );
}
