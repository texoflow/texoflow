import {
  agentOf,
  type Agents,
  dyesOf,
  inOrder,
  isRecord,
  readable,
  stepStatus,
  titleOf,
} from "../lib/graph";
import type { Edge, FlowSpec, NodeSpec, Run } from "../lib/types";
import { KINDS } from "../nodes/kinds";
import { detail, Selvedge } from "../nodes/StepCard";
import { ICON, Status } from "../ui";

interface OutlineProps {
  spec: FlowSpec;
  agents: Agents;
  /** Steps with an error in the file. */
  broken: ReadonlySet<string>;
  run: Run | null;
  selected: string | null;
  onSelect: (id: string) => void;
}

/** The same workflow as the canvas, as a list in running order. */
export function Outline({ spec, agents, broken, run, selected, onSelect }: OutlineProps) {
  return (
    <div className="outline" role="region" aria-label="Outline">
      <div className="outline-page">
        <div>
          <h2>{readable(spec.name)}</h2>
          <p className="muted">{spec.description}</p>
        </div>
        <ol className="outline-steps">
          {inOrder(spec.nodes, spec.edges).map((id, index) => {
            const node = spec.nodes[id];
            if (!node) {
              return null;
            }
            const Icon = KINDS[node.type].icon;
            return (
              <li key={id}>
                <button
                  type="button"
                  className={node.type === "human_approval" ? "row row-approval" : "row"}
                  aria-pressed={id === selected}
                  onClick={() => {
                    onSelect(id);
                  }}
                >
                  <Selvedge dyes={dyesOf(node, agents)} />
                  <span className="row-number">{index + 1}</span>
                  <Icon size={ICON} aria-hidden />
                  <span>
                    <span className="row-title">{titleOf(id, node, agents)}</span>
                    <span className="entry-about">{waitsFor(id, node, spec, agents)}</span>
                  </span>
                  {broken.has(id) ? (
                    <Status value="failed" word="Error" />
                  ) : (
                    run && <Status value={stepStatus(id, run)} />
                  )}
                </button>
                <Inside node={node} agents={agents} />
              </li>
            );
          })}
        </ol>
      </div>
    </div>
  );
}

/** The kind of step, and what it follows: in words, what the threads show. */
function waitsFor(id: string, node: NodeSpec, spec: FlowSpec, agents: Agents): string {
  const before = (spec.edges ?? [])
    .filter(([, target]) => target === id)
    .map(([source]) => {
      const step = spec.nodes[source];
      return step ? titleOf(source, step, agents) : readable(source);
    });
  const when = before.length === 0 ? "Starts first" : `After ${before.join(", ")}`;
  const model = node.type === "agent" ? agentOf(node, agents).model : undefined;
  return `${detail(node)}${model ? `, ${model}` : ""}. ${when}`;
}

/** Steps nested in a loop, or the one step a map repeats. */
function Inside({ node, agents }: { node: NodeSpec; agents: Agents }) {
  let nodes: Record<string, NodeSpec>;
  if (isRecord(node.nodes)) {
    nodes = node.nodes as Record<string, NodeSpec>;
  } else if (isRecord(node.node)) {
    nodes = { each_item: node.node as NodeSpec };
  } else {
    return null;
  }
  const edges = Array.isArray(node.edges) ? (node.edges as Edge[]) : [];
  return (
    <ol className="outline-steps">
      {inOrder(nodes, edges).map((id) => {
        const inner = nodes[id];
        if (!inner) {
          return null;
        }
        const Icon = KINDS[inner.type].icon;
        return (
          <li key={id} className="kind">
            <Icon size={ICON} aria-hidden />
            <span className="entry-title">{titleOf(id, inner, agents)}</span>
            <span />
            <span className="entry-about">{detail(inner)}</span>
          </li>
        );
      })}
    </ol>
  );
}
