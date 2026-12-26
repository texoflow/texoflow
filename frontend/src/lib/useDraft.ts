/** The open workflow with its unsaved changes: editing, checking and saving it. */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { ApiError, asApiError, post, put } from "./api";
import { connect, plainRefusal } from "./edit";
import { type Agents, place, type Point } from "./graph";
import { scopeOf, within } from "./scope";
import type { Check, Diagnostic, Flow, FlowSpec } from "./types";

/** How long typing may pause before the server checks the change. */
const CHECK_AFTER_MS = 250;
/** How long to wait before asking again when the server could not check it. */
const CHECK_AGAIN_MS = 5000;
/** How often a join starts over because the workflow changed while the server checked it. */
const JOIN_TRIES = 5;

interface State {
  /** The last version of the file this page was given. */
  source: Flow | null;
  /** The version the draft started from, and that a save must still find on disk. */
  base: Flow | null;
  spec: FlowSpec | null;
  positions: Record<string, Point>;
  dirty: boolean;
  /** The answer that was here when this page last saved: older than `base`, not a change. */
  before: Flow | null;
  check: Check | null;
  /** What `check` is about. */
  checked: FlowSpec | null;
  /** What the server could not check. */
  unchecked: FlowSpec | null;
}

function fresh(flow: Flow | null, source: Flow | null = flow): State {
  return {
    source,
    base: flow,
    spec: flow?.spec ?? null,
    positions: flow?.layout.positions ?? {},
    dirty: false,
    before: null,
    check: null,
    checked: null,
    unchecked: null,
  };
}

export interface Draft {
  /** The workflow as it is on screen: the file with any unsaved changes. */
  flow: Flow | null;
  dirty: boolean;
  /** The file changed on disk while there were unsaved changes here. */
  outdated: boolean;
  /** The last change has not been checked yet: the problems shown are of the version before. */
  checking: boolean;
  /** The server could not check the last change. */
  unchecked: boolean;
  saving: boolean;
  saveProblem: ApiError | null;
  edit: (change: (spec: FlowSpec) => FlowSpec, placed?: Record<string, Point>) => void;
  move: (id: string, at: Point) => void;
  /** Join two steps (inside the loop `parent`, if given) if the server finds no new error in the result; otherwise say why not. */
  tryConnect: (source: string, target: string, parent?: string | null) => Promise<string | null>;
  save: () => Promise<boolean>;
  /** Drop the unsaved changes and show the file as it is on disk. */
  discard: () => void;
}

interface OnDisk {
  /** The file is not in the project any more, so saving creates it again. */
  gone: boolean;
  onRestored: (saved: Flow) => void;
  /** The workflow and its positions are both written. */
  onSaved: () => void;
}

