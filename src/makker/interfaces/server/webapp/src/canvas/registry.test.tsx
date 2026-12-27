import { act } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { View } from "../store";
import { renderWithStore } from "../test/util";
import { framePool } from "./framePool";
import { FilePanel, ImagePanel, IframePanel, PagePanel, panelFor, stageGeometry } from "./registry";

// A freshly-registered live plot's Bonito route can take a couple of seconds
// to start answering (see the comment in registry.tsx). A failed iframe
// navigation doesn't fire a DOM `error` event, so readiness is checked with a
// `fetch` ping instead. These tests drive that ping directly (mocking global
// fetch) rather than the iframe's load/error events.

const plotView: View = { id: "v1", url: "http://127.0.0.1:1/viz/abc", title: "plot", kind: "plot", nonce: 0 };
const reportView: View = { id: "v2", url: "http://127.0.0.1:1/report", title: "report", kind: "report", nonce: 0 };
const DELAYS = [400, 800, 1200, 2000, 3000];

describe("FilePanel", () => {
  afterEach(() => vi.unstubAllGlobals());
  const file = (name: string): View => ({
    id: name,
    url: `/sessions/s1/file?path=${name}`,
    title: name,
    kind: "file",
    nonce: 0,
  });
  const shown = async (name: string, text: string) => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, text: async () => text });
    vi.stubGlobal("fetch", fetchMock);
    const onLoaded = vi.fn();
    const utils = renderWithStore(<FilePanel view={file(name)} active reloadToken={0} onLoaded={onLoaded} />);
    await act(async () => {});
    expect(fetchMock).toHaveBeenCalledWith(file(name).url);
    expect(onLoaded).toHaveBeenCalled();
    return utils;
  };

  it("shows a script as a step shows code, coloured in its language", async () => {
    expect(panelFor(file("fit.py"))).toBe(FilePanel);
    const { container } = await shown("fit.py", "def fit(x):\n    return '<b>x</b>'  # done");
    const code = container.querySelector(".canvas-file pre.tool-code code");
    expect(code?.textContent).toBe("def fit(x):\n    return '<b>x</b>'  # done");
    expect(code?.querySelector(".tok-kw")?.textContent).toBe("def");
    expect(code?.querySelector(".tok-str")?.textContent).toBe("'<b>x</b>'");
    expect(container.querySelector("b")).toBeNull();
  });

  it("shows any other text plain", async () => {
    const { container } = await shown("run.log", "step 1 # ok");
    expect(container.querySelector("pre.tool-code")?.textContent).toContain("step 1 # ok");
    expect(container.querySelector("[class^=tok-]")).toBeNull();
  });

  it("shows Markdown as a reply shows it, and its source when asked", async () => {
    const { container, getByText, store } = await shown("notes.md", "# Fit\n\nSee [the script](fit.py).");
    expect(container.querySelector(".markdown h1")?.textContent).toBe("Fit");
    // A link in it opens through the session, as in a reply.
    act(() => store.setState({ sessionId: "s1" }));
    expect(container.querySelector("a")?.getAttribute("href")).toBe("/sessions/s1/file?path=fit.py");
    act(() => getByText("Source").click());
    expect(container.querySelector("pre.tool-code")?.textContent).toContain("# Fit");
    expect(getByText("Rendered")).toBeInTheDocument();
  });

  it("says why a file cannot be shown", async () => {
    const reply = { ok: false, status: 415, json: async () => ({ detail: "data.bin is not a text file." }) };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(reply));
    const { container } = renderWithStore(
      <FilePanel view={file("data.bin")} active reloadToken={0} onLoaded={() => {}} />,
    );
    await act(async () => {});
    expect(container.textContent).toBe("data.bin is not a text file.");
  });
});

