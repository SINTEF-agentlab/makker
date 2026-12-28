// Updating Makker from the page: the dialog, the update's output as it runs, and
// the reload into the server that comes back.

import type { StoreApi } from "zustand/vanilla";

import { api, type SysimageChoice, type UpdateStatus } from "./api";
import { desktop } from "./desktop";
import { failureMessage, sleep } from "./requests";
import { readStored, writeStored } from "./storage";
import type { SessionStore } from "./store";

// Status readings in a row an update may leave unanswered before the page takes
// it as restarting.
const UPDATE_UNANSWERED = 5;

// Remembers across the reload into an updated server that the page asked for it.
const UPDATED_KEY = "ja_updated";

/** What an update needs of the page: the server closes every session for it. */
interface Page {
  leaveSession(): void;
  returnToSession(): void;
  /** Say something in the thread the page will show once its chat is back. */
  noteOnArrival(note: string): void;
  refreshVersions(): void;
}

export class Updates {
  // True from starting an update until it ends or the page reloads into the new
  // server. The server closes every session for it, so nothing reconnects meanwhile.
  running = false;

  constructor(
    private store: StoreApi<SessionStore>,
    private page: Page,
  ) {}

  private get s() {
    return this.store.getState();
  }

  /** Open the update dialog, showing what an update would do here. */
  async open(): Promise<void> {
    const setUpdate = this.s.setUpdate;
    setUpdate({ open: true, status: null, phase: "idle", lines: [], error: null });
    const status = await api.updateStatus();
    setUpdate({ status });
    // Another tab may have started one: follow it rather than offer a second.
    const job = status?.job;
    if (job && (job.state === "running" || job.state === "restarting")) {
      this.running = true;
      this.page.leaveSession();
      setUpdate({ phase: job.state, lines: job.lines });
      void this.followUpdate(status);
    }
  }

  /** Close the dialog. Not while an update runs: the page has to follow it. */
  close(): void {
    const { phase } = this.s.update;
    if (phase === "starting" || phase === "running" || phase === "restarting") return;
    this.s.setUpdate({ open: false });
    // The update closed the sessions; pick the conversation back up.
    if (phase === "done" || phase === "failed") {
      this.s.setUpdate({ phase: "idle", lines: [], error: null });
      this.page.returnToSession();
    }
  }

  /** Start updating: Makker itself first if `install`, then the environment. */
  async start(install: boolean, sysimage: SysimageChoice | null): Promise<void> {
    const setUpdate = this.s.setUpdate;
    setUpdate({ phase: "starting", error: null });
    // Set before asking: the server closes this page's session as it accepts, and
    // that must not set off a reconnect.
    this.running = true;
    let status: UpdateStatus;
    try {
      status = await api.startUpdate({ install, sysimage });
    } catch (e) {
      // Refused before anything ran (a turn is still going, say): the session is
      // untouched, so say why and let the user try again.
      this.running = false;
      setUpdate({ phase: "idle", error: failureMessage(e, "Could not start the update.") });
      return;
    }
    this.page.leaveSession();
    setUpdate({ phase: "running", lines: [] });
    await this.followUpdate(status);
  }

  /** Show the update's output until it ends, or until the server restarts. */
  private async followUpdate(status: UpdateStatus | null): Promise<void> {
    const setUpdate = this.s.setUpdate;
    const boot = this.s.versions?.boot ?? null;
    let next = status?.job?.next ?? 0;
    let unanswered = 0;
    for (;;) {
      await sleep(1000);
      const now = await api.updateStatus(next);
      // No answer: the server has gone to restart, or one request failed. An
      // update that does not restart (the environment alone) goes on answering,
      // so a few in a row are needed before it counts as gone, unless it said
      // it restarts.
      if (now === null && this.s.update.phase !== "restarting") {
        if (++unanswered < UPDATE_UNANSWERED) continue;
      }
      unanswered = 0;
      // Gone, or a new server without the job: the restart is under way.
      if (!now?.job) break;
      const job = now.job;
      next = job.next;
      setUpdate({ lines: [...this.s.update.lines, ...job.lines], error: job.error });
      if (job.state === "done" || job.state === "failed") {
        this.running = false;
        setUpdate({ phase: job.state });
        if (job.state === "done" && !job.install) {
          // Earlier notes in the thread said it was out of date.
          this.s.addSysNote("Updated this folder's Julia environment.");
        }
        this.page.refreshVersions();
        return;
      }
      if (job.state === "restarting") setUpdate({ phase: "restarting" });
    }
    await this.waitForRestart(boot);
  }

  /** Reload into the new server once it answers; the page it serves may be new too. */
  private async waitForRestart(boot: string | null): Promise<void> {
    this.s.setUpdate({ phase: "restarting" });
    // Starting can include preparing the Julia environment. In a separate window, or
    // under the desktop app, the whole update may run first, maybe rebuilding a
    // system image.
    const separateWindow = this.s.update.status?.separate_window ?? false;
    const deadline = Date.now() + (separateWindow || desktop() ? 60 : 10) * 60_000;
    while (Date.now() < deadline) {
      await sleep(1500);
      const versions = await api.version();
      if (versions.boot && versions.boot !== boot) {
        writeStored("session", UPDATED_KEY, versions.makker ?? "");
        window.location.reload();
        return;
      }
    }
    this.running = false;
    this.s.setUpdate({
      phase: "failed",
      error: separateWindow
        ? "Makker hasn't come back after updating. Check the window it updates in."
        : "Makker hasn't come back after updating. Check the terminal it runs in.",
    });
  }

  /** After the reload into an updated server, say once how the update went. */
  async noteFinished(): Promise<void> {
    const version = readStored("session", UPDATED_KEY);
    writeStored("session", UPDATED_KEY, null);
    if (version === null) return;
    // The new server keeps the outcome: this page may not have seen the update run.
    const status = await api.updateStatus();
    const job = status?.job;
    if (job?.state === "failed") {
      this.s.setUpdate({ open: true, status, phase: "failed", lines: job.lines, error: job.error });
      return;
    }
    const note = version ? `Updated to Makker ${version}.` : "Makker was updated.";
    this.page.noteOnArrival(note);
  }
}