/** The open workflow as an editable copy, kept apart from the file until it is saved. */
export function useDraft(flow: Flow | null, agents: Agents, { gone, onRestored, onSaved }: OnDisk): Draft {
  const [state, setState] = useState<State>(() => fresh(flow));
  const [saving, setSaving] = useState(false);
  const [saveProblem, setSaveProblem] = useState<ApiError | null>(null);
  const latest = useRef(state);
  const agentsRef = useRef(agents);
  useLayoutEffect(() => {
    latest.current = state;
    agentsRef.current = agents;
  }, [state, agents]);

  // The file on disk moved on: follow it, unless that would throw away unsaved work.
  if (flow !== state.source) {
    if (!flow || !state.base || flow.name !== state.base.name || !state.dirty) {
      setState(fresh(flow));
    } else {
      setState({ ...state, source: flow });
    }
  }

  // Ask the server about the change once typing pauses, and again when the project changes: the
  // answer depends on its agents and its texo.toml too.
  const { spec, dirty } = state;
  useEffect(() => {
    if (!dirty || spec === null) {
      return;
    }
    let over = false;
    const ask = () => {
      post<Check>("check/flow", { spec }).then(
        (check) => {
          setState((now) =>
            now.spec === spec ? { ...now, check, checked: spec, unchecked: null } : now,
          );
        },
        (error: unknown) => {
          setState((now) => (now.spec === spec ? { ...now, unchecked: spec } : now));
          // A refusal stays one until something changes; a failure may pass.
          const { status } = asApiError(error);
          if (!over && (status === 0 || status >= 500)) {
            timer = window.setTimeout(ask, CHECK_AGAIN_MS);
          }
        },
      );
    };
    let timer = window.setTimeout(ask, CHECK_AFTER_MS);
    return () => {
      over = true;
      window.clearTimeout(timer);
    };
  }, [spec, dirty, agents]);

  const edit = useCallback(
    (change: (spec: FlowSpec) => FlowSpec, placed?: Record<string, Point>) => {
      setState((now) =>
        now.spec === null
          ? now
          : {
              ...now,
              spec: change(now.spec),
              positions: placed ? { ...now.positions, ...placed } : now.positions,
              dirty: true,
            },
      );
      setSaveProblem(null);
    },
    [],
  );

  const move = useCallback((id: string, at: Point) => {
    // Moving one step pins the others where they are drawn, so the layout file is complete and
    // a later change to the workflow does not rearrange them.
    setState((now) => ({
      ...now,
      positions: {
        ...(now.spec ? Object.fromEntries(place(now.spec, now.positions)) : now.positions),
        [id]: { x: Math.round(at.x), y: Math.round(at.y) },
      },
      dirty: true,
    }));
  }, []);

  const tryConnect = useCallback(async (source: string, target: string, parent: string | null = null) => {
    // The workflow can change while the server checks the join, by another join for one. What was
    // checked is then not what is on screen, so the join starts over from there.
    for (let tries = 0; tries < JOIN_TRIES; tries += 1) {
      const now = latest.current;
      const scope = now.spec && scopeOf(now.spec, parent);
      if (now.spec === null || !scope) {
        return "Open a workflow first.";
      }
      const plain = plainRefusal(scope, source, target);
      if (plain !== null) {
        return plain;
      }
      const candidate = within(now.spec, parent, (inside) =>
        connect(inside, source, target, agentsRef.current),
      );
      let check: Check;
      try {
        check = await post<Check>("check/flow", { spec: candidate });
      } catch (error) {
        return asApiError(error).message;
      }
      const known = new Set(errorsOf(now.check?.diagnostics ?? now.base?.diagnostics ?? []));
      const added = check.diagnostics.find((d) => d.severity === "error" && !known.has(key(d)));
      if (added) {
        return `${added.message} ${added.fix}`.trim();
      }
      let joined = false as boolean; // set inside setState, which runs at once
      flushSync(() => {
        setState((current) => {
          joined = current.spec === now.spec;
          return joined
            ? { ...current, spec: candidate, dirty: true, check, checked: candidate }
            : current;
        });
      });
      if (joined) {
        return null;
      }
    }
    return "The workflow kept changing while this was checked. Try again.";
  }, []);

  const save = useCallback(async () => {
    const now = latest.current;
    if (now.base === null || now.spec === null) {
      return false;
    }
    setSaving(true);
    setSaveProblem(null);
    const name = encodeURIComponent(now.base.name);
    try {
      const known = new Set(Object.keys(now.spec.nodes));
      const positions = Object.fromEntries(
        Object.entries(now.positions).filter(([id]) => known.has(id)),
      );
      const saved = await put<Flow>(`flows/${name}`, {
        spec: now.spec,
        revision: gone ? null : now.base.revision,
      });
      // From here on this is the file, even if the positions below cannot be written.
      // Another workflow may have been opened meanwhile: then there is nothing here to settle.
      const here = (current: State) => current.base?.name === saved.name;
      setState((current) =>
        here(current) ? { ...current, base: saved, before: current.source } : current,
      );
      if (gone) {
        onRestored(saved);
      }
      await put(`flows/${name}/layout`, { layout: { version: 1, positions } });
      onSaved();
      const settled = { ...saved, layout: { positions } };
      setState((current) => {
        if (!here(current)) {
          return current;
        }
        // Only what was sent is saved: a change made meanwhile, to a step or its place, is not.
        return current.spec === now.spec && current.positions === now.positions
          ? { ...fresh(settled, current.source), before: current.source }
          : { ...current, base: settled };
      });
      return true;
    } catch (error) {
      setSaveProblem(asApiError(error));
      return false;
    } finally {
      setSaving(false);
    }
  }, [gone, onRestored, onSaved]);

  const discard = useCallback(() => {
    setState(fresh(flow));
    setSaveProblem(null);
  }, [flow]);

  const shown: Flow | null =
    state.base === null
      ? null
      : {
          ...state.base,
          spec: state.spec,
          layout: { positions: state.positions },
          diagnostics: state.dirty
            ? (state.check?.diagnostics ?? state.base.diagnostics)
            : state.base.diagnostics,
          determinism: state.dirty
            ? (state.check?.determinism ?? state.base.determinism)
            : state.base.determinism,
        };

  const { source, base, before } = state;
  const unknown = state.dirty && state.spec !== state.checked && state.spec !== base?.spec;
  const failed = state.spec === state.unchecked;
  return {
    flow: shown,
    dirty: state.dirty,
    outdated:
      state.dirty && !saving && source !== before && source?.revision !== base?.revision,
    checking: unknown && !failed,
    unchecked: unknown && failed,
    saving,
    saveProblem,
    edit,
    move,
    tryConnect,
    save,
    discard,
  };
}

function key(d: Diagnostic): string {
  return `${d.code}|${d.node ?? ""}|${d.message}`;
}

function errorsOf(found: Diagnostic[]): string[] {
  return found.filter((d) => d.severity === "error").map(key);
}
