/** The form for one step: what it runs, what it runs after, and its settings. */

import { BookPlus, Trash2 } from "lucide-react";
import { useId, useState } from "react";

import type { Dropped } from "../canvas/Canvas";
import {
  after,
  before,
  casesOf,
  disconnect,
  oneOffAgent,
  setBranch,
  setNode,
  STARTERS,
  type Stock,
  whyNot,
} from "../lib/edit";
import { agentOf, type Agents, inOrder, isRecord, names, readable, titleOf } from "../lib/graph";
import { nodeSchemas, resolve, type Schema } from "../lib/schema";
import { insideOf, leaf, parentOf, pathOf, scopeOf, stepAt, within } from "../lib/scope";
import type { Flow, FlowSpec, Json, NodeSpec, NodeType } from "../lib/types";
import { KIND_LIST, KINDS } from "../nodes/kinds";
import { StepMark } from "../nodes/StepCard";
import { AgentTile, KindIcon } from "../nodes/Tile";
import { Button, Field, ICON, Select } from "../ui";
import { type Choices, SchemaForm } from "../ui/SchemaForm";
import { AddStep } from "./AddStep";
import { type Choice, Choosing } from "./Choosing";
import { ProblemNotice } from "./Inspector";

/** Settings the editor handles itself. */
const OMIT = new Set(["type", "agent", "nodes", "edges", "node", "rules", "cases", "default"]);
/** Settings few people change. */
const MORE = new Set(["description", "retry", "timeout_s", "fallback_model", "limits"]);

export interface StepEditing {
  edit: (change: (spec: FlowSpec) => FlowSpec) => void;
  /** Joins two steps of the workflow, or of the loop `parent`. */
  tryConnect: (source: string, target: string, parent: string | null) => Promise<string | null>;
  remove: (path: string) => void;
  /** Save a one-off agent as a library agent, then use it in this step. */
  promote: (path: string) => Promise<string | null>;
  /** The step at this path is a new one now: what was kept for the one before is dropped. */
  renew: (path: string) => void;
  add: (step: Dropped, parent: string | null, after: string | null) => void;
  stock: Stock;
}

interface StepEditorProps {
  /** Where the step is: `write`, or `review.writer` for a step in the loop `review`. */
  path: string;
  node: NodeSpec;
  flow: Flow & { spec: FlowSpec };
  agents: Agents;
  schema: Schema;
  choices: Choices;
  editing: StepEditing;
  onShowAgent: (id: string) => void;
  /** Opens another step, for steps inside this one or around it. Not needed in the outline. */
  onOpen?: (path: string) => void;
}

