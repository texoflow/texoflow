/** The editor: holds the open workflow, the run and the selection, and lays out the panels. */

import "../panels/panels.css";
import "./editor.css";

import { PanelLeftOpen, PanelRightOpen, Plus } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { Canvas, type CanvasEditing, type Dropped } from "../canvas/Canvas";
import { Sketch } from "../canvas/Sketch";
import { Grid } from "../canvas/Grid";
import { type ApiError, asApiError, get, post, put } from "../lib/api";
import { useHandOver, whenLost } from "../lib/focus";
import { plural } from "../lib/format";
import {
  addStep,
  blankFlow,
  connect,
  disconnect,
  freshId,
  oneOffAgent,
  removeStep,
  setNode,
  STARTERS,
  type Stock,
  whyNot,
} from "../lib/edit";
import {
  type Agents,
  clearOf,
  dyesOf,
  inOrder,
  place,
  type Point,
  readable,
  sizeOf,
  stepProblems,
  titleOf,
} from "../lib/graph";
import { allNames, leaf, parentOf, pathOf, scopeOf, stepAt, within } from "../lib/scope";
import { own } from "../lib/own";
import type { Schema } from "../lib/schema";
import type {
  Diagnostic,
  Flow,
  FlowSpec,
  Json,
  NodeSpec,
  NodeType,
  Project,
  StudioEvent,
  Template,
} from "../lib/types";
import { newForm, useAgentForms } from "../lib/useAgentForms";
import { useDraft } from "../lib/useDraft";
import { type ProjectState, useProject } from "../lib/useProject";
import { useRun } from "../lib/useRun";
import { useTrials } from "../lib/useTrial";
import { showUnfinished, Unfinished, useUnfinished } from "../lib/useUnfinished";
import {
  Inspector,
  ProblemNotice,
  type Schemas,
  type Selection,
  StepDetails,
} from "../panels/Inspector";
import { Library, type LibraryEditing, type Tab } from "../panels/Library";
import { idFrom } from "../panels/AgentPanel";
import { Export } from "../panels/Export";
import { Outline } from "../panels/Outline";
import { RunDrawer } from "../panels/RunDrawer";
import { Shortcuts } from "../panels/Shortcuts";
import { type StepEditing, StepEditor } from "../panels/StepEditor";
import { TopBar, type View } from "../panels/TopBar";
import { Wizard } from "../panels/Wizard";
import { freeColour, GAP, GRID } from "../theme/tokens";
import { Button, Field, FilePath, ICON, IconButton, Notice, Problem } from "../ui";
import { Boundary } from "../ui/Boundary";
import type { Choices, Named } from "../ui/SchemaForm";

/** Wide enough for the library, the canvas and the inspector side by side. */
const ROOMY = window.matchMedia("(min-width: 1200px)");

