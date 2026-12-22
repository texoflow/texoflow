import "@xyflow/react/dist/base.css";
import "./canvas.css";

import {
  type Edge as FlowEdge,
  type EdgeProps,
  getBezierPath,
  Handle,
  type Node,
  type NodeProps,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  useViewport,
} from "@xyflow/react";
import { Maximize, ZoomIn, ZoomOut } from "lucide-react";
import { type DragEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { plainRefusal } from "../lib/edit";
import {
  type Agents,
  brokenSteps,
  dyesOf,
  type EdgeState,
  edgeState,
  frame,
  names,
  place,
  type Point,
  sizeOf,
  slide,
  stepStatus,
  titleOf,
} from "../lib/graph";
import type { Flow, FlowSpec, NodeSpec, Run, StepStatus } from "../lib/types";
import { KINDS } from "../nodes/kinds";
import { StepCard } from "../nodes/StepCard";
import { ICON, IconButton, statusWord } from "../ui";
import { Thread } from "./Thread";
import { Warp } from "./Warp";

type StepNode = Node<
  {
    node: NodeSpec;
    agents: Agents;
    status: StepStatus | undefined;
    broken: boolean;
    chosen: boolean;
    related: boolean;
    editable: boolean;
  },
  "step"
>;
type ThreadEdge = FlowEdge<{ color: string | undefined; state: EdgeState }, "thread">;

const NODE_TYPES = { step: Step };
const EDGE_TYPES = { thread: ThreadLine };

/** What the library puts on a drag: a library agent, or a kind of step. */
export const DRAG_TYPE = "application/x-texo-step";
export type Dropped = { agent: string } | { kind: string };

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
  onSelect: (id: string | null) => void;
  editing: CanvasEditing | null;
}

/** The workflow as cloth: steps joined by threads over the warp lines. */
export function Canvas(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <Cloth {...props} />
    </ReactFlowProvider>
  );
}

function Cloth({ flow, spec, agents, run, selected, agent, onSelect, editing }: CanvasProps) {
  const saved = flow.layout.positions;
  const placed = useMemo(() => place(spec, saved), [spec, saved]);
  /** The thread chosen with a click or Enter, so Delete can remove it. */
  const [thread, setThread] = useState<string | null>(null);
  const broken = useMemo(() => brokenSteps(flow), [flow]);
  const { screen, showStart, keep, showAll } = useView(spec, placed, selected);
  const { screenToFlowPosition } = useReactFlow();
  const editable = editing !== null;

  const nodes: StepNode[] = Object.entries(spec.nodes).map(([id, node]) => {
    const status = run ? stepStatus(id, run) : undefined;
    const name = [
      titleOf(id, node, agents),
      KINDS[node.type].label,
      status && statusWord(status).toLowerCase(),
      broken.has(id) && "error",
    ];
    return {
      id,
      type: "step",
      position: placed.get(id) ?? { x: 0, y: 0 },
      data: {
        node,
        agents,
        status,
        broken: broken.has(id),
        chosen: id === selected,
        related: agent !== null && (node.agent === agent || names(node.agents).includes(agent)),
        editable,
      },
      selected: id === selected,
      ...sizeOf(node),
      handles: handlesOf(node),
      ariaLabel: name.filter(Boolean).join(", "),
    };
  });
  const edges: ThreadEdge[] = (spec.edges ?? []).map(([source, target]) => {
    const from = spec.nodes[source];
    const to = spec.nodes[target];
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
        color: from ? dyesOf(from, agents)[0] : undefined,
        state: run ? edgeState(stepStatus(source, run), stepStatus(target, run)) : "still",
      },
    };
  });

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
      className={editable ? "canvas canvas-editable" : "canvas"}
      role="region"
      aria-label="Canvas"
      ref={screen}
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
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        nodesDraggable={editable}
        nodesConnectable={editable}
        edgesFocusable={editable}
        deleteKeyCode={editable ? ["Delete", "Backspace"] : null}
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
        <MovingWarp />
      </ReactFlow>
      <Controls onWhole={showAll} onZoom={keep} />
      {editing && Object.values(spec.nodes).every((node) => node.type === "input") && (
        <p className="canvas-hint">Add a step from the library, or drag one here.</p>
      )}
    </div>
  );
}

/**
 * Frames the workflow when it opens, and again when the window changes, until the person moves it.
 * Panels opening and closing never change the scale: text must not shrink under the reader.
 */
function useView(spec: FlowSpec, placed: Map<string, Point>, selected: string | null) {
  const { getViewport, setViewport } = useReactFlow();
  const screen = useRef<HTMLDivElement>(null);
  const moved = useRef(false);
  const whole = useRef(false);
  const chosen = useRef(selected);
  /** What the view was last framed for. */
  const framed = useRef({ window: 0, steps: 0, height: 0 });
  useEffect(() => {
    chosen.current = selected;
  }, [selected]);

  const arrange = useCallback(() => {
    const box = screen.current?.getBoundingClientRect();
    if (!box || box.width === 0) {
      return;
    }
    const last = framed.current;
    framed.current = { window: window.innerWidth, steps: placed.size, height: box.height };
    const view = getViewport();
    let next = { ...view };
    if (!moved.current && (last.window !== window.innerWidth || last.steps !== placed.size)) {
      next = frame(spec, placed, box, whole.current);
    } else if (!moved.current) {
      next.y += (box.height - last.height) / 2; // stay centred when the run drawer opens
    }
    // The chosen step stays in sight: a step just added may lie past the edge of the view.
    const at = chosen.current === null ? undefined : placed.get(chosen.current);
    const node = chosen.current === null ? undefined : spec.nodes[chosen.current];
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
  }, [selected, placed.size]);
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
    framed.current = { window: 0, steps: 0, height: 0 };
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
        broken={data.broken}
        selected={data.chosen}
        related={data.related}
      />
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={data.editable && data.node.type !== "output"}
      />
    </>
  );
}

function ThreadLine(props: EdgeProps<ThreadEdge>) {
  const [path] = getBezierPath(props);
  return (
    <Thread
      path={path}
      color={props.data?.color}
      state={props.data?.state ?? "still"}
      selected={props.selected ?? false}
    />
  );
}

/** The warp moves and scales with the canvas. */
function MovingWarp() {
  const { x, zoom } = useViewport();
  return <Warp x={x} zoom={zoom} />;
}

function Controls({ onWhole, onZoom }: { onWhole: () => void; onZoom: () => void }) {
  const { zoomIn, zoomOut } = useReactFlow();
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
