/** What a workflow looks like: names, colours, places on the canvas, and how a run goes. */

import { CARD, GAP, GRID, PILL } from "../theme/tokens";
import { own } from "./own";
import { insideOf } from "./scope";
import type {
  Agent,
  AgentSpec,
  Diagnostic,
  Edge,
  Flow,
  FlowSpec,
  Json,
  NodeSpec,
  Run,
  StepStatus,
} from "./types";

export type Agents = ReadonlyMap<string, Agent>;
/** All that is needed to know an agent's colour. */
type Dyes = Pick<ReadonlyMap<string, { spec: Pick<AgentSpec, "color"> | null }>, "get">;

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
      missing: !spec,
      model: spec?.model,
      tools: node.tools === undefined ? (spec?.tools ?? []) : names(node.tools),
      icon: spec?.icon,
      color: colourOf(value, agents),
    };
  }
  const inline = isRecord(value) ? value : {};
  return {
    name: text(inline.name) || "Agent",
    description: text(inline.description),
    missing: false,
    model: text(inline.model),
    tools: names(node.tools ?? inline.tools),
    icon: text(inline.icon),
    color: colourOf(value, agents),
  };
}

/** Undefined for an agent that is not in the library. */
function colourOf(agent: Json | undefined, agents: Dyes): string | undefined {
  if (typeof agent === "string") {
    const spec = agents.get(agent)?.spec;
    return spec ? (spec.color ?? "indigo") : undefined;
  }
  return (isRecord(agent) && text(agent.color)) || "indigo";
}

/** A step's name on the canvas and in lists. The step a "for each" repeats has none of its own. */
export function titleOf(id: string, node: NodeSpec, agents: Agents, repeated = false): string {
  if (node.type === "agent") {
    return agentOf(node, agents).name;
  }
  return repeated ? "Each item" : readable(id);
}

/** The colours of the threads a step works with; empty for steps without an agent. */
export function dyesOf(node: NodeSpec, agents: Dyes): (string | undefined)[] {
  if (node.type === "agent") {
    return [colourOf(node.agent, agents)];
  }
  return node.type === "router" ? names(node.agents).map((id) => colourOf(id, agents)) : [];
}

/** The colour of the threads that leave a step: its agent's, or none when it could be several. */
export function threadOf(node: NodeSpec | undefined, agents: Dyes): string | undefined {
  const [first, ...others] = node ? dyesOf(node, agents) : [];
  return others.every((color) => color === first) ? first : undefined;
}

/** The agents a step works with: its own, those it picks from, or those inside it, however deep. */
export function teamOf(node: NodeSpec, agents: Agents): ReturnType<typeof agentOf>[] {
  if (node.type === "agent") {
    return [agentOf(node, agents)];
  }
  if (node.type === "router") {
    return names(node.agents).map((agent) => agentOf({ type: "agent", agent }, agents));
  }
  return Object.values(insideOf(node)?.nodes ?? {}).flatMap((step) => teamOf(step, agents));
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
    if (Object.hasOwn(nodes, source)) {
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
  return ["agent", "router", "human_approval", "loop", "map"].includes(node.type) ? CARD : PILL;
}

export interface Point {
  x: number;
  y: number;
}

/** An area of the canvas. */
export type Area = Point & { width: number; height: number };

/** The area the steps take up. */
export function areaOf(spec: FlowSpec, placed: Map<string, Point>): Area | null {
  const steps = [...placed].map(([id, at]) => ({
    ...at,
    ...sizeOf(spec.nodes[id] ?? { type: "input" }),
  }));
  if (steps.length === 0) {
    return null;
  }
  const x = Math.min(...steps.map((step) => step.x));
  const y = Math.min(...steps.map((step) => step.y));
  return {
    x,
    y,
    width: Math.max(...steps.map((step) => step.x + step.width)) - x,
    height: Math.max(...steps.map((step) => step.y + step.height)) - y,
  };
}

/** Below this, the text on a step is too small to read. */
const READABLE = 0.82;
/** Below this, cards say less in larger letters (`.canvas-far`). */
export const FAR = 0.9;
/** Room kept between the steps and the edge of the canvas. */
const EDGE = 24;

/** Where to look: every step if they stay readable, otherwise from the first one on. */
export function frame(
  spec: FlowSpec,
  placed: Map<string, Point>,
  screen: { width: number; height: number },
  whole: boolean,
): Point & { zoom: number } {
  const { width, height } = areaOf(spec, placed) ?? { width: 1, height: 1 };
  const fit = Math.min((screen.width - 2 * EDGE) / width, (screen.height - 2 * EDGE) / height, 1);
  const zoom = Math.max(fit, whole ? 0.25 : READABLE);
  return { ...centre(spec, placed, screen, zoom), zoom };
}

/** The steps in the middle, or from the first one on when there is no room for all of them. */
export function centre(
  spec: FlowSpec,
  placed: Map<string, Point>,
  screen: { width: number; height: number },
  zoom: number,
): Point {
  const area = areaOf(spec, placed) ?? { x: 0, y: 0, width: 1, height: 1 };
  const middle = (room: number, size: number) => Math.max(EDGE, (room - size * zoom) / 2);
  return {
    x: middle(screen.width, area.width) - area.x * zoom,
    y: middle(screen.height, area.height) - area.y * zoom,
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

/** The steps left to right: each column comes after the ones it waits for. */
export function columnsOf(spec: Pick<FlowSpec, "nodes" | "edges">): string[][] {
  const depth = depths(spec.nodes, spec.edges ?? []);
  const columns: string[][] = [];
  for (const id of inOrder(spec.nodes, spec.edges)) {
    (columns[depth.get(id) ?? 0] ??= []).push(id);
  }
  return columns;
}

/** Saved positions, and a left-to-right arrangement for steps that have none. */
export function place(spec: FlowSpec, saved: Record<string, Point>): Map<string, Point> {
  const placed = new Map<string, Point>();
  let x = 0;
  for (const column of columnsOf(spec)) {
    const sizes = column.map((id) => sizeOf(spec.nodes[id] ?? { type: "input" }));
    const width = Math.max(...sizes.map((s) => s.width));
    const height = sizes.reduce((sum, s) => sum + s.height + GAP.y, -GAP.y);
    let y = -height / 2;
    column.forEach((id, row) => {
      placed.set(id, own(saved, id) ?? { x, y });
      y += (sizes[row]?.height ?? 0) + GAP.y;
    });
    x += Math.ceil((width + GAP.x) / GRID) * GRID;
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

export type Severity = Diagnostic["severity"];

/**
 * The worst problem of each step that has one, by path. One inside a loop counts for the loop too.
 */
export function stepProblems(flow: Flow): Map<string, Severity> {
  const found = new Map<string, Severity>();
  for (const { severity, node } of flow.diagnostics) {
    const parts = node?.split(".") ?? [];
    parts.forEach((_, index) => {
      const path = parts.slice(0, index + 1).join(".");
      if (found.get(path) !== "error") {
        found.set(path, severity);
      }
    });
  }
  return found;
}

/** What a step is doing in the run on screen. */
export function stepStatus(id: string, run: Run): StepStatus {
  if (run.working.includes(id)) {
    return "running";
  }
  const ended = run.status !== "running" && run.status !== "paused";
  const result = own(run.nodes, id);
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

/** Move `at` right, along the grid, until a card of `size` there touches no placed step. */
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
    x = Math.ceil((hit[1].x + box.width + GAP.x) / GRID) * GRID;
  }
  return { x, y: at.y };
}
