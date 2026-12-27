/**
 * Steps inside other steps. A step's path is its names joined with dots, as in the problems the
 * server reports: `review.writer` is `writer` in the loop `review`, and `each.node` is the one
 * step that `each` repeats.
 */

import { own } from "./own";
import type { Edge, FlowSpec, NodeSpec } from "./types";

export function leaf(path: string): string {
  return path.slice(path.lastIndexOf(".") + 1);
}

/** The step around this one, or null for a step of the workflow itself. */
export function parentOf(path: string): string | null {
  const dot = path.lastIndexOf(".");
  return dot === -1 ? null : path.slice(0, dot);
}

export function pathOf(parent: string | null, id: string): string {
  return parent === null ? id : `${parent}.${id}`;
}

/** The step is the one that a "for each" repeats. */
export function isRepeated(spec: FlowSpec, path: string): boolean {
  const parent = parentOf(path);
  return parent !== null && stepAt(spec, parent)?.type === "map";
}

/** The steps written inside a loop or a "for each", or null for every other step. */
export function insideOf(node: NodeSpec): { nodes: Record<string, NodeSpec>; edges: Edge[] } | null {
  if (node.type === "loop") {
    return {
      nodes: (node.nodes ?? {}) as Record<string, NodeSpec>,
      edges: (node.edges ?? []) as Edge[],
    };
  }
  return node.type === "map" ? { nodes: { node: node.node as NodeSpec }, edges: [] } : null;
}

/** The workflow seen from inside `parent`: the same inputs, with only the steps in there. */
export function scopeOf(spec: FlowSpec, parent: string | null): FlowSpec | null {
  if (parent === null) {
    return spec;
  }
  const node = stepAt(spec, parent);
  const inside = node ? insideOf(node) : null;
  return inside && { ...spec, ...inside };
}

export function stepAt(spec: FlowSpec, path: string): NodeSpec | undefined {
  return own(scopeOf(spec, parentOf(path))?.nodes, leaf(path));
}

/** Change the steps inside `parent` with a function that works on a whole workflow. */
export function within(
  spec: FlowSpec,
  parent: string | null,
  change: (scope: FlowSpec) => FlowSpec,
): FlowSpec {
  if (parent === null) {
    return change(spec);
  }
  const scope = scopeOf(spec, parent);
  if (!scope) {
    return spec;
  }
  const { nodes, edges } = change(scope);
  return within(spec, parentOf(parent), (outer) => {
    const id = leaf(parent);
    const node = own(outer.nodes, id);
    if (!node) {
      return outer;
    }
    const inner: Record<string, unknown> =
      node.type === "map" ? { node: nodes.node ?? node.node } : { nodes, edges };
    const next = { ...node, ...inner } as NodeSpec;
    if (edges === undefined || edges.length === 0) {
      delete next.edges; // an empty list says nothing
    }
    return { ...outer, nodes: { ...outer.nodes, [id]: next } };
  });
}

/** Every step name in the workflow, nested ones too: a new step takes none of them. */
export function allNames(nodes: Record<string, NodeSpec>): Set<string> {
  const found = new Set<string>();
  for (const [id, node] of Object.entries(nodes)) {
    found.add(id);
    const inside = insideOf(node);
    if (inside) {
      allNames(inside.nodes).forEach((name) => found.add(name));
    }
  }
  return found;
}
