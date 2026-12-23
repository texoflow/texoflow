import { FlaskConical, LoaderCircle, NotebookPen, PenLine, Save } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { type ApiError, asApiError, post, put } from "../lib/api";
import { plural, price, seconds } from "../lib/format";
import { readable } from "../lib/graph";
import type { Schema } from "../lib/schema";
import type { Agent, AgentDraft, Json, Trial } from "../lib/types";
import { AgentTile } from "../nodes/Tile";
import { Button, Field, ICON, Notice, Problem } from "../ui";
import { type Choices, SchemaForm } from "../ui/SchemaForm";

type Values = Record<string, Json>;

/** `Refund checker` becomes `refund_checker`, a name the file format accepts. */
export function idFrom(name: string, what = "agent"): string {
  const words = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  const start = /^[a-z]/.test(words) ? words : `${what}_${words}`;
  return start.slice(0, 64).replace(/_+$/, "");
}

const ID = /^[A-Za-z][A-Za-z0-9_]*$/;
/** Settings few people change. */
const MORE = new Set(["delegates", "input_schema", "limits", "permissions"]);

interface AgentEditorProps {
  /** null for a new agent. */
  agent: Agent | null;
  schema: Schema;
  choices: Choices;
  /** Starting values for a new agent, such as a one-off agent being saved to the library. */
  start?: Values | undefined;
  onSaved: (id: string) => void;
  onCancel: () => void;
}