/** One step's settings as a form generated from the file format. */
export function StepEditor(props: StepEditorProps) {
  const { path, node, flow, agents, schema, choices, editing, onShowAgent, onOpen } = props;
  const id = leaf(path);
  const parent = parentOf(path);
  const scope = scopeOf(flow.spec, parent) ?? flow.spec;
  const outer = parent === null ? undefined : stepAt(flow.spec, parent);
  const repeated = outer?.type === "map";
  const last = outer?.type === "loop" && Object.keys(scope.nodes).length === 1;
  const change = (edit: (inside: FlowSpec) => FlowSpec) => {
    editing.edit((spec) => within(spec, parent, edit));
  };
  const kind = KINDS[node.type];
  const agent = node.type === "agent" ? agentOf(node, agents) : null;
  const own = nodeSchemas(schema).get(node.type) ?? {};
  const update = (next: NodeSpec) => {
    change((inside) =>
      next.type === "branch" ? setBranch(inside, id, next) : setNode(inside, id, next),
    );
  };
  const ways = <Ways id={id} node={node} scope={scope} agents={agents} onChange={update} />;
  return (
    <>
      {onOpen && parent !== null && outer && (
        <button
          type="button"
          className="link"
          onClick={() => {
            onOpen(parent);
          }}
        >
          Back to {titleOf(leaf(parent), outer, agents)}
        </button>
      )}
      {onOpen ? (
        <div className="inspector-head">
          {agent ? (
            <AgentTile agent={agent} size={48} />
          ) : (
            <KindIcon type={node.type} size={48} />
          )}
          <div>
            <h3>{titleOf(id, node, agents, repeated)}</h3>
            <p className="muted">
              {kind.label} · <span className="mono">{path}</span>
            </p>
          </div>
        </div>
      ) : (
        <p className="muted">
          Name in the file: <span className="mono">{id}</span>
        </p>
      )}
      {flow.diagnostics
        .filter((d) => d.node === path || (onOpen && d.node?.startsWith(`${path}.`)))
        .map((problem, index) => (
          <ProblemNotice key={index} problem={problem} />
        ))}
      {repeated && (
        <KindChoice
          node={node}
          stock={editing.stock}
          onChange={(next) => {
            editing.renew(path);
            update(next);
          }}
        />
      )}
      {node.type === "agent" && (
        <AgentChoice
          id={path}
          node={node}
          agents={agents}
          schema={schema}
          choices={choices}
          onChange={update}
          onShowAgent={onShowAgent}
          promote={editing.promote}
        />
      )}
      {!repeated && (
        <RunsAfter
          id={id}
          scope={scope}
          agents={agents}
          onJoin={(source) => editing.tryConnect(source, id, parent)}
          onPart={(source) => {
            change((inside) => disconnect(inside, source, id));
          }}
        />
      )}
      {node.type === "branch" && ways}
      <SchemaForm
        schema={own}
        root={schema}
        value={node as Record<string, Json>}
        onChange={(next) => {
          update(next as NodeSpec);
        }}
        choices={choices}
        omit={OMIT}
        more={MORE}
        about={{
          ...(typeof node.agent === "string" && {
            task: {
              hint: "Leave empty to use the agent's own task.",
              placeholder: agents.get(node.agent)?.spec?.task,
            },
          }),
          ...(node.type === "agent" && {
            tools: { hint: toolsHint(node, agents), leaveOut: "Use the agent's tools" },
          }),
        }}
      />
      {node.type === "router" && ways}
      {onOpen && (
        <InsideSteps
          path={path}
          node={node}
          spec={flow.spec}
          agents={agents}
          editing={editing}
          onOpen={onOpen}
        />
      )}
      {!repeated && (
        <div className="step-actions">
          <Button
            disabled={last}
            onClick={() => {
              editing.remove(path);
            }}
          >
            <Trash2 size={ICON} aria-hidden />
            Remove step
          </Button>
          {last && <span className="field-hint">A loop needs at least one step.</span>}
        </div>
      )}
    </>
  );
}

/** Which tools an agent step has: a list of its own, even an empty one, or its agent's. */
function toolsHint(node: NodeSpec, agents: Agents): string {
  if (Array.isArray(node.tools)) {
    return "This step has only the tools ticked here. Nothing ticked means no tools.";
  }
  const { tools } = agentOf(node, agents);
  return tools.length === 0
    ? "Nothing ticked: the step uses the agent's own tools. The agent has none."
    : `Nothing ticked: the step uses the agent's own tools (${tools.join(", ")}).`;
}

