import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { framePool } from "./canvas/framePool";
import { createSessionStore } from "./store";
import type { SessionStore, ThreadItem } from "./store";
import type { StoreApi } from "zustand/vanilla";

let store: StoreApi<SessionStore>;
const state = () => store.getState();
const items = () => state().items;
const byKind = <K extends ThreadItem["kind"]>(kind: K) =>
  items().filter((it): it is Extract<ThreadItem, { kind: K }> => it.kind === kind);

beforeEach(() => {
  store = createSessionStore();
});

describe("assistant text streaming", () => {
  it("coalesces deltas into one assistant item and clears the thinking indicator", () => {
    state().beginWorking();
    state().handle({ type: "text", text: "Hel" });
    state().handle({ type: "text", text: "lo" });
    const msgs = byKind("assistant");
    expect(msgs).toHaveLength(1);
    expect(msgs[0].text).toBe("Hello");
    expect(state().working).toBe(false);
  });
});

describe("compaction", () => {
  const compaction = {
    type: "compaction" as const,
    text: "Context compacted automatically: summarized 16 older messages.",
    summarized: 16,
    kept: 3,
    offloaded: true,
    manual: false,
  };

  it("adds a note mid-turn without ending the turn, and later text starts a new bubble", () => {
    state().beginWorking();
    state().handle({ type: "text", text: "before" });
    state().handle(compaction);
    expect(state().busy).toBe(true);
    state().handle({ type: "text", text: "after" });
    expect(items().map((it) => it.kind)).toEqual(["assistant", "sys-note", "assistant"]);
    expect(byKind("sys-note")[0].text).toBe(compaction.text);
  });

  it("replays as the same note", () => {
    state().replay([{ type: "user", text: "q" }, compaction]);
    expect(byKind("sys-note").map((it) => it.text)).toEqual([compaction.text]);
  });
});

describe("a turn that ends with no reply", () => {
  const note = { type: "note" as const, text: "The model stopped without a reply." };

  it("shows its note after the turn's reasoning, live and on replay", () => {
    state().beginWorking();
    state().handle({ type: "reasoning", text: "thinking" });
    state().handle(note);
    state().handle({ type: "turn_end", text: "" });
    expect(items().map((it) => it.kind)).toEqual(["reasoning", "sys-note"]);
    expect(byKind("reasoning")[0].live).toBe(false);
    expect(byKind("sys-note")[0].text).toBe(note.text);

    store = createSessionStore();
    state().replay([{ type: "user", text: "q" }, { type: "reasoning", text: "thinking" }, note]);
    expect(items().map((it) => it.kind)).toEqual(["user", "reasoning", "sys-note"]);
  });
});

describe("reasoning", () => {
  it("streams into a live block and collapses it when assistant prose starts", () => {
    state().handle({ type: "reasoning", text: "thinking " });
    state().handle({ type: "reasoning", text: "hard" });
    expect(byKind("reasoning")[0]).toMatchObject({ text: "thinking hard", live: true });
    state().handle({ type: "text", text: "Answer" });
    expect(byKind("reasoning")[0].live).toBe(false);
    expect(byKind("assistant")[0].text).toBe("Answer");
  });

  it("starts a fresh assistant bubble after interleaved reasoning, in order", () => {
    // text -> reasoning -> text must render the second text AFTER the reasoning,
    // not appended back into the first bubble.
    state().handle({ type: "text", text: "first" });
    state().handle({ type: "reasoning", text: "rethink" });
    state().handle({ type: "text", text: "second" });
    const assistants = byKind("assistant");
    expect(assistants.map((a) => a.text)).toEqual(["first", "second"]);
    // The reasoning sits between the two assistant items in the thread.
    const kinds = items().map((it) => it.kind);
    expect(kinds).toEqual(["assistant", "reasoning", "assistant"]);
  });
});

