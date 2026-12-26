import { act, fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PictureViewer } from "./components/Pictures";
import { StepGroup } from "./components/messages";
import type { ThreadItem } from "./store";
import { renderWithStore } from "./test/util";

type Tool = Extract<ThreadItem, { kind: "tool" }>;

const call = (id: string, name: string): Tool => ({
  kind: "tool",
  id,
  toolCallId: id,
  name,
  label: name,
  args: {},
  status: "done",
  output: "",
});

function chat(images: number) {
  const steps = [call("c1", "run_python"), call("c2", "plot_julia")];
  const utils = renderWithStore(
    <>
      <StepGroup steps={steps} />
      <PictureViewer />
    </>,
  );
  act(() => {
    const { handle } = utils.store.getState();
    for (let i = 1; i <= images; i++) {
      handle({
        type: "artifact",
        url: `/fig${i}.png`,
        mime: "image/png",
        caption: `Figure ${i}`,
        tool_call_id: "c1",
      });
    }
    // A plot is a view in the side panel; its still is the call's picture.
    handle({
      type: "viz",
      url: "/live/plot",
      kind: "plot",
      title: "Saturation",
      slot: "fig",
      poster: "/plot.png",
      tool_call_id: "c2",
    });
  });
  return utils;
}

const names = () =>
  screen.getAllByRole("button", { name: /^View / }).map((b) => b.getAttribute("aria-label"));

describe("a call's pictures on its line", () => {
  it("are those of its own subagent, when two have calls with the same id", () => {
    const steps = [{ ...call("read:0", "run_python"), task: "t1" }];
    const { store } = renderWithStore(
      <>
        <StepGroup steps={steps} />
        <StepGroup steps={[call("t2", "task")]} />
      </>,
    );
    act(() => {
      for (const task of ["t1", "t2"]) {
        store.getState().handle({
          type: "artifact",
          url: `/${task}.png`,
          mime: "image/png",
          kind: "step",
          caption: task,
          tool_call_id: "read:0",
          task,
        });
      }
    });
    // The second line is the chat's own, for the subagent that drew the other.
    expect(names()).toEqual(["View t1", "View t2"]);
  });

  it("are small at the end of the steps' line, and of each step's own once opened", () => {
    const { store } = chat(2);
    expect(store.getState().pictures.map((p) => p.url)).toEqual([
      "/fig1.png",
      "/fig2.png",
      "/plot.png",
    ]);
    expect(names()).toEqual(["View Figure 1", "View Figure 2", "View Saturation"]);

    fireEvent.click(screen.getByText("Ran Python, made a plot"));
    const rows = [...document.querySelectorAll<HTMLElement>(".steps .step")];
    expect(rows.map((row) => within(row).getAllByRole("button", { name: /^View / }).length)).toEqual(
      [2, 1],
    );
    expect(names()).toHaveLength(3); // the opened line leaves them to its steps
  });

  it("past four are a count", () => {
    chat(6);
    expect(names()).toEqual([
      "View Figure 1",
      "View Figure 2",
      "View Figure 3",
      "View Figure 4",
      "View 3 more pictures",
    ]);
  });

  it("the one under the pointer shows larger", () => {
    chat(1);
    fireEvent.mouseEnter(screen.getByRole("button", { name: "View Figure 1" }));
    expect(document.querySelector(".thumb-peek")?.getAttribute("src")).toBe("/fig1.png");
    fireEvent.mouseLeave(screen.getByRole("button", { name: "View Figure 1" }));
    expect(document.querySelector(".thumb-peek")).toBeNull();
  });
});

describe("the picture viewer", () => {
  it("opens on a picture and steps through the chat's others", () => {
    chat(2);
    fireEvent.click(screen.getByRole("button", { name: "View Figure 2" }));
    const viewer = within(screen.getByRole("dialog", { name: "Pictures" }));
    expect(viewer.getByText("2 of 3")).toBeTruthy();
    expect(viewer.getByRole("img", { name: "Figure 2" }).getAttribute("src")).toBe("/fig2.png");

    fireEvent.keyDown(document, { key: "ArrowRight" });
    expect(viewer.getByRole("img", { name: "Saturation" })).toBeTruthy();
    expect(viewer.getByRole("button", { name: "Next picture" }).hasAttribute("disabled")).toBe(true);
    fireEvent.keyDown(document, { key: "ArrowRight" }); // the last one: stays
    expect(viewer.getByText("3 of 3")).toBeTruthy();
    fireEvent.click(viewer.getByRole("button", { name: "Previous picture" }));
    fireEvent.keyDown(document, { key: "ArrowLeft" });
    expect(viewer.getByText("1 of 3")).toBeTruthy();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("hands a picture to the side panel: a plot's own view, else an image tab", () => {
    const { store } = chat(1);
    fireEvent.click(screen.getByRole("button", { name: "View Saturation" }));
    fireEvent.click(screen.getByRole("button", { name: "Open in panel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(store.getState().activeView).toBe("slot:fig");

    fireEvent.click(screen.getByRole("button", { name: "View Figure 1" }));
    fireEvent.click(screen.getByRole("button", { name: "Open in panel" }));
    expect(store.getState().views["url:/fig1.png"].kind).toBe("image");
    expect(store.getState().activeView).toBe("url:/fig1.png");
  });
});
