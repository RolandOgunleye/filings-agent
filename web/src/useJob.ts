import { useEffect, useState } from "react";
import { eventsUrl, getJob, type Job } from "./api.ts";

type State = { job?: Job; progress: string[]; error?: string };

/** Loads a job and, while it is still running, follows its progress until it ends. */
export function useJob(id: string): State {
  const [state, setState] = useState<State>({ progress: [] });

  useEffect(() => {
    const abort = new AbortController();
    let events: EventSource | undefined;
    const fail = (e: unknown) => {
      if (!abort.signal.aborted) setState((s) => ({ ...s, error: e instanceof Error ? e.message : String(e) }));
    };
    const load = async () => {
      const job = await getJob(id, abort.signal);
      if (!abort.signal.aborted) setState((s) => ({ ...s, job }));
      return job;
    };

    setState({ progress: [] });
    load().then((job) => {
      if (abort.signal.aborted || job.status === "done" || job.status === "failed") return;
      events = new EventSource(eventsUrl(id)); // replays earlier steps first, so a refresh misses nothing
      events.onmessage = (m) => {
        const message: string = JSON.parse(m.data);
        if (message === "done" || message === "failed") {
          events?.close();
          load().catch(fail);
        } else setState((s) => ({ ...s, progress: [...s.progress, message] }));
      };
      events.onerror = () => {
        events?.close();
        fail(new Error("The connection was lost. Refresh the page to pick this question up again."));
      };
    }).catch(fail);

    return () => {
      abort.abort();
      events?.close();
    };
  }, [id]);

  return state;
}
