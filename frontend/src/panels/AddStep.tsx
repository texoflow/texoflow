/** The form that adds a step without a mouse, in the outline and inside loops. */

import { Plus } from "lucide-react";
import { type RefObject, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type { Dropped } from "../canvas/Canvas";
import { type Stock, whyNot } from "../lib/edit";
import { type Agents, inOrder, titleOf } from "../lib/graph";
import type { FlowSpec } from "../lib/types";
import { FAMILIES, type Family, KIND_LIST } from "../nodes/kinds";
import { Button, Field, ICON, Select } from "../ui";

interface AddStepProps {
  /** The steps the new one joins: the workflow's, or those inside one loop. */
  scope: FlowSpec;
  /** The name of the loop, when the step goes inside one. */
  inside: string | null;
  agents: Agents;
  stock: Stock;
  /** `after` is the step it runs after, or null to start on its own. */
  onAdd: (step: Dropped, after: string | null) => void;
}

/** Add a step with two choices, what and where: the keyboard's way of dragging one in. */
export function AddStep(props: AddStepProps) {
  const { scope, inside, agents, stock, onAdd } = props;
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const first = useRef<HTMLSelectElement>(null);
  const show = (next: boolean, focus: RefObject<HTMLElement | null>) => {
    flushSync(() => {
      setOpen(next);
    });
    focus.current?.focus();
  };
  if (!open) {
    return (
      <Button
        ref={opener}
        kind={inside === null ? "plain" : "quiet"}
        className="add-step"
        data-add={inside ?? ""}
        onClick={() => {
          show(true, first);
        }}
      >
        <Plus size={ICON} aria-hidden />
        {inside === null ? "Add step" : `Add step to ${inside}`}
      </Button>
    );
  }
  const before = inOrder(scope.nodes, scope.edges).filter(
    (id) => scope.nodes[id]?.type !== "output",
  );
  const kinds = KIND_LIST.filter(([kind]) => whyNot(kind, stock, inside !== null) === null);
  return (
    <form
      className="add-form"
      aria-label={inside === null ? "Add step" : `Add step to ${inside}`}
      onSubmit={(event) => {
        event.preventDefault();
        const chosen = new FormData(event.currentTarget);
        const read = (field: string) => {
          const value = chosen.get(field);
          return typeof value === "string" ? value : "";
        };
        const [group = "", name = ""] = read("step").split(":");
        const after = read("after");
        setOpen(false);
        onAdd(group === "agent" ? { agent: name } : { kind: name }, after === "" ? null : after);
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          show(false, opener);
        }
      }}
    >
      <Field label="Step">
        {(ids) => (
          <Select {...ids} name="step" ref={first}>
            {agents.size > 0 && (
              <optgroup label="Agents from the library">
                {[...agents.values()]
                  .filter((agent) => agent.spec !== null)
                  .map((agent) => (
                    <option key={agent.id} value={`agent:${agent.id}`}>
                      {agent.spec?.name}
                    </option>
                  ))}
              </optgroup>
            )}
            {(Object.keys(FAMILIES) as Family[]).map((family) => {
              const own = kinds.filter(([, kind]) => kind.family === family);
              return own.length === 0 ? null : (
                <optgroup key={family} label={FAMILIES[family].label}>
                  {own.map(([type, kind]) => (
                    <option key={type} value={`kind:${type}`}>
                      {type === "agent" ? "New one-off agent" : kind.label}
                    </option>
                  ))}
                </optgroup>
              );
            })}
          </Select>
        )}
      </Field>
      <Field label="Runs after">
        {(ids) => (
          <Select {...ids} name="after" defaultValue={before.at(-1) ?? ""}>
            {before.map((id) => {
              const node = scope.nodes[id];
              return (
                node && (
                  <option key={id} value={id}>
                    {titleOf(id, node, agents)}
                  </option>
                )
              );
            })}
            <option value="">Nothing: it starts first</option>
          </Select>
        )}
      </Field>
      <span className="actions">
        <Button type="submit" kind="primary">
          <Plus size={ICON} aria-hidden />
          Add
        </Button>
        <Button
          onClick={() => {
            show(false, opener);
          }}
        >
          Cancel
        </Button>
      </span>
    </form>
  );
}
