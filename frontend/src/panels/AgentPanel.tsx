/** One library agent: the form that makes or changes it, and "Try it". */

import { FlaskConical, LoaderCircle, NotebookPen, PenLine, Save } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { type ApiError, asApiError, get, post, put } from "../lib/api";
import { useHandOver } from "../lib/focus";
import { dollars, plural, seconds, textOf } from "../lib/format";
import { readable } from "../lib/graph";
import type { Schema } from "../lib/schema";
import type { Agent, AgentDraft, Json } from "../lib/types";
import type { AgentForm, AgentForms } from "../lib/useAgentForms";
import type { Trials } from "../lib/useTrial";
import { showUnfinished, Unfinished, useUnfinished } from "../lib/useUnfinished";
import { AgentTile } from "../nodes/Tile";
import { Button, Field, ICON, Notice, Problem } from "../ui";
import { type Choices, SchemaForm } from "../ui/SchemaForm";
import { collect, InputControls } from "./InputForm";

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
const MORE = new Set(["skills", "delegates", "input_schema", "limits", "permissions"]);

interface AgentEditorProps {
  /** null for a new agent. */
  agent: Agent | null;
  /** Its file is not in the project any more: saving writes it again. */
  gone?: boolean;
  /** Where the form is kept while it is not on screen. */
  place: string;
  forms: AgentForms;
  schema: Schema;
  choices: Choices;
  /** Starting values for a new agent, such as a one-off agent being saved to the library. */
  start?: Values | undefined;
  onSaved: (id: string) => void;
  onCancel: () => void;
}

/** A form as it opens, with nothing changed yet. */
function opening(agent: Agent | null, blank: Values): AgentForm {
  const values: Values = agent?.spec ? { ...(agent.spec as unknown as Values) } : blank;
  delete values.id;
  delete values.version;
  return { agent, start: values, values, id: null, wish: "" };
}