describe("tool lifecycle", () => {
  it("creates one card and ends with the final terminal output", () => {
    state().handle({ type: "tool", event: "requested", name: "run_julia", tool_call_id: "1", args: { code: "1+1" } });
    state().handle({ type: "tool", event: "delta", name: "run_julia", tool_call_id: "1", content: "running…" });
    state().handle({ type: "tool", event: "finished", name: "run_julia", tool_call_id: "1", content: "2" });
    const tools = byKind("tool");
    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({ status: "done", output: "2", args: { code: "1+1" } });
  });

  it("notes what a finished call did, next to its output", () => {
    state().handle({ type: "tool", event: "requested", name: "read_file", tool_call_id: "r", args: { file_path: "a.jl" } });
    state().handle({ type: "tool", event: "finished", name: "read_file", tool_call_id: "r", content: "l1\nl2\nl3" });
    expect(byKind("tool")[0]).toMatchObject({ status: "done", output: "l1\nl2\nl3", note: "3 lines" });
  });

  it("a call first seen while the model writes it gets its arguments and clock later", () => {
    state().handle({ type: "tool", event: "composing", name: "write_file", tool_call_id: "w", at: 1000 });
    expect(byKind("tool")[0]).toMatchObject({ status: "running", args: null, startedAt: 1000 });
    state().handle({ type: "tool", event: "requested", name: "write_file", tool_call_id: "w", args: { file_path: "a.jl", content: "x\ny" }, at: 4000 });
    state().handle({ type: "tool", event: "started", name: "write_file", tool_call_id: "w", at: 5000 });
    state().handle({ type: "tool", event: "finished", name: "write_file", tool_call_id: "w", content: "Updated file a.jl", at: 5200 });
    const tools = byKind("tool");
    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({ status: "done", note: "2 lines", startedAt: 5000, endedAt: 5200 });
  });

  it("keeps the thought and the answer open while the model writes a call", () => {
    // Thinking and the call's first chunk come down separate streams: what the
    // model thought or said just before the call can arrive after it is announced.
    state().handle({ type: "reasoning", text: "Let me " });
    state().handle({ type: "tool", event: "composing", name: "read_file", tool_call_id: "r" });
    state().handle({ type: "reasoning", text: "look." });
    expect(items().map((it) => it.kind)).toEqual(["reasoning", "tool"]);
    expect(byKind("reasoning")[0]).toMatchObject({ text: "Let me look.", live: true });
    // The call whole, the message is too: what follows starts afresh.
    state().handle({ type: "tool", event: "requested", name: "read_file", tool_call_id: "r", args: {} });
    expect(byKind("reasoning")[0].live).toBe(false);
    state().handle({ type: "reasoning", text: "Next" });
    expect(items().map((it) => it.kind)).toEqual(["reasoning", "tool", "reasoning"]);

    state().handle({ type: "text", text: "Checking" });
    state().handle({ type: "tool", event: "composing", name: "grep", tool_call_id: "g" });
    state().handle({ type: "text", text: " the file." });
    expect(byKind("assistant")).toHaveLength(1);
    expect(byKind("assistant")[0].text).toBe("Checking the file.");
  });

  it("always surfaces error output", () => {
    state().handle({ type: "tool", event: "error", name: "ls", tool_call_id: "e", content: "boom" });
    expect(byKind("tool")[0]).toMatchObject({ status: "error", output: "boom" });
  });
});

describe("canvas views", () => {
  it("opens a plot view and adds an inline chip; same slot refreshes in place", () => {
    state().handle({ type: "viz", url: "/a", kind: "plot", slot: "fig", title: "First" });
    expect(state().canvasOpen).toBe(true);
    expect(state().activeView).toBe("slot:fig");
    expect(state().viewOrder).toEqual(["slot:fig"]);
    const nonce0 = state().views["slot:fig"].nonce;

    state().handle({ type: "viz", url: "/b", kind: "plot", slot: "fig", title: "Updated" });
    expect(state().viewOrder).toEqual(["slot:fig"]); // not stacked
    expect(state().views["slot:fig"].url).toBe("/b");
    expect(state().views["slot:fig"].nonce).toBe(nonce0 + 1); // forces a reload
    expect(byKind("viz-chip")).toHaveLength(2); // a fresh reference each time
  });

  it("removing the active view closes the canvas", () => {
    state().handle({ type: "viz", url: "/a", kind: "plot", slot: "fig" });
    state().removeView("slot:fig");
    expect(state().canvasOpen).toBe(false);
    expect(state().activeView).toBeNull();
  });

  it("an overview over the page makes way for what is opened, not for what arrives", () => {
    const plot = { type: "viz", url: "/a", kind: "plot", slot: "fig" } as const;
    store.setState({ panelOpen: true, panelOver: true });
    state().handle(plot);
    expect(state().panelOpen).toBe(true);
    state().openView("slot:fig");
    expect(state()).toMatchObject({ panelOpen: false, panelOver: false, canvasOpen: true });

    // Beside the chat it covers nothing, and stays.
    store.setState({ panelOpen: true, panelOver: false });
    state().openView("slot:fig");
    expect(state().panelOpen).toBe(true);
  });
});

