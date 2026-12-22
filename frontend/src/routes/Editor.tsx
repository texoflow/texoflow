import "../panels/panels.css";
import "./editor.css";

import { PanelLeftOpen, PanelRightOpen, Plus } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { Canvas, type CanvasEditing, type Dropped } from "../canvas/Canvas";
import { Warp } from "../canvas/Warp";
import { type ApiError, asApiError, get, post, put } from "../lib/api";
import {
  addStep,
  blankFlow,
  disconnect,
  freshId,
  oneOffAgent,
  removeStep,
  STARTERS,
} from "../lib/edit";
import { brokenSteps, clearOf, place, type Point, readable, sizeOf, titleOf } from "../lib/graph";
import type { Schema } from "../lib/schema";
import type { Flow, FlowSpec, Json, NodeSpec, NodeType, StudioEvent, Template } from "../lib/types";
import { useDraft } from "../lib/useDraft";
import { type ProjectState, useProject } from "../lib/useProject";
import { useRun } from "../lib/useRun";
import { Inspector, ProblemNotice, type Schemas, type Selection } from "../panels/Inspector";
import { Library, type LibraryEditing } from "../panels/Library";
import { Outline } from "../panels/Outline";
import { RunDrawer } from "../panels/RunDrawer";
import type { StepEditing } from "../panels/StepEditor";
import { TopBar, type View } from "../panels/TopBar";
import { GAP, WARP_GAP } from "../theme/tokens";
import { Button, Field, ICON, IconButton, Notice, Problem } from "../ui";
import type { Choices } from "../ui/SchemaForm";

