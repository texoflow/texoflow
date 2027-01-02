/** The project's files as the server reads them, loaded again whenever they change on disk. */

import { useCallback, useEffect, useRef, useState } from "react";

import { type ApiError, asApiError, get } from "./api";
import { listen } from "./events";
import type { Agents } from "./graph";
import type { Agent, Flow, FlowEntry, Project, StudioEvent, Template } from "./types";

export interface ProjectState {
  project: Project;
  flows: FlowEntry[];
  agents: Agents;
  templates: Template[];
}

/** The project's files, kept current: loaded again whenever something changes on disk. */
export function useProject(flowName: string | null, onRunEvent: (event: StudioEvent) => void) {
  const [state, setState] = useState<ProjectState | null>(null);
  const [flow, setFlow] = useState<Flow | null>(null);
  const [problem, setProblem] = useState<ApiError | null>(null);
  /** Why the open workflow could not be loaded: kept apart, since the rest may load fine. */
  const [flowProblem, setFlowProblem] = useState<{ name: string; error: ApiError } | null>(null);
  const [connected, setConnected] = useState(true);
  const wanted = useRef(flowName);
  const heard = useRef(onRunEvent);
  /** Requests can overtake each other: an answer older than the one on screen is dropped. */
  const turns = useRef({ last: 0, project: 0, flow: 0 });

  const load = useCallback(async () => {
    const turn = ++turns.current.last;
    const late = () => {
      const passed = turn < turns.current.project;
      turns.current.project = Math.max(turn, turns.current.project);
      return passed;
    };
    try {
      const [project, flows, agents, templates] = await Promise.all([
        get<Project>("project"),
        get<FlowEntry[]>("flows"),
        get<Agent[]>("agents"),
        get<Template[]>("templates"),
      ]);
      if (late()) {
        return;
      }
      setState({
        project,
        flows,
        agents: new Map(agents.map((a) => [a.id, a])),
        templates,
      });
      setProblem(null);
    } catch (error) {
      if (!late()) {
        setProblem(asApiError(error));
      }
    }
  }, []);

  const loadFlow = useCallback((name: string | null) => {
    if (name === null) {
      return;
    }
    const turn = ++turns.current.last;
    const late = () => {
      const passed = turn < turns.current.flow || wanted.current !== name;
      turns.current.flow = Math.max(turn, turns.current.flow);
      return passed;
    };
    get<Flow>(`flows/${encodeURIComponent(name)}`).then(
      (loaded) => {
        if (!late()) {
          setFlow(loaded);
          setFlowProblem(null);
        }
      },
      (error: unknown) => {
        // The last version stays: there may be unsaved work on it, and the file may come back.
        if (!late()) {
          setFlowProblem({ name, error: asApiError(error) });
        }
      },
    );
  }, []);

  useEffect(() => {
    heard.current = onRunEvent;
  }, [onRunEvent]);

  useEffect(() => {
    wanted.current = flowName;
    loadFlow(flowName);
  }, [flowName, loadFlow]);

  useEffect(
    () =>
      listen({
        onOpen: () => {
          setConnected(true);
          void load();
          loadFlow(wanted.current);
          heard.current({
            type: "run",
            kind: "reconnected",
            run_id: "",
            node: null,
          });
        },
        onEvent: (event) => {
          if (event.type === "files") {
            void load();
            loadFlow(wanted.current);
          } else {
            heard.current(event);
          }
        },
        onLost: () => {
          setConnected(false);
        },
      }),
    [load, loadFlow],
  );

  // What a person trusts is kept outside the project, so no file here changes when they have
  // typed the command in a terminal. Coming back to this window is when it is looked at again.
  const waiting = state?.project.servers.some((server) => server.state !== "trusted") ?? false;
  useEffect(() => {
    if (!waiting) {
      return;
    }
    const again = () => {
      void load();
      loadFlow(wanted.current);
    };
    window.addEventListener("focus", again);
    return () => {
      window.removeEventListener("focus", again);
    };
  }, [waiting, load, loadFlow]);

  const reload = useCallback(() => {
    void load();
    loadFlow(wanted.current);
  }, [load, loadFlow]);

  /** The open workflow was just saved: answers from before that hold an older version of it. */
  const saved = useCallback(() => {
    turns.current.flow = ++turns.current.last;
    loadFlow(wanted.current);
  }, [loadFlow]);

  /** A workflow whose file was gone is saved again: it is listed before the news of it arrives. */
  const restored = useCallback(({ name, spec }: Flow) => {
    setFlowProblem(null);
    setState((now) =>
      now === null || now.flows.some((entry) => entry.name === name)
        ? now
        : {
            ...now,
            flows: [
              ...now.flows,
              {
                name,
                description: spec?.description ?? "",
                steps: Object.keys(spec?.nodes ?? {}).length,
                problem: null,
              },
            ].sort((a, b) => (a.name < b.name ? -1 : 1)),
          },
    );
  }, []);

  const failed = flowProblem?.name === flowName ? flowProblem.error : null;
  return {
    state,
    flow: flow?.name === flowName ? flow : null,
    problem,
    /** Why the open workflow could not be read. `flow` is then the version from before. */
    flowProblem: failed?.status === 404 ? null : failed,
    /** The open workflow's file is not in the project any more. */
    gone: failed?.status === 404,
    connected,
    load,
    reload,
    saved,
    restored,
  };
}
