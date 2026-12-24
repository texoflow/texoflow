/** A small drawing of a template, for lists of them. */

import { getSmoothStepPath, Position } from "@xyflow/react";
import { type ReactNode, useId } from "react";

import { columnsOf, names, type Point, readable, threadOf } from "../lib/graph";
import { own } from "../lib/own";
import { insideOf } from "../lib/scope";
import type { NodeSpec, Template } from "../lib/types";
import { AGENT, glyphOf, STEP } from "../nodes/glyphs";
import { KINDS } from "../nodes/kinds";
import { dyed } from "../theme/tokens";

const FRAME = { width: 216, height: 112 };
/** Room round the steps, and how much a small workflow is enlarged. */
const MARGIN = 10;
const LARGEST = 1.2;
const TILE = 28;
const GAP = { x: 24, y: 6 };
/** Between the steps in a loop, and how far apart a router and its agents lie. */
const INSIDE = 22;
const FANNED = 17;
/** How far below the steps of a loop the thread runs back to the first one. */
const BACK = 16;
const DOTS = 12;
/** The end of the threads into one step, where they lie on top of each other. */
const SHARED = 6;

/** How each agent looks, by its name in the files. */
type Looks = ReadonlyMap<string, { spec: { color: string; icon: string | undefined } }>;

/** A template's own workflow, small enough for a list. What it does is in words beside it. */
export function Sketch({ template }: { template: Template }) {
  const id = useId();
  const agents: Looks = new Map(
    Object.entries(template.colors).map(([agent, color]) => [
      agent,
      { spec: { color, icon: template.icons[agent] } },
    ]),
  );
  const columns = columnsOf(template).map((ids) =>
    ids.flatMap((step) => {
      const node = own(template.nodes, step);
      return node ? [{ id: step, node, ...sizeOf(node) }] : [];
    }),
  );
  const widths = columns.map((column) => Math.max(...column.map((step) => step.width)));
  const total = widths.reduce((sum, width) => sum + width + GAP.x, -GAP.x);
  const middle = FRAME.height / 2;
  const talls = columns.map((column) =>
    column.reduce((sum, step) => sum + step.height + GAP.y, -GAP.y),
  );
  const scale = Math.min(
    (FRAME.width - 2 * MARGIN) / total,
    (FRAME.height - 2 * MARGIN) / Math.max(...talls),
    LARGEST,
  );

  const at = new Map<string, Point & { width: number; color: string | undefined }>();
  const steps: ReactNode[] = [];
  let x = (FRAME.width - total) / 2;
  columns.forEach((column, index) => {
    let y = middle - (talls[index] ?? 0) / 2;
    for (const { id: step, node, width, height } of column) {
      const left = x + ((widths[index] ?? width) - width) / 2;
      at.set(step, { x: left, y: y + height / 2, width, color: threadOf(node, agents) });
      steps.push(<Step key={step} node={node} agents={agents} x={left} y={y + height / 2} />);
      y += height + GAP.y;
    }
    x += (widths[index] ?? 0) + GAP.x;
  });

  return (
    <svg
      className="sketch"
      aria-hidden
      viewBox={`0 0 ${String(FRAME.width)} ${String(FRAME.height)}`}
      {...FRAME}
    >
      <pattern id={id} x="6" y="4" width={DOTS} height={DOTS} patternUnits="userSpaceOnUse">
        <circle className="grid-dot" cx="1" cy="1" r="0.75" />
      </pattern>
      {/* Wider than the drawing, which is centred where the list is wider. */}
      <path
        d={`M${String(-FRAME.width)} 0H${String(2 * FRAME.width)}V${String(FRAME.height)}H${String(-FRAME.width)}z`}
        fill={`url(#${id})`}
      />
      <g transform={`translate(${String(FRAME.width / 2)} ${String(middle)}) scale(${String(scale)}) translate(${String(-FRAME.width / 2)} ${String(-middle)})`}>
      {template.edges.map(([source, target]) => {
        const [from, to] = [at.get(source), at.get(target)];
        return (
          from &&
          to && (
            <path
              key={`${source}-${target}`}
              className="thread"
              style={dyed(from.color)}
              d={line({ x: from.x + from.width, y: from.y }, to)}
            />
          )
        );
      })}
      {[...at].map(([step, { x: end, y: height }]) => {
        const into = template.edges.filter(([, target]) => target === step);
        const colours = new Set(into.map(([source]) => at.get(source)?.color));
        return (
          colours.size > 1 && (
            <path
              key={step}
              className="thread-shared"
              d={`M${String(end - SHARED)} ${String(height)}H${String(end)}`}
            />
          )
        );
      })}
      {steps}
      </g>
    </svg>
  );
}

