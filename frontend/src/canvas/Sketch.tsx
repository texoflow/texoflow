import { type CSSProperties, type ReactNode, useId } from "react";

import { columnsOf, type Dyes, dyesOf, type Point } from "../lib/graph";
import { insideOf } from "../lib/scope";
import type { NodeSpec, Template } from "../lib/types";
import { dye } from "../theme/tokens";
import { Weave } from "./Warp";

/** A swatch in pixels. Its sides are a whole number of teeth long. */
const SWATCH = { width: 210, height: 96 };
const TOOTH = 6;
const PATCH = { width: 32, height: 22 };
const DISC = 18;
const GAP = { x: 26, y: 6 };
/** Between the steps in a loop, and how far apart the agents of a router lie. */
const INSIDE = 26;
const FANNED = 7;
/** How far below the steps of a loop the thread runs back to the first one. */
const BACK = 18;

/** The edge pinking shears leave, so the swatch does not fray. */
const PINKED = (() => {
  const teeth = (side: number, out: string) => out.repeat((side - TOOTH) / TOOTH);
  return [
    "M3 3",
    teeth(SWATCH.width, "l3 -3l3 3"),
    teeth(SWATCH.height, "l3 3l-3 3"),
    teeth(SWATCH.width, "l-3 3l-3 -3"),
    teeth(SWATCH.height, "l-3 -3l3 -3"),
    "z",
  ].join("");
})();

/**
 * A template as a swatch of cloth with its workflow on it, small enough for a list: agents are
 * patches in their colours, other steps are discs. What it does is in words beside it.
 */
export function Sketch({ template }: { template: Template }) {
  const id = useId();
  const agents: Dyes = new Map(
    Object.entries(template.colors).map(([agent, color]) => [agent, { spec: { color } }]),
  );
  const columns = columnsOf(template).map((ids) =>
    ids.flatMap((step) => {
      const node = template.nodes[step];
      return node ? [{ id: step, node, ...sizeOf(node, agents) }] : [];
    }),
  );
  const widths = columns.map((column) => Math.max(...column.map((step) => step.width)));
  const total = widths.reduce((sum, width) => sum + width + GAP.x, -GAP.x);
  const middle = SWATCH.height / 2;

  const at = new Map<string, Point & { width: number; dye: string }>();
  const steps: ReactNode[] = [];
  let x = Math.round((SWATCH.width - total) / 2);
  columns.forEach((column, index) => {
    const tall = column.reduce((sum, step) => sum + step.height + GAP.y, -GAP.y);
    let y = middle - tall / 2;
    for (const { id: step, node, width, height } of column) {
      const left = x + ((widths[index] ?? width) - width) / 2;
      at.set(step, { x: left, y: y + height / 2, width, dye: dye(dyesOf(node, agents)[0]) });
      steps.push(<Step key={step} node={node} agents={agents} x={left} y={y + height / 2} />);
      y += height + GAP.y;
    }
    x += (widths[index] ?? 0) + GAP.x;
  });

  return (
    <svg className="sketch" aria-hidden {...SWATCH}>
      <Weave id={id} x={0} y={0} gap={16} />
      <path className="sketch-cloth" d={PINKED} />
      <path d={PINKED} fill={`url(#${id})`} />
      <path className="cloth-edge" d={PINKED} />
      {template.edges.map(([source, target]) => {
        const [from, to] = [at.get(source), at.get(target)];
        return (
          from &&
          to && (
            <path
              key={`${source}-${target}`}
              className="thread"
              style={{ "--dye": from.dye } as CSSProperties}
              d={curve({ x: from.x + from.width, y: from.y }, to)}
            />
          )
        );
      })}
      {steps}
    </svg>
  );
}

function curve(from: Point, to: Point): string {
  const half = (from.x + to.x) / 2;
  return `M${String(from.x)} ${String(from.y)}C${String(half)} ${String(from.y)} ${String(half)} ${String(to.y)} ${String(to.x)} ${String(to.y)}`;
}

const within = (node: NodeSpec) => Object.values(insideOf(node)?.nodes ?? {});

function sizeOf(node: NodeSpec, agents: Dyes): { width: number; height: number } {
  const inner = within(node).map((step) => sizeOf(step, agents));
  if (inner.length > 0) {
    return {
      width: inner.reduce((sum, step) => sum + step.width + INSIDE, -INSIDE),
      height: Math.max(...inner.map((step) => step.height)) + 2 * BACK,
    };
  }
  const fan = Math.max(0, dyesOf(node, agents).length - 1) * FANNED;
  return ["agent", "router", "human_approval"].includes(node.type)
    ? { width: PATCH.width + fan, height: PATCH.height }
    : { width: DISC, height: DISC };
}

/** One step, with the middle of its left side at `x`, `y`. */
function Step({ node, agents, x, y }: Point & { node: NodeSpec; agents: Dyes }) {
  const { width, height } = sizeOf(node, agents);
  const patch = { y: y - PATCH.height / 2, ...PATCH, rx: 5 };
  const inner = within(node);
  if (inner.length > 0) {
    const before = (index: number) =>
      inner.slice(0, index).reduce((sum, step) => sum + sizeOf(step, agents).width + INSIDE, 0);
    const low = y + height / 2 - BACK;
    const [first, last] = [x + PATCH.width / 2, x + width - PATCH.width / 2];
    return (
      <>
        <path className="thread" style={{ "--dye": dye(undefined) } as CSSProperties} d={`M${String(x)} ${String(y)}H${String(x + width)}`} />
        {/* Round again: under the steps, back to the first one. */}
        <path
          className="thread thread-waiting"
          d={`M${String(last)} ${String(low)}c0 ${String(BACK)} ${String(first - last)} ${String(BACK)} ${String(first - last)} 0`}
        />
        {inner.map((step, index) => (
          <Step key={index} node={step} agents={agents} x={x + before(index)} y={y} />
        ))}
      </>
    );
  }
  if (node.type === "human_approval") {
    return <rect className="sketch-person" x={x} {...patch} />;
  }
  const dyes = dyesOf(node, agents);
  if (dyes.length === 0) {
    const kind = node.type === "llm" ? "sketch-model" : "sketch-fixed";
    return <circle className={kind} cx={x + width / 2} cy={y} r={DISC / 2 - 1} />;
  }
  // A router's agents lie fanned out: it picks one of them.
  return dyes
    .map((value, index) => (
      <g key={index} style={{ "--dye": dye(value) } as CSSProperties}>
        <rect className="sketch-agent" x={x + index * FANNED} {...patch} />
        <path
          className="sketch-stitch"
          d={`M${String(x + index * FANNED + 4)} ${String(patch.y + 3)}v${String(PATCH.height - 6)}`}
        />
      </g>
    ))
    .reverse();
}
