import { useCallback, useEffect, useRef, useState } from "react";

import { type ApiError, asApiError, post, put } from "./api";
import { connect, plainRefusal } from "./edit";
import { type Agents, place, type Point } from "./graph";
import { scopeOf, within } from "./scope";
import type { Check, Diagnostic, Flow, FlowSpec } from "./types";

/** How long typing may pause before the server checks the change. */
const CHECK_AFTER_MS = 250;

interface State {
  /** The last version of the file this page was given. */
  source: Flow | null;
  /** The version the draft started from, and that a save must still find on disk. */
  base: Flow | null;
  spec: FlowSpec | null;
  positions: Record<string, Point>;
  dirty: boolean;
  /** The file changed on disk while there were unsaved changes here. */
  outdated: boolean;
  check: Check | null;
  /** What `check` is about. */
  checked: FlowSpec | null;
}

function fresh(flow: Flow | null, source: Flow | null = flow): State {
  return {
    source,
    base: flow,
    spec: flow?.spec ?? null,
    positions: flow?.layout.positions ?? {},
    dirty: false,
    outdated: false,
    check: null,
    checked: null,
  };
}

export interface Draft {
  /** The workflow as it is on screen: the file with any unsaved changes. */
  flow: Flow | null;
  dirty: boolean;
  outdated: boolean;
  /** The last change has not been checked yet: the problems shown are of the version before. */
  checking: boolean;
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

/** The open workflow as an editable copy, kept apart from the file until it is saved. */
export function useDraft(flow: Flow | null, agents: Agents): Draft {
  const [state, setState] = useState<State>(() => fresh(flow));
  const [saving, setSaving] = useState(false);
  const [saveProblem, setSaveProblem] = useState<ApiError | null>(null);
  const latest = useRef(state);
  const agentsRef = useRef(agents);
  useEffect(() => {
    latest.current = state;
    agentsRef.current = agents;
  }, [state, agents]);

  // The file on disk moved on: follow it, unless that would throw away unsaved work.
  if (flow !== state.source) {
    if (!flow || !state.base || flow.name !== state.base.name || !state.dirty) {
      setState(fresh(flow));
    } else {
      const moved = flow.revision !== state.base.revision && !saving;
      setState({ ...state, source: flow, outdated: state.outdated || moved });
    }
  }

  // Ask the server about the change once typing pauses.
  const { spec, dirty } = state;
  useEffect(() => {
    if (!dirty || spec === null) {
      return;
    }
    const timer = window.setTimeout(() => {
      post<Check>("check/flow", { spec }).then(
        (check) => {
          setState((now) => (now.spec === spec ? { ...now, check, checked: spec } : now));
        },
        () => undefined, // the page shows a lost connection by itself
      );
    }, CHECK_AFTER_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [spec, dirty]);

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
    const added = check.diagnostics.find(
      (d) => d.severity === "error" && !known.has(key(d)),
    );
    if (added) {
      return `${added.message} ${added.fix}`.trim();
    }
    setState((current) =>
      current.spec === now.spec
        ? { ...current, spec: candidate, dirty: true, check, checked: candidate }
        : current,
    );
    return null;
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
      const saved = await put<Flow>(`flows/${name}`, { spec: now.spec, revision: now.base.revision });
      await put(`flows/${name}/layout`, { layout: { version: 1, positions } });
      const settled = { ...saved, layout: { positions } };
      setState((current) =>
        current.spec === now.spec
          ? fresh(settled, current.source)
          : { ...current, base: settled, outdated: false },
      );
      return true;
    } catch (error) {
      setSaveProblem(asApiError(error));
      return false;
    } finally {
      setSaving(false);
    }
  }, []);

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

  return {
    flow: shown,
    dirty: state.dirty,
    outdated: state.outdated,
    checking: state.dirty && state.spec !== state.checked && state.spec !== state.base?.spec,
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
