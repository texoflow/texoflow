/** Forms for the inputs a workflow or an agent declares, and reading what was typed in them. */

import { Play } from "lucide-react";
import { type Ref, useState } from "react";

import { readable } from "../lib/graph";
import { TOO_LARGE, wouldRound } from "../lib/numbers";
import { own } from "../lib/own";
import type { FieldSpec, FlowSpec, Json } from "../lib/types";
import { Button, Field, ICON, Select } from "../ui";

type Inputs = Record<string, FieldSpec>;

/** What the form holds as the server expects it, or null with the errors to show. */
export function collect(
  form: HTMLFormElement,
  fields: Inputs,
  needed: string,
): { inputs: Record<string, Json> | null; errors: Record<string, string> } {
  const answers = new FormData(form);
  const inputs: Record<string, Json> = {};
  const errors: Record<string, string> = {};
  for (const [name, field] of Object.entries(fields)) {
    const answer = read(answers.get(name), field, needed);
    if (answer.error !== undefined) {
      errors[name] = answer.error;
    } else if (answer.value !== undefined) {
      inputs[name] = answer.value;
    }
  }
  const first = Object.keys(errors)[0];
  if (first === undefined) {
    return { inputs, errors };
  }
  const control = form.elements.namedItem(first);
  if (control instanceof HTMLElement) {
    control.focus();
  }
  return { inputs: null, errors };
}

interface InputControlsProps {
  fields: Inputs;
  errors: Record<string, string>;
  /** What was typed the last time the form was open, by field; unticked boxes are left out. */
  typed?: Record<string, string> | null;
}

/** One control for each field. A field that changes in the file starts again. */
export function InputControls({ fields, errors, typed = null }: InputControlsProps) {
  return Object.entries(fields).map(([name, field]) => (
    <InputControl
      key={`${name} ${JSON.stringify(field)}`}
      name={name}
      field={field}
      error={own(errors, name)}
      typed={typed && (own(typed, name) ?? (controlFor(field) === "check" ? "" : null))}
    />
  ));
}

interface InputFormProps {
  spec: FlowSpec;
  disabled: boolean;
  /** Something else on screen matters more now. */
  quiet: boolean;
  onRun: (inputs: Record<string, Json>) => Promise<void>;
  formRef: Ref<HTMLFormElement>;
}

/** The workflow's inputs as a form. The server checks them again before anything runs. */
export function InputForm({ spec, disabled, quiet, onRun, formRef }: InputFormProps) {
  const fields = spec.inputs ?? {};
  const [errors, setErrors] = useState<Record<string, string>>({});

  const send = (form: HTMLFormElement) => {
    const found = collect(form, fields, "Fill this in to run the workflow.");
    setErrors(found.errors);
    if (found.inputs) {
      void onRun(found.inputs);
    }
  };

  return (
    <form
      className="stack"
      ref={formRef}
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled) {
          send(event.currentTarget);
        }
      }}
    >
      <h3>Inputs</h3>
      {Object.keys(fields).length === 0 && <p className="muted">This workflow takes no inputs.</p>}
      <InputControls fields={fields} errors={errors} />
      <div className="form-actions">
        <Button type="submit" kind={quiet ? "plain" : "run"} disabled={disabled}>
          <Play size={ICON} className="run-mark" aria-hidden />
          Run
        </Button>
      </div>
    </form>
  );
}

type ControlKind = "text" | "number" | "choice" | "check" | "json";

function controlFor(field: FieldSpec): ControlKind {
  if (field.enum) {
    return "choice";
  }
  switch (field.type) {
    case "string":
      return "text";
    case "number":
    case "integer":
      return "number";
    case "boolean":
      return "check";
    default:
      return "json";
  }
}

/** One form value as the flow expects it, or what is wrong with it. */
function read(
  raw: FormDataEntryValue | null,
  field: FieldSpec,
  needed: string,
): { value?: Json; error?: string } {
  const control = controlFor(field);
  if (control === "check") {
    return { value: raw !== null };
  }
  const written = typeof raw === "string" ? raw : "";
  if (written.trim() === "") {
    const missing = field.required !== false && field.default === undefined;
    return missing ? { error: needed } : {};
  }
  if (control === "choice") {
    return { value: field.enum?.[Number(written)] ?? null };
  }
  if (control === "number") {
    const value = Number(written);
    const whole = field.type === "integer";
    if (!Number.isFinite(value) || (whole && !Number.isInteger(value))) {
      return { error: whole ? "Enter a whole number." : "Enter a number." };
    }
    return wouldRound(written) ? { error: TOO_LARGE } : { value };
  }
  if (control === "json") {
    try {
      const value = JSON.parse(written) as Json;
      return wouldRound(written) ? { error: TOO_LARGE } : { value };
    } catch {
      return {
        error: 'Write this as JSON, like ["one", "two"] or "some text".',
      };
    }
  }
  return { value: written };
}

interface InputControlProps {
  name: string;
  field: FieldSpec;
  error: string | undefined;
  typed: string | null;
}

function InputControl({ name, field, error, typed }: InputControlProps) {
  const control = controlFor(field);
  const start = field.default;
  const label = readable(name) + (field.required === false ? " (optional)" : "");
  if (control === "check") {
    return (
      <label className="check">
        <input type="checkbox" name={name} defaultChecked={typed === null ? start === true : typed !== ""} />
        {label}
      </label>
    );
  }
  const plain = typeof start === "string" && control !== "json";
  const usual = start === undefined ? "" : plain ? start : JSON.stringify(start);
  const written = typed ?? usual;
  return (
    <Field label={label} hint={field.description} error={error}>
      {(ids) => {
        const shared = { ...ids, name, className: "input" };
        if (control === "choice") {
          const chosen = field.enum?.findIndex((option) => option === start) ?? -1;
          return (
            <Select {...shared} defaultValue={typed ?? (chosen === -1 ? "" : chosen)}>
              {chosen === -1 && <option value="">Choose one</option>}
              {field.enum?.map((option, index) => (
                <option key={index} value={index}>
                  {String(option)}
                </option>
              ))}
            </Select>
          );
        }
        if (control === "number") {
          return <input {...shared} inputMode="decimal" defaultValue={written} />;
        }
        return <textarea {...shared} rows={3} defaultValue={written} />;
      }}
    </Field>
  );
}
