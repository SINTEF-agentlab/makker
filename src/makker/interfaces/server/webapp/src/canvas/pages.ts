// The agent's use of the pages in the side panel (`use_page`, agent/pages.py). The
// server asks for a page and a script to run on it; the answer is what the script
// returned, what the page reported and a picture. A page of the user's own is a frame
// that is closed off, and draws its picture itself. A website is the desktop app's.

import type { StoreApi } from "zustand/vanilla";

import { desktop, siteOf } from "../desktop";
import type { ClientMessage, ServerMessage } from "../protocol";
import { sleep } from "../requests";
import { isNarrow } from "../screen";
import type { SessionStore } from "../store";
import frameScript from "./pageFrame.js?raw";
import pageScript from "./pageScript.js?raw";

type Ask = Extract<ServerMessage, { type: "page" }>;
type Answer = Omit<Extract<ClientMessage, { type: "page_answer" }>, "type" | "id">;

/** A page that has loaded in the side panel. */
export interface OpenPage {
  /** The value of `code`, an expression, on the page. */
  evaluate(code: string): Promise<unknown>;
  /** As it looks now: a PNG as a `data:` address, no longer than 1024 on a side. */
  picture(): Promise<string>;
  /** What it has complained of since it was last asked. */
  reported(): string[];
  /** Where a website is now. */
  at?(): string;
}

interface Entry {
  url: string;
  page: OpenPage;
  /** Fails once the page is gone. */
  gone: Promise<never>;
}

// The panels tell of their pages here, by view, with the address they were read from.
const open = new Map<string, Entry>();

/** Say that a view's page has loaded. What it returns takes the page away again. */
export function pageOpened(id: string, url: string, page: OpenPage): () => void {
  let close!: () => void;
  const gone = new Promise<never>((_, reject) => (close = () => reject(new Error("it was closed or shown anew"))));
  gone.catch(() => {}); // also when nobody uses it
  const entry = { url, page, gone };
  open.set(id, entry);
  return () => {
    if (open.get(id) === entry) open.delete(id);
    close();
  };
}

/** A page's text with what the agent needs first in it, and its forms sent nowhere. Its links
 *  within itself would lead to this app, whose address such a frame has, but for the base. */
export function withFrameScript(html: string): string {
  const limit = `<meta http-equiv="Content-Security-Policy" content="form-action 'none'"><base href="about:srcdoc">`;
  const script = `${limit}<script>${frameScript}</script>`;
  const head = /<head(\s[^>]*)?>/i.exec(html) ?? /<!doctype[^>]*>/i.exec(html);
  const at = head ? head.index + head[0].length : 0;
  return html.slice(0, at) + script + html.slice(at);
}

let asked = 0;

/** The page in a closed-off frame. */
export function framePage(frame: HTMLIFrameElement): OpenPage {
  let reported: string[] = [];
  const evaluate = (code: string) =>
    new Promise<unknown>((resolve, reject) => {
      const number = ++asked;
      const hear = ({ source, data }: MessageEvent) => {
        if (source !== frame.contentWindow || data?.makker !== number) return;
        window.removeEventListener("message", hear);
        reported.push(...data.reported);
        if (data.error === undefined) resolve(data.value);
        else reject(new Error(data.error));
      };
      window.addEventListener("message", hear);
      frame.contentWindow?.postMessage({ makker: number, code }, "*");
    });
  return {
    evaluate,
    picture: async () => {
      const { default: library } = await import("../../node_modules/@zumer/snapdom/dist/snapdom.js?raw");
      return (await evaluate(`(async () => {
        if (typeof snapdom === "undefined") (0, eval)(${JSON.stringify(library)});
        const look = (el) => getComputedStyle(el);
        const [root, body] = [document.documentElement, document.body];
        const colour = [look(root), look(body)].map((s) => s.backgroundColor).find((c) => !/, 0\\)$/.test(c));
        const scheme = look(root).colorScheme;
        const dark = /dark/.test(scheme) && !(/light/.test(scheme) && matchMedia("(prefers-color-scheme: light)").matches);
        // Firefox forgets it, and draws the controls' light text on white.
        const keepDark = ({ clone }) => clone.querySelectorAll("*").forEach((el) => (el.style.colorScheme = "dark"));
        const drawn = await snapdom.toCanvas(root, {
          clip: "viewport", scale: ${pageScript}.shrink(), dpr: 1, exclude: ["makker-pointer"],
          backgroundColor: colour ?? (dark ? "#121212" : "white"),
          plugins: dark ? [{ name: "dark", afterClone: keepDark }] : [],
        });
        return drawn.toDataURL();
      })()`)) as string;
    },
    reported: () => reported.splice(0),
  };
}

