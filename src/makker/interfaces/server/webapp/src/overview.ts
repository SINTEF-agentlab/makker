// The overview beside the chat, and the session's jobs, which it lists.

import type { StoreApi } from "zustand/vanilla";

import { api } from "./api";
import { failureMessage } from "./requests";
import type { Setup } from "./setup";
import { readStored, writeStored } from "./storage";
import type { SessionStore } from "./store";

// Whether the session panel is shown: "open" or "closed".
const PANEL_KEY = "makker.panel";

export class Overview {
  private jobsTimer: ReturnType<typeof setTimeout> | undefined;
  // Readings of the jobs that failed one after the other.
  private jobsMissed = 0;

  // Whether the chat has room beside the overview, as last measured, and
  // whether the overview stepped aside for want of it.
  private panelFits = true;
  private panelAside = false;

  constructor(
    private store: StoreApi<SessionStore>,
    private setup: Setup,
  ) {}

  private get s() {
    return this.store.getState();
  }

  /** Whether the page opens with the overview, as it was left: off until it is
   *  turned on, and aside where the chat has no room beside it. */
  opensWithPage(): boolean {
    const open = readStored("local", PANEL_KEY) === "open";
    this.panelAside = open && !this.panelFits;
    return open && this.panelFits;
  }

  /** Show or hide the overview, which reads what only it shows. Turned on
   *  where the chat has no room beside it, it lies over the chat. */
  setPanel(open: boolean): void {
    writeStored("local", PANEL_KEY, open ? "open" : "closed");
    this.panelAside = false;
    this.showPanel(open, open && !this.panelFits);
  }

  /** The room beside the chat changed. Where it runs out, the overview steps
   *  aside rather than lie over the chat, and comes back once there is room. */
  fitPanel(fits: boolean): void {
    if (fits === this.panelFits) return;
    this.panelFits = fits;
    if (!fits && this.s.panelOpen && !this.s.panelOver) {
      this.panelAside = true;
      this.store.setState({ panelOpen: false });
    } else if (fits && this.panelAside) {
      this.panelAside = false;
      this.showPanel(true, false);
    } else if (fits && this.s.panelOver) {
      this.store.setState({ panelOver: false });
    }
  }

  private showPanel(open: boolean, over: boolean): void {
    this.store.setState({ panelOpen: open, panelOver: over });
    if (open) {
      void this.setup.refreshMcp();
      void this.refreshJobs();
    }
  }

  /** Read the session's jobs, and again in a while as long as one is going:
   *  the panel and the top bar's count hold without a standing poll. */
  async refreshJobs(): Promise<void> {
    const { sessionId } = this.s;
    if (!sessionId) return;
    const read = await api.jobs(sessionId);
    if (this.s.sessionId !== sessionId) return;
    // A reading that fails leaves the list as it is: a job goes on while the
    // server is busy. A few in a row, and the session is gone.
    this.jobsMissed = read ? 0 : this.jobsMissed + 1;
    const jobs = read ?? (this.jobsMissed <= 3 ? this.s.jobs : null);
    this.store.setState({ jobs });
    clearTimeout(this.jobsTimer);
    const going = jobs?.jobs.some((job) => job.state === "running" || job.state === "queued");
    if (jobs?.enabled && going) {
      this.jobsTimer = setTimeout(() => void this.refreshJobs(), this.s.panelOpen ? 2000 : 5000);
    }
  }

  /** Stop a job. Resolves to the server's reason when it could not, else null. */
  async stopJob(jobId: string): Promise<string | null> {
    const { sessionId } = this.s;
    if (!sessionId) return null;
    try {
      await api.stopJob(sessionId, jobId);
      return null;
    } catch (e) {
      return failureMessage(e, "Could not stop the job.");
    } finally {
      void this.refreshJobs();
    }
  }
}
