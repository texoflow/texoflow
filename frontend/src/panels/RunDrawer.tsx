/** The drawer below the canvas: the inputs, how the run goes step by step, and its result. */

import { ChevronDown, ChevronUp, StepForward } from "lucide-react";
import { type ReactNode, type Ref, useId, useLayoutEffect, useRef, useState } from "react";

import { dollars, exact, plural, seconds, shown, textOf, visible } from "../lib/format";
import { type Agents, inOrder, readable, stepStatus, titleOf } from "../lib/graph";
import { own } from "../lib/own";
import type { FlowSpec, Json, Pending, Run, RunNode, RunStatus } from "../lib/types";
import type { RunState } from "../lib/useRun";
import { StepMark } from "../nodes/StepCard";
import { Button, ICON, IconButton, Notice, Problem, Status } from "../ui";
import { InputForm } from "./InputForm";

const RUN_WORDS: Record<RunStatus, string> = {
  running: "Running",
  paused: "Waiting for approval",
  completed: "Run finished",
  failed: "Run failed",
  rejected: "Run rejected",
};
const ELSEWHERE = "Interrupted, or running in another program";

interface RunDrawerProps {
  spec: FlowSpec;
  agents: Agents;
  state: RunState;
  /** Errors in the workflow: with any, it cannot run. */
  errors: number;
  /** Changes on screen not saved yet: a run uses the saved file. */
  unsaved: boolean;
  open: boolean;
  onOpen: (open: boolean) => void;
  step: string | null;
  onStep: (id: string) => void;
  formRef: Ref<HTMLFormElement>;
}

export function RunDrawer(props: RunDrawerProps) {
  const { spec, agents, state, errors, unsaved, open, onOpen, step, onStep, formRef } = props;
  const { run, live, elsewhere, busy } = state;
  return (
    <section className="panel" aria-label="Run">
      <div className="drawer-head">
        <h2 tabIndex={-1}>Run</h2>
        <div className="drawer-facts">
          {run ? (
            <>
              {elsewhere ? (
                <Status value="unreached" word={ELSEWHERE} />
              ) : (
                <Status value={run.status} word={own(RUN_WORDS, run.status)} />
              )}
              <span>{dollars(run.cost_usd)}</span>
              <span>{seconds(Math.max(0, run.updated - run.started))}</span>
            </>
          ) : (
            <span>
              {busy
                ? "Starting"
                : errors > 0
                ? `Fix ${plural(errors, "error")} to run this workflow`
                : unsaved
                  ? "Save your changes to run them"
                  : "Nothing has run yet"}
            </span>
          )}
        </div>
        <IconButton
          label={open ? "Hide run details" : "Show run details"}
          aria-expanded={open}
          onClick={() => {
            onOpen(!open);
          }}
        >
          {open ? <ChevronDown size={ICON} aria-hidden /> : <ChevronUp size={ICON} aria-hidden />}
        </IconButton>
      </div>
      {/* Hidden, not taken away: what was typed in the inputs is still there when it opens. */}
      <div className="drawer-body" hidden={!open}>
        <section aria-label="Inputs">
          <InputForm
            spec={spec}
            disabled={busy || live || errors > 0 || unsaved}
            quiet={run?.status === "paused"}
            onRun={state.start}
            formRef={formRef}
          />
        </section>
        {open && (
          <>
            <section aria-label="Steps">
              <h3>Steps</h3>
              {run ? (
                <Steps spec={spec} agents={agents} run={run} step={step} onStep={onStep} />
              ) : (
                <p className="muted">Each step shows here as the workflow runs.</p>
              )}
            </section>
            <section aria-label="Result">
              {state.problem && <Problem error={state.problem} />}
              <Result spec={spec} agents={agents} state={state} step={step} onStep={onStep} />
              {run && (run.status === "failed" || elsewhere) && (
                <Continue run={run} state={state} />
              )}
            </section>
          </>
        )}
      </div>
      <p className="hidden-text" role="status">
        {elsewhere ? `${ELSEWHERE}.` : run ? announcement(run, spec, agents) : ""}
      </p>
    </section>
  );
}