/** The agent's script as an expression, with the page's hand for it to use. On a website
 *  it runs only where that is on the `site` the user was asked about. */
function asCode(script: string, site?: string): string {
  const there = JSON.stringify([site, `www.${site}`]);
  return `(async () => {
    ${site ? `if (!${there}.includes(location.host)) return { error: "the page is on another site" };` : ""}
    const hand = ${pageScript};
    const { click, hover, drag, set, key, wait } = hand.begin();
    try {
      const value = await (async () => { ${script}
      })();
      return { value: hand.say(value) };
    } catch (error) {
      return { error: String(error?.message ?? error) };
    } finally {
      await hand.settle();
    }
  })()`;
}

const PAGE_LOAD_MS = 20_000;

export class Pages {
  private stops = 0;

  constructor(
    private store: StoreApi<SessionStore>,
    private send: (message: ClientMessage) => boolean,
  ) {}

  /** This window can do what the server asks for. */
  announce(): void {
    this.send({ type: "pages" });
  }

  async answer({ id, ...ask }: Ask): Promise<void> {
    const answer = await this.use(ask).catch((e: unknown) => ({
      refused: e instanceof Error ? e.message : String(e),
    }));
    this.send({ type: "page_answer", id, ...answer });
  }

  /** The turn is over, or was stopped: so is what its scripts still do. */
  stop(): void {
    this.stops += 1;
    for (const { page } of open.values()) void page.evaluate("window.makkerHand?.stop()").catch(() => {});
  }

  private async use({ file, url, script }: Omit<Ask, "id" | "type">): Promise<Answer> {
    const { stops } = this;
    const { page, gone } = await this.opened(file, url);
    if (stops !== this.stops) throw new Error("it was stopped");
    return Promise.race([gone, this.run(page, script, url)]);
  }

  private async run(page: OpenPage, script: string, url?: string): Promise<Answer> {
    const said: Answer = {};
    const site = url && siteOf(url);
    if (!script) {
      await page.evaluate(`${pageScript}.settle()`); // it may only just have loaded
    } else {
      try {
        new Function(`return async () => { ${script}\n}`); // a website does not say what is wrong with it
        Object.assign(said, await page.evaluate(asCode(script, site)));
      } catch (e) {
        said.error = e instanceof Error ? e.message : String(e);
      }
    }
    said.picture = await page.picture().catch(() => undefined);
    const [reported, at] = [page.reported(), page.at?.()];
    if (site && siteOf(at) !== site) {
      // The user was asked about the one site, not about where it leads.
      return { value: said.value, error: `the page has gone on to another site, ${at}: use it by that address` };
    }
    return { ...said, reported, at };
  }

  /** The page in front in the side panel, once it has loaded. */
  private async opened(file?: string, url?: string): Promise<Entry> {
    if (url && !desktop()?.sites) {
      throw new Error("web addresses open only in the Makker desktop app, on Ubuntu the one from the .deb");
    }
    const s = this.store.getState();
    if (isNarrow() && !s.canvasOpen) throw new Error("the user's screen has no room for it beside the chat");
    const id = url ? s.openSite(url) : Object.values(s.views).find((v) => v.kind === "page" && v.file === file)?.id;
    if (!id) throw new Error("it is not open; `show` it first");
    s.openView(id, true);
    for (const until = Date.now() + PAGE_LOAD_MS; Date.now() < until; await sleep(50)) {
      const found = open.get(id);
      if (found && found.url === this.store.getState().views[id]?.url) return found;
    }
    throw new Error(url ? "it did not load" : "it did not load, or has gone on to another address: `show` it again");
  }
}