describe("artifacts", () => {
  it("an image artifact is an inline image item and claims no canvas tab", () => {
    // Its card shows the image in full, so a tab up front is one the user never
    // asked for, sitting next to the live views the canvas exists for.
    state().handle({ type: "artifact", url: "/p.png", mime: "image/png", caption: "Fig" });
    expect(byKind("artifact-image")[0]).toMatchObject({ url: "/p.png", title: "Fig" });
    expect(Object.keys(state().views)).toHaveLength(0);
    expect(state().canvasOpen).toBe(false);
  });
  it("a picture a call made on the way is only the picture on its step", () => {
    // The agent shows large what it chooses: in its reply, or with `show`.
    const made = { type: "artifact", url: "/f.png", mime: "image/png", caption: "Fig" } as const;
    state().handle({ ...made, kind: "step", tool_call_id: "c1" });
    expect(byKind("artifact-image")).toHaveLength(0);
    expect(state().pictures).toEqual([{ url: "/f.png", title: "Fig", toolCallId: "c1" }]);
    // Shown: the card comes, and the picture is not there twice.
    state().handle({ ...made, kind: "snapshot", tool_call_id: "c2" });
    expect(byKind("artifact-image")).toHaveLength(1);
    expect(state().pictures).toHaveLength(1);
    // With no call to stand beside, it is shown as any picture.
    state().handle({ ...made, url: "/g.png", kind: "step" });
    expect(byKind("artifact-image")).toHaveLength(2);
  });
  it("opening an image registers its view on demand and shows it", () => {
    state().handle({ type: "artifact", url: "/p.png", mime: "image/png", caption: "Fig" });
    state().openImage("/p.png", "Fig");
    expect(state().views["url:/p.png"].kind).toBe("image");
    expect(state().activeView).toBe("url:/p.png");
    expect(state().canvasOpen).toBe(true);
    // Opening the same image again must not stack a duplicate tab.
    state().openImage("/p.png", "Fig");
    expect(state().viewOrder).toEqual(["url:/p.png"]);
  });
  it("a file a reply names opens in the side panel: a picture as one, another as text", () => {
    state().openFile("/sessions/s1/file?path=src%2Ffit.py", "fit.py");
    const id = state().activeView as string;
    expect(state().views[id]).toMatchObject({ kind: "file", title: "fit.py" });
    expect(state().canvasOpen).toBe(true);
    state().openFile("/sessions/s1/picture?path=out%2Ffit.png", "fit.png");
    expect(state().views[state().activeView as string].kind).toBe("image");
    // The same file again is the same tab.
    state().openFile("/sessions/s1/file?path=src%2Ffit.py", "fit.py");
    expect(state().viewOrder).toHaveLength(2);
    expect(state().activeView).toBe(id);
  });
  it("a file whose address does not decode opens as the file it names", () => {
    state().openFile("/sessions/s1/file?path=%E0%A4%A", "notes");
    expect(state().views[state().activeView as string]).toMatchObject({ kind: "file", title: "notes" });
  });
  it("a link to a plot's still opens the plot, not a second tab with the picture", () => {
    state().setSession("2026-01-02-0304-ab12", "");
    state().handle({
      type: "viz",
      url: "/live/2026-01-02-0304-ab12/s/viz/1",
      poster: "/sessions/2026-01-02-0304-ab12/artifacts/pressure.png",
      title: "Pressure",
      kind: "plot",
      slot: "pressure",
      live: true,
    });
    state().closeCanvas();
    const still = "makker-output/sessions/2026-01-02-0304-ab12-a-title/artifacts/pressure.png";
    state().openFile(`/sessions/2026-01-02-0304-ab12/picture?path=${encodeURIComponent(still)}`, "pressure.png");
    expect(state().activeView).toBe("slot:pressure");
    expect(state().canvasOpen).toBe(true);
    expect(state().viewOrder).toEqual(["slot:pressure"]);
    // So does the name the plot tool gave it.
    state().openView("slot:pressure");
    state().openFile("/sessions/2026-01-02-0304-ab12/picture?path=artifacts%2Fpressure.png", "pressure.png");
    expect(state().viewOrder).toEqual(["slot:pressure"]);
    // A picture of that name elsewhere is a picture of its own.
    state().openFile("/sessions/2026-01-02-0304-ab12/picture?path=old%2Fartifacts%2Fpressure.png", "pressure.png");
    expect(state().views[state().activeView as string].kind).toBe("image");
  });
  it("a link to the file a page was copied from opens the page, not its text", () => {
    store.setState({ project: "/home/me/project" });
    state().handle({
      type: "viz",
      url: "/sessions/s1/artifacts/pages/grid-0a1b2c3d.html",
      title: "Grid",
      kind: "page",
      file: "/home/me/project/faulted/grid.html",
    });
    state().closeCanvas();
    for (const named of ["faulted%2Fgrid.html", "%2Fhome%2Fme%2Fproject%2Ffaulted%2Fgrid.html", ".%2Ffaulted%2Fgrid.html"]) {
      state().openFile(`/sessions/s1/file?path=${named}`, "grid.html");
      expect(state().activeView).toBe("file:/home/me/project/faulted/grid.html");
      expect(state().viewOrder).toHaveLength(1);
    }
    // Another file of that name is a file of its own, the one at the project's
    // root too.
    for (const named of ["other%2Fgrid.html", "grid.html"]) {
      state().openFile(`/sessions/s1/file?path=${named}`, "grid.html");
      expect(state().views[state().activeView as string]).toMatchObject({
        kind: "file",
        url: `/sessions/s1/file?path=${named}`,
      });
    }
  });
  it("a film artifact plays in the thread", () => {
    state().handle({ type: "artifact", url: "/run.mp4", mime: "video/mp4", caption: "Run" });
    expect(byKind("artifact-video")[0]).toMatchObject({ url: "/run.mp4", title: "Run" });
    expect(Object.keys(state().views)).toHaveLength(0);
  });
  it("a non-image artifact is just a file link, no view", () => {
    state().handle({ type: "artifact", url: "/f.csv", mime: "text/csv", caption: "Data" });
    expect(byKind("artifact-file")[0]).toMatchObject({ url: "/f.csv", caption: "Data" });
    expect(Object.keys(state().views)).toHaveLength(0);
  });
});

