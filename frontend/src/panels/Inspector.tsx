/** The panel beside the canvas: details and settings of a step, an agent or the workflow. */

import { PanelRightClose } from "lucide-react";
import { Fragment, type ReactNode, type Ref, useState } from "react";

import { plural, price, visible } from "../lib/format";
import {
  agentOf,
  type Agents,
  dyesOf,
  isRecord,
  names,
  readable,
  text,
  titleOf,
} from "../lib/graph";
import { insideOf, isRepeated, leaf, stepAt } from "../lib/scope";
import type {
  Agent,
  Diagnostic,
  FieldSpec,
  Flow,
  FlowSpec,
  Json,
  Limits,
  NodeSpec,
  Permissions,
} from "../lib/types";
import { labelOf, type Schema } from "../lib/schema";
import { type AgentForms, newForm } from "../lib/useAgentForms";
import type { Trials } from "../lib/useTrial";
import { AgentTile, KindIcon } from "../nodes/Tile";
import { KINDS } from "../nodes/kinds";
import { dyed } from "../theme/tokens";
import { Chip, Empty, Fact, Facts, FilePath, ICON, IconButton, Notice } from "../ui";
import { Boundary } from "../ui/Boundary";
import { type Choices, SchemaForm } from "../ui/SchemaForm";
import { AgentEditor, EditAgentButton, TryPanel } from "./AgentPanel";
import { type StepEditing, StepEditor } from "./StepEditor";

export type Selection =
  | { kind: "step" | "agent"; id: string }
  | { kind: "new-agent"; start?: Record<string, Json>; from?: string }
  | null;

export interface Schemas {
  flow: Schema;
  agent: Schema;
}

interface InspectorProps {
  flow: Flow | null;
  agents: Agents;
  selection: Selection;
  onSelect: (selection: Selection) => void;
  onStep: (path: string) => void;
  onClose: () => void;
  /** Escape in the panel: back to the step on the canvas. */
  onLeave: () => void;
  headingRef: Ref<HTMLHeadingElement>;
  schemas: Schemas | null;
  choices: Choices;
  /** Null while the workflow cannot be changed here. */
  editing: StepEditing | null;
  /** A new or changed agent file was saved; ``from`` names a one-off step it came from. */
  onAgentSaved: (id: string, from?: string) => Promise<void>;
  trials: Trials;
  forms: AgentForms;
}