function line(from: Point, to: Point): string {
  const [path] = getSmoothStepPath({
    sourceX: from.x,
    sourceY: from.y,
    sourcePosition: Position.Right,
    targetX: to.x,
    targetY: to.y,
    targetPosition: Position.Left,
    borderRadius: 6,
    offset: 6,
  });
  return path;
}

const within = (node: NodeSpec) => Object.values(insideOf(node)?.nodes ?? {});

function sizeOf(node: NodeSpec): { width: number; height: number } {
  const inner = within(node).map(sizeOf);
  if (inner.length > 0) {
    return {
      width: inner.reduce((sum, step) => sum + step.width + INSIDE, -INSIDE),
      height: Math.max(...inner.map((step) => step.height)) + 2 * BACK,
    };
  }
  const fan = node.type === "router" ? names(node.agents).length * FANNED : 0;
  return { width: TILE + fan, height: TILE };
}

/** One step, with the middle of its left side at `x`, `y`. */
function Step({ node, agents, x, y }: Point & { node: NodeSpec; agents: Looks }) {
  const { width, height } = sizeOf(node);
  const inner = within(node);
  if (inner.length > 0) {
    const before = (index: number) =>
      inner.slice(0, index).reduce((sum, step) => sum + sizeOf(step).width + INSIDE, 0);
    const low = y + height / 2 - BACK;
    const [first, last] = [x + TILE / 2, x + width - TILE / 2];
    const back = [`M${String(last)} ${String(low)}v5a6 6 0 0 1 -6 6`, `H${String(first + 6)}a6 6 0 0 1 -6 -6v-5`];
    return (
      <>
        <path className="thread" style={dyed(undefined)} d={`M${String(x)} ${String(y)}H${String(x + width)}`} />
        {/* Round again: under the steps, back to the first one. */}
        <path className="thread thread-waiting" d={back.join("")} />
        {inner.map((step, index) => (
          <Step key={index} node={step} agents={agents} x={x + before(index)} y={y} />
        ))}
      </>
    );
  }
  if (node.type === "agent") {
    return <Agent id={text(node.agent)} agents={agents} x={x} y={y} />;
  }
  const { family } = KINDS[node.type];
  const own = (
    <Tile look={family === "agent" ? "solid" : family} x={x} y={y}>
      {STEP[node.type]}
    </Tile>
  );
  if (node.type !== "router") {
    return own;
  }
  // The agents it picks from lie behind it.
  return (
    <>
      {names(node.agents)
        .map((id, index) => (
          <Agent key={id} id={id} agents={agents} x={x + (index + 1) * FANNED} y={y} />
        ))
        .reverse()}
      {own}
    </>
  );
}

const text = (value: unknown) => (typeof value === "string" ? value : "");

function Agent({ id, agents, x, y }: Point & { id: string; agents: Looks }) {
  const look = agents.get(id)?.spec;
  return (
    <g style={dyed(look?.color)}>
      <Tile look="agent" x={x} y={y}>
        {AGENT[glyphOf({ name: readable(id), icon: look?.icon })]}
      </Tile>
    </g>
  );
}

function Tile({ look, x, y, children }: Point & { look: string; children: ReactNode }) {
  const top = y - TILE / 2;
  const scale = 0.68;
  const inset = (TILE - 24 * scale) / 2;
  return (
    <g className={`sketch-tile sketch-${look}`}>
      <rect x={x} y={top} width={TILE} height={TILE} rx="8.5" />
      <g
        className="glyph"
        transform={`translate(${String(x + inset)} ${String(top + inset)}) scale(${String(scale)})`}
      >
        {children}
      </g>
    </g>
  );
}