export function Editor() {
  /** The workflow in the address; the project decides which one really opens. */
  const [asked, setAsked] = useState(() => new URLSearchParams(window.location.search).get("flow"));
  const [view, setView] = useState<View>("canvas");
  const [selection, setSelection] = useState<Selection>(null);
  const [library, setLibrary] = useState(ROOMY.matches);
  const [tab, setTab] = useState<Tab>("agents");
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
  /** Files a template would have added, but that were here already and are used as they are. */
  const [kept, setKept] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);
  /** The wizard that recommends a template is open. */
  const [choosing, setChoosing] = useState(false);
  /** The export of the open workflow is on screen. */
  const [exporting, setExporting] = useState(false);
  /** A workflow asked for while this one has unsaved changes. */
  const [switching, setSwitching] = useState<string | null>(null);
  /** What the last change on the canvas did, for everyone (a live region). */
  const [said, setSaid] = useState("");
  /**
   * Something that was asked for and refused: a join pulled on the canvas, since the pointer gave
   * no other sign, or a new workflow while this one is `unsaved`.
   */
  const [refused, setRefused] = useState<{ title: string; fix: string; unsaved?: true } | null>(null);
  const bench = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const shortcuts = useRef<HTMLDialogElement>(null);

  const toRun = useRef<(event: StudioEvent) => void>(() => undefined);
  const onRunEvent = useCallback((event: StudioEvent) => {
    toRun.current(event);
  }, []);
  const [open, setOpen] = useState(asked);
  const project = useProject(open, onRunEvent);
  const { state, problem, flowProblem, connected, load, reload } = project;
  const run = useRun(open);
  useEffect(() => {
    toRun.current = run.onEvent;
  }, [run.onEvent]);
  const noAgents: Agents = useMemo(() => new Map(), []);
  const draft = useDraft(project.flow, state?.agents ?? noAgents, {
    gone: project.gone,
    onRestored: project.restored,
    onSaved: project.saved,
  });
  // Unsaved work keeps its workflow open, whatever happens to the file.
  const name = draft.dirty ? open : pick(state, asked, open);
  if (state && name !== open) {
    setOpen(name);
  }
  const [unfinished, report] = useUnfinished();
  const unsaved = draft.dirty || unfinished > 0;
  // What was only in the way of something else is saved, or dropped: so is the notice about it.
  if (!unsaved && switching !== null) {
    setSwitching(null);
  }
  if (!unsaved && refused?.unsaved) {
    setRefused(null);
  }
  const flow = draft.flow && withProject(draft.flow, state?.project.diagnostics ?? []);
  const schemas = useSchemas();
  const trials = useTrials();
  const forms = useAgentForms();

  const choices: Choices = useMemo(
    () => ({
      models: state?.project.models.map((m) => m.alias) ?? [],
      tools: toolChoices(state?.project),
      skills: (state?.project.skills ?? []).map(({ name, description, problem }) => ({
        id: name,
        name,
        ...(problem === null ? { note: shorten(description) } : { problem }),
      })),
      agents: [...(state?.agents.values() ?? [])].map((a) => ({
        id: a.id,
        name: a.spec?.name ?? a.id,
        face: a.spec ? { color: "indigo", ...a.spec } : { name: a.id },
      })),
    }),
    [state],
  );

  // Unsaved work is not lost to a closed tab or a reload.
  const leaving = unsaved || forms.unsaved.size > 0;
  useEffect(() => {
    if (!leaving) {
      return;
    }
    const keep = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", keep);
    return () => {
      window.removeEventListener("beforeunload", keep);
    };
  }, [leaving]);

  const save = useCallback(async () => {
    if (unfinished > 0) {
      showUnfinished(bench.current);
      return false;
    }
    if (await draft.save()) {
      setSaid("Saved.");
      return true;
    }
    return false;
  }, [draft, unfinished]);
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (unsaved && !draft.saving) {
          void save();
        }
      } else if ((event.ctrlKey || event.metaKey) && event.key === "/") {
        event.preventDefault();
        if (shortcuts.current?.open === false) {
          shortcuts.current.showModal();
        }
      }
    };
    window.addEventListener("keydown", press);
    return () => {
      window.removeEventListener("keydown", press);
    };
  }, [unsaved, draft.saving, save]);

  const openFlow = (next: string) => {
    setAsked(next);
    setSelection(null);
    setSwitching(null);
    setCreating(false);
    setChoosing(false);
    window.history.replaceState(null, "", `?flow=${encodeURIComponent(next)}`);
  };
  const askFlow = (next: string) => {
    if (unsaved && next !== name) {
      setSwitching(next);
    } else {
      openFlow(next);
    }
  };
  /** Choose a step. The outline shows its settings in the list, the canvas in the inspector. */
  const selectStep = (id: string | null) => {
    setSelection(id === null ? null : { kind: "step", id });
    if (id !== null && view === "canvas") {
      setInspector(true);
    }
  };
  const openStep = (id: string) => {
    flushSync(() => {
      selectStep(id);
    });
    heading.current?.focus();
  };
  const showView = (next: View) => {
    setView(next);
    if (selection?.kind === "step") {
      setInspector(next === "canvas");
    }
  };
  /** What had the focus is gone: go to the step nearest to it, in the view that is open. */
  const goTo = (path: string | null) => {
    whenLost(() => {
      const root = bench.current;
      const spot =
        path === null
          ? null
          : root?.querySelector<HTMLElement>(
              `[data-step="${CSS.escape(path)}"], .react-flow__node[data-id="${CSS.escape(path)}"]`,
            );
      return spot ?? root?.querySelector<HTMLElement>("[data-add]") ?? heading.current;
    });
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
      const written = await post<{ flow: string; kept: string[] }>(`templates/${template.name}`);
      const added = written.flow;
      setKept(written.kept);
      await load();
      askFlow(added);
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
  const startNew = (withWizard: boolean) => {
    if (unsaved) {
      setRefused({
        title: "This workflow has changes that are not saved.",
        fix: "Save them before starting another workflow.",
        unsaved: true,
      });
    } else {
      setCreating(true);
      setChoosing(withWizard);
    }
  };
  /** From the empty canvas to the steps it can start with. */
  const pickStep = () => {
    flushSync(() => {
      setLibrary(true);
      setTab("steps");
    });
    bench.current?.querySelector<HTMLElement>(".kind .button-icon")?.focus();
  };
  const showProblems = () => {
    if (unfinished > 0) {
      showUnfinished(bench.current); // the list would take its place, and the text with it
      return;
    }
    flushSync(() => {
      setSelection(null);
      setInspector(true);
    });
    heading.current?.focus();
  };

  // ------------------------------------------------------------- editing

  const spec = flow?.spec ?? null;
  const editable = spec !== null && connected && !creating;
  const agents = state?.agents ?? noAgents;
  const stock: Stock = {
    models: choices.models,
    tools: choices.tools.map(({ id }) => id),
    agents: choices.agents.map(({ id }) => id),
  };

  /** For a new agent: the colour fewest others have, in the library or in this workflow. */
  const newColour = () => {
    const oneOffs = Object.values(spec?.nodes ?? {}).filter(({ agent }) => typeof agent === "object");
    return freeColour([
      ...[...agents.values()].map((agent) => agent.spec?.color ?? "indigo"),
      ...oneOffs.flatMap((node) => dyesOf(node, agents)).filter((color) => color !== undefined),
    ]);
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

  /** A new step from the library or the outline, with a name nothing else has. */
  const make = (dropped: Dropped, current: FlowSpec): { id: string; node: NodeSpec } | null => {
    const taken = allNames(current.nodes);
    if ("agent" in dropped) {
      return { id: freshId(taken, dropped.agent), node: { type: "agent", agent: dropped.agent } };
    }
    if ("tool" in dropped) {
      return { id: freshId(taken, dropped.tool), node: { type: "tool", tool: dropped.tool } };
    }
    const kind = dropped.kind as NodeType;
    if (kind === "agent") {
      const model = stock.models[0];
      return model === undefined
        ? null
        : { id: freshId(taken, "new_agent"), node: oneOffAgent(model, newColour()) };
    }
    const made = STARTERS[kind].make(stock);
    return typeof made === "string" ? null : { id: freshId(taken, STARTERS[kind].id), node: made };
  };

  /** Where a step added to the workflow is drawn. Steps placed automatically stay where they are. */
  const placeNew = (current: FlowSpec, id: string, node: NodeSpec, at?: Point) => {
    const size = sizeOf(node);
    // A dropped card sits centred under the pointer, and never on top of another step.
    const where = at ? { x: at.x - size.width / 2, y: at.y - size.height / 2 } : nextSpot(current);
    const now = place(current, flow?.layout.positions ?? {});
    const snapped = clearOf(
      now,
      current,
      { x: Math.round(where.x / GRID) * GRID, y: Math.round(where.y) },
      size,
    );
    return { ...Object.fromEntries(now), [id]: snapped };
  };

  /** A new step can get the name of a removed one, but not the agent form kept for that. */
  const renew = (path: string) => {
    forms.change(newForm(name ?? undefined, path), () => undefined);
  };

  const addFrom = (dropped: Dropped, at?: Point) => {
    const made = spec && make(dropped, spec);
    if (!spec || !made) {
      return;
    }
    const { id, node } = made;
    renew(id);
    draft.edit((current) => addStep(current, id, node), placeNew(spec, id, node, at));
    selectStep(id);
    setSaid(`Added ${titleOf(id, node, agents)}. Choose the steps it runs after.`);
  };

  /** Add a step that runs after another one, in the workflow or inside a loop. */
  const addAfter = (dropped: Dropped, parent: string | null, after: string | null) => {
    const made = spec && make(dropped, spec);
    if (!spec || !made) {
      return;
    }
    const { id, node } = made;
    const from = after === null ? undefined : own(scopeOf(spec, parent)?.nodes, after);
    draft.edit(
      (current) =>
        within(current, parent, (inside) => {
          const added = addStep(inside, id, node);
          return after === null ? added : connect(added, after, id, agents);
        }),
      parent === null ? placeNew(spec, id, node) : undefined,
    );
    const path = pathOf(parent, id);
    renew(path);
    selectStep(path);
    setSaid(
      after !== null && from
        ? `Added ${titleOf(id, node, agents)} after ${titleOf(after, from, agents)}.`
        : `Added ${titleOf(id, node, agents)}.`,
    );
    goTo(path);
  };

  const remove = (path: string) => {
    const parent = parentOf(path);
    const id = leaf(path);
    const scope = spec && scopeOf(spec, parent);
    const node = own(scope?.nodes, id);
    if (!scope || !node) {
      return;
    }
    const order = inOrder(scope.nodes, scope.edges);
    const at = order.indexOf(id);
    const next = order[at - 1] ?? order[at + 1];
    draft.edit((current) => within(current, parent, (inside) => removeStep(inside, id)));
    if (selection?.kind === "step" && `${selection.id}.`.startsWith(`${path}.`)) {
      setSelection(null);
    }
    setSaid(`Removed ${titleOf(id, node, agents)}.`);
    goTo(next === undefined ? null : pathOf(parent, next));
  };

  const connectSteps = async (source: string, target: string, parent: string | null = null) => {
    const refusal = await draft.tryConnect(source, target, parent);
    setSaid(
      refusal === null
        ? `Joined ${pairOf(source, target, parent)}.`
        : `Could not join ${pairOf(source, target, parent)}: ${refusal}`,
    );
    if (refusal === null) {
      setRefused(null);
    }
    return refusal;
  };
  const pairOf = (source: string, target: string, parent: string | null) => {
    const nodes = (spec && scopeOf(spec, parent)?.nodes) ?? {};
    const titles = Object.entries(nodes).map(([id, node]) => titleOf(id, node, agents));
    // As on the cards: the name in the file tells two steps with one title apart.
    const called = (id: string, node: NodeSpec) => {
      const title = titleOf(id, node, agents);
      return titles.filter((other) => other === title).length > 1 ? `${title} (${id})` : title;
    };
    const [from, to] = [own(nodes, source), own(nodes, target)];
    return from && to ? `${called(source, from)} and ${called(target, to)}` : "them";
  };
  /** A join pulled with the mouse: a refusal is shown, since the pointer gives no other sign. */
  const pullThread = async (source: string, target: string) => {
    const refusal = await connectSteps(source, target);
    if (refusal !== null) {
      setRefused({ title: `Could not join ${pairOf(source, target, null)}.`, fix: refusal });
      setSaid(""); // the notice is an alert: said once, not twice
    }
  };

  const canvasEditing: CanvasEditing | null = editable
    ? {
        onMove: draft.move,
        onConnect: (source, target) => {
          void pullThread(source, target);
        },
        onDisconnect: (source, target) => {
          draft.edit((current) => disconnect(current, source, target));
          setSaid("Removed the thread.");
          goTo(source);
        },
        onRemove: remove,
        onDrop: addFrom,
      }
    : null;
  const libraryEditing: LibraryEditing | null = editable
    ? { onAdd: addFrom, draggable: view === "canvas", whyNot: (kind) => whyNot(kind, stock) }
    : null;
  const stepEditing: StepEditing | null = editable
    ? {
        edit: draft.edit,
        tryConnect: connectSteps,
        remove,
        add: addAfter,
        renew,
        stock,
        promote: (id) => {
          const node = stepAt(spec, id);
          if (node && typeof node.agent === "object" && node.agent !== null) {
            select({ kind: "new-agent", start: node.agent as Record<string, Json>, from: id });
          }
          return Promise.resolve(null);
        },
      }
    : null;

  const agentSaved = async (id: string, from?: string) => {
    await load();
    if (from && spec && stepAt(spec, from)) {
      // The one-off agent is in the library now: the step uses it from there.
      draft.edit((current) =>
        within(current, parentOf(from), (inside) => {
          const node = own(inside.nodes, leaf(from));
          return node ? setNode(inside, leaf(from), { ...node, type: "agent", agent: id }) : inside;
        }),
      );
      selectStep(from);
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
  /** The run on screen, while it can be stopped from here. */
  const live = run.live && !run.busy ? run.run : null;
  /** No workflow, or one that cannot be read: the page itself says what to do. */
  const nothingToInspect = selection === null && spec === null;
  const trouble = connected ? (problem ?? flowProblem) : null;
  /** Nothing to show below a notice, so the page itself says what is wrong. */
  const bare = !state || (name !== null && !flow && !creating && !choosing);
  let middle: ReactNode = null;
  if (trouble && bare) {
    middle = (
      <div className="welcome">
        <Problem error={trouble} />
        <span>
          <Button onClick={reload}>Try again</Button>
        </span>
      </div>
    );
  } else if (state && choosing) {
    middle = (
      <Wizard
        templates={state.templates}
        flows={new Set(state.flows.map((f) => f.name))}
        adding={adding}
        onAdd={(template) => void addTemplate(template)}
        onOpen={askFlow}
        onBack={() => {
          setChoosing(false);
        }}
      />
    );
  } else if (state && (creating || name === null)) {
    middle = (
      <Welcome
        state={state}
        adding={adding}
        onAdd={(template) => void addTemplate(template)}
        onWizard={() => {
          setChoosing(true);
        }}
        onCreate={createFlow}
        onCancel={
          name === null
            ? undefined
            : () => {
                setCreating(false);
                whenLost(() => document.querySelector<HTMLElement>("[data-new-workflow]"));
              }
        }
      />
    );
  } else if (state && flow?.spec) {
    const shared = {
      spec: flow.spec,
      agents: state.agents,
      run: run.run,
      onSelect: selectStep,
    };
    const opened = { ...flow, spec: flow.spec };
    middle =
      view === "canvas" ? (
        <Canvas
          key={flow.name}
          flow={flow}
          agent={selection?.kind === "agent" ? selection.id : null}
          selected={step?.split(".")[0] ?? null}
          onOpen={openStep}
          onPick={pickStep}
          troubled={inspector && selection === null ? firstTroubled(flow) : null}
          editing={canvasEditing}
          {...shared}
        />
      ) : (
        <Outline
          key={flow.name}
          {...shared}
          selected={step}
          problems={stepProblems(flow)}
          adding={editable ? { stock, onAdd: addAfter } : null}
          form={(path, node) =>
            stepEditing && schemas ? (
              <StepEditor
                path={path}
                node={node}
                flow={opened}
                agents={state.agents}
                schema={schemas.flow}
                choices={choices}
                editing={stepEditing}
                onShowAgent={(id) => {
                  select({ kind: "agent", id });
                }}
              />
            ) : (
              <StepDetails id={path} node={node} agents={state.agents} flow={flow} />
            )
          }
        />
      );
  } else if (flow) {
    middle = <Unreadable flow={flow} />;
  }

  return (
    <Unfinished value={report}>
      <div className="studio">
        <TopBar
          flows={state?.flows ?? []}
          flow={state ? name : null}
          onFlow={askFlow}
          view={view}
          onView={showView}
          diagnostics={flow?.diagnostics ?? null}
          checking={draft.checking}
          unchecked={draft.unchecked}
          unfinished={unfinished}
          onProblems={showProblems}
          viewable={Boolean(flow?.spec) && !creating && !choosing}
          running={run.live}
          onStop={live && (() => void run.stop(live.run_id))}
          quiet={drawer || run.run?.status === "paused"}
          empty={Object.values(spec?.nodes ?? {}).every((node) => node.type === "input")}
          onRun={pressRun}
          onExport={() => {
            setExporting(true);
          }}
          dirty={draft.dirty}
          saving={draft.saving}
          creating={creating || choosing}
          outdated={draft.outdated}
          onSave={() => void save()}
          onNewFlow={() => {
            startNew(false);
          }}
          onShortcuts={() => {
            shortcuts.current?.showModal();
          }}
        />
        <Shortcuts ref={shortcuts} />
        {exporting && state && name !== null && (
          <Export
            flow={name}
            project={state.project}
            titleOfStep={(path) => {
              const node = spec && stepAt(spec, path);
              return node ? titleOf(leaf(path), node, agents) : readable(leaf(path));
            }}
            onStep={openStep}
            onClose={() => {
              setExporting(false);
            }}
          />
        )}
        <main className="bench" ref={bench}>
          {library && state && (
            <Library
              agents={[...state.agents.values()]}
              templates={state.templates}
              tools={state.project.tools}
              servers={state.project.servers}
              flows={new Set(state.flows.map((f) => f.name))}
              selected={selection?.kind === "agent" ? selection.id : null}
              unsaved={forms.unsaved}
              onSelect={(id) => {
                select({ kind: "agent", id });
              }}
              onNewAgent={() => {
                const color = newColour();
                select({ kind: "new-agent", start: color === "indigo" ? {} : { color } });
              }}
              onAddTemplate={(template) => void addTemplate(template)}
              onWizard={() => {
                startNew(true);
              }}
              adding={adding}
              onClose={() => {
                toggle("library", false);
              }}
              editing={libraryEditing}
              tab={tab}
              onTab={setTab}
            />
          )}
          <div className="middle">
            <Grid />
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
            {!inspector && !creating && !choosing && !nothingToInspect && (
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
              gone={draft.dirty && project.gone}
              saving={draft.saving}
              onSave={() => void save()}
              trouble={bare ? null : trouble}
              onRetry={reload}
              addProblem={addProblem}
              onAddProblem={() => {
                setAddProblem(null);
              }}
              refused={refused}
              onDismiss={() => {
                setRefused(null);
              }}
              kept={kept}
              onKept={() => {
                setKept([]);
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
            <Boundary
              key={`${view} ${flow?.name ?? ""}`}
              what={!flow?.spec ? "This page" : view === "canvas" ? "The canvas" : "The outline"}
            >
              {middle}
            </Boundary>
            <p className="hidden-text" role="status">
              {said}
            </p>
            <p className="hidden-text" role="status">
              {problemsNow(flow, draft.dirty)}
            </p>
          </div>
          {inspector && state && !nothingToInspect && (
            <Inspector
              flow={flow}
              agents={state.agents}
              // In the outline a step's settings are in the list, so here are the workflow's.
              selection={view === "outline" && step !== null ? null : selection}
              onSelect={select}
              onStep={selectStep}
              onClose={() => {
                toggle("inspector", false);
              }}
              onLeave={() => {
                if (view === "canvas" && step !== null) {
                  bench.current
                    ?.querySelector<HTMLElement>(
                      `.react-flow__node[data-id="${CSS.escape(step.split(".")[0] ?? "")}"]`,
                    )
                    ?.focus();
                }
              }}
              headingRef={heading}
              schemas={schemas}
              choices={choices}
              editing={stepEditing}
              onAgentSaved={agentSaved}
              trials={trials}
              forms={forms}
            />
          )}
        </main>
        {flow?.spec && state && !creating && !choosing && (
          <Boundary key={flow.name} what="The run">
            <RunDrawer
              spec={flow.spec}
              agents={state.agents}
              state={run}
              errors={unfinished + flow.diagnostics.filter((d) => d.severity === "error").length}
              unsaved={draft.dirty}
              open={drawer}
              onOpen={setDrawer}
              step={step?.split(".")[0] ?? null}
              onStep={selectStep}
              formRef={form}
            />
          </Boundary>
        )}
      </div>
    </Unfinished>
  );
}

/** A workflow with the problems of the project itself (texo.toml), which stop its runs too. */
function withProject(flow: Flow, problems: Diagnostic[]): Flow {
  const known = new Set(flow.diagnostics.map((d) => d.message));
  const others = problems.filter((d) => !known.has(d.message));
  return others.length === 0 ? flow : { ...flow, diagnostics: [...others, ...flow.diagnostics] };
}

/** Enough of a description to tell one skill from another, and when it is for. */
function shorten(text: string): string {
  return text.length <= 140 ? text : `${text.slice(0, text.lastIndexOf(" ", 136))} ...`;
}

const SERVER_NOTES = {
  trusted: "",
  "not trusted": ", not trusted yet",
  "cannot start": ", cannot be used now",
};

/** The project's tools to pick from; one of an MCP server says so. */
function toolChoices(project: Project | undefined): Named[] {
  const notes = new Map(project?.servers.map((s) => [s.name, SERVER_NOTES[s.state]]));
  return (project?.tools ?? []).map(({ name, server }) => ({
    id: name,
    name,
    ...(server === null ? {} : { note: `from ${server}${notes.get(server) ?? ""}` }),
  }));
}

/** The first step on the canvas that has a problem. */
function firstTroubled(flow: Flow): string | null {
  return flow.diagnostics.find(({ node }) => node !== null)?.node?.split(".")[0] ?? null;
}

/** Errors that appear or go away while editing, for screen readers (the top bar shows them). */
function problemsNow(flow: Flow | null, editing: boolean): string {
  if (!flow || !editing) {
    return "";
  }
  const errors = flow.diagnostics.filter((d) => d.severity === "error");
  const first = errors[0];
  return first ? `${plural(errors.length, "error")}. ${first.message}` : "No errors.";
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

/** The workflow asked for if it exists, otherwise the one that is open, otherwise the first one. */
function pick(state: ProjectState | null, asked: string | null, open: string | null): string | null {
  if (!state) {
    return asked;
  }
  const named = (name: string | null) => state.flows.find((f) => f.name === name);
  return (named(asked) ?? named(open) ?? state.flows[0])?.name ?? null;
}

interface EditNoticesProps {
  outdated: boolean;
  saveProblem: ApiError | null;
  /** The file of the workflow with unsaved changes is not there any more. */
  gone: boolean;
  saving: boolean;
  onSave: () => void;
  /** The files could not be read again: what is on screen may be old. */
  trouble: ApiError | null;
  onRetry: () => void;
  /** A template could not be added. */
  addProblem: ApiError | null;
  onAddProblem: () => void;
  refused: { title: string; fix: string } | null;
  onDismiss: () => void;
  kept: string[];
  onKept: () => void;
  switching: string | null;
  current: string | null;
  onDiscard: () => void;
  onSaveAndSwitch: () => Promise<void>;
  onDiscardAndSwitch: () => void;
  onStay: () => void;
}

function EditNotices(props: EditNoticesProps) {
  const { saveProblem, gone, saving, trouble, addProblem, refused, kept, switching } = props;
  const outdated = props.outdated && !gone;
  if (
    !(outdated || saveProblem || gone || trouble || addProblem || refused) &&
    kept.length === 0 &&
    switching === null
  ) {
    return null;
  }
  return (
    <div className="edit-notices" role="alert">
      {switching !== null && (
        <Notice
          kind="warning"
          title={`${readable(props.current ?? "This workflow")} has changes that are not saved.`}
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
      {gone && (
        <Notice
          kind="warning"
          title="The file of this workflow is not in the project any more."
          fix="Your version is still here. If the file comes back you can go on, or save yours as a new file."
        >
          <span className="actions">
            <Button waiting={saving} onClick={props.onSave}>
              Save it again
            </Button>
          </span>
        </Notice>
      )}
      {trouble && (
        <Notice
          kind="warning"
          title="The project's files could not be read just now."
          fix={`What you see may be out of date. ${trouble.message}`}
        >
          <span className="actions">
            <Button onClick={props.onRetry}>Try again</Button>
          </span>
        </Notice>
      )}
      {addProblem && (
        <Notice title={addProblem.message} fix={addProblem.fix}>
          <span className="actions">
            <Button onClick={props.onAddProblem}>Close</Button>
          </span>
        </Notice>
      )}
      {outdated && (
        <Notice
          kind="warning"
          title="The file changed on disk while you were editing."
          fix="Saving would replace that change, so it is refused. To continue, load the file; your changes here are lost."
        >
          <span className="actions">
            <Button onClick={props.onDiscard}>Drop my changes and load the file</Button>
          </span>
        </Notice>
      )}
      {kept.length > 0 && (
        <Notice
          kind="warning"
          title="Some files of this template were in the project already."
          fix="They were not changed, and the workflow uses them as they are. Check that they are what it expects."
        >
          {kept.map((file) => (
            <FilePath key={file} path={file} />
          ))}
          <span className="actions">
            <Button onClick={props.onKept}>Close</Button>
          </span>
        </Notice>
      )}
      {refused && !outdated && (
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
  onWizard: () => void;
  onCreate: (name: string) => Promise<void>;
  onCancel: (() => void) | undefined;
}

function Welcome({ state, adding, onAdd, onWizard, onCreate, onCancel }: WelcomeProps) {
  const [title, setTitle] = useState("");
  const blankForm = useRef<HTMLFormElement>(null);
  const page = useRef<HTMLDivElement>(null);
  useHandOver(page);
  const name = title.trim() === "" ? "" : idFrom(title, "workflow");
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const taken = state.flows.some((f) => f.name.toLowerCase() === name.toLowerCase());
  const wrong = taken ? "There is already a workflow with this name." : undefined;
  const first = state.flows.length === 0;
  const blank = (
      <form
        className="stack"
        ref={blankForm}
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
              className="input"
              value={title}
              onChange={(event) => {
                setTitle(event.target.value);
              }}
            />
          )}
        </Field>
        <span className="actions">
          <Button type="submit" kind="primary" waiting={working || name === "" || wrong !== undefined}>
            <Plus size={ICON} aria-hidden />
            Create workflow
          </Button>
          {onCancel && <Button onClick={onCancel}>Cancel</Button>}
        </span>
      </form>
  );
  const templates = (
    <section className="stack" aria-label="Templates">
      <div className="welcome-choose">
        <div>
          <h3>Start from a template</h3>
          <p className="muted">
            Adds a workflow with its agents and prompts to <strong>{state.project.folder}</strong>.
          </p>
        </div>
        <span className="actions">
          <Button kind={first ? "primary" : "plain"} onClick={onWizard}>
            Help me choose
          </Button>
          {first && (
            <Button
              onClick={() => {
                blankForm.current?.querySelector("input")?.focus();
              }}
            >
              Start blank
            </Button>
          )}
        </span>
      </div>
      <ul className="welcome-templates">
        {state.templates.map((template) => (
          <li key={template.name}>
            <Sketch template={template} />
            <div>
              <h3>{template.title}</h3>
              <p className="muted">{template.description}</p>
            </div>
            <Button
              waiting={adding}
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
    </section>
  );
  // Somebody new sees what a workflow can be before being asked to name one.
  return (
    <div className="welcome welcome-wide" ref={page}>
      <h2>{first ? "No workflows yet" : "New workflow"}</h2>
      {state.project.diagnostics.map((problem, index) => (
        <ProblemNotice key={index} problem={problem} />
      ))}
      {first ? templates : blank}
      {first ? blank : templates}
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

