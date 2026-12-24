/** Changes to a workflow, as plain functions on its spec. The server checks every result. */

import { type Agents, isRecord } from "./graph";
import { own } from "./own";
import type { Edge, FieldSpec, FlowSpec, Json, NodeSpec, NodeType } from "./types";

/** Words the file format keeps for itself (src/texoflow/spec/common.py). */
const RESERVED = new Set(["inputs", "item", "loop", "true", "false", "null", "none"]);

/** A step name not used yet, from a base like `writer`: writer, writer_2, writer_3. */
export function freshId(taken: ReadonlySet<string>, base: string): string {
  const clean = base.replace(/[^A-Za-z0-9_]/g, "_").replace(/^[^A-Za-z]+/, "") || "step";
  const start = RESERVED.has(clean.toLowerCase()) ? `${clean}_step` : clean;
  let id = start;
  for (let n = 2; taken.has(id); n += 1) {
    id = `${start}_${String(n)}`;
  }
  return id;
}

/** What the project offers a new step. */
export interface Stock {
  models: string[];
  tools: string[];
  agents: string[];
}

/** Where a new branch leads until somebody chooses a step; the check then asks for one. */
const NOWHERE = "next_step";
const NO_MODEL = "Add a model to texo.toml first.";

function modelCall(model: string, prompt: string, input?: string): NodeSpec {
  return { type: "llm", model, prompt, ...(input === undefined ? {} : { input }) };
}

/** A new step of each kind, or why it cannot be made yet. Agent steps are made by `oneOffAgent`. */
export const STARTERS: Record<
  Exclude<NodeType, "agent">,
  { id: string; make: (stock: Stock) => NodeSpec | string }
> = {
  input: { id: "start", make: () => ({ type: "input" }) },
  llm: {
    id: "model_call",
    make: ({ models: [model] }) =>
      model === undefined
        ? NO_MODEL
        : modelCall(model, "Summarise the input in one short paragraph."),
  },
  router: {
    id: "route",
    make: ({ models: [model], agents }) =>
      agents.length < 2
        ? "Create two agents first."
        : model === undefined
          ? NO_MODEL
          : { type: "router", agents: agents.slice(0, 2), model },
  },
  tool: {
    id: "tool_call",
    make: ({ tools: [tool] }) =>
      tool === undefined ? "Add a tool to texo.toml first." : { type: "tool", tool },
  },
  http: { id: "web_request", make: () => ({ type: "http", url: "https://api.example.com/" }) },
  branch: {
    id: "decide",
    make: () => ({ type: "branch", cases: [{ when: "true", goto: NOWHERE }] }),
  },
  loop: {
    id: "repeat",
    make: ({ models: [model] }) =>
      model === undefined
        ? NO_MODEL
        : {
            type: "loop",
            max_rounds: 3,
            nodes: {
              draft: modelCall(model, "Improve this text.", "$loop.input"),
            } as unknown as Json,
          },
  },
  map: {
    id: "for_each",
    make: ({ models: [model] }) =>
      model === undefined
        ? NO_MODEL
        : {
            type: "map",
            over: "",
            node: modelCall(model, "Summarise this item.", "$item") as unknown as Json,
          },
  },
  transform: { id: "reshape", make: () => ({ type: "transform", template: "{{ input }}" }) },
  parallel: { id: "split", make: () => ({ type: "parallel" }) },
  merge: { id: "join", make: () => ({ type: "merge" }) },
  human_approval: {
    id: "approval",
    make: () => ({ type: "human_approval", message: "Check this before it goes on." }),
  },
  output: { id: "finish", make: () => ({ type: "output", values: { result: null } }) },
};
/** Kinds that only make sense in the workflow itself, not inside a loop or a "for each". */
const TOP_ONLY = new Set<NodeType>(["input", "output", "human_approval"]);

/** Why a kind of step cannot be added, or null when it can. */
export function whyNot(kind: NodeType, stock: Stock, nested = false): string | null {
  if (nested && TOP_ONLY.has(kind)) {
    return "Only in the workflow itself.";
  }
  if (kind === "agent") {
    return stock.models.length === 0 ? NO_MODEL : null;
  }
  const made = STARTERS[kind].make(stock);
  return typeof made === "string" ? made : null;
}

