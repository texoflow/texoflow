/** Export: the open workflow as a Python file, shown in full before it is written. */

import { Check, Copy, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { type ApiError, asApiError, get, post } from "../lib/api";
import type { ExportedFile, ExportPreview, Project } from "../lib/types";
import { Button, FilePath, ICON, IconButton, Notice, Problem, Segments, Status } from "../ui";
import { ProblemNotice } from "./Inspector";

/** In place of an SDK: the one that the workflow's models belong to. */
const FITTING = "fitting";

/** How long "Copied" stays on the button. */
const COPIED_MS = 2000;

interface ExportProps {
  /** The workflow's file name. The saved file is exported, so there are no unsaved changes. */
  flow: string;
  project: Project;
  titleOfStep: (path: string) => string;
  onStep: (path: string) => void;
  onClose: () => void;
}

/** A native dialog: it keeps the focus, Escape closes it, and the focus goes back afterwards. */
export function Export({ flow, project, titleOfStep, onStep, onClose }: ExportProps) {
  const targets = project.export_targets;
  const [target, setTarget] = useState(FITTING);
  /** Goes up to ask for the file again. */
  const [turn, setTurn] = useState(0);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [writing, setWriting] = useState(false);
  const [refusal, setRefusal] = useState<ApiError | null>(null);
  const [written, setWritten] = useState<ExportedFile | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const done = useRef<HTMLHeadingElement>(null);
  const address = `flows/${encodeURIComponent(flow)}/export/${encodeURIComponent(target)}`;

  useEffect(() => {
    if (dialog.current?.open === false) {
      dialog.current.showModal();
    }
  }, []);

  useEffect(() => {
    let over = false;
    const settle = (found: Partial<Answer>) => {
      if (!over) {
        setAnswer({ preview: null, error: null, ...found, address, turn });
      }
    };
    get<ExportPreview>(address).then(
      (preview) => {
        settle({ preview });
      },
      (error: unknown) => {
        settle({ error: asApiError(error) });
      },
    );
    return () => {
      over = true;
    };
  }, [address, turn]);

  const current = answer?.address === address && answer.turn === turn ? answer : null;
  const busy = current === null;
  /** While the next file is prepared, the last one stays: the dialog keeps its size. */
  const { preview = null, error = null } = current ?? answer ?? {};
  const file = preview?.file ?? null;
  const problems = preview?.problems ?? [];
  /** The SDK on screen. While another one is prepared, it is the one that was picked. */
  const chosen = target === FITTING ? (preview?.target ?? "") : target;
  const sdk = targets.find(({ name }) => name === chosen)?.title;

  /** The new version is read from the top: a second press must not write it unseen. */
  const again = () => {
    title.current?.focus();
    setRefusal(null);
    setTurn(turn + 1);
  };
  const write = async (shown: ExportedFile) => {
    setWriting(true);
    setRefusal(null);
    try {
      await post(address, {
        revision: shown.revision,
        accepted: shown.losses.map(({ code }) => code),
        replace: shown.replaces,
      });
      // The button that was pressed goes away, so the focus moves to what comes next.
      flushSync(() => {
        setWritten(shown);
      });
      done.current?.focus();
    } catch (error) {
      setRefusal(asApiError(error));
    } finally {
      setWriting(false);
    }
  };

  const reasons = problems.length > 0 && (
    <ul className="problems" aria-label="Problems">
      {problems.map((problem, index) => (
        <li key={index}>
          <ProblemNotice problem={problem}>
            {problem.node !== null && (
              <StepLink
                title={titleOfStep(problem.node)}
                step={problem.node}
                onStep={(step) => {
                  dialog.current?.close();
                  onStep(step);
                }}
              />
            )}
          </ProblemNotice>
        </li>
      ))}
    </ul>
  );

  return (
    <dialog className="modal export" aria-labelledby="export-title" ref={dialog} onClose={onClose}>
      <div className="panel-head">
        <h2 id="export-title" ref={title} tabIndex={-1}>
          Export as Python
        </h2>
        <form method="dialog">
          <IconButton label="Close" type="submit">
            <X size={ICON} aria-hidden />
          </IconButton>
        </form>
      </div>
      {written ? (
        <div className="export-done">
          <Status value="completed" word="Written" />
          <h3 ref={done} tabIndex={-1}>
            <FilePath path={written.path} /> is in {project.folder}
          </h3>
          {written.environment.length > 0 && (
            <div className="stack">
              <p>It reads its keys from the environment. Set these first:</p>
              <ul className="export-keys">
                {written.environment.map(({ name, purpose }) => (
                  <li key={name}>
                    <span className="mono">{name}</span> <span className="muted">{purpose}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="stack">
            <div className="export-code-head">
              <p id="export-commands">Run it from a terminal in that folder:</p>
              <CopyButton text={written.commands.join("\n")} what="commands" />
            </div>
            <pre className="value" tabIndex={0} role="region" aria-labelledby="export-commands">
              {written.commands.join("\n")}
            </pre>
          </div>
        </div>
      ) : (
        <div className={file ? "export-body" : "export-body export-alone"} aria-busy={busy}>
          <div
            className="export-about"
            {...(file && { tabIndex: 0, role: "region", "aria-label": "About this file" })}
          >
            {targets.length > 1 && (
              <Segments
                label="SDK"
                options={targets.map(({ name, title }) => ({
                  value: name,
                  label: title.replace(/ SDK$/, ""),
                }))}
                value={chosen}
                onChange={(next) => {
                  setRefusal(null);
                  setTarget(next);
                }}
              />
            )}
            <p role="status">
              {busy
                ? "Preparing the file."
                : file
                  ? `One Python file for the ${sdk ?? "SDK"}. It runs without Texo Flow and is yours to change: the Studio never reads it back.`
                  : problems.length > 0
                    ? `This workflow cannot be ${sdk ? `written for the ${sdk}` : "exported"} yet.`
                    : "The file could not be prepared."}
            </p>
            {error && <Problem error={error} />}
            {!file && reasons}
            {file && (
              <section className="stack" aria-labelledby="export-losses">
                <h3 id="export-losses">What the file leaves out</h3>
                <ul className="export-losses">
                  {file.losses.map(({ code, title, detail }) => (
                    <li key={code}>
                      <span className="export-loss">{title}</span>
                      <span className="muted">{detail}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
          {file && (
            <div className="export-code">
              <div className="export-code-head">
                <h3>
                  <FilePath path={file.path} />
                </h3>
                <CopyButton text={file.text} what="code" />
              </div>
              <pre className="value" tabIndex={0} role="region" aria-label="The file's code">
                {file.text}
              </pre>
            </div>
          )}
        </div>
      )}
      {(written !== null || refusal !== null || file !== null) && (
        <div className="export-foot">
          {refusal && <Problem error={refusal} />}
          {!written && !refusal && reasons}
          {!written && !refusal && file?.replaces && (
            <Notice
              kind="warning"
              title={`${file.path} is there already, from an earlier export.`}
              fix="Replacing it drops everything you changed in it."
            />
          )}
          <span className="actions">
            {written ? (
              <Button
                onClick={() => {
                  dialog.current?.close();
                }}
              >
                Done
              </Button>
            ) : refusal ? (
              <Button onClick={again}>Load it again</Button>
            ) : problems.length > 0 ? (
              <Button onClick={again}>Check again</Button>
            ) : (
              file && (
                <Button
                  kind="primary"
                  aria-disabled={writing || busy}
                  onClick={writing || busy ? undefined : () => void write(file)}
                >
                  {file.replaces ? "Replace file" : "Write file"}
                </Button>
              )
            )}
          </span>
        </div>
      )}
    </dialog>
  );
}

interface Answer {
  /** What was asked for: an answer to anything else is not shown. */
  address: string;
  turn: number;
  preview: ExportPreview | null;
  error: ApiError | null;
}

interface StepLinkProps {
  title: string;
  step: string;
  onStep: (step: string) => void;
}

function StepLink({ title, step, onStep }: StepLinkProps) {
  return (
    <button
      type="button"
      className="link"
      onClick={() => {
        onStep(step);
      }}
    >
      Show {title}
    </button>
  );
}

/** Copies a text. The button itself says how it went, to everyone. */
function CopyButton({ text, what }: { text: string; what: string }) {
  const [state, setState] = useState<"ready" | "copied" | "failed">("ready");
  useEffect(() => {
    if (state !== "copied") {
      return;
    }
    const timer = window.setTimeout(() => {
      setState("ready");
    }, COPIED_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [state]);
  const said = { ready: "", copied: "Copied.", failed: "Could not copy. Select the text instead." };
  return (
    <span className="export-copy">
      {state === "failed" && <span className="muted small">{said.failed}</span>}
      <Button
        onClick={() => {
          navigator.clipboard.writeText(text).then(
            () => {
              setState("copied");
            },
            () => {
              setState("failed");
            },
          );
        }}
      >
        {state === "copied" ? <Check size={ICON} aria-hidden /> : <Copy size={ICON} aria-hidden />}
        {state === "copied" ? "Copied" : `Copy ${what}`}
      </Button>
      <span className="hidden-text" role="status">
        {said[state]}
      </span>
    </span>
  );
}