describe("interrupts", () => {
  it("records the pending approval and frees the composer", () => {
    state().beginWorking();
    state().handle({
      type: "interrupt",
      interrupt_id: "x",
      actions: [{ name: "execute" }],
      allowed_decisions: ["approve", "reject"],
      allowlist: [],
    });
    expect(state().busy).toBe(false);
    expect(state().pending?.actions[0].name).toBe("execute");
    state().clearInterrupt();
    expect(state().pending).toBeNull();
  });

  it("drops the card and shows the turn running when the server resolves it itself", () => {
    // /approval-mode auto with a card on screen: the server resumes the turn.
    state().handle({
      type: "interrupt",
      interrupt_id: "x",
      actions: [{ name: "execute" }],
      allowed_decisions: ["approve", "reject"],
      allowlist: [],
    });
    state().handle({ type: "interrupt_resolved" });
    expect(state().pending).toBeNull();
    expect(state().busy).toBe(true);
    expect(state().working).toBe(true);
  });

  it("shows every pending interrupt on one card, offering what all of them allow", () => {
    // The server applies one decision to all of them.
    const card = (id: string, name: string, allowed: string[], allowlist: string[]) => ({
      type: "interrupt" as const,
      interrupt_id: id,
      actions: [{ name }],
      allowed_decisions: allowed,
      allowlist,
    });
    state().handle(card("a", "write_file", ["approve", "reject"], ["file_edits"]));
    state().handle(card("b", "execute", ["approve", "reject", "respond"], []));
    state().handle(card("a", "write_file", ["approve", "reject"], ["file_edits"])); // re-sent
    expect(state().pending).toMatchObject({ ids: ["a", "b"], allowed: ["approve", "reject"], allowlist: [] });
    expect(state().pending?.actions.map((a) => a.name)).toEqual(["write_file", "execute"]);
  });
});

describe("context meter", () => {
  const meter = { model: "openai:m", window: 1000, compact_at: 850, offload_at: 595, used: 260, estimated: false };
  it("takes the meter from each context message", () => {
    state().handle({ type: "context", ...meter });
    expect(state().context).toEqual(meter);
    state().handle({ type: "context", ...meter, used: 400 });
    expect(state().context?.used).toBe(400);
  });
  it("takes the meter from the snapshot, and keeps none when it has none", () => {
    state().handle({ type: "snapshot", messages: [], turn: [], busy: false, model: null, context: meter });
    expect(state().context).toEqual(meter);
    state().handle({ type: "snapshot", messages: [], turn: [], busy: false, model: null });
    expect(state().context).toBeNull();
  });
  it("takes the approval mode from the snapshot, and a change while the agent works", () => {
    state().handle({
      type: "snapshot", messages: [], turn: [], busy: false, model: null, approval_mode: "ask",
    });
    expect(state().approvalMode).toBe("ask");
    state().beginWorking();
    state().handle({ type: "approval_mode", mode: "auto" });
    expect(state().approvalMode).toBe("auto");
    expect(state().working).toBe(true); // the turn goes on
    state().handle({ type: "snapshot", messages: [], turn: [], busy: false, model: null });
    expect(state().approvalMode).toBeNull();
  });
});

describe("side outputs do not clear the thinking indicator", () => {
  it("keeps working through context ticks and viz, clears on text", () => {
    state().beginWorking();
    state().handle({ type: "context", window: 1000, used: 10 });
    expect(state().working).toBe(true);
    state().handle({ type: "viz", url: "/a", kind: "plot" });
    expect(state().working).toBe(true);
    state().handle({ type: "text", text: "done" });
    expect(state().working).toBe(false);
  });
});