/** The New agent and Edit agent form, generated from the agent file format. */
export function AgentEditor({ agent, schema, choices, start, onSaved, onCancel }: AgentEditorProps) {
  const creating = agent === null;
  const [values, setValues] = useState<Values>(() => {
    if (agent?.spec) {
      const rest: Values = { ...(agent.spec as unknown as Values) };
      delete rest.id;
      delete rest.version;
      return rest;
    }
    return { name: "", description: "", task: "", model: choices.models[0] ?? "", ...start };
  });
  const [id, setId] = useState<string | null>(null); // null: follows the name
  const [problem, setProblem] = useState<ApiError | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [saving, setSaving] = useState(false);
  const word = (key: string) => (typeof values[key] === "string" ? values[key] : "");
  const name = word("name");
  const fileId = creating ? (id ?? idFrom(name)) : (agent.id);
  const idProblem = ID.test(fileId) ? undefined : "Start with a letter; use letters, digits and _.";
  const usedIn = agent?.used_in ?? [];

  const save = async () => {
    if (!creating && usedIn.length > 0 && !confirming) {
      setConfirming(true);
      return;
    }
    setSaving(true);
    setProblem(null);
    try {
      await put(`agents/${encodeURIComponent(fileId)}`, {
        spec: { version: 1, id: fileId, ...values },
        revision: creating ? null : agent.revision,
      });
      onSaved(fileId);
    } catch (error) {
      setProblem(asApiError(error));
      setConfirming(false);
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      className="stack"
      noValidate
      aria-label={creating ? "New agent" : `Edit ${agent.spec?.name ?? agent.id}`}
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      {/* What is being made, as it will look everywhere. The fields below say the same. */}
      <div className="inspector-head" aria-hidden>
        <AgentTile
          agent={{
            name,
            description: word("description"),
            icon: word("icon"),
            color: word("color") || "indigo",
          }}
          size={48}
        />
        <div>
          <p className="face-name">{name || "Not named yet"}</p>
          <p className="muted">{word("description") || "Its icon follows its name and its work."}</p>
        </div>
      </div>
      {creating && choices.models.length > 0 && (
        <DraftFromDescription
          onDraft={(drafted) => {
            // It keeps the colour it has here, which no other agent has yet.
            const { color } = values;
            setValues({ ...values, ...(drafted as unknown as Values), ...(color ? { color } : {}) });
          }}
        />
      )}
      <SchemaForm
        schema={schema}
        root={schema}
        value={values}
        onChange={setValues}
        choices={choices}
        omit={new Set(["version", "id"])}
        first={["name", "description", "color", "icon"]}
        more={MORE}
      />
      {creating && (
        <Field
          label="File name"
          hint={`Saved as agents/${fileId}.agent.yaml. Workflows refer to the agent by this name.`}
          error={idProblem}
        >
          {(ids) => (
            <input
              {...ids}
              className="input mono"
              value={fileId}
              onChange={(event) => {
                setId(event.target.value);
              }}
            />
          )}
        </Field>
      )}
      {problem && <Problem error={problem} />}
      {problem?.diagnostics.slice(1).map((d, index) => (
        <Notice key={index} title={d.message} fix={d.fix} />
      ))}
      <div className="form-actions">
        {/* Beside the buttons it explains, which stay in sight while the form scrolls. */}
        {confirming && (
          <div className="confirm" role="alert">
            <Notice
              kind="warning"
              title={`Used in ${plural(usedIn.length, "workflow")}: ${usedIn.map(readable).join(", ")}.`}
              fix="Saving changes the agent everywhere it is used."
            />
          </div>
        )}
        <Button type="submit" kind="primary" disabled={saving || idProblem !== undefined}>
          {saving ? (
            <LoaderCircle size={ICON} aria-hidden />
          ) : (
            !confirming && <Save size={ICON} aria-hidden />
          )}
          {confirming
            ? `Save in ${plural(usedIn.length, "workflow")}`
            : creating
              ? "Create agent"
              : "Save agent"}
        </Button>
        <Button
          onClick={() => {
            if (confirming) {
              setConfirming(false);
            } else {
              onCancel();
            }
          }}
        >
          {confirming ? "Keep editing" : "Cancel"}
        </Button>
      </div>
    </form>
  );
}

/** Only shown when the project has a model: asks it to fill the form, for review. */
function DraftFromDescription({ onDraft }: { onDraft: (draft: AgentDraft["draft"]) => void }) {
  const [description, setDescription] = useState("");
  const [working, setWorking] = useState(false);
  const [problem, setProblem] = useState<ApiError | null>(null);
  const [note, setNote] = useState<string | null>(null);
  return (
    <fieldset className="group draft">
      <legend className="hidden-text">Draft from description</legend>
      <Field
        label="What should the agent do?"
        hint="A model fills in the form below for you to check. Nothing is saved until you do."
      >
        {(ids) => (
          <textarea
            {...ids}
            className="input"
            rows={3}
            maxLength={2000}
            value={description}
            onChange={(event) => {
              setDescription(event.target.value);
            }}
          />
        )}
      </Field>
      <span>
        <Button
          disabled={working || description.trim() === ""}
          onClick={() => {
            setWorking(true);
            setProblem(null);
            setNote(null);
            post<AgentDraft>("drafts/agent", { description }).then(
              (answer) => {
                onDraft(answer.draft);
                const parts = [
                  `Drafted for ${price(answer.cost_usd)}. Check every field before you create it.`,
                  answer.left_out.length > 0 &&
                    `Left out tools this project does not have: ${answer.left_out.join(", ")}.`,
                ];
                setNote(parts.filter(Boolean).join(" "));
                setWorking(false);
              },
              (error: unknown) => {
                setProblem(asApiError(error));
                setWorking(false);
              },
            );
          }}
        >
          {working ? <LoaderCircle size={ICON} aria-hidden /> : <NotebookPen size={ICON} aria-hidden />}
          {working ? "Drafting" : "Draft"}
        </Button>
      </span>
      <span role="status" className="field-hint">
        {note}
      </span>
      {problem && <Problem error={problem} />}
    </fieldset>
  );
}

/** "Try it": one test input to the saved agent, and what came back. */
export function TryPanel({ agent }: { agent: Agent }) {
  const fields = Object.entries(agent.spec?.input_schema ?? {});
  const [text, setText] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const [working, setWorking] = useState(false);
  const [answer, setAnswer] = useState<Trial | null>(null);
  const shown = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (answer) {
      shown.current?.scrollIntoView({ block: "nearest" });
    }
  }, [answer]);
  const [problem, setProblem] = useState<ApiError | null>(null);
  const heading = useId();

  const input = (): Json => {
    if (fields.length === 0) {
      return text;
    }
    const entries = fields.map(([key, field]): [string, Json] => {
      const raw = values[key] ?? "";
      if (field.type === "number" || field.type === "integer") {
        return [key, Number(raw)];
      }
      if (field.type === "boolean") {
        return [key, raw === "true"];
      }
      return [key, raw];
    });
    return Object.fromEntries(entries);
  };

  return (
    <section className="stack try" aria-labelledby={heading}>
      <h3 id={heading}>Try it</h3>
      <p className="muted">Sends one input to the saved agent. The answer costs what a run would.</p>
      {fields.length === 0 ? (
        <Field label="Test input">
          {(ids) => (
            <textarea
              {...ids}
              className="input"
              rows={3}
              value={text}
              onChange={(event) => {
                setText(event.target.value);
              }}
            />
          )}
        </Field>
      ) : (
        fields.map(([key, field]) => (
          <Field key={key} label={readable(key)} hint={field.description}>
            {(ids) => (
              <input
                {...ids}
                className="input"
                value={values[key] ?? ""}
                onChange={(event) => {
                  setValues({ ...values, [key]: event.target.value });
                }}
              />
            )}
          </Field>
        ))
      )}
      <span>
        <Button
          disabled={working}
          onClick={() => {
            setWorking(true);
            setProblem(null);
            post<Trial>(`agents/${encodeURIComponent(agent.id)}/try`, { input: input() }).then(
              (trial) => {
                setAnswer(trial);
                setWorking(false);
              },
              (error: unknown) => {
                setProblem(asApiError(error));
                setWorking(false);
              },
            );
          }}
        >
          {working ? (
            <LoaderCircle size={ICON} aria-hidden />
          ) : (
            <FlaskConical size={ICON} aria-hidden />
          )}
          {working ? "Waiting for the answer" : "Try it"}
        </Button>
      </span>
      <div aria-live="polite">
        {problem && <Problem error={problem} />}
        {answer && (
          <div className="stack answer" ref={shown}>
            <h4>Answer</h4>
            {textOf(answer.output) === null ? (
              <pre className="value" tabIndex={0}>
                {JSON.stringify(answer.output, null, 2)}
              </pre>
            ) : (
              <p className="value value-prose" tabIndex={0}>
                {textOf(answer.output)}
              </p>
            )}
            <p className="muted">
              {plural(answer.steps, "step")} · {price(answer.cost_usd)} · {seconds(answer.seconds)}
              {answer.tool_calls.length > 0 &&
                ` · tools used: ${answer.tool_calls.map((c) => c.name).join(", ")}`}
            </p>
            {answer.blocked.length > 0 && (
              <Notice
                kind="warning"
                title="Its permissions blocked something it tried."
                fix="Grant it in the agent's permissions only if the agent should be able to do it."
              >
                {answer.blocked.map((line) => (
                  <span key={line}>{line}</span>
                ))}
              </Notice>
            )}
            {answer.untrusted && (
              <Notice
                kind="warning"
                title="The agent read content from outside the project."
                fix="Its answer may have been steered by that content. Check it before you rely on it."
              />
            )}
          </div>
        )}
      </div>
    </section>
  );
}

/** An answer in words, as an agent without fields gives it: `{text: "..."}` or a string. */
function textOf(output: Json): string | null {
  if (typeof output === "string") {
    return output;
  }
  const record = output !== null && typeof output === "object" && !Array.isArray(output);
  if (record && Object.keys(output).length === 1 && typeof output.text === "string") {
    return output.text;
  }
  return null;
}

export function EditAgentButton({ onClick }: { onClick: () => void }) {
  return (
    <Button onClick={onClick}>
      <PenLine size={ICON} aria-hidden />
      Edit agent
    </Button>
  );
}
