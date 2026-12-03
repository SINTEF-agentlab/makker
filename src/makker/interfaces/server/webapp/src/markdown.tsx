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

// Defined once: new component functions on each render would remount the whole
// rendered tree (every formula and code block) on every streamed delta.
const components: Components = {
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
  pre: ({ node, children }) => {
    const tex = mathBlock(node);
    return tex === null ? <Pre>{children}</Pre> : <Tex tex={tex} display />;
  },
  code: ({ node: _node, className: cls, children, ...rest }) =>
    cls?.split(" ").includes("language-math") ? (
      <Tex tex={String(children)} />
    ) : (
      <code className={cls} {...rest}>
        {children}
      </code>
    ),
};

interface MdNode {
  type: string;
  url?: string;
  children?: MdNode[];
}

/** Remark plugin: a linked picture that is a file on the server's machine is
    fetched through the session. A web address stays as it is. */
function filePictures(sessionId: string) {
  return function visit(node: MdNode): void {
    if (node.type === "image" && node.url && !/^(https?:)?\/\//i.test(node.url))
      node.url = withBase(`/sessions/${sessionId}/picture?path=${encodeURIComponent(node.url)}`);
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
}: {
  text: string;
  className?: string;
  live?: boolean;
  /** The session whose files the text's pictures are. */
  sessionId?: string | null;
}) {
  const remark = useMemo(
    () => (sessionId ? [...remarkPlugins, [filePictures, sessionId] as [typeof filePictures, string]] : remarkPlugins),
    [sessionId],
  );
  return (
    <div className={className}>
      <Live.Provider value={live}>
        <ReactMarkdown remarkPlugins={remark} rehypePlugins={rehypePlugins} components={components}>
          {normalizeMath(text)}
        </ReactMarkdown>
      </Live.Provider>
    </div>
  );
}
