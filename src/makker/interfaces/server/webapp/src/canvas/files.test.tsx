import { act } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { View } from "../store";
import { renderWithStore } from "../test/util";
import { FilesPanel } from "./files";
import { panelFor } from "./registry";

const tree: View = { id: "files", url: "/sessions/s1/files", title: "Files", kind: "files", nonce: 0 };

const FOLDERS: Record<string, unknown> = {
  "": {
    entries: [
      { name: "src", dir: true, changed: false },
      { name: "fit one.png", dir: false, changed: true },
      { name: "notes.md", dir: false, changed: false },
    ],
    more: 2,
  },
  src: { entries: [{ name: "fit.py", dir: false, changed: false }], more: 0 },
};

describe("FilesPanel", () => {
  afterEach(() => vi.unstubAllGlobals());

  const shown = async (reloadToken = 0) => {
    const fetchMock = vi.fn(async (url: string) => {
      const listed = FOLDERS[decodeURIComponent(url.split("?dir=")[1])];
      return { ok: !!listed, status: 404, json: async () => listed ?? { detail: "There is no folder." } };
    });
    vi.stubGlobal("fetch", fetchMock);
    const onLoaded = vi.fn();
    const utils = renderWithStore(<FilesPanel view={tree} active reloadToken={reloadToken} onLoaded={onLoaded} />);
    act(() => utils.store.setState({ sessionId: "s1" }));
    await act(async () => {});
    expect(onLoaded).toHaveBeenCalled();
    return { fetchMock, ...utils };
  };

  it("lists the project folder, and a folder when it is opened", async () => {
    expect(panelFor(tree)).toBe(FilesPanel);
    const { container, getByText, fetchMock } = await shown();
    const names = () => [...container.querySelectorAll(".file-name")].map((n) => n.textContent);
    expect(names()).toEqual(["src", "fit one.png", "notes.md"]);
    expect(container.textContent).toContain("and 2 more");
    // What was written since the session started is marked.
    expect(getByText("fit one.png").parentElement?.querySelector(".file-changed")).not.toBeNull();
    expect(getByText("notes.md").parentElement?.querySelector(".file-changed")).toBeNull();

    await act(async () => getByText("src").click());
    expect(fetchMock).toHaveBeenLastCalledWith("/sessions/s1/files?dir=src", { cache: "no-store" });
    expect(names()).toEqual(["src", "fit.py", "fit one.png", "notes.md"]);
    await act(async () => getByText("src").click());
    expect(names()).toEqual(["src", "fit one.png", "notes.md"]);
  });

  it("opens a file as a link in a reply does", async () => {
    const { getByText, store } = await shown();
    await act(async () => getByText("src").click());
    act(() => getByText("fit.py").click());
    const opened = store.getState().views[store.getState().activeView!];
    expect(opened).toMatchObject({ kind: "file", title: "fit.py", url: "/sessions/s1/file?path=src%2Ffit.py" });
    act(() => getByText("fit one.png").click());
    const picture = store.getState().views[store.getState().activeView!];
    expect(picture).toMatchObject({ kind: "image", url: "/sessions/s1/picture?path=fit%20one.png" });
  });

  it("lists the open folders again when a turn ends", async () => {
    const { fetchMock, store } = await shown();
    const before = fetchMock.mock.calls.length;
    await act(async () => store.setState({ busy: true }));
    await act(async () => store.setState({ busy: false }));
    expect(fetchMock.mock.calls.length).toBe(before + 2);
  });

  it("says why a folder cannot be listed", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    const { container, store } = renderWithStore(
      <FilesPanel view={tree} active reloadToken={0} onLoaded={() => {}} />,
    );
    act(() => store.setState({ sessionId: "s1" }));
    await act(async () => {});
    expect(container.textContent).toBe("The folder could not be listed.");
  });
});