describe("turn end / error / notice", () => {
  it("turn_end clears busy and collapses live reasoning", () => {
    state().handle({ type: "reasoning", text: "mid" });
    state().beginWorking();
    state().handle({ type: "turn_end", text: "" });
    expect(state().busy).toBe(false);
    expect(state().working).toBe(false);
    expect(byKind("reasoning")[0].live).toBe(false);
  });

  it("a stopped turn stops the spinner of the tool it interrupted", () => {
    state().handle({ type: "tool", event: "requested", name: "run_julia", tool_call_id: "c1" });
    state().handle({ type: "turn_end", text: "", cancelled: true });
    expect(byKind("tool")[0].status).toBe("stopped");
    // A turn that ends normally settles a card that never heard its end as done,
    // which is how the record replays it.
    state().handle({ type: "tool", event: "requested", name: "write_todos", tool_call_id: "c2" });
    state().handle({ type: "turn_end", text: "" });
    expect(byKind("tool").map((t) => t.status)).toEqual(["stopped", "done"]);
  });

  it("an error offers to retry the prompt that failed, once one was sent", () => {
    state().handle({ type: "error", message: "first" });
    expect(byKind("error")[0].retry).toBeNull();
    state().startTurn("hello");
    state().handle({ type: "error", message: "second" });
    state().startTurn("again");
    expect(byKind("error").map((e) => e.retry)).toEqual([null, "hello"]);
  });

  it("a declined call's card shows it was rejected instead of spinning", () => {
    const args = { file_path: "a.txt", content: "x" };
    state().handle({ type: "tool", event: "requested", name: "write_file", tool_call_id: "w", args });
    state().handle({ type: "tool", event: "requested", name: "read_file", tool_call_id: "r", args: {} });
    state().markRejected([{ name: "write_file", args }]);
    expect(byKind("tool").map((t) => t.status)).toEqual(["rejected", "running"]);
  });

  it("notice clears busy and adds a system note", () => {
    state().beginWorking();
    state().handle({ type: "notice", text: "Compacted." });
    expect(state().busy).toBe(false);
    expect(byKind("sys-note")[0].text).toBe("Compacted.");
  });

  it("a command's late answer leaves a turn begun since alone, unless the page waits for it", () => {
    state().startTurn("hello");
    state().handle({ type: "text", text: "Working " });
    state().handle({ type: "error", message: "no such model", command: "set_model" });
    state().handle({ type: "notice", text: "Added /data.", command: "add_dir" });
    state().handle({ type: "text", text: "on it" });
    expect(state().busy).toBe(true);
    expect(byKind("assistant").map((it) => it.text)).toEqual(["Working on it"]);
    expect(byKind("error")[0].retry).toBeNull(); // the prompt did not fail
    expect(byKind("sys-note")[0].text).toBe("Added /data.");

    state().handle({ type: "error", message: "no model", command: "compact" });
    expect(state().busy).toBe(false);
    expect(byKind("error")[1].retry).toBeNull();
  });
});

describe("ui history_changed is internal (no thread item)", () => {
  it("does not surface as a ui-note", () => {
    state().handle({ type: "ui", action: "history_changed", payload: { title: "x" } });
    expect(byKind("ui-note")).toHaveLength(0);
    state().handle({ type: "ui", action: "well_placed", payload: { id: 3 } });
    expect(byKind("ui-note")[0].action).toBe("well_placed");
  });
});

describe("replay", () => {
  it("reconstructs a recorded conversation and opens the last view", () => {
    state().replay([
      { type: "user", text: "hi" },
      { type: "assistant", text: "hello" },
      { type: "tool", event: "requested", name: "ls", tool_call_id: "1" },
      { type: "tool", event: "finished", name: "ls", tool_call_id: "1", content: "['a/']" },
      { type: "viz", url: "/p.png", kind: "plot", slot: "fig" },
    ]);
    expect(byKind("user")[0].text).toBe("hi");
    expect(byKind("assistant")[0].text).toBe("hello");
    expect(byKind("tool")[0].status).toBe("done");
    expect(state().canvasOpen).toBe(true);
    expect(state().liveAssistantId).toBeNull();
  });
});

