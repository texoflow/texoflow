/** The workflow as a nested list of steps, each of which opens to its settings. */

import { ChevronDown, ChevronRight } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useEffect, useRef } from "react";

import type { Dropped } from "../canvas/Canvas";
import type { Stock } from "../lib/edit";
import {
  agentOf,
  type Agents,
  inOrder,
  readable,
  type Severity,
  stepStatus,
  titleOf,
} from "../lib/graph";
import { own } from "../lib/own";
import { insideOf, pathOf } from "../lib/scope";
import type { FlowSpec, NodeSpec, Run } from "../lib/types";
import { detail, StepMark } from "../nodes/StepCard";
import { Chip, ICON, Status } from "../ui";
import { AddStep } from "./AddStep";

interface OutlineProps {
  spec: FlowSpec;
  agents: Agents;
  /** The worst problem the checks found in each step, by path. */
  problems: ReadonlyMap<string, Severity>;
  run: Run | null;
  /** The open step, by path (`review.writer` for a step in a loop). */
  selected: string | null;
  onSelect: (path: string | null) => void;
  /** The settings of a step: a form, or its details while nothing can be changed. */
  form: (path: string, node: NodeSpec) => ReactNode;
  /** Null while the workflow cannot be changed. */
  adding: {
    stock: Stock;
    onAdd: (step: Dropped, parent: string | null, after: string | null) => void;
  } | null;
}

/**
 * The same workflow as the canvas, as a nested list in running order. It is an editor of its own:
 * every step opens to its settings, and steps are added, joined and removed without a mouse.
 */
export function Outline(props: OutlineProps) {
  const { spec, selected } = props;
  const page = useRef<HTMLDivElement>(null);
  // A step opened from elsewhere (a problem, the run) comes into sight.
  useEffect(() => {
    if (selected !== null) {
      page.current?.querySelector(`[data-step="${CSS.escape(selected)}"]`)?.scrollIntoView({ block: "nearest" });
    }
  }, [selected]);
  return (
    <div className="outline" role="region" aria-label="Outline">
      <div className="outline-page" ref={page} onKeyDown={move}>
        <div>
          <h2>{readable(spec.name)}</h2>
          <p className="muted">{spec.description}</p>
        </div>
        <Steps {...props} scope={spec} parent={null} before="" around={null} repeated={false} />
      </div>
    </div>
  );
}

/** The up and down arrows, Home and End go from step to step. */
function move(event: KeyboardEvent<HTMLDivElement>) {
  if (!(event.target instanceof HTMLElement) || event.target.dataset.step === undefined) {
    return;
  }
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-step]")];
  const at = rows.indexOf(event.target);
  const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: rows.length - 1 }[event.key];
  if (to !== undefined) {
    event.preventDefault();
    rows[to]?.focus();
  }
}

interface StepsProps extends OutlineProps {
  scope: FlowSpec;
  parent: string | null;
  /** The number of the step around these, like "3.". */
  before: string;
  /** The name of the step around these. */
  around: string | null;
  /** The one step of a "for each": there is nothing to join or add beside it. */
  repeated: boolean;
}

function Steps(props: StepsProps) {
  const { scope, parent, before, around, repeated, agents, adding } = props;
  return (
    <>
      <ol className="outline-steps">
        {inOrder(scope.nodes, scope.edges).map((id, index) => {
          const node = scope.nodes[id];
          return (
            node && (
              <Row
                key={id}
                {...props}
                id={id}
                node={node}
                number={`${before}${String(index + 1)}`}
              />
            )
          );
        })}
      </ol>
      {adding && !repeated && (
        <AddStep
          scope={scope}
          inside={around}
          agents={agents}
          stock={adding.stock}
          onAdd={(step, after) => {
            adding.onAdd(step, parent, after);
          }}
        />
      )}
    </>
  );
}

function Row(props: StepsProps & { id: string; node: NodeSpec; number: string }) {
  const { id, node, number, scope, parent, agents, run, selected, onSelect, form } = props;
  const { repeated, problems } = props;
  const path = pathOf(parent, id);
  const open = path === selected;
  const Mark = open ? ChevronDown : ChevronRight;
  const inside = insideOf(node);
  const title = titleOf(id, node, agents, repeated);
  const problem = problems.get(path);
  // As on the canvas: an error first, then how the run goes, then a warning.
  const status =
    run && parent === null && problem !== "error" ? stepStatus(id, run) : problem;
  return (
    <li>
      <div
        className={[
          "row",
          node.type === "human_approval" ? "row-approval" : "",
          open ? "row-open" : "",
        ].join(" ")}
      >
        <button
          type="button"
          className="row-head"
          data-step={path}
          aria-expanded={open}
          onClick={() => {
            onSelect(open ? null : path);
          }}
        >
          <span className="row-number">{number}</span>
          <StepMark
            node={node}
            agents={agents}
            working={status === "running" || status === "pending"}
          />
          <span>
            <span className="row-title">
              {title} <Chip>{kindOf(node, agents)}</Chip>
            </span>
            <span className="entry-about">
              {repeated ? "Once for every item" : waitsFor(id, scope, agents)}
            </span>
          </span>
          {status && <Status value={status} />}
          <Mark size={ICON} className="row-mark" aria-hidden />
        </button>
        {open && (
          <div className="row-form" role="group" aria-label={`${title} settings`}>
            {form(path, node)}
          </div>
        )}
      </div>
      {inside && (
        <div className="outline-inside">
          <Steps
            {...props}
            scope={{ ...scope, ...inside }}
            parent={path}
            before={`${number}.`}
            around={title}
            repeated={node.type === "map"}
          />
        </div>
      )}
    </li>
  );
}

function kindOf(node: NodeSpec, agents: Agents): string {
  const model = node.type === "agent" ? agentOf(node, agents).model : undefined;
  return model ? `${detail(node)}, ${model}` : detail(node);
}

/** What a step follows: in words, what the threads show. */
function waitsFor(id: string, spec: FlowSpec, agents: Agents): string {
  const before = (spec.edges ?? [])
    .filter(([, target]) => target === id)
    .map(([source]) => {
      const step = own(spec.nodes, source);
      return step ? titleOf(source, step, agents) : readable(source);
    });
  return before.length === 0 ? "Starts first" : `After ${before.join(", ")}`;
}
