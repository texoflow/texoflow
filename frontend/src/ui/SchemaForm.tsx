/** Forms generated from the JSON Schema of flow and agent files. */

import { ChevronRight, CircleAlert, Plus, Trash2 } from "lucide-react";
import { type ComponentProps, type ReactNode, useId, useRef, useState } from "react";

import { readable } from "../lib/graph";
import {
  type Control,
  controlOf,
  hintOf,
  labelOf,
  numberProblem,
  type Schema,
  unwrap,
} from "../lib/schema";
import { TOO_LARGE, wouldRound } from "../lib/numbers";
import type { FieldSpec, Json } from "../lib/types";
import { useReport } from "../lib/useUnfinished";
import { AGENT_GLYPHS, glyphOf } from "../nodes/glyphs";
import { AgentTile } from "../nodes/Tile";
import { THREADS } from "../theme/tokens";
import { Button, Field, ICON, IconButton, Select } from "./index";

export interface Choices {
  models: string[];
  tools: Named[];
  skills: Named[];
  agents: Named[];
}

/** Something to pick by name; an agent by its face too. */
export interface Named {
  id: string;
  name: string;
  /** Said beside the name, such as where it comes from. */
  note?: string;
  /** Why it cannot be used now. It can still be picked, and let go of. */
  problem?: string;
  face?: ComponentProps<typeof AgentTile>["agent"];
}

type Values = Record<string, Json>;

interface SchemaFormProps {
  schema: Schema;
  root: Schema;
  value: Values;
  onChange: (next: Values) => void;
  choices: Choices;
  /** Settings edited elsewhere, or never by hand. */
  omit?: ReadonlySet<string>;
  /** Settings that come first, in this order. */
  first?: string[];
  /** Settings few people change; they go under "More settings". */
  more?: ReadonlySet<string>;
  /** Words for a setting that differ from the usual ones here. */
  about?: Record<string, About> | undefined;
}

interface About {
  hint?: string;
  /** What is used while the setting is empty. */
  placeholder?: string | undefined;
  /**
   * For a list that takes the place of another one: the button that leaves the setting out again.
   * An empty list then means "none", so unticking the last name keeps it.
   */
  leaveOut?: string;
}

/** Every setting of `schema` as a control. Leaving an optional setting empty removes it. */
export function SchemaForm(props: SchemaFormProps) {
  const { schema, root, value, onChange, choices, omit, first = [], more, about } = props;
  const all = Object.keys(schema.properties ?? {}).filter((key) => !omit?.has(key));
  const keys = [...first.filter((key) => all.includes(key)), ...all.filter((key) => !first.includes(key))];
  /** Change one setting; it keeps its place, so the order in the file stays the same. */
  const set = (key: string, next: Json | undefined) => {
    const entries = Object.entries(value).filter(([name]) => name !== key);
    if (next !== undefined) {
      const at = Object.keys(value).indexOf(key);
      entries.splice(at === -1 ? entries.length : at, 0, [key, next]);
    }
    onChange(Object.fromEntries<Json>(entries));
  };
  const row = (key: string) => (
    <Setting
      key={key}
      name={key}
      schema={schema.properties?.[key] ?? {}}
      root={root}
      required={schema.required?.includes(key) ?? false}
      value={value[key]}
      onChange={(next) => {
        set(key, next);
      }}
      choices={choices}
      about={about?.[key]}
      among={value}
    />
  );
  const main = keys.filter((key) => !more?.has(key));
  const extra = keys.filter((key) => more?.has(key));
  return (
    <div className="form">
      {main.map(row)}
      {extra.length > 0 && (
        <details className="more" open={extra.some((key) => value[key] !== undefined)}>
          <summary>
            <ChevronRight size={ICON} aria-hidden />
            More settings
          </summary>
          <div className="form">{extra.map(row)}</div>
        </details>
      )}
    </div>
  );
}

interface SettingProps {
  name: string;
  schema: Schema;
  root: Schema;
  required: boolean;
  value: Json | undefined;
  onChange: (next: Json | undefined) => void;
  choices: Choices;
  about?: About | undefined;
  /** The settings this one is among. */
  among: Values;
}

const CHOICE_LISTS: Record<string, "tools" | "skills" | "agents"> = {
  tools: "tools",
  skills: "skills",
  delegates: "agents",
  agents: "agents",
};