describe("snapshot", () => {
  it("replaces the page and carries on with a running turn", () => {
    state().setSession("s1", "model · s1");
    state().addSysNote("from before the reconnect");
    state().handle({
      type: "snapshot",
      messages: [{ type: "user", text: "simulate it" }],
      busy: true,
      model: null,
      turn: [
        { type: "tool", event: "requested", name: "run_julia", tool_call_id: "c1" },
        {
          type: "tool", event: "delta", name: "run_julia", tool_call_id: "c1",
          content: "step 1", replace: true,
        },
        { type: "text", text: "Hal" },
      ],
    });
    state().handle({ type: "text", text: "fway" }); // the turn goes on, live

    expect(items().map((it) => it.kind)).toEqual(["user", "tool", "assistant"]);
    expect(byKind("tool")[0]).toMatchObject({ status: "running", output: "step 1" });
    expect(byKind("assistant")[0].text).toBe("Halfway");
    expect(state().busy).toBe(true);
    expect(state().sessionId).toBe("s1");
    expect(state().meta).toBe("model · s1");
  });

  it("times a running turn from when it began, whatever the server's clock says", () => {
    const serverNow = Date.now() - 3_600_000; // the server's clock is an hour behind
    state().handle({
      type: "snapshot",
      messages: [],
      busy: true,
      model: null,
      started_at: serverNow - 90_000,
      now: serverNow,
      turn: [
        { type: "tool", event: "started", name: "run_julia", tool_call_id: "c1", at: serverNow - 30_000 },
      ],
    });
    expect(Date.now() - (state().turnStartedAt ?? 0)).toBeGreaterThanOrEqual(90_000);
    expect(Date.now() - (state().turnStartedAt ?? 0)).toBeLessThan(91_000);
    expect(Date.now() - (byKind("tool")[0].startedAt ?? 0)).toBeLessThan(31_000);
    expect(Date.now() - (byKind("tool")[0].startedAt ?? 0)).toBeGreaterThanOrEqual(30_000);
  });

  it("leaves the composer free when no turn is running", () => {
    state().handle({
      type: "snapshot", messages: [{ type: "user", text: "hi" }], busy: false, turn: [], model: null,
    });
    expect(byKind("user")[0].text).toBe("hi");
    expect(state().busy).toBe(false);
  });

  it("keeps each time a REPL got ready, with what is said of it as it comes", () => {
    const setup = {
      type: "repl_setup" as const, name: "Julia", task: null, at: 1000, ran: 4000, status: "running" as const,
      step: "Compiling", done: 0, total: 3, log: "Compiling\n",
    };
    const ended = { ...setup, at: 500, ran: 9000, status: "done" as const, log: "Starting\n" };
    const its = { ...setup, task: "t1", log: "Starting\n" };
    vi.spyOn(Date, "now").mockReturnValue(50_000);
    state().handle({
      type: "snapshot", messages: [], turn: [], model: null, busy: true, setups: [ended, setup, its],
    });
    // One of the record is timed as its calls are, and one under way by this page's clock.
    expect(state().setups.map((s) => [s.startedAt, s.endedAt])).toEqual([
      [500, 9500],
      [46_000, undefined],
      [46_000, undefined],
    ]);
    const repls = [{ name: "Julia", environment: null, running: false }];
    state().setConfig({ plugins: { plugins: [], problems: [], repls } });
    state().handle({ type: "text", text: "Reading the examples" });
    state().handle({ ...setup, ran: 5000, done: 2, log: "a\nb\n" });
    expect(state().setups[1]).toMatchObject({ done: 2, log: "Compiling\na\nb\n", startedAt: 46_000 });
    expect(state().plugins?.repls).toEqual(repls);
    state().handle({ ...setup, ran: 6000, status: "done", log: "c\n" });
    expect(state().setups[1]).toMatchObject({ status: "done", log: "Compiling\na\nb\nc\n", endedAt: 52_000 });
    expect(state().setups[2]).toMatchObject({ status: "running", log: "Starting\n" });
    // Its packages were prepared, which starts nothing.
    expect(state().plugins?.repls).toEqual(repls);
    // Once started it runs, before the list is read again. The turn goes on.
    state().handle({ ...setup, at: 2000, status: "done", log: "Starting Julia\nLoading\n" });
    expect(state().plugins?.repls?.[0].running).toBe(true);
    expect(state().busy).toBe(true);
    vi.restoreAllMocks();
  });
});

describe("reset", () => {
  it("clears the thread and canvas but keeps config", () => {
    state().setConfig({ welcome: { display_name: "BattMo", examples: [] }, model: "anthropic:claude" });
    state().startTurn("hi");
    state().handle({ type: "viz", url: "/a", kind: "plot" });
    state().reset();
    expect(state().items).toHaveLength(0);
    expect(state().canvasOpen).toBe(false);
    expect(Object.keys(state().views)).toHaveLength(0);
    expect(state().welcome?.display_name).toBe("BattMo");
    expect(state().model).toBe("anthropic:claude");
  });

  it("keeps the provider key status across a reset (it is account-wide)", () => {
    state().setCredentials([
      {
        provider: "openai",
        label: "OpenAI",
        env_var: "OPENAI_API_KEY",
        is_set: true,
        masked: "sk-***z",
        source: "file",
        shadowed: false,
      },
    ]);
    state().reset();
    expect(state().credentials).toHaveLength(1);
  });
});

