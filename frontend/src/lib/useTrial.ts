/** Trials of agents ("Try it") and their answers. */

import { useCallback, useState } from "react";

import { type ApiError, asApiError, post } from "./api";
import { own } from "./own";
import type { Json, Trial } from "./types";

/** One agent's "Try it": what was typed, and what came back. */
interface TrialState {
  text: string;
  /** The fields as typed, as a form sends them; null until one is changed. */
  values: Record<string, string> | null;
  working: boolean;
  answer: Trial | null;
  /** The version of the agent file that gave the answer. */
  revision: string | null;
  problem: ApiError | null;
}

export interface Trials {
  of: (agent: string) => TrialState;
  type: (agent: string, typed: Partial<Pick<TrialState, "text" | "values">>) => void;
  send: (agent: string, revision: string, input: Json) => void;
}

const NOTHING: TrialState = {
  text: "",
  values: null,
  working: false,
  answer: null,
  revision: null,
  problem: null,
};

/**
 * Trials of every agent, kept while the page is open. They live above the inspector because an
 * answer costs money: closing the panel, or a narrower window doing so, must not lose it.
 */
export function useTrials(): Trials {
  const [trials, setTrials] = useState<Record<string, TrialState>>({});
  const change = useCallback((agent: string, part: Partial<TrialState>) => {
    setTrials((before) => ({
      ...before,
      [agent]: { ...(own(before, agent) ?? NOTHING), ...part },
    }));
  }, []);
  const send = useCallback(
    (agent: string, revision: string, input: Json) => {
      change(agent, { working: true, problem: null });
      post<Trial>(`agents/${encodeURIComponent(agent)}/try`, { input }).then(
        (answer) => {
          change(agent, { working: false, answer, revision });
        },
        (error: unknown) => {
          change(agent, { working: false, problem: asApiError(error) });
        },
      );
    },
    [change],
  );
  return { of: (agent) => own(trials, agent) ?? NOTHING, type: change, send };
}