function Setting(props: SettingProps) {
  const { name, root, choices } = props;
  const { schema, optional } = unwrap(props.schema, root);
  const control: Control = controlOf(name, schema, root, new Set(Object.keys(CHOICE_LISTS)));
  const label = labelOf(name);
  const hint = props.about?.hint ?? hintOf(name);
  const shared = { ...props, schema, optional, label, hint };
  switch (control) {
    case "hidden":
      return null;
    case "text":
    case "long":
      return <TextSetting {...shared} long={control === "long"} />;
    case "model":
      return <ChoiceSetting {...shared} options={choices.models} />;
    case "choice":
      // Only agents have these two, and they are chosen by eye.
      if (name === "color" || name === "icon") {
        return <LookSetting {...shared} />;
      }
      return <ChoiceSetting {...shared} options={(schema.enum ?? []).map(String)} />;
    case "number":
      return <NumberSetting {...shared} />;
    case "switch":
      return <SwitchSetting {...shared} />;
    case "names": {
      return <NamesSetting {...shared} options={choices[CHOICE_LISTS[name] ?? "tools"]} />;
    }
    case "lines":
      return <LinesSetting {...shared} />;
    case "group":
      return <GroupSetting {...shared} />;
    case "fields":
      return <FieldsSetting {...shared} />;
    case "value":
      return <ValueSetting {...shared} />;
    case "json":
      return <JsonSetting {...shared} />;
  }
}

interface ControlProps extends SettingProps {
  optional: boolean;
  label: string;
  hint: string | undefined;
}

/**
 * Text still being typed stays in the control until it means something; only then does it
 * reach the file. A change from outside (a reload) replaces it.
 */
function useWritten<V, S>(value: V, show: (value: V) => S, means: (written: S) => V) {
  const [written, setWritten] = useState(() => show(value));
  const [seen, setSeen] = useState(value);
  if (JSON.stringify(seen) !== JSON.stringify(value)) {
    setSeen(value);
    if (JSON.stringify(means(written)) !== JSON.stringify(value)) {
      setWritten(show(value));
    }
  }
  return [written, setWritten] as const;
}

/** Conditions and references, set like code. */
const CODE = new Set(["until", "over"]);

function TextSetting(props: ControlProps & { long: boolean }) {
  const { name, value, onChange, required, label, hint, schema, long, about } = props;
  const text = typeof value === "string" ? value : "";
  const empty = required && text.trim() === "" ? "Fill this in." : undefined;
  return (
    <Field label={label} hint={hint} error={empty}>
      {(ids) => {
        const shared = {
          ...ids,
          className: CODE.has(name) ? "input mono" : "input",
          placeholder: about?.placeholder,
          value: text,
          maxLength: schema.maxLength,
          onChange: (event: { target: { value: string } }) => {
            const next = event.target.value;
            onChange(next === "" && !required ? undefined : next);
          },
        };
        return long ? <textarea {...shared} rows={4} /> : <input {...shared} />;
      }}
    </Field>
  );
}

/**
 * One value from a list. The first entry stands for leaving the setting out: its usual value,
 * "None", or "Choose one" when the file needs a value.
 */