describe("the side panel over a reconnect", () => {
  const plot = { type: "viz" as const, url: "/live/s1/viz/res", kind: "plot", slot: "res", live: true, poster: "/res.png" };
  const other = { type: "viz" as const, url: "/other.png", kind: "plot", slot: "other" };
  const snapshot = (...messages: (typeof plot | typeof other)[]) =>
    state().handle({ type: "snapshot", messages, turn: [], busy: false, model: "m" });

  it("stays as the user had it, with what came meanwhile behind a tab of its own", () => {
    state().setSession("s1", "");
    snapshot(plot);
    state().setViewMode("slot:res", "fill");
    state().openStudy("assumptions");
    state().setCanvasFull(true);
    state().setSession("s1", "");
    snapshot({ ...plot, url: "/live/s1/viz/res2" }, other);
    expect(state()).toMatchObject({ canvasOpen: true, canvasFull: true, activeView: "study" });
    expect(state().study.tab).toBe("assumptions");
    expect(state().viewOrder).toEqual(["slot:res", "study", "slot:other"]);
    expect(state().views["slot:res"]).toMatchObject({ url: "/live/s1/viz/res2", mode: "fill" });

    // Closed is closed: the panel, and a tab of it.
    state().removeView("slot:res");
    state().closeCanvas();
    snapshot(plot, other);
    expect(state().canvasOpen).toBe(false);
    expect(state().viewOrder).toEqual(["study", "slot:other"]);
    expect(state().views["slot:res"]).toMatchObject({ closed: true, live: false });
  });

  it("is another chat's own, also where the page comes back from one that never arrived", () => {
    state().setSession("s1", "");
    snapshot(plot);
    state().openFiles();
    state().setSession("s2", "");
    snapshot(other);
    expect(state().viewOrder).toEqual(["slot:other"]);
    expect(state().activeView).toBe("slot:other");
    // A new chat, left before it was there.
    state().reset();
    state().setSession("s2", "");
    snapshot(other);
    expect(state()).toMatchObject({ canvasOpen: true, activeView: "slot:other" });
  });
});

describe("api-keys modal", () => {
  it("opens with a required provider and closes back to empty", () => {
    const required = { provider: "openai", label: "OpenAI", env_var: "OPENAI_API_KEY" };
    state().openApiKeys(required);
    expect(state().apiKeys).toEqual({ open: true, required });
    state().closeApiKeys();
    expect(state().apiKeys).toEqual({ open: false, required: null });
  });
});

describe("view sizing mode", () => {
  it("a viz carries its live/record/size fields into the view", () => {
    state().handle({
      type: "viz",
      url: "/live/s/viz/res",
      kind: "plot",
      slot: "res",
      live: true,
      record: "artifacts/res.png",
      width: 1600,
      height: 900,
    });
    const v = state().views["slot:res"];
    expect(v.live).toBe(true);
    expect(v.record).toBe("artifacts/res.png");
    expect([v.width, v.height]).toEqual([1600, 900]);
    expect(v.mode).toBeUndefined(); // unset: the stage defaults to "scale"
  });

  it("setViewMode flips the mode and a same-slot refresh keeps the choice", () => {
    state().handle({ type: "viz", url: "/a", kind: "plot", slot: "res", width: 800, height: 600 });
    state().setViewMode("slot:res", "fill");
    expect(state().views["slot:res"].mode).toBe("fill");
    state().handle({ type: "viz", url: "/b", kind: "plot", slot: "res", width: 800, height: 600 });
    expect(state().views["slot:res"].mode).toBe("fill"); // the user's choice survives
    expect(state().views["slot:res"].url).toBe("/b");
  });
});