/** Wide enough for the library, the canvas and the inspector side by side. */
const ROOMY = window.matchMedia("(min-width: 1200px)");
const NAME = /^[A-Za-z][A-Za-z0-9_]*$/;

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
  const [creating, setCreating] = useState(false);
  /** A workflow asked for while this one has unsaved changes. */
  const [switching, setSwitching] = useState<string | null>(null);
  /** What the last change on the canvas did, for everyone (a live region). */
  const [said, setSaid] = useState("");
  /** A join pulled on the canvas and refused: shown, since the pointer gave no other sign. */
  const [refused, setRefused] = useState<{ title: string; fix: string } | null>(null);
  const bench = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const form = useRef<HTMLFormElement>(null);

  const toRun = useRef<(event: StudioEvent) => void>(() => undefined);
  const onRunEvent = useCallback((event: StudioEvent) => {
    toRun.current(event);
  }, []);
  const [open, setOpen] = useState(asked);
  const { state, flow: onDisk, problem, connected, load } = useProject(open, onRunEvent);
  const name = pick(state, asked);
  if (state && name !== open) {
    setOpen(name);
  }
  const run = useRun(open);
  useEffect(() => {
    toRun.current = run.onEvent;
  }, [run.onEvent]);
  const noAgents = useMemo(() => new Map(), []);
  const draft = useDraft(onDisk, state?.agents ?? noAgents);
  const flow = draft.flow;
  const schemas = useSchemas();

  const choices: Choices = useMemo(
    () => ({
      models: state?.project.models.map((m) => m.alias) ?? [],
      tools: state?.project.tools.map((t) => t.name) ?? [],
      agents: [...(state?.agents.values() ?? [])].map((a) => ({
        id: a.id,
        name: a.spec?.name ?? a.id,
      })),
    }),
    [state],
  );

  // Unsaved work is not lost to a closed tab or a reload.
  useEffect(() => {
    if (!draft.dirty) {
      return;
    }
    const keep = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", keep);
    return () => {
      window.removeEventListener("beforeunload", keep);
    };
  }, [draft.dirty]);

  const save = useCallback(async () => {
    if (await draft.save()) {
      setSaid("Saved.");
      return true;
    }
    return false;
  }, [draft]);
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (draft.dirty && !draft.saving) {
          void save();
        }
      }
    };
    window.addEventListener("keydown", press);
    return () => {
      window.removeEventListener("keydown", press);
    };
  }, [draft.dirty, draft.saving, save]);

  const openFlow = (next: string) => {
    setAsked(next);
    setSelection(null);
    setSwitching(null);
    setCreating(false);
    window.history.replaceState(null, "", `?flow=${encodeURIComponent(next)}`);
  };
  const askFlow = (next: string) => {
    if (draft.dirty && next !== name) {
      setSwitching(next);
    } else {
      openFlow(next);
    }
  };
  const selectStep = (id: string | null) => {
    setSelection(id === null ? null : { kind: "step", id });
    if (id !== null) {
      setInspector(true);
    }
  };
  const select = (next: Selection) => {
    setSelection(next);
    if (next !== null) {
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

  // ------------------------------------------------------------- editing

  const spec = flow?.spec ?? null;
  const editable = spec !== null && connected && !creating;
  const models = choices.models;

  const whyNot = (kind: NodeType): string | null => {
    if (kind === "agent") {
      return models.length === 0 ? "Add a model to texo.toml first." : null;
    }
    const starter = STARTERS[kind];
    if (!starter) {
      return "Write this kind of step in the file for now.";
    }
    return starter.make(models, choices.tools) === null
      ? kind === "tool"
        ? "Add a tool to texo.toml first."
        : "Add a model to texo.toml first."
      : null;
  };

  /** Where a new step goes when it is not dropped somewhere: right of the others. */
  const nextSpot = (current: FlowSpec): Point => {
    const placed = place(current, flow?.layout.positions ?? {});
    let right = -Infinity;
    let y = 0;
    for (const [id, at] of placed) {
      const end = at.x + sizeOf(current.nodes[id] ?? { type: "input" }).width;
      if (end > right) {
        right = end;
        y = at.y;
      }
    }
    return right === -Infinity ? { x: 0, y: 0 } : { x: right + GAP.x * 2, y };
  };

  const addFrom = (dropped: Dropped, at?: Point) => {
    if (spec === null) {
      return;
    }
    let id: string;
    let node: NodeSpec | null;
    if ("agent" in dropped) {
      id = freshId(spec, dropped.agent);
      node = { type: "agent", agent: dropped.agent };
    } else if (dropped.kind === "agent") {
      id = freshId(spec, "new_agent");
      node = models[0] === undefined ? null : oneOffAgent(models[0]);
    } else {
      const starter = STARTERS[dropped.kind as NodeType];
      id = freshId(spec, starter?.id ?? dropped.kind);
      node = starter?.make(models, choices.tools) ?? null;
    }
    if (node === null) {
      return;
    }
    const made = node;
    const size = sizeOf(made);
    // A dropped card sits centred under the pointer, and never on top of another step.
    const where = at ? { x: at.x - size.width / 2, y: at.y - size.height / 2 } : nextSpot(spec);
    // Steps placed automatically are pinned where they are, so adding one moves no other.
    const now = place(spec, flow?.layout.positions ?? {});
    const snapped = clearOf(
      now,
      spec,
      { x: Math.round(where.x / WARP_GAP) * WARP_GAP, y: Math.round(where.y) },
      size,
    );
    draft.edit((current) => addStep(current, id, made), {
      ...Object.fromEntries(now),
      [id]: snapped,
    });
    setSelection({ kind: "step", id });
    setInspector(true);
    setSaid(`Added ${titleOf(id, made, state?.agents ?? new Map())}. Choose the steps it runs after.`);
  };

  const remove = (id: string) => {
    const node = spec?.nodes[id];
    draft.edit((current) => removeStep(current, id));
    if (selection?.kind === "step" && selection.id === id) {
      setSelection(null);
    }
    if (node) {
      setSaid(`Removed ${titleOf(id, node, state?.agents ?? new Map())}.`);
    }
  };

  const connectSteps = async (source: string, target: string, show = false) => {
    const refusal = await draft.tryConnect(source, target);
    const agents = state?.agents ?? new Map();
    const from = spec?.nodes[source];
    const to = spec?.nodes[target];
    const names =
      from && to ? `${titleOf(source, from, agents)} and ${titleOf(target, to, agents)}` : "them";
    if (refusal !== null && show) {
      setRefused({ title: `Could not join ${names}.`, fix: refusal });
      setSaid(""); // the notice is an alert: said once, not twice
    } else {
      setRefused(null);
      setSaid(refusal === null ? `Joined ${names}.` : `Could not join ${names}: ${refusal}`);
    }
    return refusal;
  };

  const canvasEditing: CanvasEditing | null = editable
    ? {
        onMove: draft.move,
        onConnect: (source, target) => {
          void connectSteps(source, target, true);
        },
        onDisconnect: (source, target) => {
          draft.edit((current) => disconnect(current, source, target));
          setSaid("Removed the thread.");
        },
        onRemove: remove,
        onDrop: addFrom,
      }
    : null;
  const libraryEditing: LibraryEditing | null = editable ? { onAdd: addFrom, whyNot } : null;
  const stepEditing: StepEditing | null = editable
    ? {
        edit: draft.edit,
        tryConnect: connectSteps,
        remove,
        promote: (id) => {
          const node = spec.nodes[id];
          if (node && typeof node.agent === "object" && node.agent !== null) {
            select({ kind: "new-agent", start: node.agent as Record<string, Json>, from: id });
          }
          return Promise.resolve(null);
        },
      }
    : null;

  const agentSaved = async (id: string, from?: string) => {
    await load();
    if (from && spec?.nodes[from]) {
      // The one-off agent is in the library now: the step uses it from there.
      draft.edit((current) => ({
        ...current,
        nodes: { ...current.nodes, [from]: { ...current.nodes[from], type: "agent", agent: id } },
      }));
      setSelection({ kind: "step", id: from });
      setSaid("Saved the agent to the library. Save the workflow to keep the change.");
    } else {
      setSelection({ kind: "agent", id });
      setSaid("Saved the agent.");
    }
  };

  const createFlow = async (newName: string) => {
    await put(`flows/${encodeURIComponent(newName)}`, {
      spec: blankFlow(newName),
      revision: null,
    });
    await load();
    openFlow(newName);
  };

  // -------------------------------------------------------------- layout

  const step = selection?.kind === "step" ? selection.id : null;
  let middle: ReactNode = null;
  if (connected && (problem ?? addProblem)) {
    middle = (
      <div className="welcome">
        {problem && <Problem error={problem} />}
        {addProblem && <Problem error={addProblem} />}
      </div>
    );
  } else if (state && (creating || name === null)) {
    middle = (
      <Welcome
        state={state}
        adding={adding}
        onAdd={(template) => void addTemplate(template)}
        onCreate={createFlow}
        onCancel={
          name === null
            ? undefined
            : () => {
                setCreating(false);
              }
        }
      />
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
          editing={canvasEditing}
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
        onFlow={askFlow}
        view={view}
        onView={setView}
        diagnostics={flow?.diagnostics ?? null}
        onProblems={showProblems}
        viewable={Boolean(flow?.spec) && !creating}
        running={run.run?.status === "running"}
        quiet={drawer || run.run?.status === "paused"}
        onRun={pressRun}
        dirty={draft.dirty}
        saving={draft.saving}
        creating={creating}
        outdated={draft.outdated}
        onSave={() => void save()}
        onNewFlow={() => {
          if (draft.dirty) {
            setSaid("Save or discard your changes before starting another workflow.");
          } else {
            setCreating(true);
          }
        }}
      />
      <main className="bench" ref={bench}>
        {library && state && (
          <Library
            agents={[...state.agents.values()]}
            templates={state.templates}
            flows={new Set(state.flows.map((f) => f.name))}
            selected={selection?.kind === "agent" ? selection.id : null}
            onSelect={(id) => {
              select({ kind: "agent", id });
            }}
            onNewAgent={() => {
              select({ kind: "new-agent" });
            }}
            onAddTemplate={(template) => void addTemplate(template)}
            adding={adding}
            onClose={() => {
              toggle("library", false);
            }}
            editing={libraryEditing}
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
          <EditNotices
            outdated={draft.outdated}
            saveProblem={draft.saveProblem}
            refused={refused}
            onDismiss={() => {
              setRefused(null);
            }}
            switching={switching}
            current={name}
            onDiscard={() => {
              draft.discard();
            }}
            onSaveAndSwitch={async () => {
              if (switching !== null && (await save())) {
                openFlow(switching);
              }
            }}
            onDiscardAndSwitch={() => {
              if (switching !== null) {
                draft.discard();
                openFlow(switching);
              }
            }}
            onStay={() => {
              setSwitching(null);
            }}
          />
          {middle}
          <p className="hidden-text" role="status" aria-live="polite">
            {said}
          </p>
        </div>
        {inspector && state && (
          <Inspector
            flow={flow}
            agents={state.agents}
            selection={selection}
            onSelect={select}
            onStep={selectStep}
            onClose={() => {
              toggle("inspector", false);
            }}
            headingRef={heading}
            schemas={schemas}
            choices={choices}
            editing={stepEditing}
            onAgentSaved={agentSaved}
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
          unsaved={draft.dirty}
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

function useSchemas(): Schemas | null {
  const [schemas, setSchemas] = useState<Schemas | null>(null);
  useEffect(() => {
    Promise.all([get<Schema>("schema/flow"), get<Schema>("schema/agent")]).then(
      ([flow, agent]) => {
        setSchemas({ flow, agent });
      },
      () => undefined, // without them the inspector shows details instead of forms
    );
  }, []);
  return schemas;
}

/** The workflow asked for if it exists, otherwise the first one. */
function pick(state: ProjectState | null, asked: string | null): string | null {
  if (!state) {
    return asked;
  }
  return (state.flows.find((f) => f.name === asked) ?? state.flows[0])?.name ?? null;
}

interface EditNoticesProps {
  outdated: boolean;
  saveProblem: ApiError | null;
  refused: { title: string; fix: string } | null;
  onDismiss: () => void;
  switching: string | null;
  current: string | null;
  onDiscard: () => void;
  onSaveAndSwitch: () => Promise<void>;
  onDiscardAndSwitch: () => void;
  onStay: () => void;
}

function EditNotices(props: EditNoticesProps) {
  const { outdated, saveProblem, refused, switching, current } = props;
  if (!outdated && !saveProblem && !refused && switching === null) {
    return null;
  }
  return (
    <div className="edit-notices" role="alert">
      {switching !== null && (
        <Notice
          kind="warning"
          title={`${readable(current ?? "This workflow")} has changes that are not saved.`}
          fix={`Save them or leave them before opening ${readable(switching)}.`}
        >
          <span className="actions">
            <Button kind="primary" onClick={() => void props.onSaveAndSwitch()}>
              Save and open {readable(switching)}
            </Button>
            <Button onClick={props.onDiscardAndSwitch}>Leave the changes</Button>
            <Button kind="quiet" onClick={props.onStay}>
              Stay here
            </Button>
          </span>
        </Notice>
      )}
      {outdated && (
        <Notice
          kind="warning"
          title="The file changed on disk while you were editing."
          fix="Saving would replace that change, so it is refused. Load the file's version to continue; your changes here are dropped."
        >
          <span className="actions">
            <Button onClick={props.onDiscard}>Load the file's version</Button>
          </span>
        </Notice>
      )}
      {refused && (
        <Notice kind="error" title={refused.title} fix={refused.fix}>
          <span className="actions">
            <Button onClick={props.onDismiss}>
              Close
            </Button>
          </span>
        </Notice>
      )}
      {saveProblem && !outdated && (
        <Notice title={saveProblem.message} fix={saveProblem.fix}>
          {saveProblem.diagnostics.slice(1).map((d, index) => (
            <span key={index}>{d.message}</span>
          ))}
        </Notice>
      )}
    </div>
  );
}

interface WelcomeProps {
  state: ProjectState;
  adding: boolean;
  onAdd: (template: Template) => void;
  onCreate: (name: string) => Promise<void>;
  onCancel: (() => void) | undefined;
}

function Welcome({ state, adding, onAdd, onCreate, onCancel }: WelcomeProps) {
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const taken = state.flows.some((f) => f.name.toLowerCase() === name.toLowerCase());
  const wrong =
    name === ""
      ? undefined
      : !NAME.test(name)
        ? "Start with a letter; use letters, digits and _."
        : taken
          ? "There is already a workflow with this name."
          : undefined;
  return (
    <div className="welcome">
      <h2>{state.flows.length === 0 ? "No workflows yet" : "New workflow"}</h2>
      <form
        className="stack welcome-blank"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (name === "" || wrong) {
            return;
          }
          setWorking(true);
          setProblem(null);
          onCreate(name).catch((error: unknown) => {
            setProblem(asApiError(error).message);
            setWorking(false);
          });
        }}
      >
        <h3>Start blank</h3>
        <Field
          label="Workflow name"
          hint={`Saved as workflows/${name || "name"}.flow.yaml.`}
          error={wrong ?? problem ?? undefined}
        >
          {(ids) => (
            <input
              {...ids}
              className="input mono"
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          )}
        </Field>
        <span className="actions">
          <Button type="submit" kind="primary" disabled={working || name === "" || wrong !== undefined}>
            <Plus size={ICON} aria-hidden />
            Create workflow
          </Button>
          {onCancel && <Button onClick={onCancel}>Cancel</Button>}
        </span>
      </form>
      <h3>Or start from a template</h3>
      <p>
        A template adds a workflow with its agents and prompts to{" "}
        <strong>{state.project.folder}</strong>, as files you can read and change.
      </p>
      <ul className="welcome-templates">
        {state.templates.map((template) => (
          <li key={template.name}>
            <div>
              <h3>{template.title}</h3>
              <p className="muted">{template.description}</p>
            </div>
            <Button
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

