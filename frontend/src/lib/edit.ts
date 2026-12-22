/** Changes to a workflow, as plain functions on its spec. The server checks every result. */

import { type Agents, isRecord } from "./graph";
import type { Edge, FieldSpec, FlowSpec, Json, NodeSpec, NodeType } from "./types";

/** Words the file format keeps for itself (src/texoflow/spec/common.py). */
const RESERVED = new Set(["inputs", "item", "loop", "true", "false", "null", "none"]);

/** A step name not used yet, from a base like `writer`: writer, writer_2, writer_3. */
export function freshId(spec: FlowSpec, base: string): string {
  const clean = base.replace(/[^A-Za-z0-9_]/g, "_").replace(/^[^A-Za-z]+/, "") || "step";
  const start = RESERVED.has(clean.toLowerCase()) ? `${clean}_step` : clean;
  let id = start;
  for (let n = 2; id in spec.nodes; n += 1) {
    id = `${start}_${String(n)}`;
  }
  return id;
}

/** The kinds of step that can be added without writing structure by hand. */
export const STARTERS: Partial<Record<NodeType, { id: string; make: (models: string[], tools: string[]) => NodeSpec | null }>> = {
  input: { id: "start", make: () => ({ type: "input" }) },
  llm: {
    id: "model_call",
    make: (models) =>
      models[0] === undefined
        ? null
        : { type: "llm", model: models[0], prompt: "Summarise the input in one short paragraph." },
  },
  tool: {
    id: "tool_call",
    make: (_, tools) => (tools[0] === undefined ? null : { type: "tool", tool: tools[0] }),
  },
  http: { id: "web_request", make: () => ({ type: "http", url: "https://api.example.com/" }) },
  transform: { id: "reshape", make: () => ({ type: "transform", template: "{{ input }}" }) },
  parallel: { id: "split", make: () => ({ type: "parallel" }) },
  merge: { id: "join", make: () => ({ type: "merge" }) },
  human_approval: {
    id: "approval",
    make: () => ({ type: "human_approval", message: "Check this before it goes on." }),
  },
  output: { id: "finish", make: () => ({ type: "output", values: { result: null } }) },
};

/** A one-off agent written in the step itself, ready to be described. */
export function oneOffAgent(model: string): NodeSpec {
  return {
    type: "agent",
    agent: {
      name: "New agent",
      description: "Describe what this agent does in one sentence.",
      task: "Describe what it must produce each time it runs.",
      model,
    },
  };
}

export function addStep(spec: FlowSpec, id: string, node: NodeSpec): FlowSpec {
  return { ...spec, nodes: { ...spec.nodes, [id]: node } };
}

/**
 * Remove a step, its threads, and inputs that were only a reference to it. Other references
 * stay and show as problems, so nothing is changed without the person seeing it.
 */
export function removeStep(spec: FlowSpec, id: string): FlowSpec {
  const nodes: Record<string, NodeSpec> = {};
  for (const [name, node] of Object.entries(spec.nodes)) {
    if (name === id) {
      continue;
    }
    nodes[name] = node.input === `$${id}` ? withoutInput(node) : node;
  }
  return { ...spec, nodes, edges: (spec.edges ?? []).filter(([a, b]) => a !== id && b !== id) };
}

function withoutInput(node: NodeSpec): NodeSpec {
  const copy = { ...node };
  delete copy.input;
  return copy;
}

/** Why a thread from `source` to `target` can never be drawn, before asking the server. */
export function plainRefusal(spec: FlowSpec, source: string, target: string): string | null {
  const from = spec.nodes[source];
  const to = spec.nodes[target];
  if (!from || !to) {
    return "Both ends must be steps of this workflow.";
  }
  if (source === target) {
    return "A step cannot run after itself.";
  }
  if (to.type === "input") {
    return "Nothing runs before the start of the workflow.";
  }
  if (from.type === "output") {
    return "Nothing runs after the workflow's result.";
  }
  if ((spec.edges ?? []).some(([a, b]) => a === source && b === target)) {
    return "These steps are already joined.";
  }
  return null;
}

