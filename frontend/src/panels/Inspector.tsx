import { PanelRightClose } from "lucide-react";
import type { ReactNode, Ref } from "react";

import { plural, price } from "../lib/format";
import { agentOf, type Agents, isRecord, names, readable, text, titleOf } from "../lib/graph";
import type {
  Agent,
  Diagnostic,
  FieldSpec,
  Flow,
  Json,
  Limits,
  NodeSpec,
  Permissions,
} from "../lib/types";
import { KINDS } from "../nodes/kinds";
import { Chip, Empty, Fact, Facts, FilePath, ICON, IconButton, Monogram, Notice } from "../ui";

export type Selection = { kind: "step" | "agent"; id: string } | null;

interface InspectorProps {
  flow: Flow | null;
  agents: Agents;
  selection: Selection;
  onStep: (id: string) => void;
  onClose: () => void;
  headingRef: Ref<HTMLHeadingElement>;
}

/** Details of whatever is selected; of the whole workflow when nothing is. */
export function Inspector(props: InspectorProps) {
  const { flow, agents, selection, onStep, onClose, headingRef } = props;
  const agent = selection?.kind === "agent" ? agents.get(selection.id) : undefined;
  const node = selection?.kind === "step" ? flow?.spec?.nodes[selection.id] : undefined;
  let title = "Workflow";
  let body = <Empty>Open a workflow to see its details here.</Empty>;
  if (agent) {
    title = "Agent";
    body = <AgentDetails agent={agent} />;
  } else if (flow && selection && node) {
    title = "Step";
    body = <StepDetails id={selection.id} node={node} agents={agents} flow={flow} />;
  } else if (flow) {
    body = <FlowDetails flow={flow} agents={agents} onStep={onStep} />;
  }
  return (
    <aside className="panel inspector" aria-label="Inspector">
      <div className="panel-head">
        <h2 tabIndex={-1} ref={headingRef}>
          {title}
        </h2>
        <IconButton label="Hide inspector" data-toggles="inspector" onClick={onClose}>
          <PanelRightClose size={ICON} aria-hidden />
        </IconButton>
      </div>
      <div className="panel-body" role="group" aria-label={`${title} details`} tabIndex={0}>
        {body}
      </div>
    </aside>
  );
}

// ------------------------------------------------------------------ workflow

function FlowDetails({
  flow,
  agents,
  onStep,
}: {
  flow: Flow;
  agents: Agents;
  onStep: (id: string) => void;
}) {
  const { spec, diagnostics } = flow;
  if (!spec) {
    // The page itself shows what is wrong with the file.
    return <Empty>The details show here once the file can be read.</Empty>;
  }
  return (
    <>
      {diagnostics.length > 0 && (
        <ul className="problems" aria-label="Problems">
          {diagnostics.map((problem, index) => {
            const { node: id } = problem;
            const node = id === null ? undefined : spec.nodes[id];
            return (
              <li key={index}>
                <ProblemNotice problem={problem}>
                  {id !== null && node && (
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        onStep(id);
                      }}
                    >
                      Show {titleOf(id, node, agents)}
                    </button>
                  )}
                </ProblemNotice>
              </li>
            );
          })}
        </ul>
      )}
      <Facts>
        <Fact label="Description">{spec.description ?? "None"}</Fact>
        <Fact label="Inputs">
          <Fields fields={spec.inputs} />
        </Fact>
        <Fact label="Outputs">
          <Fields fields={spec.outputs} />
        </Fact>
        <Fact label="Limits">{limitsText(spec.limits)}</Fact>
        <Fact label="May reach">
          <Reach permissions={spec.permissions} />
        </Fact>
        <Fact label="File">
          <FilePath path={flow.file} />
        </Fact>
      </Facts>
    </>
  );
}

export function ProblemNotice({
  problem,
  children,
}: {
  problem: Diagnostic;
  children?: ReactNode;
}) {
  return (
    <Notice title={problem.message} fix={problem.fix} kind={problem.severity}>
      {problem.file !== null && <FilePath path={problem.file} line={problem.line} />}
      {children}
    </Notice>
  );
}

// ---------------------------------------------------------------------- step

const NOT_SETTINGS = new Set(["type", "description", "agent", "agents", "nodes", "edges", "node"]);
const SETTING_LABELS: Record<string, string> = {
  max_rounds: "Most rounds",
  max_items: "Most items",
  on_reject: "If rejected",
  output_schema: "Answer fields",
  fallback_model: "Backup model",
  timeout_s: "Time limit (seconds)",
  over: "For each item in",
  until: "Stop when",
};

interface StepDetailsProps {
  id: string;
  node: NodeSpec;
  agents: Agents;
  flow: Flow;
}