describe("replayed live views and the frame pool", () => {
  afterEach(() => framePool.clear());

  const liveViz = {
    type: "viz" as const,
    url: "/live/s1/viz/res",
    kind: "plot",
    slot: "res",
    live: true,
    poster: "/sessions/s1/artifacts/res.png",
    record: "artifacts/res.png",
    width: 1600,
    height: 900,
  };

  it("a replayed live view adopts its frame when it survives in the pool", () => {
    state().setSession("s1", "");
    framePool.register({
      sessionId: "s1",
      viewId: "slot:res",
      url: liveViz.url,
      title: "res",
      nonce: 2,
    });
    state().replay([liveViz]);
    const v = state().views["slot:res"];
    expect(v.live).toBe(true);
    expect(v.url).toBe(liveViz.url);
    expect(v.nonce).toBe(2); // aligned with the mounted frame's reload token
  });

  it("a replayed live view without its frame stays live, on a fresh frame", () => {
    // After a reload: the server still serves the figure, and a new view takes
    // it over, so the plot comes back interactive rather than as its poster.
    state().setSession("s1", "");
    state().replay([liveViz]);
    const v = state().views["slot:res"];
    expect(v.live).toBe(true);
    expect(v.url).toBe(liveViz.url);
    expect(v.nonce).toBe(0);
  });

  it("a figure the server no longer serves replays as its poster", () => {
    // The server sends the poster, not live, and the stale frame is let go.
    state().setSession("s1", "");
    framePool.register({
      sessionId: "s1",
      viewId: "slot:res",
      url: liveViz.url,
      title: "res",
      nonce: 0,
    });
    state().replay([{ ...liveViz, live: false, url: liveViz.poster }]);
    const v = state().views["slot:res"];
    expect(v.live).toBe(false);
    expect(v.url).toBe(liveViz.poster);
    expect(v.record).toBe("artifacts/res.png"); // regenerate stays available
    expect(framePool.has("s1", "slot:res", liveViz.url)).toBe(false);
  });

  it("downgradeView releases the frame and falls back to the poster", () => {
    state().setSession("s1", "");
    state().handle(liveViz);
    framePool.register({
      sessionId: "s1",
      viewId: "slot:res",
      url: liveViz.url,
      title: "res",
      nonce: 0,
    });
    state().downgradeView("slot:res");
    expect(framePool.has("s1", "slot:res", liveViz.url)).toBe(false);
    const v = state().views["slot:res"];
    expect(v.live).toBe(false);
    expect(v.url).toBe(liveViz.poster);
  });

  it("removing a view releases its pooled frame", () => {
    state().setSession("s1", "");
    state().handle(liveViz);
    framePool.register({
      sessionId: "s1",
      viewId: "slot:res",
      url: liveViz.url,
      title: "res",
      nonce: 0,
    });
    state().removeView("slot:res");
    expect(framePool.has("s1", "slot:res", liveViz.url)).toBe(false);
  });
});

describe("closed views and the thread chip", () => {
  const liveViz = {
    type: "viz" as const,
    url: "/live/s1/viz/res",
    kind: "plot",
    slot: "res",
    live: true,
    poster: "/sessions/s1/artifacts/res.png",
    record: "artifacts/res.png",
    width: 1600,
    height: 900,
  };

  it("a closed view keeps its record and the chip reopens it downgraded", () => {
    state().setSession("s1", "");
    state().handle(liveViz);
    state().removeView("slot:res");
    expect(state().canvasOpen).toBe(false);
    const kept = state().views["slot:res"];
    expect(kept.closed).toBe(true);
    expect(kept.live).toBe(false); // its frame is gone; a fresh one would corrupt
    expect(kept.url).toBe(liveViz.poster);
    expect(kept.record).toBe("artifacts/res.png"); // regenerate stays available

    // The chip in the thread calls openView: the tab re-pins and shows again.
    state().openView("slot:res");
    expect(state().canvasOpen).toBe(true);
    expect(state().activeView).toBe("slot:res");
    expect(state().viewOrder).toEqual(["slot:res"]);
    expect(state().views["slot:res"].closed).toBe(false);
  });

  it("a fresh viz on a closed slot re-pins its tab", () => {
    state().setSession("s1", "");
    state().handle(liveViz);
    state().removeView("slot:res");
    expect(state().viewOrder).toEqual([]);
    state().handle({ ...liveViz, url: "/live/s1/viz/res" });
    expect(state().viewOrder).toEqual(["slot:res"]);
    expect(state().views["slot:res"].closed).toBe(false);
    expect(state().views["slot:res"].live).toBe(true);
  });
});

describe("failed tool calls", () => {
  const ended = (event: "finished" | "error", content: string) => {
    state().handle({ type: "tool", event: "requested", name: "run_julia", tool_call_id: "c1", args: {} });
    state().handle({ type: "tool", event, name: "run_julia", tool_call_id: "c1", content });
  };

  it("an error event marks the step failed and keeps what it printed", () => {
    ended("error", "printed first\nERROR: UndefVarError: `x` not defined");
    const [step] = byKind("tool");
    expect(step.status).toBe("error");
    expect(step.output).toContain("printed first");
  });

  it("the event decides, not the text: a finished call that printed ERROR is done", () => {
    ended("finished", "ERROR_CODES = {1: 'bad'}");
    expect(byKind("tool")[0].status).toBe("done");
  });
});

describe("the turn clock", () => {
  it("starts with the turn and stops when it ends", () => {
    state().startTurn("go");
    expect(state().turnStartedAt).not.toBeNull();
    state().handle({ type: "turn_end", text: "" });
    expect(state().turnStartedAt).toBeNull();
  });
});
