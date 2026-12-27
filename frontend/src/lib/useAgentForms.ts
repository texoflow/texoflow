/**
 * Agent forms with changes that are not saved. They live above the inspector, like trials, so a
 * click elsewhere or a narrower window closes the panel without losing what was typed.
 */

import { useCallback, useState } from "react";

import type { Agent, Json } from "./types";

export interface AgentForm {
  /** The agent as it was when the form opened, with the revision a save must still find. */
  agent: Agent | null;
  start: Record<string, Json>;
  values: Record<string, Json>;
  /** The file name typed for a new agent; null while it follows the agent's name. */
  id: string | null;
  /** What was typed under "What should the agent do?". */
  wish: string;
}

export interface AgentForms {
  /** `place` is the agent's id, or one of the names `newForm` gives. */
  of: (place: string) => AgentForm | undefined;
  /** Change a form. It gets the kept one, if any, and what it returns is kept instead. */
  change: (place: string, next: (kept: AgentForm | undefined) => AgentForm | undefined) => void;
  /** The places of the forms with something to lose. */
  unsaved: ReadonlySet<string>;
}

/**
 * The place of a new agent's form. One that starts with the one-off agent of a step belongs to
 * that step, and names it with its workflow: other workflows have steps of the same name.
 */
export function newForm(flow?: string, step?: string): string {
  return step === undefined ? "new:" : `new:${flow ?? ""}:${step}`; // no agent id has a colon
}

export function useAgentForms(): AgentForms {
  const [forms, setForms] = useState<ReadonlyMap<string, AgentForm>>(new Map());
  const change = useCallback<AgentForms["change"]>((place, next) => {
    setForms((before) => {
      const form = next(before.get(place));
      const after = new Map(before);
      after.delete(place);
      if (form && touched(form)) {
        after.set(place, form);
      }
      return after;
    });
  }, []);
  return { of: (place) => forms.get(place), change, unsaved: new Set(forms.keys()) };
}

function touched({ start, values, id, wish }: AgentForm): boolean {
  return id !== null || wish !== "" || JSON.stringify(values) !== JSON.stringify(start);
}
