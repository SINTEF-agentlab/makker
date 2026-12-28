import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type JobInfo, type JobsListing } from "./api";
import { PanelToggle, SessionPanel } from "./components/SessionPanel";
import { renderWithStore } from "./test/util";

function job(id: string, state: string, extra: Partial<JobInfo> = {}): JobInfo {
  return {
    id,
    kind: "process",
    title: `sweep ${id}`,
    command: `run ${id}`,
    state,
    elapsed: "",
    cores: 1,
    repl: null,
    ...extra,
  };
}

const listing: JobsListing = {
  enabled: true,
  jobs: [
    job("job-3", "queued"),
    job("job-2", "running", { elapsed: "2 min 5 s", cores: 4 }),
    job("eval-1", "running", {
      kind: "eval",
      title: "A long call",
      command: null,
      elapsed: "40 s",
    }),
    job("job-1", "failed", { elapsed: "12 s" }),
  ],
};

function open(jobs: JobsListing = listing) {
  const utils = renderWithStore(<SessionPanel />);
  vi.spyOn(api, "jobs").mockResolvedValue(jobs);
  act(() => utils.store.setState({ sessionId: "s1", jobs, panelOpen: true }));
  return utils;
}

const row = (name: string) => screen.getByText(name).closest(".panel-job") as HTMLElement;

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  localStorage.clear();
});

describe("the session panel's jobs", () => {
  it("lists what runs or waits before what ended, each with its state and time", () => {
    const { container } = open();
    expect([...container.querySelectorAll(".panel-job .panel-name")].map((n) => n.textContent)).toEqual(
      ["sweep job-3", "sweep job-2", "A long call", "sweep job-1"],
    );
    expect(within(row("sweep job-2")).getByText("Running · 2 min 5 s")).toBeTruthy();
    expect(within(row("sweep job-3")).getByText("Queued")).toBeTruthy();
    expect(within(row("sweep job-1")).getByText("Failed · 12 s").className).toContain("warn");
    // A command that runs or waits can be stopped; a call in the session, or one
    // that ended, cannot.
    expect(within(row("sweep job-2")).getByRole("button", { name: "Stop" })).toBeTruthy();
    expect(within(row("sweep job-3")).getByRole("button", { name: "Stop" })).toBeTruthy();
    expect(within(row("A long call")).queryByRole("button", { name: "Stop" })).toBeNull();
    expect(within(row("sweep job-1")).queryByRole("button", { name: "Stop" })).toBeNull();
  });

  it("opens a job on its command and the end of its output", async () => {
    open();
    const read = vi
      .spyOn(api, "job")
      .mockResolvedValue({ ...listing.jobs[1], output: "step 4 of 9" });
    fireEvent.click(within(row("sweep job-2")).getByRole("button", { name: /^sweep job-2/ }));
    expect((await screen.findByText("step 4 of 9")).closest("pre.job-log")).toBeTruthy();
    expect(read).toHaveBeenCalledWith("s1", "job-2");
    expect(screen.getByText("run job-2")).toBeTruthy();
    expect(screen.getByText("job-2 · 4 cores")).toBeTruthy();
  });

  it("follows a running job's output at each reading of the list", async () => {
    // An hour in, a job's time in words stands still for a minute at a time.
    const reading = (state: string) => ({
      enabled: true,
      jobs: [job("job-2", state, { elapsed: "1 h 5 min" })],
    });
    const { store } = open(reading("running"));
    const read = vi.spyOn(api, "job");
    const says = (output: string) => read.mockResolvedValue({ ...reading("running").jobs[0], output });

    says("step 4 of 9");
    fireEvent.click(within(row("sweep job-2")).getByRole("button", { name: /^sweep job-2/ }));
    expect(await screen.findByText("step 4 of 9")).toBeTruthy();
    says("step 5 of 9");
    act(() => store.setState({ jobs: reading("running") }));
    expect(await screen.findByText("step 5 of 9")).toBeTruthy();

    // Its end is read once; what has ended says no more.
    says("done");
    act(() => store.setState({ jobs: reading("done") }));
    expect(await screen.findByText("done")).toBeTruthy();
    act(() => store.setState({ jobs: reading("done") }));
    expect(read).toHaveBeenCalledTimes(3);
  });

  it("stops a job, and says why one could not be stopped", async () => {
    open();
    const stop = vi
      .spyOn(api, "stopJob")
      .mockResolvedValueOnce(listing.jobs[1])
      .mockRejectedValueOnce(new Error("no such job"));
    fireEvent.click(within(row("sweep job-2")).getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stop).toHaveBeenCalledWith("s1", "job-2"));
    // It can take some seconds to end.
    expect(within(row("sweep job-2")).getByRole("button", { name: "Stopping" })).toBeTruthy();
    fireEvent.click(within(row("sweep job-3")).getByRole("button", { name: "Stop" }));
    expect(await screen.findByText("no such job")).toBeTruthy();
    expect(within(row("sweep job-3")).getByRole("button", { name: "Stop" })).toBeTruthy();
  });

  it("keeps the ended ones to the newest few until asked for the rest", () => {
    const ended = Array.from({ length: 6 }, (_, i) => job(`old-${i}`, "done"));
    const { container } = open({ enabled: true, jobs: [job("job-9", "running"), ...ended] });
    expect(container.querySelectorAll(".panel-job").length).toBe(4);
    fireEvent.click(screen.getByRole("button", { name: "3 more" }));
    expect(container.querySelectorAll(".panel-job").length).toBe(7);
  });

  it("are left out until there is one, and where the session keeps no jobs", () => {
    const { store } = open({ enabled: true, jobs: [] });
    expect(screen.queryByRole("region", { name: "Jobs" })).toBeNull();
    act(() => store.setState({ jobs: listing }));
    expect(within(screen.getByRole("region", { name: "Jobs" })).getByText("3 going")).toBeTruthy();
    act(() => store.setState({ jobs: { enabled: false, jobs: [] } }));
    expect(screen.queryByRole("region", { name: "Jobs" })).toBeNull();
  });
});

