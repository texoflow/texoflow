import "../panels/panels.css";
import "./editor.css";

import { PanelLeftOpen, PanelRightOpen, Plus } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { Canvas } from "../canvas/Canvas";
import { Warp } from "../canvas/Warp";
import { type ApiError, asApiError, post } from "../lib/api";
import { brokenSteps, readable } from "../lib/graph";
import type { Flow, StudioEvent, Template } from "../lib/types";
import { type ProjectState, useProject } from "../lib/useProject";
import { useRun } from "../lib/useRun";
import { Inspector, ProblemNotice, type Selection } from "../panels/Inspector";
import { Library } from "../panels/Library";
import { Outline } from "../panels/Outline";
import { RunDrawer } from "../panels/RunDrawer";
import { TopBar, type View } from "../panels/TopBar";
import { Button, ICON, IconButton, Notice, Problem } from "../ui";

/** Wide enough for the library, the canvas and the inspector side by side. */
const ROOMY = window.matchMedia("(min-width: 1200px)");

export function Editor() {
  /** The workflow in the address; the project decides which one really opens. */
  const [asked, setAsked] = useState(() => new URLSearchParams(window.location.search).get("flow"));
  const [view, setView] = useState<View>("canvas");
  const [selection, setSelection] = useState<Selection>(null);
  const [library, setLibrary] = useState(ROOMY.matches);
  // The canvas gets the room: details open when something is chosen, and on a small window the
  // library opens when it is asked for.
  const [inspector, setInspector] = useState(false);
  useEffect(() => {
    const follow = (event: MediaQueryListEvent) => {
      setLibrary(event.matches);
      if (!event.matches) {
        setInspector(false);
      }
    };
    ROOMY.addEventListener("change", follow);
    return () => {
      ROOMY.removeEventListener("change", follow);
    };
  }, []);
  const [drawer, setDrawer] = useState(false);
  const [adding, setAdding] = useState(false);
  const [addProblem, setAddProblem] = useState<ApiError | null>(null);
  const bench = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const form = useRef<HTMLFormElement>(null);

  const toRun = useRef<(event: StudioEvent) => void>(() => undefined);
  const onRunEvent = useCallback((event: StudioEvent) => {
    toRun.current(event);
  }, []);
  const [open, setOpen] = useState(asked);
  const { state, flow, problem, connected, load } = useProject(open, onRunEvent);
  const name = pick(state, asked);
  if (state && name !== open) {
    setOpen(name);
  }
  const run = useRun(open);
  useEffect(() => {
    toRun.current = run.onEvent;
  }, [run.onEvent]);

  const openFlow = (next: string) => {
    setAsked(next);
    setSelection(null);
    window.history.replaceState(null, "", `?flow=${encodeURIComponent(next)}`);
  };
  const selectStep = (id: string | null) => {
    setSelection(id === null ? null : { kind: "step", id });
    if (id !== null) {
      setInspector(true);
    }
  };
  const addTemplate = async (template: Template) => {
    setAdding(true);
    setAddProblem(null);
    try {
      const { flow: added } = await post<{ flow: string }>(`templates/${template.name}`);
      await load();
      openFlow(added);
    } catch (error) {
      setAddProblem(asApiError(error));
    } finally {
      setAdding(false);
    }
  };
  const pressRun = () => {
    // The form must be on the page before it can be focused or sent.
    flushSync(() => {
      setDrawer(true);
    });
    if (Object.keys(flow?.spec?.inputs ?? {}).length === 0) {
      form.current?.requestSubmit();
    } else {
      form.current?.querySelector<HTMLElement>("input, select, textarea")?.focus();
    }
  };
  /** Hiding a panel hides the button that was pressed, so the focus moves to its counterpart. */
  const toggle = (panel: "library" | "inspector", open: boolean) => {
    flushSync(() => {
      (panel === "library" ? setLibrary : setInspector)(open);
    });
    bench.current?.querySelector<HTMLElement>(`[data-toggles=${panel}]`)?.focus();
  };
  const showProblems = () => {
    flushSync(() => {
      setSelection(null);
      setInspector(true);
    });
    heading.current?.focus();
  };

  const step = selection?.kind === "step" ? selection.id : null;
  let middle: ReactNode = null;
  if (connected && (problem ?? addProblem)) {
    middle = (
      <div className="welcome">
        {problem && <Problem error={problem} />}
        {addProblem && <Problem error={addProblem} />}
      </div>
    );
  } else if (state && name === null) {
    middle = (
      <Welcome state={state} adding={adding} onAdd={(template) => void addTemplate(template)} />
    );
  } else if (state && flow?.spec) {
    const shared = {
      spec: flow.spec,
      agents: state.agents,
      run: run.run,
      selected: step,
      onSelect: selectStep,
    };
    middle =
      view === "canvas" ? (
        <Canvas
          key={flow.name}
          flow={flow}
          agent={selection?.kind === "agent" ? selection.id : null}
          {...shared}
        />
      ) : (
        <Outline {...shared} broken={brokenSteps(flow)} />
      );
  } else if (flow) {
    middle = <Unreadable flow={flow} />;
  }

  return (
    <div className="studio">
      <TopBar
        flows={state?.flows ?? []}
        flow={state ? name : null}
        onFlow={openFlow}
        view={view}
        onView={setView}
        diagnostics={flow?.diagnostics ?? null}
        onProblems={showProblems}
        viewable={Boolean(flow?.spec)}
        running={run.run?.status === "running"}
        quiet={drawer || run.run?.status === "paused"}
        onRun={pressRun}
      />
      <main className="bench" ref={bench}>
        {library && state && (
          <Library
            agents={[...state.agents.values()]}
            templates={state.templates}
            flows={new Set(state.flows.map((f) => f.name))}
            selected={selection?.kind === "agent" ? selection.id : null}
            onSelect={(id) => {
              setSelection({ kind: "agent", id });
              setInspector(true);
            }}
            onAddTemplate={(template) => void addTemplate(template)}
            adding={adding}
            onClose={() => {
              toggle("library", false);
            }}
          />
        )}
        <div className="middle">
          {!flow?.spec && <Warp />}
          {!library && (
            <IconButton
              label="Show library"
              className="button-icon reopen reopen-library"
              data-toggles="library"
              onClick={() => {
                toggle("library", true);
              }}
            >
              <PanelLeftOpen size={ICON} aria-hidden />
            </IconButton>
          )}
          {!inspector && (
            <IconButton
              label="Show inspector"
              className="button-icon reopen reopen-inspector"
              data-toggles="inspector"
              onClick={() => {
                toggle("inspector", true);
              }}
            >
              <PanelRightOpen size={ICON} aria-hidden />
            </IconButton>
          )}
          {!connected && (
            <div className="offline" role="alert">
              <Notice
                title="The Studio has stopped."
                fix="Run texo studio in your terminal again, then open the new link."
              />
            </div>
          )}
          {middle}
        </div>
        {inspector && state && (
          <Inspector
            flow={flow}
            agents={state.agents}
            selection={selection}
            onStep={selectStep}
            onClose={() => {
              toggle("inspector", false);
            }}
            headingRef={heading}
          />
        )}
      </main>
      {flow?.spec && state && (
        <RunDrawer
          key={flow.name}
          spec={flow.spec}
          agents={state.agents}
          state={run}
          errors={flow.diagnostics.filter((d) => d.severity === "error").length}
          open={drawer}
          onOpen={setDrawer}
          step={step}
          onStep={selectStep}
          formRef={form}
        />
      )}
    </div>
  );
}

