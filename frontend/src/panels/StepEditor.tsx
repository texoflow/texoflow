import { BookPlus, Trash2 } from "lucide-react";
import { useId, useState } from "react";

import { after, before, disconnect } from "../lib/edit";
import { agentOf, type Agents, isRecord, titleOf } from "../lib/graph";
import { nodeSchemas, resolve, type Schema } from "../lib/schema";
import type { Flow, FlowSpec, Json, NodeSpec } from "../lib/types";
import { KINDS } from "../nodes/kinds";
import { Button, Field, ICON, Monogram, Select } from "../ui";
import { type Choices, SchemaForm } from "../ui/SchemaForm";
import { ProblemNotice } from "./Inspector";

/** Settings the editor handles itself, or that need the file for now. */
const OMIT = new Set(["type", "agent", "nodes", "edges"]);
/** Settings few people change. */
const MORE = new Set(["description", "retry", "timeout_s", "fallback_model", "limits"]);

export interface StepEditing {
  edit: (change: (spec: FlowSpec) => FlowSpec) => void;
  tryConnect: (source: string, target: string) => Promise<string | null>;
  remove: (id: string) => void;
  /** Save a one-off agent as a library agent, then use it in this step. */
  promote: (id: string) => Promise<string | null>;
}

interface StepEditorProps {
  id: string;
  node: NodeSpec;
  flow: Flow & { spec: FlowSpec };
  agents: Agents;
  schema: Schema;
  choices: Choices;
  editing: StepEditing;
  onShowAgent: (id: string) => void;
}

/** One step's settings as a form generated from the file format. */
export function StepEditor(props: StepEditorProps) {
  const { id, node, flow, agents, schema, choices, editing, onShowAgent } = props;
  const kind = KINDS[node.type];
  const agent = node.type === "agent" ? agentOf(node, agents) : null;
  const own = nodeSchemas(schema).get(node.type) ?? {};
  const update = (next: NodeSpec) => {
    editing.edit((spec) => ({ ...spec, nodes: { ...spec.nodes, [id]: next } }));
  };
  return (
    <>
      <div className="inspector-head">
        {agent ? <Monogram name={agent.name} color={agent.color} /> : <kind.icon size={20} aria-hidden />}
        <div>
          <h3>{titleOf(id, node, agents)}</h3>
          <p className="muted">
            {kind.label} · <span className="mono">{id}</span>
          </p>
        </div>
      </div>
      {flow.diagnostics
        .filter((d) => d.node?.split(".")[0] === id)
        .map((problem, index) => (
          <ProblemNotice key={index} problem={problem} />
        ))}
      {node.type === "agent" && (
        <AgentChoice
          id={id}
          node={node}
          agents={agents}
          schema={schema}
          choices={choices}
          onChange={update}
          onShowAgent={onShowAgent}
          promote={editing.promote}
        />
      )}
      <RunsAfter id={id} flow={flow} agents={agents} editing={editing} />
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
      />
      <div className="step-actions">
        <Button
          onClick={() => {
            editing.remove(id);
          }}
        >
          <Trash2 size={ICON} aria-hidden />
          Remove step
        </Button>
      </div>
    </>
  );
}

/** The steps this one waits for, as check boxes: the keyboard way to join steps. */
function RunsAfter({ id, flow, agents, editing }: Pick<StepEditorProps, "id" | "flow" | "agents" | "editing">) {
  const spec = flow.spec;
  const waits = before(spec, id);
  const later = after(spec, id);
  const others = Object.entries(spec.nodes).filter(
    ([other, node]) => other !== id && node.type !== "output" && !later.has(other),
  );
  const [refusal, setRefusal] = useState<string | null>(null);
  const hint = useId();
  if (spec.nodes[id]?.type === "input") {
    return null; // nothing runs before the start
  }
  return (
    <fieldset className="field names" aria-describedby={hint}>
      <legend className="field-label">Runs after</legend>
      <span className="field-hint" id={hint}>
        The steps that must finish first. The first one chosen also gives this step its input.
      </span>
      {others.length === 0 && (
        <span className="muted">No step can come before this one: the others all run after it.</span>
      )}
      {others.map(([other, node]) => (
        <label key={other} className="check">
          <input
            type="checkbox"
            checked={waits.includes(other)}
            onChange={(event) => {
              setRefusal(null);
              if (event.target.checked) {
                void editing.tryConnect(other, id).then(setRefusal);
              } else {
                editing.edit((current) => disconnect(current, other, id));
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
        more={new Set(["delegates", "input_schema", "limits", "permissions", "instructions"])}
      />
      <span>
        <Button
          disabled={saving}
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