/** Details of whatever is selected; of the whole workflow when nothing is. */
export function Inspector(props: InspectorProps) {
  const { flow, agents, selection, onSelect, onStep, onClose, onLeave, headingRef } = props;
  const { schemas, choices, editing, onAgentSaved, trials, forms } = props;
  const listed = selection?.kind === "agent" ? agents.get(selection.id) : undefined;
  // One whose file is gone stays while there is something to lose.
  const agent =
    listed ?? (selection?.kind === "agent" ? forms.of(selection.id)?.agent : undefined);
  const node =
    flow?.spec && selection?.kind === "step" ? stepAt(flow.spec, selection.id) : undefined;
  let title = "Workflow";
  let body = <Empty>Open a workflow to see its details here.</Empty>;
  if (selection?.kind === "new-agent" && schemas) {
    title = "New agent";
    body = (
      <AgentEditor
        key={newForm(flow?.name, selection.from)}
        agent={null}
        place={newForm(flow?.name, selection.from)}
        forms={forms}
        schema={schemas.agent}
        choices={choices}
        start={selection.start}
        onSaved={(id) => {
          void onAgentSaved(id, selection.from);
        }}
        onCancel={() => {
          onSelect(selection.from ? { kind: "step", id: selection.from } : null);
        }}
      />
    );
  } else if (agent) {
    title = "Agent";
    body = (
      <AgentView
        key={agent.id}
        agent={agent}
        gone={listed === undefined}
        schemas={schemas}
        choices={choices}
        trials={trials}
        forms={forms}
        onSaved={(id) => {
          void onAgentSaved(id);
        }}
      />
    );
  } else if (flow?.spec && selection?.kind === "step" && node && editing && schemas) {
    title = "Step";
    body = (
      <StepEditor
        key={selection.id}
        path={selection.id}
        node={node}
        flow={{ ...flow, spec: flow.spec }}
        agents={agents}
        schema={schemas.flow}
        choices={choices}
        editing={editing}
        onShowAgent={(id) => {
          onSelect({ kind: "agent", id });
        }}
        onOpen={onStep}
      />
    );
  } else if (flow && selection?.kind === "step" && node) {
    title = "Step";
    body = <StepDetails id={selection.id} node={node} agents={agents} flow={flow} />;
  } else if (flow) {
    body = (
      <FlowDetails
        flow={flow}
        agents={agents}
        onStep={onStep}
        settings={
          editing && schemas && flow.spec ? (
            <SchemaForm
              schema={schemas.flow}
              root={schemas.flow}
              value={flow.spec as unknown as Record<string, Json>}
              onChange={(next) => {
                editing.edit(() => next as unknown as NonNullable<Flow["spec"]>);
              }}
              choices={choices}
              omit={new Set(["version", "name", "nodes", "edges"])}
              more={new Set(["limits", "permissions", "accept_risk"])}
              about={{ description: { hint: "One sentence about what this workflow does." } }}
            />
          ) : null
        }
      />
    );
  }
  return (
    <aside
      className="panel inspector"
      aria-label="Inspector"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          onLeave();
        }
      }}
    >
      <div className="panel-head">
        <h2 tabIndex={-1} ref={headingRef}>
          {title}
        </h2>
        <IconButton label="Hide inspector" data-toggles="inspector" onClick={onClose}>
          <PanelRightClose size={ICON} aria-hidden />
        </IconButton>
      </div>
      <div className="panel-body" role="group" aria-label={`${title} details`} tabIndex={0}>
        <Boundary key={`${title} ${selection && "id" in selection ? selection.id : ""}`} what="This panel">
          {body}
        </Boundary>
      </div>
    </aside>
  );
}

// ------------------------------------------------------------------ workflow

function FlowDetails({
  flow,
  agents,
  onStep,
  settings,
}: {
  flow: Flow;
  agents: Agents;
  onStep: (id: string) => void;
  /** The workflow's own settings as a form, when it can be changed here. */
  settings: ReactNode;
}) {
  const { spec, diagnostics, determinism } = flow;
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
            const node = id === null ? undefined : stepAt(spec, id);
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
                      Show {titleOf(leaf(id), node, agents, isRepeated(spec, id))}
                    </button>
                  )}
                </ProblemNotice>
              </li>
            );
          })}
        </ul>
      )}
      {determinism && <Predictable determinism={determinism} spec={spec} agents={agents} />}
      {settings ?? (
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
        <Fact label="File" wide>
          <FilePath path={flow.file} />
        </Fact>
      </Facts>
      )}
      {settings && (
        <Facts>
          <Fact label="File" wide>
            <FilePath path={flow.file} />
          </Fact>
        </Facts>
      )}
    </>
  );
}

/** The colour of every agent step, those inside other steps too. A router has none. */
function agentColours(nodes: Record<string, NodeSpec>, agents: Agents): (string | undefined)[] {
  return Object.values(nodes).flatMap((node) => [
    ...(node.type === "agent" ? dyesOf(node, agents) : []),
    ...agentColours(insideOf(node)?.nodes ?? {}, agents),
  ]);
}

