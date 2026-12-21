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
  const [connected, setConnected] = useState(true);
  const wanted = useRef(flowName);
  const heard = useRef(onRunEvent);

  const load = useCallback(async () => {
    try {
      const [project, flows, agents, templates] = await Promise.all([
        get<Project>("project"),
        get<FlowEntry[]>("flows"),
        get<Agent[]>("agents"),
        get<Template[]>("templates"),
      ]);
      setState({
        project,
        flows,
        agents: new Map(agents.map((a) => [a.id, a])),
        templates,
      });
      setProblem(null);
    } catch (error) {
      setProblem(asApiError(error));
    }
  }, []);

  const loadFlow = useCallback((name: string | null) => {
    if (name === null) {
      return;
    }
    get<Flow>(`flows/${encodeURIComponent(name)}`).then(
      (loaded) => {
        if (wanted.current === name) {
          setFlow(loaded);
        }
      },
      (error: unknown) => {
        const failed = asApiError(error);
        if (wanted.current !== name) {
          return;
        }
        setFlow(null);
        if (failed.status !== 404) {
          setProblem(failed); // a deleted file is not an error; the list no longer has it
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

  return {
    state,
    flow: flow?.name === flowName ? flow : null,
    problem,
    connected,
    load,
  };
}
