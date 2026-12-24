/** "Help me choose": a few questions, then a template that fits the answers. */

import { CircleAlert, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { Sketch } from "../canvas/Sketch";
import { type ApiError, asApiError, get, post } from "../lib/api";
import type { Advice, Question, Template } from "../lib/types";
import { Button, ICON, Problem } from "../ui";

interface WizardProps {
  templates: Template[];
  /** Workflows already in the project. */
  flows: ReadonlySet<string>;
  adding: boolean;
  onAdd: (template: Template) => void;
  onOpen: (flow: string) => void;
  onBack: () => void;
}

/** Text with commands and file names between backticks. */
function Marked({ text }: { text: string }) {
  return text
    .split("`")
    .map((part, index) => (index % 2 === 1 ? <code key={index}>{part}</code> : part));
}

/** Three questions, then a pattern and a template. Rules only: it needs no key and no network. */
export function Wizard({ templates, flows, adding, onAdd, onOpen, onBack }: WizardProps) {
  const [questions, setQuestions] = useState<Question[]>([]);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [missing, setMissing] = useState<ReadonlySet<string>>(new Set());
  const [advice, setAdvice] = useState<Advice | null>(null);
  const [problem, setProblem] = useState<ApiError | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const form = useRef<HTMLFormElement>(null);

  useEffect(() => {
    heading.current?.focus();
    get<Question[]>("advice").then(setQuestions, (error: unknown) => {
      setProblem(asApiError(error));
    });
  }, []);

  const send = async () => {
    const open = questions.filter(({ id }) => answers[id] === undefined);
    setMissing(new Set(open.map(({ id }) => id)));
    if (open[0]) {
      form.current?.querySelector<HTMLElement>(`input[name="${open[0].id}"]`)?.focus();
      return;
    }
    try {
      const found = await post<Advice>("advice", { answers });
      flushSync(() => {
        setAdvice(found);
        setProblem(null);
      });
      heading.current?.focus();
    } catch (error) {
      setProblem(asApiError(error));
    }
  };

  const template = templates.find(({ name }) => name === advice?.template);
  if (advice && template) {
    return (
      <div className="welcome wizard">
        <div>
          <p className="muted">Recommended pattern</p>
          <h2 tabIndex={-1} ref={heading}>
            {advice.pattern}
          </h2>
        </div>
        {advice.why.map((line) => (
          <p key={line}>{line}</p>
        ))}
        <section className="wizard-pick" aria-label="Recommended template">
          <Sketch template={template} />
          <h3>{template.title}</h3>
          <p className="muted">{template.description}</p>
          <span className="actions">
            {flows.has(template.flow) ? (
              <Button
                kind="primary"
                onClick={() => {
                  onOpen(template.flow);
                }}
              >
                Open {template.title}
              </Button>
            ) : (
              <Button
                kind="primary"
                disabled={adding}
                onClick={() => {
                  onAdd(template);
                }}
              >
                <Plus size={ICON} aria-hidden />
                Add {template.title}
              </Button>
            )}
            <Button
              onClick={() => {
                flushSync(() => {
                  setAdvice(null);
                });
                heading.current?.focus();
              }}
            >
              Change my answers
            </Button>
          </span>
        </section>
        <h3>After you add it</h3>
        <ol className="wizard-next">
          {advice.next.map((line) => (
            <li key={line}>
              <Marked text={line} />
            </li>
          ))}
        </ol>
      </div>
    );
  }
  return (
    <form
      className="welcome wizard"
      aria-label="Find a template"
      noValidate
      ref={form}
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
    >
      <div>
        <h2 tabIndex={-1} ref={heading}>
          Find the right template
        </h2>
        <p className="muted">Three questions, answered on this computer. No key or model needed.</p>
      </div>
      {problem && <Problem error={problem} />}
      {questions.map((question) => (
        <fieldset
          key={question.id}
          className={missing.has(question.id) ? "wizard-question wizard-missing" : "wizard-question"}
          aria-describedby={missing.has(question.id) ? `${question.id}-missing` : undefined}
        >
          <legend>{question.text}</legend>
          {missing.has(question.id) && (
            <span className="field-error" id={`${question.id}-missing`}>
              <CircleAlert size={12} aria-hidden />
              Choose one.
            </span>
          )}
          {question.options.map((option) => (
            <label key={option.value} className="wizard-option">
              <input
                type="radio"
                className="radio"
                name={question.id}
                checked={answers[question.id] === option.value}
                onChange={() => {
                  setAnswers({ ...answers, [question.id]: option.value });
                  setMissing(new Set([...missing].filter((id) => id !== question.id)));
                }}
              />
              {option.label}
            </label>
          ))}
        </fieldset>
      ))}
      <span className="actions">
        <Button type="submit" kind="primary" disabled={questions.length === 0}>
          Recommend a template
        </Button>
        <Button onClick={onBack}>
          Back
        </Button>
      </span>
    </form>
  );
}
