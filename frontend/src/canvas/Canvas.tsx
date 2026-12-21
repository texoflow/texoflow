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
import { useCallback, useEffect, useMemo, useRef } from "react";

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
  },
  "step"
>;
type ThreadEdge = FlowEdge<{ color: string | undefined; state: EdgeState }, "thread">;

const NODE_TYPES = { step: Step };
const EDGE_TYPES = { thread: ThreadLine };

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

interface CanvasProps {
  flow: Flow;
  spec: FlowSpec;
  agents: Agents;
  run: Run | null;
  selected: string | null;
  /** The agent chosen in the library: steps that use it are marked. */
  agent: string | null;
  onSelect: (id: string | null) => void;
}

/** The workflow as cloth: steps joined by threads over the warp lines. */
export function Canvas(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <Cloth {...props} />
    </ReactFlowProvider>
  );
}

function Cloth({ flow, spec, agents, run, selected, agent, onSelect }: CanvasProps) {
  const saved = flow.layout.positions;
  const placed = useMemo(() => place(spec, saved), [spec, saved]);
  const broken = useMemo(() => brokenSteps(flow), [flow]);
  const { screen, showStart, keep, showAll } = useView(spec, placed, selected);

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
      },
      ...sizeOf(node),
      handles: handlesOf(node),
      ariaLabel: name.filter(Boolean).join(", "),
    };
  });
  const edges: ThreadEdge[] = (spec.edges ?? []).map(([source, target]) => {
    const from = spec.nodes[source];
    return {
      id: `${source}-${target}`,
      type: "thread",
      source,
      target,
      focusable: false,
      data: {
        color: from ? dyesOf(from, agents)[0] : undefined,
        state: run ? edgeState(stepStatus(source, run), stepStatus(target, run)) : "still",
      },
    };
  });

  return (
    <div className="canvas" role="region" aria-label="Canvas" ref={screen}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        nodesDraggable={false}
        nodesConnectable={false}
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
          // Enter or Space on a focused step arrives here as a selection.
          for (const change of changes) {
            if (change.type === "select" && change.selected) {
              onSelect(change.id);
            }
          }
        }}
        onPaneClick={() => {
          onSelect(null);
        }}
      >
        <MovingWarp />
      </ReactFlow>
      <Controls onWhole={showAll} onZoom={keep} />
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
    if (!moved.current && (last.window !== window.innerWidth || last.steps !== placed.size)) {
      void setViewport(frame(spec, placed, box, whole.current));
      return;
    }
    const view = getViewport();
    const next = { ...view };
    if (!moved.current) {
      next.y += (box.height - last.height) / 2; // stay centred when the run drawer opens
    }
    const at = chosen.current === null ? undefined : placed.get(chosen.current);
    const node = chosen.current === null ? undefined : spec.nodes[chosen.current];
    if (at && node) {
      const by = slide(next, at, sizeOf(node), box);
      next.x += by.x;
      next.y += by.y;
    }
    if (next.x !== view.x || next.y !== view.y) {
      void setViewport(next);
    }
  }, [spec, placed, getViewport, setViewport]);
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
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <StepCard
        id={id}
        node={data.node}
        agents={data.agents}
        status={data.status}
        broken={data.broken}
        selected={data.chosen}
        related={data.related}
      />
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </>
  );
}

function ThreadLine(props: EdgeProps<ThreadEdge>) {
  const [path] = getBezierPath(props);
  return <Thread path={path} color={props.data?.color} state={props.data?.state ?? "still"} />;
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