function StepDetails({ id, node, agents, flow }: StepDetailsProps) {
  const kind = KINDS[node.type];
  const agent = node.type === "agent" ? agentOf(node, agents) : null;
  const settings = Object.entries(node).filter(
    (entry): entry is [string, Json] => !NOT_SETTINGS.has(entry[0]) && entry[1] !== undefined,
  );
  const inner = isRecord(node.nodes) ? (node.nodes as Record<string, NodeSpec>) : {};
  const candidates = names(node.agents);
  return (
    <>
      <div className="inspector-head">
        {agent ? (
          <Monogram name={agent.name} color={agent.color} />
        ) : (
          <kind.icon size={20} aria-hidden />
        )}
        <div>
          <h3>{titleOf(id, node, agents)}</h3>
          <p className="muted">{node.description ?? agent?.description ?? kind.blurb}</p>
        </div>
      </div>
      {flow.diagnostics
        .filter((d) => d.node === id)
        .map((problem, index) => (
          <ProblemNotice key={index} problem={problem} />
        ))}
      <Facts>
        <Fact label="Kind">{kind.label}</Fact>
        <Fact label="Name in the file">
          <span className="mono">{id}</span>
        </Fact>
        {candidates.length > 0 && (
          <Fact label="Agents to pick from">
            <Chips items={candidates.map((c) => agents.get(c)?.spec?.name ?? readable(c))} />
          </Fact>
        )}
        {Object.keys(inner).length > 0 && (
          <Fact label="Steps inside">
            {Object.entries(inner)
              .map(([name, step]) => titleOf(name, step, agents))
              .join(", ")}
          </Fact>
        )}
        {isRecord(node.node) && (
          <Fact label="Step inside">
            <Value value={node.node} />
          </Fact>
        )}
        {settings.map(([name, value]) => (
          <Fact key={name} label={SETTING_LABELS[name] ?? readable(name)}>
            <Value value={value} />
          </Fact>
        ))}
      </Facts>
    </>
  );
}

/** A setting as written: short values inline, longer ones in a block. */
function Value({ value }: { value: Json }) {
  if (isRecord(value) && Object.values(value).every((v) => !isRecord(v) && !Array.isArray(v))) {
    return (
      <span className="pairs">
        {Object.entries(value).map(([name, item]) => (
          <span key={name} className="pair mono">
            <span className="muted">{name}</span> {text(item)}
          </span>
        ))}
      </span>
    );
  }
  const written = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return written.length > 60 || written.includes("\n") ? (
    <pre className="value" tabIndex={0}>
      {written}
    </pre>
  ) : (
    <span className="mono">{written}</span>
  );
}

// --------------------------------------------------------------------- agent

function AgentDetails({ agent }: { agent: Agent }) {
  const { spec, used_in: usedIn } = agent;
  return (
    <>
      {agent.diagnostics.map((problem, index) => (
        <ProblemNotice key={index} problem={problem} />
      ))}
      {spec && (
        <div className="inspector-head">
          <Monogram name={spec.name} color={spec.color ?? "indigo"} />
          <div>
            <h3>{spec.name}</h3>
            <p className="muted">{spec.description}</p>
          </div>
        </div>
      )}
      <Facts>
        {spec && (
          <>
            <Fact label="Task">{spec.task}</Fact>
            {spec.instructions && (
              <Fact label="Instructions">
                <Value value={spec.instructions} />
              </Fact>
            )}
            <Fact label="Model">
              <span className="mono">{spec.model}</span>
            </Fact>
            <Fact label="Tools">{spec.tools?.length ? <Chips items={spec.tools} /> : "None"}</Fact>
            <Fact label="Returns">
              <Fields fields={spec.output_schema ?? { text: { type: "string" } }} />
            </Fact>
            <Fact label="Limits">{limitsText(spec.limits ?? { max_steps: 8 })}</Fact>
            <Fact label="May reach">
              <Reach permissions={spec.permissions} />
            </Fact>
          </>
        )}
        <Fact label="Used in">
          {usedIn.length === 0
            ? "No workflow yet"
            : `${plural(usedIn.length, "workflow")}: ${usedIn.map(readable).join(", ")}`}
        </Fact>
        <Fact label="File">
          <FilePath path={agent.file} />
        </Fact>
      </Facts>
    </>
  );
}

// -------------------------------------------------------------- shared parts

function Chips({ items }: { items: string[] }) {
  return (
    <span className="chips">
      {items.map((item) => (
        <Chip key={item}>{item}</Chip>
      ))}
    </span>
  );
}

function kindOf(field: FieldSpec): string {
  return field.enum ? `one of ${field.enum.map(String).join(", ")}` : (field.type ?? "any");
}

function Fields({ fields }: { fields: Record<string, FieldSpec> | undefined }) {
  const all = Object.entries(fields ?? {});
  if (all.length === 0) {
    return "None";
  }
  return (
    <span className="pairs">
      {all.map(([name, field]) => (
        <span key={name} className="pair">
          <span className="mono">{name}</span>
          <span className="muted">{kindOf(field)}</span>
          {field.trust === "untrusted" && <Chip>Not trusted</Chip>}
          {field.sensitivity === "private" && <Chip>Private</Chip>}
        </span>
      ))}
    </span>
  );
}

function limitsText(limits: Limits | undefined): string {
  const parts = [
    limits?.max_cost_usd !== undefined && `${price(limits.max_cost_usd)} per run`,
    limits?.timeout_s !== undefined && `${String(limits.timeout_s)} seconds`,
    limits?.max_steps !== undefined && plural(limits.max_steps, "step"),
  ].filter((part) => part !== false);
  return parts.length === 0 ? "Only the project's limits" : parts.join(", ");
}

function Reach({ permissions }: { permissions: Permissions | undefined }) {
  const places = [
    ...(permissions?.network ?? []),
    ...(permissions?.files?.read ?? []).map((path) => `read ${path}`),
    ...(permissions?.files?.write ?? []).map((path) => `write ${path}`),
    ...(permissions?.secrets ?? []).map((name) => `${name} key`),
  ];
  return places.length === 0 ? "No hosts, files or keys" : <Chips items={places} />;
}