/** Go on with a run that did not get to its end. The server says when that is not possible. */
function Continue({ run, state }: { run: Run; state: RunState }) {
  const hint = useId();
  return (
    <div className="stack">
      <p className="muted" id={hint}>
        Continue keeps what the finished steps gave, and starts with the first one that did not
        finish.
      </p>
      <span>
        <Button
          waiting={state.busy}
          aria-describedby={hint}
          onClick={() => void state.resume(run.run_id)}
        >
          <StepForward size={ICON} aria-hidden />
          Continue
        </Button>
      </span>
    </div>
  );
}

interface StepsProps {
  spec: FlowSpec;
  agents: Agents;
  run: Run;
  step: string | null;
  onStep: (id: string) => void;
}

function Steps({ spec, agents, run, step, onStep }: StepsProps) {
  return (
    <ol className="steps">
      {inOrder(spec.nodes, spec.edges).map((id) => {
        const result = own(run.nodes, id);
        const node = spec.nodes[id];
        const status = stepStatus(id, run);
        return (
          <li key={id}>
            <button
              type="button"
              aria-pressed={id === step}
              onClick={() => {
                onStep(id);
              }}
            >
              {node && (
                <StepMark
                  node={node}
                  agents={agents}
                  size={24}
                  working={status === "running" || status === "pending"}
                />
              )}
              <span>{nameOf(id, spec, agents)}</span>
              <span className="steps-cost">
                {result?.status === "completed" &&
                  [seconds(result.duration_s), result.cost_usd > 0 && dollars(result.cost_usd)]
                    .filter(Boolean)
                    .join(", ")}
              </span>
              <Status
                value={status === "completed" && warningsOf(result).length > 0 ? "warning" : status}
              />
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/** What a step had to say although it went on, such as an answer that was cut off. */
function warningsOf(result: RunNode | undefined): string[] {
  const found = result?.meta.warnings;
  return Array.isArray(found) ? found.filter((text) => typeof text === "string") : [];
}

function nameOf(id: string, spec: FlowSpec, agents: Agents): string {
  const node = own(spec.nodes, id);
  return node ? titleOf(id, node, agents) : readable(id);
}

type ResultProps = Pick<RunDrawerProps, "spec" | "agents" | "state" | "step" | "onStep">;

function Result({ spec, agents, state, step, onStep }: ResultProps) {
  const { run } = state;
  if (!run) {
    return state.problem ? null : (
      <>
        <h3>Result</h3>
        <p className="muted">What the workflow returns shows here.</p>
      </>
    );
  }
  // Something waiting for an answer comes before anything else.
  if (run.status === "paused") {
    return run.pending.map((waiting) => (
      <Approval key={waiting.node} runId={run.run_id} waiting={waiting} state={state} />
    ));
  }
  const failed = Object.values(run.nodes).find((node) => node.status === "failed");
  const result = step === null ? undefined : own(run.nodes, step);
  if (result && result.status !== "skipped") {
    return (
      <>
        <h3>{nameOf(result.node_id, spec, agents)}</h3>
        {warningsOf(result).map((warning) => (
          <Notice key={warning} kind="warning" title={warning} />
        ))}
        {result.error ? <Failure text={result.error} /> : <Output value={result.output} />}
      </>
    );
  }
  return (
    <>
      <h3>{failed ? `${nameOf(failed.node_id, spec, agents)} failed` : "Result"}</h3>
      {run.error && (
        <Failure text={run.error}>
          {failed && (
            <button
              type="button"
              className="link"
              onClick={() => {
                onStep(failed.node_id);
              }}
            >
              Show {nameOf(failed.node_id, spec, agents)}
            </button>
          )}
        </Failure>
      )}
      {Object.entries(run.outputs).map(([name, value]) => (
        <div key={name} className="field">
          <span className="field-label">{readable(name)}</span>
          <Output value={value} />
        </div>
      ))}
      {state.live && <p className="muted">The workflow is still running.</p>}
      {state.elsewhere && (
        <p>
          This run has not ended, and it does not run in this Studio. You can start a new one, or
          continue it if the program that ran it has stopped.
        </p>
      )}
      {run.status === "rejected" && <p>An approval was rejected, so the run ended there.</p>}
    </>
  );
}

function Output({ value }: { value: Json }) {
  return (
    <pre className={textOf(value) === null ? "value" : "value value-text"} tabIndex={0}>
      {shown(value)}
    </pre>
  );
}

/** A value to approve: nothing in it is invisible, and it says when there is more to scroll to. */
function ToApprove({ waiting }: { waiting: Pending }) {
  const plain = textOf(waiting.value);
  const written = exact(plain ?? waiting.text);
  const box = useRef<HTMLPreElement>(null);
  const [cut, setCut] = useState(false);
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) {
      return;
    }
    const watch = new ResizeObserver(() => {
      setCut(element.scrollHeight > element.clientHeight + 1);
    });
    watch.observe(element);
    return () => {
      watch.disconnect();
    };
  }, [written]);
  return (
    <>
      {/* Above the value, where it cannot itself be out of sight. */}
      {cut && (
        <p className="muted">
          There is more than fits here: scroll to read all {written.length.toLocaleString("en")}{" "}
          characters.
        </p>
      )}
      <pre
        ref={box}
        className={`value value-asked${plain === null ? "" : " value-text"}`}
        tabIndex={0}
      >
        {written}
      </pre>
    </>
  );
}

/** A run error is plain text: "error: node 'x': what happened", then "Fix: how to solve it". */
function Failure({ text, children }: { text: string; children?: ReactNode }) {
  const { message, fix } = readError(text);
  return (
    <Notice title={message} fix={fix}>
      {children}
    </Notice>
  );
}

function readError(text: string): { message: string; fix: string | undefined } {
  const [message = "", fix] = text.split(/\n\s*Fix: /);
  return { message: message.replace(/^error: (?:node '\w+': )?/, ""), fix };
}

interface ApprovalProps {
  runId: string;
  waiting: Pending;
  state: RunState;
}

/** The person's checkpoint: the question, exactly what would be passed on, and two answers. */
function Approval({ runId, waiting, state }: ApprovalProps) {
  return (
    <div className="stack" role="group" aria-label={`Approval: ${readable(waiting.node)}`}>
      <h3>{visible(waiting.message)}</h3>
      <ToApprove waiting={waiting} />
      <div className="actions">
        <Button
          kind="primary"
          waiting={state.busy}
          onClick={() => void state.answer(runId, waiting, true)}
        >
          Approve
        </Button>
        <Button waiting={state.busy} onClick={() => void state.answer(runId, waiting, false)}>
          Reject
        </Button>
      </div>
    </div>
  );
}

/** Run progress for screen readers (a polite live region: it never moves the focus). */
function announcement(run: Run, spec: FlowSpec, agents: Agents): string {
  switch (run.status) {
    case "paused": {
      const waiting = run.pending.map((p) => nameOf(p.node, spec, agents));
      return `Waiting for approval: ${waiting.join(", ")}.`;
    }
    case "failed": {
      const failed = Object.values(run.nodes).find((node) => node.status === "failed");
      const why = readError(failed?.error ?? run.error ?? "").message;
      const what = failed ? `${nameOf(failed.node_id, spec, agents)} failed` : "Run failed";
      return why === "" ? `${what}.` : `${what}: ${why}`;
    }
    case "running": {
      const done = Object.values(run.nodes).filter((node) => node.status !== "pending").length;
      const total = Object.keys(spec.nodes).length;
      return done === 0 ? "Running." : `Step ${String(done)} of ${String(total)} finished.`;
    }
    default: {
      const warned = Object.values(run.nodes).filter((node) => warningsOf(node).length > 0).length;
      const warnings = warned > 0 ? ` With a warning at ${plural(warned, "step")}.` : "";
      return `${RUN_WORDS[run.status]}.${warnings}`;
    }
  }
}