/** The New agent and Edit agent form, generated from the agent file format. */
export function AgentEditor(props: AgentEditorProps) {
  const { agent, gone = false, place, forms, schema, choices, start, onSaved, onCancel } = props;
  const creating = agent === null;
  const [opened, setOpened] = useState(() =>
    opening(agent, {
      name: "",
      description: "",
      task: "",
      model: choices.models[0] ?? "",
      ...start,
    }),
  );
  /** The agent as the page knew it when the form loaded the file: older, not a change. */
  const [before, setBefore] = useState<Agent | null>(null);
  const kept = forms.of(place);
  const form = kept ?? opened;
  const { values, id } = form;
  const change = (part: Partial<AgentForm>) => {
    forms.change(place, (now) => ({ ...(now ?? opened), ...part }));
  };
  const [unfinished, report] = useUnfinished();
  const box = useRef<HTMLFormElement>(null);
  useHandOver(box);
  const [problem, setProblem] = useState<ApiError | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [saving, setSaving] = useState(false);
  const word = (key: string) => (typeof values[key] === "string" ? values[key] : "");
  const name = word("name");
  const fileId = creating ? (id ?? idFrom(name)) : (agent.id);
  const idProblem = ID.test(fileId) ? undefined : "Start with a letter; use letters, digits and _.";
  const usedIn = agent?.used_in ?? [];

  // Without changes here the form follows the file. With them it keeps the revision it started
  // from, so the server can refuse to replace somebody else's change.
  const moved =
    agent !== null && agent !== before && !gone && agent.revision !== form.agent?.revision;
  if (moved && !kept && agent.spec) {
    setOpened(opening(agent, {}));
  }
  const conflict = !creating && problem?.status === 409;
  const outdated = conflict || (moved && kept !== undefined && !saving);

  const load = async () => {
    try {
      const now = await get<Agent>(`agents/${encodeURIComponent(fileId)}`);
      forms.change(place, () => undefined);
      setProblem(null);
      setBefore(agent);
      if (now.spec) {
        setOpened(opening(now, {}));
      } else {
        onCancel(); // the file cannot be read: the panel says why
      }
    } catch (error) {
      setProblem(asApiError(error));
    }
  };

  const save = async () => {
    if (unfinished > 0) {
      showUnfinished(box.current);
      return;
    }
    if (!creating && usedIn.length > 0 && !confirming) {
      setConfirming(true);
      return;
    }
    setSaving(true);
    setProblem(null);
    try {
      const saved = await put<Agent>(`agents/${encodeURIComponent(fileId)}`, {
        spec: { version: 1, id: fileId, ...values },
        revision: gone ? null : (form.agent?.revision ?? null),
      });
      // What was typed while it was being saved is a change to the saved version.
      forms.change(place, (now) =>
        now && !creating && now.values !== values
          ? { ...now, agent: saved, start: values }
          : undefined,
      );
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
      ref={box}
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
          wish={form.wish}
          onWish={(wish) => {
            change({ wish });
          }}
          onDraft={(drafted) => {
            // The form may have been closed since, but not cancelled.
            forms.change(place, (now) => {
              // It keeps the colour it has here, which no other agent has yet.
              const color = now?.values.color;
              const own = { ...(drafted as unknown as Values), ...(color ? { color } : {}) };
              return now && { ...now, values: { ...now.values, ...own } };
            });
          }}
        />
      )}
      <Unfinished value={report}>
        <SchemaForm
          schema={schema}
          root={schema}
          value={values}
          onChange={(next) => {
            change({ values: next });
          }}
          choices={choices}
          omit={new Set(["version", "id"])}
          first={["name", "description", "color", "icon"]}
          more={MORE}
        />
      </Unfinished>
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
                change({ id: event.target.value });
              }}
            />
          )}
        </Field>
      )}
      {problem && !conflict && <Problem error={problem} />}
      {!conflict && problem?.diagnostics.slice(1).map((d, index) => (
        <Notice key={index} title={d.message} fix={d.fix} />
      ))}
      <div className="form-actions">
        {/* Beside the buttons it explains, which stay in sight while the form scrolls. */}
        {outdated && (
          <div className="confirm" role="alert">
            <Notice
              kind="warning"
              title="The file changed on disk while you were editing."
              fix="Saving would replace that change, so it is refused. To continue, load the file; your changes here are lost."
            >
              <span className="actions">
                <Button onClick={() => void load()}>Load the file</Button>
              </span>
            </Notice>
          </div>
        )}
        {gone && (
          <div className="confirm" role="alert">
            <Notice
              kind="warning"
              title="The file of this agent is not in the project any more."
              fix="Your version is still here. Saving writes the file again."
            />
          </div>
        )}
        {confirming && (
          <div className="confirm" role="alert">
            <Notice
              kind="warning"
              title={`Used in ${plural(usedIn.length, "workflow")}: ${usedIn.map(readable).join(", ")}.`}
              fix="Saving changes the agent everywhere it is used."
            />
          </div>
        )}
        <Button type="submit" kind="primary" waiting={saving || outdated || idProblem !== undefined}>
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
              forms.change(place, () => undefined);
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
function DraftFromDescription(props: {
  wish: string;
  onWish: (wish: string) => void;
  onDraft: (draft: AgentDraft["draft"]) => void;
}) {
  const { wish, onWish, onDraft } = props;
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
            value={wish}
            onChange={(event) => {
              onWish(event.target.value);
            }}
          />
        )}
      </Field>
      <span>
        <Button
          waiting={working || wish.trim() === ""}
          onClick={() => {
            setWorking(true);
            setProblem(null);
            setNote(null);
            post<AgentDraft>("drafts/agent", { description: wish }).then(
              (answer) => {
                onDraft(answer.draft);
                const parts = [
                  `Drafted ${answer.cost_usd > 0 ? `for ${dollars(answer.cost_usd)}` : "at no cost"}. Check every field before you create it.`,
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
export function TryPanel({ agent, trials }: { agent: Agent; trials: Trials }) {
  const fields = agent.spec?.input_schema ?? {};
  const plain = Object.keys(fields).length === 0;
  const { text, values, working, answer, revision, problem } = trials.of(agent.id);
  const [typed] = useState(values);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const shown = useRef<HTMLDivElement>(null);
  const seen = useRef(answer);
  useEffect(() => {
    // Only a new answer: one kept from before must not move the panel when it opens.
    if (answer && answer !== seen.current) {
      shown.current?.scrollIntoView({ block: "nearest" });
    }
    seen.current = answer;
  }, [answer]);
  const heading = useId();

  const send = (form: HTMLFormElement) => {
    const found = plain
      ? { inputs: text, errors: {} }
      : collect(form, fields, "Fill this in to try the agent.");
    setErrors(found.errors);
    if (found.inputs !== null) {
      trials.send(agent.id, agent.revision, found.inputs);
    }
  };

  return (
    <section className="stack try" aria-labelledby={heading}>
      <h3 id={heading}>Try it</h3>
      <p className="muted">Sends one input to the saved agent. The answer costs what a run would.</p>
      <form
        className="stack"
        noValidate
        onChange={(event) => {
          if (!plain) {
            const written = [...new FormData(event.currentTarget)].filter(
              (entry): entry is [string, string] => typeof entry[1] === "string",
            );
            trials.type(agent.id, { values: Object.fromEntries(written) });
          }
        }}
        onSubmit={(event) => {
          event.preventDefault();
          send(event.currentTarget);
        }}
      >
        {plain ? (
          <Field label="Test input">
            {(ids) => (
              <textarea
                {...ids}
                className="input"
                rows={3}
                value={text}
                onChange={(event) => {
                  trials.type(agent.id, { text: event.target.value });
                }}
              />
            )}
          </Field>
        ) : (
          <InputControls fields={fields} errors={errors} typed={typed} />
        )}
        <span>
          <Button type="submit" waiting={working}>
            {working ? (
              <LoaderCircle size={ICON} aria-hidden />
            ) : (
              <FlaskConical size={ICON} aria-hidden />
            )}
            {working ? "Waiting for the answer" : "Try it"}
          </Button>
        </span>
      </form>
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
              {plural(answer.steps, "step")} · {dollars(answer.cost_usd)} · {seconds(answer.seconds)}
              {answer.tool_calls.length > 0 &&
                ` · tools used: ${answer.tool_calls.map((c) => c.name).join(", ")}`}
            </p>
            {revision !== agent.revision && (
              <p className="muted">The agent has changed since it gave this answer.</p>
            )}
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

export function EditAgentButton({ onClick }: { onClick: () => void }) {
  return (
    <Button onClick={onClick}>
      <PenLine size={ICON} aria-hidden />
      Edit agent
    </Button>
  );
}