describe("jobs while the panel is hidden", () => {
  it("are counted on the panel's button, which shows the panel", () => {
    const { store } = renderWithStore(<PanelToggle />);
    vi.spyOn(api, "jobs").mockResolvedValue(listing);
    vi.spyOn(api, "mcp").mockResolvedValue(null);
    act(() => store.setState({ sessionId: "s1", jobs: listing }));
    const button = screen.getByRole("button", { name: "Overview" });
    expect(button.textContent).toBe("3");
    expect(button.title).toBe("Show the overview (3 jobs going)");
    expect(button.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(button);
    expect(store.getState().panelOpen).toBe(true);
    expect(localStorage.getItem("makker.panel")).toBe("open");
    // The same button, lit, hides it again; shown, the panel does the counting.
    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(button.className).toContain("on");
    expect(button.textContent).toBe("");
    fireEvent.click(button);
    expect(store.getState().panelOpen).toBe(false);
    expect(localStorage.getItem("makker.panel")).toBe("closed");
  });

  it("steps aside where the chat has no room beside it, and comes back when it has", () => {
    const { store, controller } = renderWithStore(<PanelToggle />);
    vi.spyOn(api, "jobs").mockResolvedValue(listing);
    vi.spyOn(api, "mcp").mockResolvedValue(null);
    act(() => store.setState({ sessionId: "s1" }));
    act(() => controller.overview.setPanel(true));
    act(() => controller.overview.fitPanel(false));
    expect(store.getState().panelOpen).toBe(false);
    expect(localStorage.getItem("makker.panel")).toBe("open"); // still wanted
    act(() => controller.overview.fitPanel(true));
    expect(store.getState()).toMatchObject({ panelOpen: true, panelOver: false });

    // Turned on where there is no room, it lies over the chat until there is.
    act(() => controller.overview.fitPanel(false));
    act(() => controller.overview.setPanel(true));
    expect(store.getState()).toMatchObject({ panelOpen: true, panelOver: true });
    act(() => controller.overview.fitPanel(true));
    expect(store.getState()).toMatchObject({ panelOpen: true, panelOver: false });

    // Turned off while it stood aside, it stays off when the room comes back.
    act(() => controller.overview.fitPanel(false));
    act(() => controller.overview.setPanel(false));
    act(() => controller.overview.fitPanel(true));
    expect(store.getState().panelOpen).toBe(false);
  });

  it("are read again while one is going, and rest when none is", async () => {
    vi.useFakeTimers();
    const { store, controller } = renderWithStore(<PanelToggle />);
    act(() => store.setState({ sessionId: "s1" }));
    const read = vi
      .spyOn(api, "jobs")
      .mockResolvedValueOnce(listing)
      .mockResolvedValue({ enabled: true, jobs: [job("job-1", "done")] });
    await act(() => controller.overview.refreshJobs());
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(read).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(20000));
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("stay through a reading that fails, and are read again", async () => {
    vi.useFakeTimers();
    const { store, controller } = renderWithStore(<PanelToggle />);
    act(() => store.setState({ sessionId: "s1" }));
    const read = vi
      .spyOn(api, "jobs")
      .mockResolvedValueOnce(listing)
      .mockResolvedValueOnce(null)
      .mockResolvedValue(listing);
    await act(() => controller.overview.refreshJobs());
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Overview" }).textContent).toBe("3");
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(read).toHaveBeenCalledTimes(3);
  });

  it("go once their session answers no more, and are then left alone", async () => {
    vi.useFakeTimers();
    const { store, controller } = renderWithStore(<PanelToggle />);
    act(() => store.setState({ sessionId: "s1" }));
    const read = vi.spyOn(api, "jobs").mockResolvedValueOnce(listing).mockResolvedValue(null);
    await act(() => controller.overview.refreshJobs());
    await act(() => vi.advanceTimersByTimeAsync(60000));
    expect(store.getState().jobs).toBeNull();
    expect(read).toHaveBeenCalledTimes(5);
  });
});