/** The determinism score, with what it is made of. */
function Predictable(props: {
  determinism: NonNullable<Flow["determinism"]>;
  spec: FlowSpec;
  agents: Agents;
}) {
  const { score, fixed, bounded, agentic } = props.determinism;
  // One piece for every step, an agent's in its own colour.
  const colours = agentColours(props.spec.nodes, props.agents);
  const pieces = [
    ...Array.from({ length: fixed }, () => <span className="meter-fixed" />),
    ...Array.from({ length: bounded }, () => <span className="meter-bounded" />),
    ...Array.from({ length: agentic }, (_, at) => (
      <span
        className={at < colours.length && !colours[at] ? "meter-undyed" : "meter-agentic"}
        style={colours[at] ? dyed(colours[at]) : undefined}
      />
    )),
  ];
  return (
    <div className="predictable">
      <div className="predictable-head">
        <span className="predictable-score">{score}%</span>
        <span>predictable</span>
      </div>
      <div className="meter" aria-hidden>
        {pieces.map((piece, index) => (
          <Fragment key={index}>{piece}</Fragment>
        ))}
      </div>
      <p className="muted">
        {plural(fixed, "fixed step")}, {plural(bounded, "model call")} and{" "}
        {plural(agentic, "agent")}. Fixed steps give the same result for the same input; model
        calls give a typed answer; agents choose their own way.
      </p>
    </div>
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

interface StepDetailsProps {
  id: string;
  node: NodeSpec;
  agents: Agents;
  flow: Flow;
}

export function StepDetails({ id, node, agents, flow }: StepDetailsProps) {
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
          <AgentTile agent={agent} size={48} />
        ) : (
          <KindIcon type={node.type} size={48} />
        )}
        <div>
          <h3>{titleOf(leaf(id), node, agents, flow.spec !== null && isRepeated(flow.spec, id))}</h3>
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
          <Fact key={name} label={labelOf(name)}>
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

interface AgentViewProps {
  agent: Agent;
  /** Its file is not in the project any more; `agent` is what it held. */
  gone: boolean;
  schemas: Schemas | null;
  choices: Choices;
  trials: Trials;
  forms: AgentForms;
  onSaved: (id: string) => void;
}

/** A library agent: its details and "Try it", or the form to change it. */
function AgentView(props: AgentViewProps) {
  const { agent, gone, schemas, choices, trials, forms, onSaved } = props;
  const [editing, setEditing] = useState(false);
  const unsaved = forms.of(agent.id) !== undefined;
  if (schemas && (unsaved || (editing && agent.spec))) {
    return (
      <AgentEditor
        agent={agent}
        gone={gone}
        place={agent.id}
        forms={forms}
        schema={schemas.agent}
        choices={choices}
        onSaved={(id) => {
          setEditing(false);
          onSaved(id);
        }}
        onCancel={() => {
          setEditing(false);
        }}
      />
    );
  }
  return (
    <>
      <AgentDetails agent={agent} />
      {agent.spec && schemas && (
        <div className="form-actions">
          <EditAgentButton
            onClick={() => {
              setEditing(true);
            }}
          />
        </div>
      )}
      {agent.spec && <TryPanel agent={agent} trials={trials} />}
    </>
  );
}

function AgentDetails({ agent }: { agent: Agent }) {
  const { spec, used_in: usedIn } = agent;
  return (
    <>
      {agent.diagnostics.map((problem, index) => (
        <ProblemNotice key={index} problem={problem} />
      ))}
      {spec && (
        <div className="inspector-head">
          <AgentTile agent={{ color: "indigo", ...spec }} size={48} />
          <div>
            <h3>{spec.name}</h3>
            <p className="muted">{spec.description}</p>
          </div>
        </div>
      )}
      <Facts>
        {spec && (
          <>
            <Fact label="Task">{visible(spec.task)}</Fact>
            {spec.instructions && (
              <Fact label="Instructions">
                <Value value={visible(spec.instructions)} />
              </Fact>
            )}
            <Fact label="Model">
              <span className="mono">{spec.model}</span>
            </Fact>
            <Fact label="Tools">{spec.tools?.length ? <Chips items={spec.tools} /> : "None"}</Fact>
            {spec.skills?.length ? (
              <Fact label="Skills">
                <Chips items={spec.skills} />
              </Fact>
            ) : null}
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
        <Fact label="File" wide>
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
    ...(permissions?.private_network ? ["private and local addresses"] : []),
  ];
  return places.length === 0 ? "No hosts, files or keys" : <Chips items={places} />;
}