/** What a "for each" repeats: one step, of any kind that can run on its own. */
function KindChoice({
  node,
  stock,
  onChange,
}: {
  node: NodeSpec;
  stock: Stock;
  onChange: (next: NodeSpec) => void;
}) {
  const kinds = KIND_LIST.filter(
    ([kind]) =>
      kind === node.type ||
      (!["branch", "parallel", "merge"].includes(kind) && whyNot(kind, stock, true) === null),
  );
  return (
    <Field label="Kind of step" hint="A new kind starts with new settings.">
      {(ids) => (
        <Select
          {...ids}
          value={node.type}
          onChange={(event) => {
            const kind = event.target.value as NodeType;
            const made =
              kind === "agent" ? oneOffAgent(stock.models[0] ?? "") : STARTERS[kind].make(stock);
            if (typeof made !== "string") {
              const input = node.input ?? "$item";
              onChange(made.type === "map" || made.type === "http" ? made : { ...made, input });
            }
          }}
        >
          {kinds.map(([kind, { label }]) => (
            <option key={kind} value={kind}>
              {label}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}

const CONDITION = 'A condition like $classify.category == "billing". The first one that is true wins.';

/** Where a router or a branch goes next. */
function Ways(props: {
  id: string;
  node: NodeSpec;
  scope: FlowSpec;
  agents: Agents;
  onChange: (next: NodeSpec) => void;
}) {
  const { id, node, scope, agents, onChange } = props;
  const usual = typeof node.default === "string" ? node.default : undefined;
  const send = (settings: Record<string, Json>, otherwise: string | undefined) => {
    const next: NodeSpec = { ...node, ...settings };
    delete next.default;
    onChange(otherwise === undefined ? next : { ...next, default: otherwise });
  };
  if (node.type === "router") {
    const rules = (Array.isArray(node.rules) ? node.rules : []) as unknown as {
      when: string;
      agent: string;
    }[];
    return (
      <Choosing
        word="Rule"
        what="agent"
        hint={`${CONDITION} Without a match, a model reads the agents' descriptions and picks.`}
        rows={rules.map(({ when, agent }) => ({ when, target: agent }))}
        targets={names(node.agents).map((agent) => ({
          id: agent,
          name: agents.get(agent)?.spec?.name ?? readable(agent),
        }))}
        least={0}
        otherwise={usual}
        otherwiseHint="The agent used when no rule fits and no model may choose."
        onChange={(rows: Choice[], otherwise) => {
          send({ rules: rows.map(({ when, target }) => ({ when, agent: target })) }, otherwise);
        }}
      />
    );
  }
  const earlier = new Set(
    Object.keys(scope.nodes).filter((other) => after(scope, other).has(id)),
  );
  return (
    <Choosing
      word="Case"
      what="go to"
      hint={CONDITION}
      rows={casesOf(node).map(({ when, goto }) => ({ when, target: goto }))}
      targets={Object.entries(scope.nodes)
        .filter(([other, step]) => other !== id && step.type !== "input" && !earlier.has(other))
        .map(([other, step]) => ({ id: other, name: titleOf(other, step, agents) }))}
      least={1}
      otherwise={usual}
      otherwiseHint="The step to go to when no case fits. The other steps are skipped."
      onChange={(rows: Choice[], otherwise) => {
        send({ cases: rows.map(({ when, target }) => ({ when, goto: target })) }, otherwise);
      }}
    />
  );
}

/** The steps in a loop or "for each", for the inspector; the outline shows them as rows. */
function InsideSteps(props: {
  path: string;
  node: NodeSpec;
  spec: FlowSpec;
  agents: Agents;
  editing: StepEditing;
  onOpen: (path: string) => void;
}) {
  const { path, node, spec, agents, editing, onOpen } = props;
  const inside = insideOf(node);
  if (!inside) {
    return null;
  }
  return (
    <section className="stack" aria-label="Steps inside">
      <h4>{node.type === "map" ? "Repeated for every item" : "Steps inside"}</h4>
      <ol className="inside-list">
        {inOrder(inside.nodes, inside.edges).map((id, index) => {
          const step = inside.nodes[id];
          return (
            step && (
              <li key={id}>
                <Button
                  onClick={() => {
                    onOpen(pathOf(path, id));
                  }}
                >
                  <span className="row-number">{index + 1}</span>
                  <StepMark node={step} agents={agents} size={24} />
                  {titleOf(id, step, agents, node.type === "map")}
                </Button>
              </li>
            )
          );
        })}
      </ol>
      {node.type === "loop" && (
        <AddStep
          scope={{ ...spec, ...inside }}
          inside={titleOf(leaf(path), node, agents)}
          agents={agents}
          stock={editing.stock}
          onAdd={(step, afterId) => {
            editing.add(step, path, afterId);
          }}
        />
      )}
    </section>
  );
}

/** The steps this one waits for, as check boxes: the keyboard way to join steps. */
function RunsAfter(props: {
  id: string;
  scope: FlowSpec;
  agents: Agents;
  onJoin: (source: string) => Promise<string | null>;
  onPart: (source: string) => void;
}) {
  const { id, scope: spec, agents, onJoin, onPart } = props;
  const waits = before(spec, id);
  const later = after(spec, id);
  const others = Object.entries(spec.nodes).filter(
    ([other, node]) => other !== id && node.type !== "output" && !later.has(other),
  );
  const [refusal, setRefusal] = useState<string | null>(null);
  const hint = useId();
  const alone = Object.keys(spec.nodes).length === 1;
  if (spec.nodes[id]?.type === "input") {
    return null; // nothing runs before the start
  }
  return (
    <fieldset className="field names" aria-describedby={hint}>
      <legend className="field-label">Runs after</legend>
      {others.length === 0 ? (
        <span className="muted" id={hint}>
          {alone
            ? "This is the only step here."
            : "No step can come before this one: the others all run after it."}
        </span>
      ) : (
        <span className="field-hint" id={hint}>
          The steps that must finish first. The first one chosen also gives this step its input.
        </span>
      )}
      {others.map(([other, node]) => (
        <label key={other} className="check">
          <input
            type="checkbox"
            checked={waits.includes(other)}
            onChange={(event) => {
              setRefusal(null);
              if (event.target.checked) {
                void onJoin(other).then(setRefusal);
              } else {
                onPart(other);
              }
            }}
          />
          {titleOf(other, node, agents)}
          <code className="check-id">{other}</code>
        </label>
      ))}
      {refusal && (
        <span className="field-error" role="alert">
          {refusal}
        </span>
      )}
    </fieldset>
  );
}

interface AgentChoiceProps {
  id: string;
  node: NodeSpec;
  agents: Agents;
  schema: Schema;
  choices: Choices;
  onChange: (next: NodeSpec) => void;
  onShowAgent: (id: string) => void;
  promote: (id: string) => Promise<string | null>;
}

/** A step runs a library agent, or a one-off agent written into the step. */
function AgentChoice(props: AgentChoiceProps) {
  const { id, node, agents, schema, choices, onChange, onShowAgent, promote } = props;
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  if (typeof node.agent === "string") {
    const chosen = node.agent;
    return (
      <div className="form">
        <Field label="Agent" hint="Changing the agent here leaves the agent itself as it is.">
          {(ids) => (
            <Select
              {...ids}
              value={chosen}
              onChange={(event) => {
                onChange({ ...node, agent: event.target.value });
              }}
            >
              {!agents.has(chosen) && <option value={chosen}>{chosen} (not in the library)</option>}
              {[...agents.values()].map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.spec?.name ?? agent.id}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {agents.has(chosen) && (
          <span>
            <Button
              onClick={() => {
                onShowAgent(chosen);
              }}
            >
              Show {agents.get(chosen)?.spec?.name ?? chosen} in the library
            </Button>
          </span>
        )}
      </div>
    );
  }
  const body = isRecord(node.agent) ? node.agent : {};
  const agentSchema = resolve({ $ref: "#/$defs/AgentBody" }, schema);
  return (
    <fieldset className="group">
      <legend>One-off agent</legend>
      <p className="field-hint">Written into this step only. Save it to the library to use it elsewhere.</p>
      <SchemaForm
        schema={agentSchema}
        root={schema}
        value={body}
        choices={choices}
        onChange={(next) => {
          onChange({ ...node, agent: next });
        }}
        more={
          new Set(["skills", "delegates", "input_schema", "limits", "permissions", "instructions"])
        }
      />
      <span>
        <Button
          waiting={saving}
          onClick={() => {
            setSaving(true);
            setProblem(null);
            void promote(id).then((failed) => {
              setProblem(failed);
              setSaving(false);
            });
          }}
        >
          <BookPlus size={ICON} aria-hidden />
          Save to library
        </Button>
      </span>
      {problem && (
        <span className="field-error" role="alert">
          {problem}
        </span>
      )}
    </fieldset>
  );
}
