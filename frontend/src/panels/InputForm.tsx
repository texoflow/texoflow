import { LoaderCircle, Play } from "lucide-react";
import { type Ref, useState } from "react";

import { readable } from "../lib/graph";
import type { FieldSpec, FlowSpec, Json } from "../lib/types";
import { Button, Field, ICON, Select } from "../ui";

interface InputFormProps {
  spec: FlowSpec;
  disabled: boolean;
  /** Something else on screen matters more now. */
  quiet: boolean;
  running: boolean;
  onRun: (inputs: Record<string, Json>) => Promise<void>;
  formRef: Ref<HTMLFormElement>;
}

/** The workflow's inputs as a form. The server checks them again before anything runs. */
export function InputForm({ spec, disabled, quiet, running, onRun, formRef }: InputFormProps) {
  const fields = Object.entries(spec.inputs ?? {});
  const [errors, setErrors] = useState<Record<string, string>>({});

  const send = (form: HTMLFormElement) => {
    const answers = new FormData(form);
    const inputs: Record<string, Json> = {};
    const wrong: Record<string, string> = {};
    for (const [name, field] of fields) {
      const answer = read(answers.get(name), field);
      if (answer.error !== undefined) {
        wrong[name] = answer.error;
      } else if (answer.value !== undefined) {
        inputs[name] = answer.value;
      }
    }
    setErrors(wrong);
    const first = Object.keys(wrong)[0];
    if (first === undefined) {
      void onRun(inputs);
      return;
    }
    const control = form.elements.namedItem(first);
    if (control instanceof HTMLElement) {
      control.focus();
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
      {fields.length === 0 && <p className="muted">This workflow takes no inputs.</p>}
      {fields.map(([name, field]) => (
        <InputControl key={name} name={name} field={field} error={errors[name]} />
      ))}
      <div className="form-actions">
        <Button type="submit" kind={quiet ? "plain" : "primary"} disabled={disabled}>
          {running ? <LoaderCircle size={ICON} aria-hidden /> : <Play size={ICON} aria-hidden />}
          {running ? "Running" : "Run"}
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
function read(raw: FormDataEntryValue | null, field: FieldSpec): { value?: Json; error?: string } {
  const control = controlFor(field);
  if (control === "check") {
    return { value: raw !== null };
  }
  const written = typeof raw === "string" ? raw : "";
  if (written.trim() === "") {
    const needed = field.required !== false && field.default === undefined;
    return needed ? { error: "Fill this in to run the workflow." } : {};
  }
  if (control === "choice") {
    return { value: field.enum?.[Number(written)] ?? null };
  }
  if (control === "number") {
    const value = Number(written);
    const whole = field.type === "integer";
    return Number.isFinite(value) && (!whole || Number.isInteger(value))
      ? { value }
      : { error: whole ? "Enter a whole number." : "Enter a number." };
  }
  if (control === "json") {
    try {
      return { value: JSON.parse(written) as Json };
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
}

function InputControl({ name, field, error }: InputControlProps) {
  const control = controlFor(field);
  const start = field.default;
  const label = readable(name) + (field.required === false ? " (optional)" : "");
  if (control === "check") {
    return (
      <label className="check">
        <input type="checkbox" name={name} defaultChecked={start === true} />
        {label}
      </label>
    );
  }
  const written =
    start === undefined ? "" : typeof start === "string" ? start : JSON.stringify(start);
  return (
    <Field label={label} hint={field.description} error={error}>
      {(ids) => {
        const shared = { ...ids, name, className: "input" };
        if (control === "choice") {
          const chosen = field.enum?.findIndex((option) => option === start) ?? -1;
          return (
            <Select {...shared} defaultValue={chosen === -1 ? "" : chosen}>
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