describe("IframePanel live readiness", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("does not mount the iframe until the readiness ping succeeds", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce({ ok: false, status: 502 }).mockResolvedValueOnce({ ok: true });
    vi.stubGlobal("fetch", fetchMock);
    const onLoaded = vi.fn();
    const { container } = renderWithStore(
      <IframePanel view={plotView} active reloadToken={0} onLoaded={onLoaded} />,
    );
    expect(container.querySelector("iframe")).toBeNull();

    await act(async () => {
      await Promise.resolve(); // let the failed proxy response settle
    });
    expect(container.querySelector("iframe")).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(400);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("gives up after the retry budget and mounts the iframe anyway", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("network error"));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = renderWithStore(
      <IframePanel view={plotView} active reloadToken={0} onLoaded={vi.fn()} />,
    );

    for (const delay of DELAYS) {
      await act(async () => {
        await Promise.resolve();
      });
      expect(container.querySelector("iframe")).toBeNull();
      await act(async () => {
        vi.advanceTimersByTime(delay);
      });
    }
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("re-probes when reloadToken changes", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal("fetch", fetchMock);
    const { container, rerender } = renderWithStore(
      <IframePanel view={plotView} active reloadToken={0} onLoaded={vi.fn()} />,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.querySelector("iframe")).not.toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      rerender(<IframePanel view={plotView} active reloadToken={1} onLoaded={vi.fn()} />);
      await Promise.resolve();
    });
    // A fresh probe ran (not just reusing the earlier "ready" result), and
    // the iframe is back once it resolves.
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("loads a page again in a new frame, not by pointing the old one elsewhere", () => {
    // A report's page sets itself apart (a CSP sandbox), and a frame that held
    // such a page stays blank when its address changes.
    const { container, rerender } = renderWithStore(
      <IframePanel view={reportView} active reloadToken={0} onLoaded={vi.fn()} />,
    );
    const first = container.querySelector("iframe");
    rerender(<IframePanel view={reportView} active reloadToken={1} onLoaded={vi.fn()} />);
    const second = container.querySelector("iframe");
    expect(second).not.toBe(first);
    expect(second?.getAttribute("src")).toBe("http://127.0.0.1:1/report?_=1");
  });

  it("skips the readiness ping for non-plot iframes (static reports)", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { container } = renderWithStore(
      <IframePanel view={reportView} active reloadToken={0} onLoaded={vi.fn()} />,
    );
    expect(fetchMock).not.toHaveBeenCalled();
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("loads a page afresh when it is read again, also after a read that failed", async () => {
    const pageView: View = { ...reportView, id: "v3", kind: "page", title: "page" };
    const fetched = vi.fn().mockResolvedValue({ ok: true, text: async () => "<p>same</p>" });
    vi.stubGlobal("fetch", fetched);
    const read = () =>
      act(async () => {
        for (let hop = 0; hop < 5; hop += 1) await Promise.resolve();
      });
    const panel = (token: number) => (
      <PagePanel view={pageView} active reloadToken={token} onLoaded={vi.fn()} />
    );
    const page = renderWithStore(panel(0));
    await read();
    const first = page.container.querySelector("iframe")!;
    // The same text again: a new frame, which loads and says so.
    page.rerender(panel(1));
    await read();
    expect(page.container.querySelector("iframe")).not.toBe(first);

    fetched.mockResolvedValueOnce({ ok: false, status: 500 });
    page.rerender(panel(2));
    await read();
    expect(page.container.textContent).toContain("could not be read");
    page.rerender(panel(3));
    await read();
    expect(page.container.querySelector("iframe")).not.toBeNull();
  });

  it("closes the frame of a page some program wrote, and no other", async () => {
    // Its scripts run, as a document of no origin: it reaches neither this
    // app nor the session. The page is handed to the frame whole, so the
    // frame asks the server for nothing. A report is Makker's own page.
    const pageView: View = { ...reportView, id: "v3", kind: "page", title: "page" };
    const text = "<script>document.title = 'drawn'</script>";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, text: async () => text }));
    const Page = panelFor(pageView);
    expect(Page).toBe(PagePanel);
    const page = renderWithStore(<Page view={pageView} active reloadToken={0} onLoaded={vi.fn()} />);
    await act(async () => {
      for (let hop = 0; hop < 5; hop += 1) await Promise.resolve(); // the page is read
    });
    const frame = page.container.querySelector("iframe")!;
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts allow-forms");
    expect(frame.getAttribute("srcdoc")).toMatch(/^<meta [^>]*form-action 'none'"><base [^>]*><script>.*<\/script>/s);
    expect(frame.getAttribute("srcdoc")!.endsWith(text)).toBe(true);
    expect(frame.hasAttribute("src")).toBe(false);

    const report = renderWithStore(
      <IframePanel view={reportView} active reloadToken={0} onLoaded={vi.fn()} />,
    );
    expect(report.container.querySelector("iframe")?.hasAttribute("sandbox")).toBe(false);
  });

  it("puts documents on paper and figures on the theme colour", async () => {
    // The frame is what shows through a figure's transparent page while a
    // resize clears the WebGL buffer, so a figure's frame must not be white:
    // it would strobe the panel white on every re-fit. A document's page is a
    // centered column with transparent margins and does want paper.
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    const doc = renderWithStore(
      <IframePanel view={reportView} active reloadToken={0} onLoaded={vi.fn()} />,
    );
    expect(doc.container.querySelector(".stage-frame")?.className).toContain("paper");

    const fig = renderWithStore(
      <IframePanel view={{ ...plotView, live: false }} active reloadToken={0} onLoaded={vi.fn()} />,
    );
    await act(async () => {
      await Promise.resolve(); // the plot's readiness ping resolves, then it mounts
    });
    expect(fig.container.querySelector(".stage-frame")?.className).toBe("stage-frame");
  });
});