/** Steps that take their whole input from the step before them, if nobody set one yet. */
const TAKES_INPUT = new Set<NodeType>([
  "agent",
  "router",
  "parallel",
  "loop",
  "llm",
  "tool",
  "transform",
  "human_approval",
]);

type Fields = Record<string, FieldSpec>;

function agentBody(node: NodeSpec, agents: Agents): Record<string, Json> | null {
  if (typeof node.agent === "string") {
    const found = agents.get(node.agent)?.spec;
    return found ? (found as unknown as Record<string, Json>) : null;
  }
  return isRecord(node.agent) ? node.agent : null;
}

/** The fields an agent step asks for, when its agent declares them. */
function fieldsIn(node: NodeSpec, agents: Agents): Fields | null {
  const body = node.type === "agent" ? agentBody(node, agents) : null;
  return body && isRecord(body.input_schema) ? (body.input_schema as unknown as Fields) : null;
}

/** The fields a step gives, when they are known before it runs. */
function fieldsOut(spec: FlowSpec, id: string, agents: Agents): Fields | null {
  const node = spec.nodes[id];
  if (!node) {
    return null;
  }
  if (node.type === "input") {
    return spec.inputs ?? {};
  }
  const declared =
    node.type === "agent" ? agentBody(node, agents)?.output_schema : node.output_schema;
  if (node.type === "agent" || node.type === "llm") {
    return isRecord(declared) ? (declared as unknown as Fields) : { text: { type: "string" } };
  }
  return null;
}

/**
 * Join two steps: `target` runs after `source`. A step with no input yet gets the output of
 * `source`, which is what joining them usually means. An agent that asks for named fields gets
 * the fields of `source` with the same names; the server then refuses a join whose types do
 * not fit, as `run()` would.
 */
export function connect(spec: FlowSpec, source: string, target: string, agents: Agents): FlowSpec {
  const edges: Edge[] = [...(spec.edges ?? []), [source, target]];
  const node = spec.nodes[target];
  if (!node) {
    return { ...spec, edges };
  }
  let next: NodeSpec = node;
  const wanted = fieldsIn(node, agents);
  if (wanted && node.input === undefined) {
    const given = fieldsOut(spec, source, agents);
    const input = Object.fromEntries(
      Object.keys(wanted).map((key) => [
        key,
        given && key in given ? `$${source}.${key}` : `$${source}`,
      ]),
    );
    next = { ...node, input };
  } else if (TAKES_INPUT.has(node.type) && node.input === undefined) {
    next = { ...node, input: `$${source}` };
  } else if (node.type === "output" && isEmptyResult(node.values)) {
    next = { ...node, values: { result: `$${source}` } };
  }
  return { ...spec, edges, nodes: { ...spec.nodes, [target]: next } };
}

function isEmptyResult(values: Json | undefined): boolean {
  return (
    typeof values === "object" &&
    values !== null &&
    !Array.isArray(values) &&
    Object.keys(values).length === 1 &&
    values.result === null
  );
}

export function disconnect(spec: FlowSpec, source: string, target: string): FlowSpec {
  return {
    ...spec,
    edges: (spec.edges ?? []).filter(([a, b]) => !(a === source && b === target)),
  };
}

/** Every step that runs after `id`, directly or not: none of them can also run before it. */
export function after(spec: FlowSpec, id: string): Set<string> {
  const found = new Set<string>();
  const queue = [id];
  while (queue.length > 0) {
    const current = queue.pop();
    for (const [a, b] of spec.edges ?? []) {
      if (a === current && !found.has(b)) {
        found.add(b);
        queue.push(b);
      }
    }
  }
  return found;
}

/** The steps `id` runs after. */
export function before(spec: FlowSpec, id: string): string[] {
  return (spec.edges ?? []).filter(([, b]) => b === id).map(([a]) => a);
}

export function setNode(spec: FlowSpec, id: string, node: NodeSpec): FlowSpec {
  return { ...spec, nodes: { ...spec.nodes, [id]: node } };
}

/** A new, empty workflow: one start step, so the file is valid from the first save. */
export function blankFlow(name: string): FlowSpec & { version: 1 } {
  return { version: 1, name, nodes: { start: { type: "input" } } };
}
