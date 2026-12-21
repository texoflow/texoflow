import { useCallback, useEffect, useRef, useState } from "react";

import { type ApiError, asApiError, get, post } from "./api";
import type { Json, Pending, Run, RunEntry, StudioEvent } from "./types";

export interface RunState {
  run: Run | null;
  /** Between pressing a button and the run answering. */
  busy: boolean;
  problem: ApiError | null;
  start: (inputs: Record<string, Json>) => Promise<void>;
  /** Both name the run they are for: the one shown next to the button. */
  answer: (runId: string, waiting: Pending, approved: boolean) => Promise<void>;
  stop: (runId: string) => Promise<void>;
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
      const waiting = recent.find((r) => r.status === "running" || r.status === "paused");
      if (waiting && open.current === flow && id.current === null) {
        id.current = waiting.run_id;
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

  const mine = shown.flow === flow;
  return {
    run: mine ? shown.run : null,
    problem: mine ? shown.problem : null,
    busy,
    start,
    answer,
    stop,
    onEvent,
  };
}