/** A one-off agent written in the step itself, ready to be described. */
export function oneOffAgent(model: string, color?: string): NodeSpec {
  return {
    type: "agent",
    agent: {
      name: "New agent",
      description: "Describe what this agent does in one sentence.",
      task: "Describe what it must produce each time it runs.",
      model,
      ...(color === undefined || color === "indigo" ? {} : { color }),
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
    const kept = node.input === `$${id}` ? withoutInput(node) : node;
    nodes[name] = kept.type === "branch" ? withoutTarget(kept, id) : kept;
  }
  return { ...spec, nodes, edges: (spec.edges ?? []).filter(([a, b]) => a !== id && b !== id) };
}

function withoutInput(node: NodeSpec): NodeSpec {
  const copy = { ...node };
  delete copy.input;
  return copy;
}

interface Case {
  when: string;
  goto: string;
}

export function casesOf(node: NodeSpec): Case[] {
  return (Array.isArray(node.cases) ? node.cases : []) as unknown as Case[];
}

/** The steps a branch can go on to. */
function targetsOf(node: NodeSpec): string[] {
  const usual = typeof node.default === "string" ? [node.default] : [];
  return [...casesOf(node).map((c) => c.goto), ...usual];
}

/** A branch that no longer goes to `target`. A branch needs one case, so the last one stays. */
function withoutTarget(node: NodeSpec, target: string): NodeSpec {
  const cases = casesOf(node).filter((c) => c.goto !== target);
  const next: NodeSpec = {
    ...node,
    cases: (cases.length > 0 ? cases : [{ when: "true", goto: NOWHERE }]) as unknown as Json,
  };
  if (next.default === target) {
    delete next.default;
  }
  return next;
}

/** Change a branch, and its threads with it: it joins exactly the steps it can go on to. */
export function setBranch(spec: FlowSpec, id: string, node: NodeSpec): FlowSpec {
  const wanted = new Set(targetsOf(node).filter((target) => Object.hasOwn(spec.nodes, target)));
  const edges = (spec.edges ?? []).filter(([a, b]) => a !== id || wanted.has(b));
  for (const target of wanted) {
    if (!edges.some(([a, b]) => a === id && b === target)) {
      edges.push([id, target]);
    }
  }
  return { ...setNode(spec, id, node), edges };
}

/** A new thread out of a branch fills its first open case, or its "otherwise". */
function branchTo(spec: FlowSpec, node: NodeSpec, target: string): NodeSpec {
  if (targetsOf(node).includes(target)) {
    return node;
  }
  const cases = casesOf(node);
  const open = cases.findIndex((c) => !Object.hasOwn(spec.nodes, c.goto));
  if (open !== -1) {
    const filled = cases.map((c, index) => (index === open ? { ...c, goto: target } : c));
    return { ...node, cases: filled as unknown as Json };
  }
  return node.default === undefined ? { ...node, default: target } : node;
}

/** Why a thread from `source` to `target` can never be drawn, before asking the server. */
export function plainRefusal(spec: FlowSpec, source: string, target: string): string | null {
  const from = own(spec.nodes, source);
  const to = own(spec.nodes, target);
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
  const node = own(spec.nodes, id);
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
  const from = own(spec.nodes, source);
  if (from?.type === "branch") {
    // A branch only chooses: what the next step works on is what came before the branch.
    const giver = before(spec, source)[0];
    const chosen = setNode(spec, source, branchTo(spec, from, target));
    const filled = giver === undefined ? chosen : fillInput(chosen, giver, target, agents);
    return { ...filled, edges };
  }
  return { ...fillInput(spec, source, target, agents), edges };
}

/** Give `target` the output of `source`, if nobody has set what it works on yet. */
function fillInput(spec: FlowSpec, source: string, target: string, agents: Agents): FlowSpec {
  const node = own(spec.nodes, target);
  if (!node) {
    return spec;
  }
  let next: NodeSpec = node;
  const wanted = fieldsIn(node, agents);
  if (wanted && node.input === undefined) {
    const given = fieldsOut(spec, source, agents);
    const input = Object.fromEntries(
      Object.keys(wanted).map((key) => [
        key,
        given && Object.hasOwn(given, key) ? `$${source}.${key}` : `$${source}`,
      ]),
    );
    next = { ...node, input };
  } else if (TAKES_INPUT.has(node.type) && node.input === undefined) {
    next = { ...node, input: `$${source}` };
  } else if (node.type === "output" && isEmptyResult(node.values)) {
    next = { ...node, values: { result: `$${source}` } };
  } else if (node.type === "map" && node.over === "") {
    const fields = Object.entries(fieldsOut(spec, source, agents) ?? {});
    const list = fields.find(([, field]) => field.type === "array")?.[0];
    const from = own(spec.nodes, source)?.type === "input" ? "inputs" : source;
    next = { ...node, over: list === undefined ? `$${source}` : `$${from}.${list}` };
  }
  return setNode(spec, target, next);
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
  const from = own(spec.nodes, source);
  return {
    ...(from?.type === "branch" ? setNode(spec, source, withoutTarget(from, target)) : spec),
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
