/** The run on screen: finding it, following it, starting, answering, continuing and stopping it. */

import { useCallback, useEffect, useRef, useState } from "react";

import { type ApiError, asApiError, get, post } from "./api";
import type { Json, Pending, Run, RunEntry, StudioEvent } from "./types";

export interface RunState {
  run: Run | null;
  /** The run is going on in this Studio, so it can be stopped here and another one has to wait. */
  live: boolean;
  /**
   * The history says "running", but not in this Studio: the program that ran it has crashed, or
   * it still runs in a terminal. Nothing here can tell which.
   */
  elsewhere: boolean;
  /** Between pressing a button and the run answering. */
  busy: boolean;
  problem: ApiError | null;
  start: (inputs: Record<string, Json>) => Promise<void>;
  /** Both name the run they are for: the one shown next to the button. */
  answer: (runId: string, waiting: Pending, approved: boolean) => Promise<void>;
  stop: (runId: string) => Promise<void>;
  /** Go on with a failed or interrupted run, from the steps that finished. */
  resume: (runId: string) => Promise<void>;
  onEvent: (event: StudioEvent) => void;
}

/** What is on screen, and the workflow it belongs to (it hides when another one opens). */
interface Shown {
  flow: string | null;
  run: Run | null;
  problem: ApiError | null;
}

/** The run on screen for one workflow: started here, or found waiting for a person. */
export function useRun(flow: string | null): RunState {
  const [shown, setShown] = useState<Shown>({ flow, run: null, problem: null });
  const [busy, setBusy] = useState(false);
  const open = useRef(flow);
  const id = useRef<string | null>(null);
  const loading = useRef(false);
  const again = useRef(false);

  const fail = useCallback((error: unknown) => {
    const problem = asApiError(error);
    setShown((before) => ({
      flow: open.current,
      // Never leave an older run on screen under a newer one's problem.
      run: before.run?.run_id === id.current ? before.run : null,
      problem,
    }));
  }, []);

  /** Load the run on screen. Calls that arrive while one is under way become one more. */
  const refresh = useCallback(async () => {
    again.current = true;
    if (loading.current) {
      return;
    }
    loading.current = true;
    try {
      while (again.current && id.current !== null) {
        again.current = false;
        const wanted = id.current;
        const run = await get<Run>(`runs/${wanted}`);
        // A newer run or another workflow may have been opened meanwhile.
        if ((id.current as string | null) === wanted) {
          setShown({ flow: open.current, run, problem: null });
        } else {
          again.current = true;
        }
      }
    } catch (error) {
      fail(error);
    } finally {
      loading.current = false;
    }
  }, [fail]);

  useEffect(() => {
    open.current = flow;
    id.current = null;
    if (flow === null) {
      return;
    }
    const find = async () => {
      const recent = await get<RunEntry[]>(`flows/${encodeURIComponent(flow)}/runs`);
      let found: string | undefined;
      for (const { run_id: runId, status, stale } of recent) {
        if (
          (status === "paused" && !stale) ||
          (status === "running" && (await get<Run>(`runs/${runId}`)).active)
        ) {
          found = runId;
          break;
        }
      }
      // One left "running" by another program, or waiting in an older version of the workflow,
      // is only news while nothing has run since.
      const last = recent[0];
      found ??= last?.status === "running" || last?.status === "paused" ? last.run_id : undefined;
      if (found !== undefined && open.current === flow && id.current === null) {
        id.current = found;
        await refresh();
      }
    };
    find().catch(() => undefined); // history is a convenience; the page works without it
  }, [flow, refresh]);

  const onEvent = useCallback(
    (event: StudioEvent) => {
      if (event.type === "run" && (event.run_id === id.current || event.kind === "reconnected")) {
        void refresh();
      }
    },
    [refresh],
  );

  const act = useCallback(
    async (action: () => Promise<unknown>) => {
      setBusy(true);
      try {
        await action();
        await refresh();
      } catch (error) {
        fail(error);
      } finally {
        setBusy(false);
      }
    },
    [refresh, fail],
  );

  const start = useCallback(
    (inputs: Record<string, Json>) =>
      act(async () => {
        const begun = await post<{ run_id: string }>("runs", { flow, inputs });
        if (open.current === flow) {
          id.current = begun.run_id;
        }
      }),
    [act, flow],
  );
  const answer = useCallback(
    (runId: string, { node, seal }: Pending, approved: boolean) =>
      act(() => post(`runs/${runId}/resume`, { node, approved, seal })),
    [act],
  );
  const stop = useCallback((runId: string) => act(() => post(`runs/${runId}/stop`)), [act]);

  const resume = useCallback((runId: string) => act(() => post(`runs/${runId}/resume`)), [act]);

  const mine = shown.flow === flow;
  const run = mine ? shown.run : null;
  const running = run?.status === "running";
  // While a button is being answered the run may have begun without being listed as active yet.
  const live = running && (run.active || busy);
  return {
    run,
    live,
    elsewhere: running && !live,
    problem: mine ? shown.problem : null,
    busy,
    start,
    answer,
    stop,
    resume,
    onEvent,
  };
}
