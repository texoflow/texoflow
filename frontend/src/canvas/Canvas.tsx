/** The workflow as steps joined by threads, moved and joined with the mouse or the keyboard. */

import "@xyflow/react/dist/base.css";
import "./canvas.css";

import {
  type Edge as FlowEdge,
  type EdgeProps,
  getSmoothStepPath,
  Handle,
  type Node,
  type NodeProps,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  useViewport,
  useViewportStore,
} from "@xyflow/react";
import { Maximize, Plus, ZoomIn, ZoomOut } from "lucide-react";
import {
  type DragEvent,
  type KeyboardEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { plainRefusal } from "../lib/edit";
import {
  type Agents,
  type Area,
  areaOf,
  centre,
  type EdgeState,
  edgeState,
  FAR,
  frame,
  inOrder,
  names,
  neighbour,
  place,
  type Point,
  type Severity,
  sizeOf,
  slide,
  stepProblems,
  stepStatus,
  threadOf,
  titleOf,
} from "../lib/graph";
import { own } from "../lib/own";
import type { Flow, FlowSpec, NodeSpec, Run, StepStatus } from "../lib/types";
import { KINDS } from "../nodes/kinds";
import { StepCard } from "../nodes/StepCard";
import { dyed, GAP, GRID } from "../theme/tokens";
import { ICON, IconButton, statusWord } from "../ui";
import { Grid } from "./Grid";
import { Thread } from "./Thread";

type StepNode = Node<
  {
    node: NodeSpec;
    agents: Agents;
    status: StepStatus | undefined;
    problem: Severity | undefined;
    chosen: boolean;
    related: boolean;
    twin: boolean;
    editable: boolean;
    /** Where threads are plugged in, in the colour and state of the first one. */
    ports: { into: Joined | undefined; out: Joined | undefined };
  },
  "step"
>;
interface Joined {
  color: string | undefined;
  state: EdgeState;
}
interface Woven extends Joined {
  /** Threads of several agents end in the same step. */
  mixed: boolean;
}
type ThreadEdge = FlowEdge<Woven & Record<string, unknown>, "thread">;

const NODE_TYPES = { step: Step };
const EDGE_TYPES = { thread: ThreadLine };

/** What the library puts on a drag: a library agent, or a kind of step. */
export const DRAG_TYPE = "application/x-texo-step";
export type Dropped = { agent: string } | { kind: string } | { tool: string };

/**
 * Where threads join a step. React Flow would measure this, but forgets it whenever a step is
 * redrawn, and then the threads vanish until the next measurement.
 */
function handlesOf(node: NodeSpec) {
  const { width, height } = sizeOf(node);
  const y = height / 2;
  return [
    { type: "target" as const, position: Position.Left, x: 0, y, width: 1, height: 1 },
    { type: "source" as const, position: Position.Right, x: width - 1, y, width: 1, height: 1 },
  ];
}

/** How a port looks: like the thread that is live, or else like all of its threads. */
function plugged(threads: ThreadEdge[]): Joined | undefined {
  const joined = threads.flatMap(({ data }) => (data ? [data] : []));
  const [first] = joined;
  const alike = joined.every(({ color }) => color === first?.color);
  return (
    joined.find(({ state }) => state === "live") ??
    (first && { ...first, color: alike ? first.color : undefined })
  );
}

/** Changes the person makes on the canvas. Without them the canvas only shows the workflow. */
export interface CanvasEditing {
  onMove: (id: string, at: Point) => void;
  onConnect: (source: string, target: string) => void;
  onDisconnect: (source: string, target: string) => void;
  onRemove: (id: string) => void;
  onDrop: (dropped: Dropped, at: Point) => void;
}

interface CanvasProps {
  flow: Flow;
  spec: FlowSpec;
  agents: Agents;
  run: Run | null;
  selected: string | null;
  /** The agent chosen in the library: steps that use it are marked. */
  agent: string | null;
  /** The first step with a problem, while the problems are being shown. */
  troubled: string | null;
  onSelect: (id: string | null) => void;
  /** Enter on a step: choose it and go to its settings. */
  onOpen: (id: string) => void;
  /** Go to where steps can be picked. */
  onPick: () => void;
  editing: CanvasEditing | null;
}

/** React Flow's own descriptions, replaced where the keys do something else here. */
const SPOKEN = {
  "node.a11yDescription.default":
    "Press Enter to open the settings, the arrow keys to go to a joined step, Shift with an arrow key to move the step, and Delete to remove it.",
  "node.a11yDescription.keyboardDisabled": "Press Enter to open the settings.",
  "edge.a11yDescription.default": "Press Delete to remove this thread.",
};

const ARROWS: Partial<Record<string, Point>> = {
  ArrowUp: { x: 0, y: -1 },
  ArrowDown: { x: 0, y: 1 },
  ArrowLeft: { x: -1, y: 0 },
  ArrowRight: { x: 1, y: 0 },
};

/** The workflow: steps joined by threads, over a grid they snap to. */
export function Canvas(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <Board {...props} />
    </ReactFlowProvider>
  );
}

