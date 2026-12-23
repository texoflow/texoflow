import { CARD, GAP, PILL, WARP_GAP } from "../theme/tokens";
import type { Agent, Edge, Flow, FlowSpec, Json, NodeSpec, Run, StepStatus } from "./types";

export type Agents = ReadonlyMap<string, Agent>;

/** `billing_agent` reads as "Billing agent". */
export function readable(id: string): string {
  const words = id.replaceAll("_", " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function text(value: Json | undefined): string {
  return typeof value === "string" ? value : value === undefined ? "" : JSON.stringify(value);
}

export function names(value: Json | undefined): string[] {
  return Array.isArray(value) ? value.filter((item) => typeof item === "string") : [];
}

export function isRecord(value: Json | undefined): value is Record<string, Json> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The agent details a step shows: from the library, or written in the step itself. */
export function agentOf(node: NodeSpec, agents: Agents) {
  const value = node.agent;
  if (typeof value === "string") {
    const spec = agents.get(value)?.spec;
    return {
      name: spec?.name ?? readable(value),
      description: spec?.description ?? "This agent is not in the library.",
      model: spec?.model,
      tools: node.tools === undefined ? (spec?.tools ?? []) : names(node.tools),
      color: spec?.color ?? (spec ? "indigo" : undefined),
    };
  }
  const inline = isRecord(value) ? value : {};
  return {
    name: text(inline.name) || "Agent",
    description: text(inline.description),
    model: text(inline.model),
    tools: names(node.tools ?? inline.tools),
    color: text(inline.color) || "indigo",
  };
}

/** A step's name on the canvas and in lists. The step a "for each" repeats has no name. */
export function titleOf(id: string, node: NodeSpec, agents: Agents): string {
  if (node.type === "agent") {
    return agentOf(node, agents).name;
  }
  return id === "node" ? "Each item" : readable(id);
}

/** The colours of the threads a step works with; empty for steps without an agent. */
export function dyesOf(node: NodeSpec, agents: Agents): (string | undefined)[] {
  if (node.type === "agent") {
    return [agentOf(node, agents).color];
  }
  if (node.type === "router") {
    return names(node.agents).map((id) => {
      const spec = agents.get(id)?.spec;
      return spec ? (spec.color ?? "indigo") : undefined;
    });
  }
  return [];
}

/** Step ids in an order where every step comes after the ones it waits for. */
export function inOrder(nodes: Record<string, NodeSpec>, edges: Edge[] = []): string[] {
  const depth = depths(nodes, edges);
  return Object.keys(nodes).sort((a, b) => (depth.get(a) ?? 0) - (depth.get(b) ?? 0));
}

/** How many steps come before each one (its longest path). Loops in a broken file are cut. */
function depths(nodes: Record<string, NodeSpec>, edges: Edge[]): Map<string, number> {
  const before = new Map<string, string[]>(Object.keys(nodes).map((id) => [id, []]));
  for (const [source, target] of edges) {
    if (source in nodes) {
      before.get(target)?.push(source);
    }
  }
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const visit = (id: string): number => {
    const known = depth.get(id);
    if (known !== undefined || visiting.has(id)) {
      return known ?? 0;
    }
    visiting.add(id);
    const value = Math.max(-1, ...(before.get(id) ?? []).map(visit)) + 1;
    visiting.delete(id);
    depth.set(id, value);
    return value;
  };
  before.forEach((_, id) => visit(id));
  return depth;
}

export function sizeOf(node: NodeSpec): { width: number; height: number } {
  return ["agent", "router", "human_approval"].includes(node.type) ? CARD : PILL;
}

export interface Point {
  x: number;
  y: number;
}

/** Below this, 14 px text on a step is too small to read. */
const READABLE = 0.82;
const EDGE = 16;

/** Where to look: everything if it stays readable, otherwise from the first step on. */
export function frame(
  spec: FlowSpec,
  placed: Map<string, Point>,
  screen: { width: number; height: number },
  whole: boolean,
): Point & { zoom: number } {
  const boxes = [...placed].map(([id, at]) => ({
    ...at,
    ...sizeOf(spec.nodes[id] ?? { type: "input" }),
  }));
  const left = Math.min(...boxes.map((b) => b.x));
  const top = Math.min(...boxes.map((b) => b.y));
  const width = Math.max(...boxes.map((b) => b.x + b.width)) - left;
  const height = Math.max(...boxes.map((b) => b.y + b.height)) - top;
  const fit = Math.min((screen.width - 2 * EDGE) / width, (screen.height - 2 * EDGE) / height, 1);
  const zoom = Math.max(fit, whole ? 0.25 : READABLE);
  const centred = (room: number, size: number) => Math.max(EDGE, (room - size * zoom) / 2);
  return {
    x: centred(screen.width, width) - left * zoom,
    y: centred(screen.height, height) - top * zoom,
    zoom,
  };
}

/** How far to slide the view so that one step is in sight. */
export function slide(
  view: Point & { zoom: number },
  at: Point,
  size: { width: number; height: number },
  screen: { width: number; height: number },
): Point {
  const along = (start: number, length: number, room: number) =>
    start < EDGE ? EDGE - start : Math.min(0, room - EDGE - (start + length));
  return {
    x: along(view.x + at.x * view.zoom, size.width * view.zoom, screen.width),
    y: along(view.y + at.y * view.zoom, size.height * view.zoom, screen.height),
  };
}

/** Saved positions, and a left-to-right arrangement for steps that have none. */
export function place(spec: FlowSpec, saved: Record<string, Point>): Map<string, Point> {
  const depth = depths(spec.nodes, spec.edges ?? []);
  const columns: string[][] = [];
  for (const id of inOrder(spec.nodes, spec.edges)) {
    (columns[depth.get(id) ?? 0] ??= []).push(id);
  }
  const placed = new Map<string, Point>();
  let x = 0;
  for (const column of columns) {
    const sizes = column.map((id) => sizeOf(spec.nodes[id] ?? { type: "input" }));
    const width = Math.max(...sizes.map((s) => s.width));
    const height = sizes.reduce((sum, s) => sum + s.height + GAP.y, -GAP.y);
    let y = -height / 2;
    column.forEach((id, row) => {
      placed.set(id, saved[id] ?? { x, y });
      y += (sizes[row]?.height ?? 0) + GAP.y;
    });
    x += Math.ceil((width + GAP.x) / WARP_GAP) * WARP_GAP;
  }
  return placed;
}

/**
 * The step an arrow key leads to: right along a thread, left back along one, up and down between
 * steps that share a step before or after them. The nearest one when there are several.
 */
export function neighbour(
  spec: FlowSpec,
  placed: Map<string, Point>,
  id: string,
  by: Point,
): string | null {
  const edges = spec.edges ?? [];
  const next = (from: string) => edges.filter(([a]) => a === from).map(([, b]) => b);
  const back = (from: string) => edges.filter(([, b]) => b === from).map(([a]) => a);
  const here = placed.get(id) ?? { x: 0, y: 0 };
  const joined =
    by.x > 0
      ? next(id)
      : by.x < 0
        ? back(id)
        : [...back(id).flatMap(next), ...next(id).flatMap(back)].filter((other) => {
            const at = placed.get(other);
            return other !== id && at !== undefined && (at.y - here.y) * by.y > 0;
          });
  const far = (other: string) => Math.abs((placed.get(other)?.y ?? 0) - here.y);
  return joined.sort((a, b) => far(a) - far(b))[0] ?? null;
}

/** The steps with an error in the file, by path. An error inside a loop counts for the loop too. */
export function brokenSteps(flow: Flow): Set<string> {
  const found = new Set<string>();
  for (const { severity, node } of flow.diagnostics) {
    const parts = severity === "error" && node !== null ? node.split(".") : [];
    parts.forEach((_, index) => found.add(parts.slice(0, index + 1).join(".")));
  }
  return found;
}

/** What a step is doing in the run on screen. */
export function stepStatus(id: string, run: Run): StepStatus {
  if (run.working.includes(id)) {
    return "running";
  }
  const ended = run.status !== "running" && run.status !== "paused";
  const result = run.nodes[id];
  if (!result) {
    return ended ? "unreached" : "waiting";
  }
  if (result.status === "completed" && typeof result.meta.approved === "boolean") {
    return result.meta.approved ? "approved" : "rejected";
  }
  return result.status;
}

export type EdgeState = "still" | "waiting" | "live" | "done";

/** Threads fill in as the run passes: dashed while waiting, solid once both ends are done. */
export function edgeState(source: StepStatus, target: StepStatus): EdgeState {
  if (!["completed", "approved", "rejected"].includes(source) || target === "skipped") {
    return "waiting";
  }
  if (target === "running" || target === "pending") {
    return "live";
  }
  return target === "waiting" || target === "unreached" ? "waiting" : "done";
}

/** Move `at` right, along the warp, until a card of `size` there touches no placed step. */
export function clearOf(
  placed: Map<string, Point>,
  spec: FlowSpec,
  at: Point,
  size: { width: number; height: number },
): Point {
  const near = (x: number) =>
    [...placed].find(([id, other]) => {
      const box = sizeOf(spec.nodes[id] ?? { type: "input" });
      return (
        x < other.x + box.width + GAP.x &&
        other.x < x + size.width + GAP.x &&
        at.y < other.y + box.height + GAP.y &&
        other.y < at.y + size.height + GAP.y
      );
    });
  let x = at.x;
  for (let hit = near(x); hit; hit = near(x)) {
    const box = sizeOf(spec.nodes[hit[0]] ?? { type: "input" });
    x = Math.ceil((hit[1].x + box.width + GAP.x) / WARP_GAP) * WARP_GAP;
  }
  return { x, y: at.y };
}
