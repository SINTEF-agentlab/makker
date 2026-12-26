import { useEffect, useState } from "react";

import { api, type JobInfo } from "../api";
import { useSel } from "../context";

const GOING = new Set(["running", "queued"]);

/** Whether a job runs or waits its turn. */
export const isGoing = (job: JobInfo): boolean => GOING.has(job.state);

/** The end of the output of the job last read, null before the first: read once, and at
 *  each new reading of the list while the job runs (each reading brings a new `job`). It
 *  stays when the job has left the list, until another is read. */
export function useJobOutput(job: JobInfo | undefined): { id: string; output: string } | null {
  const sessionId = useSel((s) => s.sessionId);
  const [read, setRead] = useState<{ id: string; output: string } | null>(null);
  useEffect(() => {
    let current = true;
    if (sessionId && job)
      void api.job(sessionId, job.id).then((found) => {
        if (current && found) setRead({ id: job.id, output: found.output });
      });
    return () => {
      current = false;
    };
  }, [sessionId, job?.id, job?.state, job && isGoing(job) && job]);
  return read;
}