function Board(props: CanvasProps) {
  const { flow, spec, agents, run, selected, agent, troubled, onSelect, onOpen, onPick } = props;
  const { editing } = props;
  const saved = flow.layout.positions;
  const placed = useMemo(() => place(spec, saved), [spec, saved]);
  /** The thread chosen with a click or Enter, so Delete can remove it. */
  const [thread, setThread] = useState<string | null>(null);
  const problems = useMemo(() => stepProblems(flow), [flow]);
  const order = useMemo(() => inOrder(spec.nodes, spec.edges), [spec]);
  const uses = (id: string) => {
    const node = spec.nodes[id];
    return agent !== null && (node?.agent === agent || names(node?.agents).includes(agent));
  };
  // What the panel beside the canvas is about stays in sight.
  const { screen, showStart, keep, showAll } = useView(
    spec,
    placed,
    selected ?? order.find(uses) ?? troubled,
  );
  const { screenToFlowPosition } = useReactFlow();
  const far = useViewportStore(({ transform }) => transform[2] < FAR);
  const editable = editing !== null;
  const titles = order.map((id) => titleOf(id, spec.nodes[id] ?? { type: "input" }, agents));

  const mixed = (target: string) => {
    const into = (spec.edges ?? []).filter(([, to]) => to === target);
    return new Set(into.map(([from]) => threadOf(own(spec.nodes, from), agents))).size > 1;
  };
  const edges: ThreadEdge[] = (spec.edges ?? []).map(([source, target]) => {
    const from = own(spec.nodes, source);
    const to = own(spec.nodes, target);
    return {
      id: `${source}-${target}`,
      type: "thread",
      source,
      target,
      focusable: editable,
      selectable: editable,
      deletable: editable,
      selected: editable && thread === `${source}-${target}`,
      ...(from && to
        ? { ariaLabel: `Thread from ${titleOf(source, from, agents)} to ${titleOf(target, to, agents)}` }
        : {}),
      data: {
        color: threadOf(from, agents),
        state: run ? edgeState(stepStatus(source, run), stepStatus(target, run)) : "still",
        mixed: mixed(target),
      },
    };
  });
  // In running order, which is also the order Tab goes through them.
  const nodes: StepNode[] = order.map((id, index) => {
    const node = spec.nodes[id] ?? { type: "input" };
    const status = run ? stepStatus(id, run) : undefined;
    const title = titles[index];
    const twin = titles.filter((other) => other === title).length > 1;
    const name = [
      title,
      KINDS[node.type].label,
      twin && id,
      status && statusWord(status).toLowerCase(),
      problems.get(id),
    ];
    return {
      id,
      type: "step",
      position: placed.get(id) ?? { x: 0, y: 0 },
      data: {
        node,
        agents,
        status,
        problem: problems.get(id),
        chosen: id === selected,
        related: uses(id),
        twin,
        editable,
        // A live thread first: that is where the work is.
        ports: {
          into: plugged(edges.filter((edge) => edge.target === id)),
          out: plugged(edges.filter((edge) => edge.source === id)),
        },
      },
      selected: id === selected,
      ...sizeOf(node),
      handles: handlesOf(node),
      ariaLabel: name.filter(Boolean).join(", "),
    };
  });

  /** Focus a step on the canvas; the browser then says its name. */
  const go = (id: string) => {
    screen.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`)?.focus();
  };
  // Before React Flow sees the key: its arrow keys move a step instead of going to the next one.
  const press = (event: KeyboardEvent) => {
    const target = event.target instanceof Element ? event.target : null;
    const item = target?.closest<HTMLElement>(".react-flow__node, .react-flow__edge");
    const id = item?.dataset.id;
    if (!item || id === undefined) {
      return;
    }
    const edge = edges.find((e) => e.id === id && item.matches(".react-flow__edge"));
    const by = ARROWS[event.key];
    if (by) {
      event.preventDefault();
      event.stopPropagation();
      if (edge) {
        go(by.x < 0 || by.y < 0 ? edge.source : edge.target);
      } else if (event.shiftKey) {
        const at = placed.get(id);
        if (at && editing) {
          editing.onMove(id, { x: at.x + by.x * GRID, y: at.y + by.y * GRID });
        }
      } else {
        const next = neighbour(spec, placed, id, by);
        if (next !== null) {
          go(next);
        }
      }
    } else if (event.key === "Enter" && !edge) {
      event.preventDefault();
      event.stopPropagation();
      onOpen(id);
    } else if ((event.key === "Delete" || event.key === "Backspace") && editing) {
      event.preventDefault();
      event.stopPropagation();
      if (edge) {
        editing.onDisconnect(edge.source, edge.target);
      } else {
        editing.onRemove(id);
      }
    }
  };

  // After a click with the mouse nothing on the canvas may have the focus: Delete then removes
  // what is chosen. Only while the last click was on the canvas: words in a panel do not take the
  // focus either.
  const clicked = useRef(false);
  useEffect(() => {
    const press = (event: PointerEvent) => {
      clicked.current =
        event.target instanceof Element && screen.current?.contains(event.target) === true;
    };
    window.addEventListener("pointerdown", press, true);
    return () => {
      window.removeEventListener("pointerdown", press, true);
    };
  }, [screen]);
  useEffect(() => {
    if (!editing) {
      return;
    }
    const erase = (event: globalThis.KeyboardEvent) => {
      const at = document.activeElement;
      const here =
        screen.current?.contains(at) === true ||
        (clicked.current && at?.contains(screen.current) === true);
      if (!here || (event.key !== "Delete" && event.key !== "Backspace")) {
        return;
      }
      const [source, target] = (spec.edges ?? []).find(([a, b]) => `${a}-${b}` === thread) ?? [];
      if (source !== undefined && target !== undefined) {
        editing.onDisconnect(source, target);
      } else if (selected !== null) {
        editing.onRemove(selected);
      }
    };
    window.addEventListener("keydown", erase);
    return () => {
      window.removeEventListener("keydown", erase);
    };
  }, [editing, screen, selected, spec.edges, thread]);

  const drop = (event: DragEvent) => {
    const raw = event.dataTransfer.getData(DRAG_TYPE);
    if (!editing || raw === "") {
      return;
    }
    event.preventDefault();
    const dropped = JSON.parse(raw) as Dropped;
    editing.onDrop(dropped, screenToFlowPosition({ x: event.clientX, y: event.clientY }));
  };

  return (
    <div
      className={["canvas", editable && "canvas-editable", far && "canvas-far"].filter(Boolean).join(" ")}
      role="region"
      aria-label="Canvas"
      ref={screen}
      onKeyDownCapture={press}
      onDragOver={(event) => {
        if (editing && event.dataTransfer.types.includes(DRAG_TYPE)) {
          event.preventDefault();
          event.dataTransfer.dropEffect = "copy";
        }
      }}
      onDrop={drop}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        ariaLabelConfig={SPOKEN}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        nodesDraggable={editable}
        nodesConnectable={editable}
        edgesFocusable={editable}
        deleteKeyCode={null}
        onInit={showStart}
        onMoveStart={(event) => {
          // Without an event it was this page that moved the view, not the person.
          if (event) {
            keep();
          }
        }}
        minZoom={0.25}
        maxZoom={2}
        proOptions={{ hideAttribution: true }}
        onNodeClick={(_, node) => {
          onSelect(node.id);
        }}
        onNodesChange={(changes) => {
          for (const change of changes) {
            // Enter or Space on a focused step arrives here as a selection.
            if (change.type === "select" && change.selected) {
              onSelect(change.id);
            } else if (change.type === "position" && change.position && editing) {
              editing.onMove(change.id, change.position);
            } else if (change.type === "remove" && editing) {
              editing.onRemove(change.id);
            }
          }
        }}
        onEdgesChange={(changes) => {
          for (const change of changes) {
            const edge = edges.find((e) => e.id === change.id);
            if (change.type === "select") {
              setThread((now) => (change.selected ? change.id : now === change.id ? null : now));
            } else if (change.type === "remove" && edge && editing) {
              editing.onDisconnect(edge.source, edge.target);
            }
          }
        }}
        isValidConnection={(connection) =>
          plainRefusal(spec, connection.source, connection.target) === null
        }
        onConnect={(connection) => {
          editing?.onConnect(connection.source, connection.target);
        }}
        onPaneClick={() => {
          onSelect(null);
        }}
      >
        <MovingGrid />
      </ReactFlow>
      <Controls onWhole={showAll} onZoom={keep} />
      {editing && Object.values(spec.nodes).every((node) => node.type === "input") && (
        <FirstStep area={areaOf(spec, placed)} onPick={onPick} />
      )}
    </div>
  );
}

/**
 * Frames the workflow when it opens, and again when the window changes, until the person moves it.
 * Panels opening and closing never change the scale: text must not shrink under the reader.
 * `subject` is the step that has to be in sight.
 */
function useView(spec: FlowSpec, placed: Map<string, Point>, subject: string | null) {
  const { getViewport, setViewport } = useReactFlow();
  const screen = useRef<HTMLDivElement>(null);
  const moved = useRef(false);
  const whole = useRef(false);
  const shown = useRef(subject);
  /** What the view was last framed for. */
  const framed = useRef({ window: 0, steps: 0, width: 0, height: 0 });
  useEffect(() => {
    shown.current = subject;
  }, [subject]);

  const arrange = useCallback(() => {
    const box = screen.current?.getBoundingClientRect();
    if (!box || box.width === 0) {
      return;
    }
    const last = framed.current;
    const { width, height } = box;
    framed.current = { window: window.innerWidth, steps: placed.size, width, height };
    const view = getViewport();
    let next = { ...view };
    if (!moved.current && (last.window !== window.innerWidth || last.steps !== placed.size)) {
      next = frame(spec, placed, box, whole.current);
    } else if (!moved.current && (last.width !== width || last.height !== height)) {
      next = { ...centre(spec, placed, box, view.zoom), zoom: view.zoom }; // a panel opened
    }
    // A step just added may lie past the edge of the view.
    const at = shown.current === null ? undefined : placed.get(shown.current);
    const node = shown.current === null ? undefined : own(spec.nodes, shown.current);
    if (at && node) {
      const by = slide(next, at, sizeOf(node), box);
      next.x += by.x;
      next.y += by.y;
    }
    if (next.x !== view.x || next.y !== view.y || next.zoom !== view.zoom) {
      void setViewport(next);
    }
  }, [spec, placed, getViewport, setViewport]);
  const latest = useRef(arrange);
  useEffect(() => {
    latest.current = arrange;
  }, [arrange]);
  // Again when a step is chosen, added or removed; not on every move, which would fight a drag.
  useEffect(() => {
    latest.current();
  }, [subject, placed.size]);
  useEffect(() => {
    const observer = new ResizeObserver(arrange);
    if (screen.current) {
      observer.observe(screen.current);
    }
    return () => {
      observer.disconnect();
    };
  }, [arrange]);

  const keep = useCallback(() => {
    moved.current = true;
  }, []);
  const showAll = useCallback(() => {
    moved.current = false;
    whole.current = true;
    const box = screen.current?.getBoundingClientRect();
    if (box) {
      void setViewport(frame(spec, placed, box, true));
    }
  }, [spec, placed, setViewport]);
  const showStart = useCallback(() => {
    framed.current = { window: 0, steps: 0, width: 0, height: 0 };
    arrange();
  }, [arrange]);
  return { screen, showStart, keep, showAll };
}

function Step({ id, data }: NodeProps<StepNode>) {
  return (
    <>
      <Handle
        type="target"
        position={Position.Left}
        isConnectable={data.editable && data.node.type !== "input"}
      />
      <StepCard
        id={id}
        node={data.node}
        agents={data.agents}
        status={data.status}
        problem={data.problem}
        selected={data.chosen}
        related={data.related}
        twin={data.twin}
      />
      <Port side="in" joined={data.ports.into} />
      <Port side="out" joined={data.ports.out} />
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={data.editable && data.node.type !== "output"}
      />
    </>
  );
}

function Port({ side, joined }: { side: "in" | "out"; joined: Joined | undefined }) {
  return (
    joined && (
      <span
        className={`port port-${side} port-${joined.state}`}
        style={dyed(joined.color)}
        aria-hidden
      />
    )
  );
}

/** How much of the threads into one step lies on top of each other, after their last bend. */
const SHARED = 10;

function ThreadLine(props: EdgeProps<ThreadEdge>) {
  const { data, selected = false, targetX: x, targetY: y } = props;
  const [path] = getSmoothStepPath({ ...props, borderRadius: 14, offset: 16 });
  const state = data?.state ?? "still";
  const plain = data?.mixed && state !== "live" && state !== "waiting";
  return (
    <Thread
      path={path}
      color={data?.color}
      state={state}
      selected={selected}
      shared={plain ? `M${String(x - SHARED)} ${String(y)}H${String(x)}` : undefined}
    />
  );
}

function MovingGrid() {
  const { x, y, zoom } = useViewport();
  return <Grid x={x} y={y} zoom={zoom} />;
}

/** What to do on a new workflow, where its next step would be. */
function FirstStep({ area, onPick }: { area: Area | null; onPick: () => void }) {
  const { x, y, zoom } = useViewport();
  const beside = area && {
    left: x + (area.x + area.width) * zoom + GAP.x,
    top: y + (area.y + area.height / 2) * zoom,
  };
  return (
    <button type="button" className="first-step" style={beside ?? undefined} onClick={onPick}>
      <Plus size={ICON} aria-hidden />
      <span>
        <strong>Add a step</strong>
        <span className="muted">Pick one, or drag it here.</span>
      </span>
    </button>
  );
}

function Controls({ onWhole, onZoom }: { onWhole: () => void; onZoom: () => void }) {
  const { zoomIn, zoomOut, zoomTo } = useReactFlow();
  const { zoom } = useViewport();
  const percent = `${String(Math.round(zoom * 100))}%`;
  return (
    <div className="canvas-controls" role="group" aria-label="Zoom">
      <IconButton
        label="Zoom out"
        onClick={() => {
          onZoom();
          void zoomOut();
        }}
      >
        <ZoomOut size={ICON} aria-hidden />
      </IconButton>
      <button
        type="button"
        className="button canvas-zoom"
        aria-label={`Zoom is ${percent}. Set it to 100%`}
        title="Set the zoom to 100%"
        onClick={() => {
          onZoom();
          void zoomTo(1);
        }}
      >
        {percent}
      </button>
      <IconButton
        label="Zoom in"
        onClick={() => {
          onZoom();
          void zoomIn();
        }}
      >
        <ZoomIn size={ICON} aria-hidden />
      </IconButton>
      <IconButton label="Show the whole workflow" onClick={onWhole}>
        <Maximize size={ICON} aria-hidden />
      </IconButton>
    </div>
  );
}