describe("ImagePanel", () => {
  const posterView: View = {
    id: "v3",
    url: "/sessions/s1/artifacts/mesh.png",
    title: "poster",
    kind: "plot",
    nonce: 0,
  };

  it("reports a load for an image the browser had already decoded", () => {
    // The canvas loader clears only from this panel, and `load` for a decoded
    // image can fire before React attaches the handler, so the panel must also
    // report from its own mount check.
    const complete = vi
      .spyOn(HTMLImageElement.prototype, "complete", "get")
      .mockReturnValue(true);
    const onLoaded = vi.fn();
    renderWithStore(<ImagePanel view={posterView} active reloadToken={0} onLoaded={onLoaded} />);
    expect(onLoaded).toHaveBeenCalled();
    complete.mockRestore();
  });

  it("reports the decoded image once per src, not once per render", () => {
    // Reporting a load re-renders the canvas, so a mount check that fires on every
    // render would keep the canvas re-rendering for as long as the panel is up.
    const complete = vi
      .spyOn(HTMLImageElement.prototype, "complete", "get")
      .mockReturnValue(true);
    const onLoaded = vi.fn();
    const { rerender } = renderWithStore(
      <ImagePanel view={posterView} active reloadToken={0} onLoaded={onLoaded} />,
    );
    expect(onLoaded).toHaveBeenCalledTimes(1);
    rerender(<ImagePanel view={posterView} active reloadToken={0} onLoaded={onLoaded} />);
    rerender(<ImagePanel view={posterView} active={false} reloadToken={0} onLoaded={onLoaded} />);
    expect(onLoaded).toHaveBeenCalledTimes(1);

    // A reload is a new src, so that image reports its own load.
    rerender(<ImagePanel view={posterView} active reloadToken={1} onLoaded={onLoaded} />);
    expect(onLoaded).toHaveBeenCalledTimes(2);
    complete.mockRestore();
  });

  it("waits for the load event when the image is still arriving", () => {
    const complete = vi
      .spyOn(HTMLImageElement.prototype, "complete", "get")
      .mockReturnValue(false);
    const onLoaded = vi.fn();
    const { container } = renderWithStore(
      <ImagePanel view={posterView} active reloadToken={0} onLoaded={onLoaded} />,
    );
    expect(onLoaded).not.toHaveBeenCalled();

    act(() => {
      container.querySelector("img")!.dispatchEvent(new Event("load"));
    });
    expect(onLoaded).toHaveBeenCalled();
    complete.mockRestore();
  });

  it("plays a film a reply links", () => {
    const film: View = { id: "f", url: "/sessions/s1/picture?path=out%2Frun.mp4", title: "run.mp4", kind: "image", nonce: 0 };
    const { container } = renderWithStore(<ImagePanel view={film} active reloadToken={0} onLoaded={vi.fn()} />);
    const video = container.querySelector("video")!;
    expect(video.getAttribute("src")).toBe(film.url);
    expect(video.controls).toBe(true);
    expect(container.querySelector("img")).toBeNull();
  });
});

describe("stageGeometry", () => {
  it("scale fits the figure inside the box, centered, aspect preserved", () => {
    // A 1600x900 figure in a 736x952 panel: width-limited, so scale = 736/1600.
    const g = stageGeometry("scale", 1600, 900, 736, 952);
    expect(g.scale).toBeCloseTo(0.46, 2);
    expect(g.width).toBe(736);
    expect(g.height).toBe(Math.round(900 * (736 / 1600)));
    expect(g.left).toBe(0);
    expect(g.top).toBe(Math.round((952 - g.height) / 2));
  });

  it("scale never upscales past the figure's own size", () => {
    // A canvas grown by CSS blurs, so a panel larger than the figure centers it
    // 1:1, and the live-frame refit (kernel-side resize) is what then grows
    // the figure itself to the panel.
    const g = stageGeometry("scale", 800, 600, 2000, 1500);
    expect(g.scale).toBe(1);
    expect(g.width).toBe(800);
    expect(g.height).toBe(600);
    expect(g.left).toBe(600);
    expect(g.top).toBe(450);
  });

  it("fill hands the figure the whole box", () => {
    expect(stageGeometry("fill", 900, 600, 736, 952)).toEqual({
      left: 0,
      top: 0,
      width: 736,
      height: 952,
      scale: 1,
    });
  });

  it("fill squeezes a figure to half its size, and shrinks it from there", () => {
    // The reservoir explorer on a phone, upright and on its side.
    const upright = stageGeometry("fill", 1600, 1000, 389, 796);
    expect([upright.width, upright.height]).toEqual([389, 796]);
    expect(389 / upright.scale).toBeCloseTo(800);
    const side = stageGeometry("fill", 1600, 1000, 843, 342);
    expect(342 / side.scale).toBeCloseTo(500);
  });

  it("an unmeasured box degrades to fill-at-zero, not NaN", () => {
    const g = stageGeometry("scale", 1600, 900, 0, 0);
    expect(g).toEqual({ left: 0, top: 0, width: 0, height: 0, scale: 1 });
  });
});

