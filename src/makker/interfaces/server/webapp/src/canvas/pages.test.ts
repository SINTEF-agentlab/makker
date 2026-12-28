// What the window does for the agent's `use_page`, on stand-ins for the pages. The pages
// themselves, and the script in them, are tested in the desktop app (desktop/test).

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ClientMessage } from "../protocol";
import { createSessionStore } from "../store";
import { siteOf } from "../desktop";
import { type OpenPage, pageOpened, Pages, withFrameScript } from "./pages";
import { asAddress } from "./SitePanel";

const FILE = "/project/rate.html";
const SITE = "https://example.org/a";
let store: ReturnType<typeof createSessionStore>;
let sent: ClientMessage[];
let pages: Pages;
const closing: (() => void)[] = [];

/** A page that answers its scripts with `value`, in the view `id`. */
function opened(id: string, page: Partial<OpenPage> = {}): () => void {
  const close = pageOpened(id, store.getState().views[id].url, {
    evaluate: async () => ({ value: "70" }),
    picture: async () => "data:image/png;base64,",
    reported: () => [],
    ...page,
  });
  closing.push(close);
  return close;
}
const ask = (request: { file?: string; url?: string; script?: string }) =>
  pages.answer({ type: "page", id: 7, script: "", ...request }).then(() => sent.pop());

beforeEach(() => {
  store = createSessionStore();
  sent = [];
  pages = new Pages(store, (msg) => (sent.push(msg), true));
  store.getState().handle({ type: "viz", kind: "page", url: "/a/rate-1.html", file: FILE });
});
afterEach(() => {
  for (const close of closing.splice(0)) close();
  delete window.makkerDesktop;
  vi.useRealTimers();
});

describe("a page of the user's own", () => {
  it("is used in front, and answers with what came of it", async () => {
    opened(`file:${FILE}`, { reported: () => ["no data"] });
    store.getState().closeCanvas();
    expect(await ask({ file: FILE, script: "return 1" })).toEqual({
      type: "page_answer",
      id: 7,
      value: "70",
      picture: "data:image/png;base64,",
      reported: ["no data"],
      at: undefined,
    });
    expect(store.getState().canvasOpen).toBe(true);
  });

  it("takes the place of what was shown of it before", async () => {
    opened(`file:${FILE}`);
    store.getState().handle({ type: "viz", kind: "page", url: "/a/rate-2.html", file: FILE });
    expect(store.getState().viewOrder).toEqual([`file:${FILE}`]);
    // The one before is not used in its stead: the new one is waited for.
    vi.useFakeTimers();
    const answer = ask({ file: FILE });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await answer).toMatchObject({ refused: expect.stringContaining("it did not load") });
  });

  it("says so when it is not open, or closed meanwhile", async () => {
    expect(await ask({ file: "/project/other.html" })).toMatchObject({ refused: expect.stringContaining("not open") });
    const close = opened(`file:${FILE}`, { evaluate: () => new Promise(() => {}) });
    const answer = ask({ file: FILE, script: "await wait(1e6)" });
    await Promise.resolve();
    close();
    expect(await answer).toMatchObject({ refused: expect.stringContaining("closed") });
  });

  it("has its forms sent nowhere and the agent's script ahead of its own, in its head", () => {
    const html = withFrameScript('<!doctype html><html><head lang="en"><script>draw()</script></head></html>');
    expect(html).toMatch(/^<!doctype html><html><head lang="en"><meta [^>]*form-action 'none'"><base [^>]*><script>.*<\/script><script>draw\(\)/s);
    expect(withFrameScript("<!doctype html><p>a")).toMatch(/^<!doctype html><meta /);
    expect(withFrameScript("<header>a</header>")).toMatch(/^<meta /);
  });
});

describe("a website", () => {
  it("opens only in the desktop app", async () => {
    expect(await ask({ url: SITE })).toMatchObject({ refused: expect.stringContaining("desktop app") });
    expect(store.getState().viewOrder).toHaveLength(1);
  });

  it("is used where the user agreed to, not where it led", async () => {
    window.makkerDesktop = { machine: null, sites: true, reveal: vi.fn(), showPlaces: vi.fn(), onNewer: vi.fn(), onSite: vi.fn() };
    const id = store.getState().openSite(SITE);
    let at = "https://www.example.org/b";
    // The code runs on the page as it is by then: here on a stand-in for its `location`.
    const evaluate = (code: string) =>
      new Function("location", "window", `return ${code}`)(new URL(at), { makkerHand: hand });
    const hand = { begin: () => ({}), say: String, settle: async () => {}, stop: () => {} };
    opened(id, { evaluate, at: () => at });
    expect(await ask({ url: SITE, script: "return 1" })).toMatchObject({ value: "1", at });
    expect(await ask({ url: SITE, script: "return (" })).toMatchObject({ error: expect.any(String), at });
    at = "https://example.com/";
    // What is there is not told, whether it was used or only looked at.
    for (const script of ["return 1", ""]) {
      const answer = { type: "page_answer", id: 7, error: expect.stringContaining(at) };
      expect(await ask({ url: SITE, script })).toEqual(answer);
    }
  });

  it("is not used once the turn was stopped while it loaded", async () => {
    window.makkerDesktop = { machine: null, sites: true, reveal: vi.fn(), showPlaces: vi.fn(), onNewer: vi.fn(), onSite: vi.fn() };
    vi.useFakeTimers();
    const evaluate = vi.fn(async () => ({}));
    const answer = ask({ url: SITE, script: "await click('Send')" });
    pages.stop();
    opened(store.getState().openSite(SITE), { evaluate });
    await vi.advanceTimersByTimeAsync(100);
    expect(await answer).toMatchObject({ refused: "it was stopped" });
    expect(evaluate).not.toHaveBeenCalled();
  });

  it("is one tab per site", () => {
    const { openSite, siteAt } = store.getState();
    const id = openSite(SITE);
    siteAt(id, "https://example.org/b", "Wells");
    expect(openSite("https://example.org/c")).toBe(id);
    expect(store.getState().views[id]).toMatchObject({ title: "Wells", url: "https://example.org/c" });
    expect(openSite("https://example.com/")).not.toBe(id);
    // Where the user has taken it elsewhere since, the site gets a tab again.
    siteAt(id, "https://example.net/", "Elsewhere");
    expect(openSite(SITE)).not.toBe(id);
    // The user's own way to it leads to the last one.
    expect(openSite()).toBe(store.getState().viewOrder.at(-1));
  });

  it.each([
    ["https://example.org/a", "https://example.org", true],
    ["https://example.org", "https://www.example.org/b", true],
    ["http://localhost:8050", "http://localhost:8888", false],
    ["https://example.org", "https://a.example.org", false],
  ])("%s and %s", (one, other, same) => expect(siteOf(one) === siteOf(other)).toBe(same));

  it.each([
    ["opm-project.org", "https://opm-project.org"],
    ["localhost:8050/a", "http://localhost:8050/a"],
    ["127.0.0.1", "http://127.0.0.1"],
    [" http://a.b ", "http://a.b"],
  ])("the address typed as %s", (typed, address) => expect(asAddress(typed)).toBe(address));
});