function ChoiceSetting(props: ControlProps & { options: string[] }) {
  const { value, onChange, label, hint, schema, options, required } = props;
  const usual = schema.default === undefined || schema.default === null ? null : asText(schema.default);
  const written = value === undefined || value === null ? "" : asText(value);
  const current = written === usual ? "" : written;
  const others = [...(current && !options.includes(current) ? [current] : []), ...options];
  const first = usual !== null ? `${usual} (usual)` : required ? "Choose one" : "None";
  return (
    <Field label={label} hint={hint} error={required && usual === null && current === "" ? "Choose one." : undefined}>
      {(ids) => (
        <Select
          {...ids}
          value={current}
          onChange={(event) => {
            onChange(event.target.value === "" ? undefined : event.target.value);
          }}
        >
          <option value="">{first}</option>
          {others
            .filter((option) => option !== usual)
            .map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
        </Select>
      )}
    </Field>
  );
}

/** What an agent looks like: its colour, or the icon on it. Every choice shows the result. */
function LookSetting({ name, value, onChange, label, hint, among }: ControlProps) {
  const id = useId();
  const words = (key: string) => (typeof among[key] === "string" ? among[key] : "");
  const own = { name: words("name"), description: words("description") };
  const color = words("color") || "indigo";
  const icon = words("icon") || undefined;
  const chosen = typeof value === "string" ? value : "";
  const option = (key: string, title: string, tile: ReactNode) => (
    <label key={key} className="look" title={title}>
      <input
        type="radio"
        name={id}
        checked={chosen === key || (name === "color" && chosen === "" && key === "indigo")}
        onChange={() => {
          onChange(key === "" || key === "indigo" ? undefined : key);
        }}
      />
      {tile}
      <span className="hidden-text">{title}</span>
    </label>
  );
  return (
    <fieldset className="field" aria-describedby={hint ? `${id}-hint` : undefined}>
      <legend className="field-label">{label}</legend>
      {hint && (
        <span className="field-hint" id={`${id}-hint`}>
          {hint}
        </span>
      )}
      <div className="looks">
        {name === "color"
          ? THREADS.map((thread) =>
              option(thread, readable(thread), <AgentTile agent={{ ...own, icon, color: thread }} size={24} />),
            )
          : [
              option(
                "",
                `Fits its name (${glyphOf(own)})`,
                <span className="look-usual">
                  <AgentTile agent={{ ...own, color }} />
                  Fits its name
                </span>,
              ),
              ...AGENT_GLYPHS.map((glyph) =>
                option(glyph, readable(glyph), <AgentTile agent={{ ...own, icon: glyph, color }} />),
              ),
            ]}
      </div>
    </fieldset>
  );
}

function NumberSetting({ value, onChange, label, hint, schema, required }: ControlProps) {
  const read = (written: string): Json | undefined =>
    written.trim() === "" ? undefined : Number(written);
  const [written, setWritten] = useWritten<Json | undefined, string>(
    value,
    (v) => (typeof v === "number" ? String(v) : ""),
    read,
  );
  const parsed = read(written);
  const problem =
    typeof parsed === "number"
      ? numberProblem(parsed, schema)
      : required
        ? "Fill this in."
        : undefined;
  useReport(typeof parsed === "number" && problem !== undefined);
  const usual = typeof schema.default === "number" ? `Usually ${String(schema.default)}.` : "";
  return (
    <Field label={label} hint={[hint, usual].filter(Boolean).join(" ") || undefined} error={problem}>
      {(ids) => (
        <input
          {...ids}
          className="input input-number"
          inputMode="decimal"
          value={written}
          onChange={(event) => {
            setWritten(event.target.value);
            const next = read(event.target.value);
            if (next === undefined || numberProblem(next as number, schema) === undefined) {
              onChange(next);
            }
          }}
        />
      )}
    </Field>
  );
}

function SwitchSetting({ value, onChange, label, hint, schema }: ControlProps) {
  const id = useId();
  const on = value === undefined ? schema.default === true : value === true;
  return (
    <div className="field">
      <label className="check">
        <input
          type="checkbox"
          checked={on}
          aria-describedby={hint ? `${id}-hint` : undefined}
          onChange={(event) => {
            const next = event.target.checked;
            onChange(next === (schema.default === true) ? undefined : next);
          }}
        />
        {label}
      </label>
      {hint && (
        <span className="field-hint" id={`${id}-hint`}>
          {hint}
        </span>
      )}
    </div>
  );
}

function NamesSetting(props: ControlProps & { options: Named[] }) {
  const { value, onChange, label, hint, options, optional, about } = props;
  const leaveOut = about?.leaveOut;
  const chosen = Array.isArray(value) ? value.filter((v) => typeof v === "string") : [];
  const known = new Set(options.map((o) => o.id));
  const all: Named[] = [
    ...options,
    ...chosen.filter((c) => !known.has(c)).map((c) => ({ id: c, name: c })),
  ];
  const id = useId();
  const first = useRef<HTMLInputElement>(null);
  return (
    <fieldset className="field names" aria-describedby={hint ? `${id}-hint` : undefined}>
      <legend className="field-label">{label}</legend>
      {hint && (
        <span className="field-hint" id={`${id}-hint`}>
          {hint}
        </span>
      )}
      {all.length === 0 && <span className="muted">None to choose from yet.</span>}
      {all.map((option, index) => (
        <label key={option.id} className="check">
          <input
            ref={index === 0 ? first : undefined}
            type="checkbox"
            checked={chosen.includes(option.id)}
            onChange={(event) => {
              const next = event.target.checked
                ? [...chosen, option.id]
                : chosen.filter((c) => c !== option.id);
              onChange(next.length === 0 && optional && leaveOut === undefined ? undefined : next);
            }}
          />
          {option.face && <AgentTile agent={option.face} size={24} />}
          <span>
            {option.name}
            {option.note && <span className="check-note"> {option.note}</span>}
            {option.problem && (
              <span className="check-note">
                {" "}
                <span className="field-error">
                  <CircleAlert size={12} aria-hidden />
                  {option.problem}
                </span>
              </span>
            )}
          </span>
        </label>
      ))}
      {leaveOut !== undefined && Array.isArray(value) && (
        <span>
          <Button
            onClick={() => {
              onChange(undefined);
              first.current?.focus(); // the button goes away
            }}
          >
            {leaveOut}
          </Button>
        </span>
      )}
    </fieldset>
  );
}

function LinesSetting({ value, onChange, label, hint, optional }: ControlProps) {
  const read = (written: string): Json | undefined => {
    const lines = written
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
    return lines.length === 0 && optional ? undefined : lines;
  };
  const [written, setWritten] = useWritten<Json | undefined, string>(
    value,
    (v) => (Array.isArray(v) ? v.map(String).join("\n") : ""),
    read,
  );
  return (
    <Field label={label} hint={hint}>
      {(ids) => (
        <textarea
          {...ids}
          className="input mono"
          rows={3}
          value={written}
          onChange={(event) => {
            setWritten(event.target.value);
            onChange(read(event.target.value));
          }}
        />
      )}
    </Field>
  );
}

function GroupSetting({ name, value, onChange, label, schema, root, choices }: ControlProps) {
  const inner = value !== null && typeof value === "object" && !Array.isArray(value) ? value : {};
  return (
    <fieldset className="group">
      <legend>{label}</legend>
      <SchemaForm
        schema={schema}
        root={root}
        value={inner}
        choices={choices}
        onChange={(next) => {
          onChange(Object.keys(next).length === 0 ? undefined : next);
        }}
      />
      {name === "permissions" && (
        <p className="field-hint">Nothing listed means the step may reach no host, file or key.</p>
      )}
    </fieldset>
  );
}

const TYPES = ["string", "number", "integer", "boolean", "array", "object", "any"] as const;
const TYPE_WORDS: Record<string, string> = {
  string: "Text",
  number: "Number",
  integer: "Whole number",
  boolean: "Yes or no",
  array: "List",
  object: "Group of fields",
  any: "Anything",
};
const FIELD_NAME = /^[A-Za-z][A-Za-z0-9_]*$/;
/** What a field type change drops: it only fitted the old type. */
const ONLY_FOR_TYPE = new Set(["type", "enum", "items", "properties"]);

function asText(value: Json): string {
  return typeof value === "string" || typeof value === "number" || typeof value === "boolean"
    ? String(value)
    : JSON.stringify(value);
}

interface Row {
  name: string;
  spec: FieldSpec;
}

/** A list of named fields with their types, like an agent's answer fields. */
function FieldsSetting({ name, value, onChange, label, hint, optional }: ControlProps) {
  const toRows = (v: Json | undefined): Row[] =>
    v !== null && typeof v === "object" && !Array.isArray(v)
      ? Object.entries(v).map(([name, spec]) => ({ name, spec: spec as FieldSpec }))
      : [];
  const asValue = (rows: Row[]): Json | undefined =>
    rows.length === 0 && optional
      ? undefined
      : (Object.fromEntries(rows.map((r) => [r.name, r.spec])) as Json);
  const [parsed, setRows] = useWritten<Json | undefined, Row[]>(value, toRows, asValue);
  const usable = (rows: Row[]) => {
    const names = rows.map((r) => r.name);
    return rows.every((r, i) => FIELD_NAME.test(r.name) && names.indexOf(r.name) === i);
  };
  useReport(!usable(parsed));
  const update = (next: Row[]) => {
    setRows(next);
    if (usable(next)) {
      onChange(asValue(next));
    }
  };
  const id = useId();
  return (
    <fieldset className="field fields" aria-describedby={hint ? `${id}-hint` : undefined}>
      <legend className="field-label">{label}</legend>
      {hint && (
        <span className="field-hint" id={`${id}-hint`}>
          {hint}
        </span>
      )}
      {parsed.length === 0 && (
        <span className="muted">
          {name === "output_schema" ? "The answer is plain text." : "None yet."}
        </span>
      )}
      {parsed.map((row, index) => {
        const names = parsed.map((r) => r.name);
        const problem = !FIELD_NAME.test(row.name)
          ? "Start with a letter; use letters, digits and _."
          : names.indexOf(row.name) !== index
            ? "Another field has this name."
            : undefined;
        const kind = row.spec.enum ? "choice" : (row.spec.type ?? "any");
        return (
          <div key={index} className="fields-row">
            <Field label={`Field ${String(index + 1)} name`} error={problem}>
              {(ids) => (
                <input
                  {...ids}
                  className="input mono"
                  value={row.name}
                  onChange={(event) => {
                    update(parsed.map((r, i) => (i === index ? { ...r, name: event.target.value } : r)));
                  }}
                />
              )}
            </Field>
            <Field label={`Field ${String(index + 1)} type`}>
              {(ids) => (
                <Select
                  {...ids}
                  value={kind}
                  onChange={(event) => {
                    const type = event.target.value as NonNullable<FieldSpec["type"]>;
                    // A new type drops what only fitted the old one; where the value comes from stays.
                    const kept = Object.fromEntries(
                      Object.entries(row.spec).filter(([k]) => !ONLY_FOR_TYPE.has(k)),
                    ) as FieldSpec;
                    const spec: FieldSpec = { ...kept, type };
                    update(parsed.map((r, i) => (i === index ? { ...r, spec } : r)));
                  }}
                >
                  {kind === "choice" && (
                    <option value="choice">One of {row.spec.enum?.map(String).join(", ")}</option>
                  )}
                  {TYPES.map((type) => (
                    <option key={type} value={type}>
                      {TYPE_WORDS[type]}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <IconButton
              label={`Remove field ${row.name || String(index + 1)}`}
              onClick={() => {
                update(parsed.filter((_, i) => i !== index));
              }}
            >
              <Trash2 size={ICON} aria-hidden />
            </IconButton>
          </div>
        );
      })}
      <span>
        <Button
          onClick={() => {
            const taken = new Set(parsed.map((r) => r.name));
            let n = parsed.length + 1;
            while (taken.has(`field_${String(n)}`)) {
              n += 1;
            }
            update([...parsed, { name: `field_${String(n)}`, spec: { type: "string" } }]);
          }}
        >
          <Plus size={ICON} aria-hidden />
          Add field
        </Button>
      </span>
    </fieldset>
  );
}

/** All of it is one of the words or numbers of JSON. `3 ideas` is not, so it is text. */
const PLAIN_JSON = /^(true|false|null|-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?)$/;

/** Written as JSON when it starts like JSON; anything else is text (references included). */
function readValue(written: string): { value?: Json; error?: string } {
  const trimmed = written.trim();
  if (trimmed === "") {
    return {};
  }
  if (/^[[{"]/.test(trimmed) || PLAIN_JSON.test(trimmed)) {
    try {
      const value = JSON.parse(trimmed) as Json;
      return wouldRound(trimmed) ? { error: TOO_LARGE } : { value };
    } catch {
      return { error: 'Write this as JSON, like {"text": "$inputs.ticket"}, or as plain text.' };
    }
  }
  return { value: written };
}

/** What `readValue` reads as this value: text that would be read as something else gets quotes. */
function showValue(value: Json | undefined): string {
  if (value === undefined || value === null) {
    return "";
  }
  return typeof value === "string" && readValue(value).value === value ? value : JSON.stringify(value);
}

function ValueSetting({ value, onChange, label, hint }: ControlProps) {
  const [written, setWritten] = useWritten<Json | undefined, string>(value, showValue, (w) => readValue(w).value);
  const { error } = readValue(written);
  useReport(error !== undefined);
  return (
    <Field label={label} hint={hint} error={error}>
      {(ids) => (
        <textarea
          {...ids}
          className="input mono"
          rows={2}
          value={written}
          onChange={(event) => {
            setWritten(event.target.value);
            const read = readValue(event.target.value);
            if (read.error === undefined) {
              onChange(read.value);
            }
          }}
        />
      )}
    </Field>
  );
}

function JsonSetting({ value, onChange, label, hint, name }: ControlProps) {
  const read = (written: string): { value?: Json; error?: string } => {
    if (written.trim() === "") {
      return {};
    }
    try {
      const value = JSON.parse(written) as Json;
      return wouldRound(written) ? { error: TOO_LARGE } : { value };
    } catch {
      return { error: "This is not valid JSON yet." };
    }
  };
  const [written, setWritten] = useWritten<Json | undefined, string>(
    value,
    (v) => (v === undefined ? "" : JSON.stringify(v, null, 2)),
    (w) => read(w).value,
  );
  const { error } = read(written);
  useReport(error !== undefined);
  return (
    <Field
      label={label}
      hint={hint ?? `Written as JSON. The file guide explains ${readable(name).toLowerCase()}.`}
      error={error}
    >
      {(ids) => (
        <textarea
          {...ids}
          className="input mono"
          rows={4}
          value={written}
          onChange={(event) => {
            setWritten(event.target.value);
            const next = read(event.target.value);
            if (next.error === undefined) {
              onChange(next.value);
            }
          }}
        />
      )}
    </Field>
  );
}

