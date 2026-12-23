/** Rows of "when this is true, go there": the rules of a router and the cases of a branch. */

import { Plus, Trash2 } from "lucide-react";

import { Button, Field, ICON, IconButton, Select } from "../ui";

export interface Choice {
  when: string;
  target: string;
}

interface ChoosingProps {
  /** One rule, in words: "Rule" or "Case". */
  word: string;
  /** What it chooses, in words: "agent" or "go to". */
  what: string;
  hint: string;
  rows: Choice[];
  /** What a rule can choose. */
  targets: { id: string; name: string }[];
  /** A branch keeps at least one case. */
  least: number;
  otherwise: string | undefined;
  otherwiseHint: string;
  onChange: (rows: Choice[], otherwise: string | undefined) => void;
}

export function Choosing(props: ChoosingProps) {
  const { word, what, hint, rows, targets, least, otherwise, otherwiseHint, onChange } = props;
  const change = (index: number, next: Partial<Choice>) => {
    onChange(
      rows.map((row, i) => (i === index ? { ...row, ...next } : row)),
      otherwise,
    );
  };
  return (
    <div className="form">
      <fieldset className="group">
        <legend>{`${word}s`}</legend>
        <p className="field-hint">{hint}</p>
        {rows.map((row, index) => {
          const name = `${word} ${String(index + 1)}`;
          return (
            <div key={index} className="fields-row">
              <Field
                label={`${name}: when`}
                error={row.when.trim() === "" ? "Write a condition." : undefined}
              >
                {(ids) => (
                  <input
                    {...ids}
                    className="input mono"
                    value={row.when}
                    onChange={(event) => {
                      change(index, { when: event.target.value });
                    }}
                  />
                )}
              </Field>
              <Target
                label={`${name}: ${what}`}
                value={row.target}
                targets={targets}
                onChange={(target) => {
                  change(index, { target });
                }}
              />
              <IconButton
                label={`Remove ${name.toLowerCase()}`}
                disabled={rows.length <= least}
                onClick={() => {
                  onChange(
                    rows.filter((_, i) => i !== index),
                    otherwise,
                  );
                }}
              >
                <Trash2 size={ICON} aria-hidden />
              </IconButton>
            </div>
          );
        })}
        <span>
          <Button
            disabled={targets.length === 0}
            onClick={() => {
              onChange([...rows, { when: "true", target: targets[0]?.id ?? "" }], otherwise);
            }}
          >
            <Plus size={ICON} aria-hidden />
            {`Add ${word.toLowerCase()}`}
          </Button>
        </span>
      </fieldset>
      <Field label="Otherwise" hint={otherwiseHint}>
        {(ids) => (
          <Select
            {...ids}
            value={otherwise ?? ""}
            onChange={(event) => {
              onChange(rows, event.target.value === "" ? undefined : event.target.value);
            }}
          >
            <option value="">Nothing set</option>
            {targets.map(({ id, name }) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </Select>
        )}
      </Field>
    </div>
  );
}

function Target(props: {
  label: string;
  value: string;
  targets: { id: string; name: string }[];
  onChange: (id: string) => void;
}) {
  const { label, value, targets, onChange } = props;
  const known = targets.some(({ id }) => id === value);
  return (
    <Field label={label} error={known ? undefined : "Choose one."}>
      {(ids) => (
        <Select
          {...ids}
          value={known ? value : ""}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        >
          {!known && <option value="">Choose one</option>}
          {targets.map(({ id, name }) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}