describe("IframePanel stage", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    // jsdom lays nothing out, so the stage would measure 0x0; give every element
    // a panel-sized client box for these tests.
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, value: 736 });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, value: 952 });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
    delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight;
  });

  it("a sized live plot renders at its design size inside a scaled frame", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    const sized: View = { ...plotView, width: 1600, height: 900 };
    const { container } = renderWithStore(
      <IframePanel view={sized} active reloadToken={0} onLoaded={() => {}} />,
    );
    await act(async () => {
      await Promise.resolve();
    });
    const iframe = container.querySelector("iframe")!;
    // The frame's inner viewport is the figure's design size; the CSS transform
    // does the shrinking, so the served layout is never crushed.
    expect(iframe.style.width).toBe("1600px");
    expect(iframe.style.height).toBe("900px");
    expect(iframe.style.transform).toContain("scale(");
    expect(container.querySelector(".canvas-stage .stage-frame")).not.toBeNull();
  });

  it("a filled plot is laid out at half the size it was made at, at the least", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    // Fitted to a small panel at three times its size, which is less than the
    // figure was made at.
    const fitted: View = { ...plotView, width: 1167, height: 1062, authored: [1840, 1000], mode: "fill" };
    const { container } = renderWithStore(
      <IframePanel view={fitted} active reloadToken={0} onLoaded={() => {}} />,
    );
    await act(async () => {
      await Promise.resolve();
    });
    const iframe = container.querySelector("iframe")!;
    expect(iframe.style.width).toBe("920px");
    expect(iframe.style.transform).toBe("scale(0.8)");
  });

  it("a plot without a recorded size fills the stage", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    const { container } = renderWithStore(
      <IframePanel view={plotView} active reloadToken={0} onLoaded={() => {}} />,
    );
    await act(async () => {
      await Promise.resolve();
    });
    const iframe = container.querySelector("iframe")!;
    expect(iframe.style.transform).toBe("");
  });

  it("never first-mounts hidden; stays mounted once shown", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
    const sized: View = { ...plotView, width: 1600, height: 900 };
    const { container, rerender } = renderWithStore(
      <IframePanel view={sized} active={false} reloadToken={0} onLoaded={() => {}} />,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.querySelector("iframe")).toBeNull(); // hidden: not mounted yet
    rerender(<IframePanel view={sized} active reloadToken={0} onLoaded={() => {}} />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.querySelector("iframe")).not.toBeNull();
    rerender(<IframePanel view={sized} active={false} reloadToken={0} onLoaded={() => {}} />);
    expect(container.querySelector("iframe")).not.toBeNull(); // shown once: stays mounted
  });
});

describe("IframePanel live views", () => {
  beforeEach(() => {
    framePool.clear();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true }));
  });
  afterEach(() => {
    framePool.clear();
    vi.unstubAllGlobals();
  });

  it("registers the frame in the pool and renders nothing itself", () => {
    const live: View = { ...plotView, live: true, width: 1600, height: 900 };
    const { container, store } = renderWithStore(
      <IframePanel view={live} active reloadToken={0} onLoaded={() => {}} />,
    );
    // The store has no session yet: nothing to key the pool on, nothing rendered.
    expect(container.querySelector("iframe")).toBeNull();
    act(() => store.getState().setSession("s1", ""));
    expect(framePool.snapshot()).toHaveLength(1);
    expect(framePool.has("s1", live.id, live.url)).toBe(true);
    // The pixels come from LiveFrames (the pool renderer), not this panel.
    expect(container.querySelector("iframe")).toBeNull();
  });
});