/** The workflow asked for if it exists, otherwise the first one. */
function pick(state: ProjectState | null, asked: string | null): string | null {
  if (!state) {
    return asked;
  }
  return (state.flows.find((f) => f.name === asked) ?? state.flows[0])?.name ?? null;
}

interface WelcomeProps {
  state: ProjectState;
  adding: boolean;
  onAdd: (template: Template) => void;
}

function Welcome({ state, adding, onAdd }: WelcomeProps) {
  return (
    <div className="welcome">
      <h2>No workflows yet</h2>
      <p>
        Start from a template. It adds a workflow with its agents and prompts to{" "}
        <strong>{state.project.folder}</strong>, as files you can read and change.
      </p>
      <ul className="welcome-templates">
        {state.templates.map((template, index) => (
          <li key={template.name}>
            <div>
              <h3>{template.title}</h3>
              <p className="muted">{template.description}</p>
            </div>
            <Button
              kind={index === 0 ? "primary" : "plain"}
              disabled={adding}
              aria-label={`Add ${template.title}`}
              onClick={() => {
                onAdd(template);
              }}
            >
              <Plus size={ICON} aria-hidden />
              Add
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Unreadable({ flow }: { flow: Flow }) {
  return (
    <div className="welcome">
      <h2>{readable(flow.name)} cannot be shown</h2>
      <p>Fix the file in your code editor and save it. This page updates by itself.</p>
      {flow.diagnostics.map((problem, index) => (
        <ProblemNotice key={index} problem={problem} />
      ))}
    </div>
  );
}
