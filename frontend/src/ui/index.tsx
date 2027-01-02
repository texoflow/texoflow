/** The base components. Every one is shown in both themes on the style guide page. */

import {
  Ban,
  Check,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  CircleSlash,
  CircleX,
  Copy,
  Hand,
  LoaderCircle,
  type LucideIcon,
  Search,
  TriangleAlert,
} from "lucide-react";
import {
  type ButtonHTMLAttributes,
  Fragment,
  type InputHTMLAttributes,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
  type Ref,
  type SelectHTMLAttributes,
  useEffect,
  useId,
  useImperativeHandle,
  useRef,
  useState,
} from "react";

import type { ApiError } from "../lib/api";
import { useHandOver } from "../lib/focus";
import { own } from "../lib/own";
import type { StepStatus } from "../lib/types";

export const ICON = 16;

// ------------------------------------------------------------------ buttons

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** "run" is only for the button that starts a run. */
  kind?: "plain" | "primary" | "quiet" | "run";
  /**
   * It cannot be used right now, for one because it is at work. Unlike with `disabled`, it keeps
   * the keyboard focus, so use this for what can change while the button is in use.
   */
  waiting?: boolean;
  ref?: Ref<HTMLButtonElement>;
}

export function Button(props: ButtonProps) {
  const { kind = "plain", className = "", waiting = false, onClick, ref, ...rest } = props;
  const button = useRef<HTMLButtonElement>(null);
  useHandOver(button); // many buttons make themselves go away
  useImperativeHandle(ref, () => button.current as HTMLButtonElement);
  return (
    <button
      ref={button}
      type="button"
      className={`button button-${kind} ${className}`}
      aria-disabled={waiting || undefined}
      // Also stops a form from being sent, by this button or with Enter in a field.
      onClick={waiting ? ignore : onClick}
      {...rest}
    />
  );
}

function ignore(event: MouseEvent) {
  event.preventDefault();
}

/** A button that shows only an icon. `label` names it for everyone who cannot see the icon. */
export function IconButton({ label, ...rest }: ButtonProps & { label: string }) {
  return <Button kind="quiet" className="button-icon" aria-label={label} title={label} {...rest} />;
}

/** How long "Copied" stays on the button. */
const COPIED_MS = 2000;

/** Copies a text. The button itself says how it went, to everyone. */
export function CopyButton({ text, what }: { text: string; what: string }) {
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
    <span className="copy">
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

// -------------------------------------------------------- segmented control

interface Option<T extends string> {
  value: T;
  label: string;
  icon?: ReactNode;
}

interface SegmentsProps<T extends string> {
  label: string;
  options: Option<T>[];
  value: T;
  onChange: (value: T) => void;
  /** Show icons alone; the labels stay for screen readers and as tooltips. */
  iconsOnly?: boolean;
  disabled?: boolean;
}

/** One choice out of a few. Built on radio buttons, so arrow keys work without extra code. */
export function Segments<T extends string>(props: SegmentsProps<T>) {
  const { label, options, value, onChange, iconsOnly = false, disabled = false } = props;
  const name = useId();
  return (
    <fieldset className="segments" disabled={disabled}>
      <legend className="hidden-text">{label}</legend>
      {options.map((option) => (
        <label
          key={option.value}
          className={iconsOnly ? "segment segment-icon" : "segment"}
          title={option.icon ? option.label : undefined}
        >
          <input
            type="radio"
            name={name}
            checked={option.value === value}
            onChange={() => {
              onChange(option.value);
            }}
          />
          {option.icon}
          <span className={iconsOnly ? "hidden-text" : option.icon ? "roomy" : undefined}>{option.label}</span>
        </label>
      ))}
    </fieldset>
  );
}

// --------------------------------------------------------------------- tabs

interface TabsProps<T extends string> {
  label: string;
  tabs: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
  children: ReactNode;
}

export function Tabs<T extends string>({ label, tabs, value, onChange, children }: TabsProps<T>) {
  const id = useId();
  const row = useRef<HTMLDivElement>(null);
  const move = (event: KeyboardEvent) => {
    const at = tabs.findIndex((tab) => tab.value === value);
    const last = tabs.length - 1;
    const targets: Partial<Record<string, number>> = {
      ArrowRight: at === last ? 0 : at + 1,
      ArrowLeft: at === 0 ? last : at - 1,
      Home: 0,
      End: last,
    };
    const next = targets[event.key];
    const tab = next === undefined ? undefined : tabs[next];
    if (next !== undefined && tab) {
      event.preventDefault();
      onChange(tab.value);
      row.current?.querySelectorAll<HTMLElement>("[role=tab]")[next]?.focus();
    }
  };
  return (
    <>
      <div className="tabs" role="tablist" aria-label={label} ref={row} onKeyDown={move}>
        {tabs.map((tab) => (
          <button
            key={tab.value}
            type="button"
            role="tab"
            id={`${id}-${tab.value}`}
            className="tab"
            aria-selected={tab.value === value}
            aria-controls={`${id}-panel`}
            tabIndex={tab.value === value ? 0 : -1}
            onClick={() => {
              onChange(tab.value);
            }}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={`${id}-panel`}
        aria-labelledby={`${id}-${value}`}
        className="tab-panel"
        tabIndex={0}
      >
        {children}
      </div>
    </>
  );
}

// ------------------------------------------------------------------- fields

interface FieldProps {
  label: string;
  hint?: string | undefined;
  error?: string | undefined;
  /** Receives the ids that tie the control to its label, hint and error. */
  children: (control: {
    id: string;
    "aria-describedby": string | undefined;
    "aria-invalid": true | undefined;
  }) => ReactNode;
}

export function Field({ label, hint, error, children }: FieldProps) {
  const id = useId();
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(" ");
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>
        {label}
      </label>
      {hint && (
        <span className="field-hint" id={`${id}-hint`}>
          {hint}
        </span>
      )}
      {children({
        id,
        "aria-describedby": described === "" ? undefined : described,
        "aria-invalid": error ? true : undefined,
      })}
      {error && (
        <span className="field-error" id={`${id}-error`}>
          <CircleAlert size={12} aria-hidden />
          {error}
        </span>
      )}
    </div>
  );
}

export function Select({
  children,
  ...rest
}: SelectHTMLAttributes<HTMLSelectElement> & { ref?: Ref<HTMLSelectElement> }) {
  return (
    <span className="select">
      <select className="input" {...rest}>
        {children}
      </select>
      <ChevronDown size={ICON} aria-hidden />
    </span>
  );
}

export function SearchField({
  label,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return (
    <div className="search">
      <Search size={ICON} aria-hidden />
      <input type="search" className="input" aria-label={label} placeholder={label} {...rest} />
    </div>
  );
}

// ------------------------------------------------------- chips and statuses

export function Chip({ icon, children }: { icon?: ReactNode; children: ReactNode }) {
  return (
    <span className="chip">
      {icon}
      <span className="chip-text">{children}</span>
    </span>
  );
}

const STATUSES = {
  waiting: { word: "Waiting", icon: CircleDashed },
  running: { word: "Running", icon: LoaderCircle },
  completed: { word: "Done", icon: CircleCheck },
  approved: { word: "Approved", icon: CircleCheck },
  skipped: { word: "Skipped", icon: CircleSlash },
  unreached: { word: "Not run", icon: CircleSlash },
  failed: { word: "Failed", icon: CircleX },
  pending: { word: "Needs you", icon: Hand },
  paused: { word: "Waiting for approval", icon: Hand },
  rejected: { word: "Rejected", icon: Ban },
  error: { word: "Error", icon: CircleX },
  warning: { word: "Warning", icon: TriangleAlert },
} as const;

/** A word of a newer version, or of a damaged run history, is shown as it is. */
function statusOf(value: string): { word: string; icon: LucideIcon } {
  return own(STATUSES, value) ?? { word: value, icon: CircleDashed };
}

export function statusWord(value: StepStatus): string {
  return statusOf(value).word;
}

/** A state as an icon, a word and a colour; never colour alone. */
export function Status({ value, word }: { value: keyof typeof STATUSES; word?: string | undefined }) {
  const { word: usual, icon: Icon } = statusOf(value);
  return (
    <span className={`status status-${value}`}>
      <Icon size={14} aria-hidden />
      {word ?? usual}
    </span>
  );
}

// ------------------------------------------------------------------ messages

interface NoticeProps {
  title: string;
  /** How to fix it: every problem says so. */
  fix?: string | undefined;
  kind?: "error" | "warning";
  children?: ReactNode;
}

export function Notice({ title, fix, kind = "error", children }: NoticeProps) {
  const Icon = kind === "error" ? CircleAlert : TriangleAlert;
  return (
    <div className={`notice notice-${kind}`}>
      <Icon size={ICON} aria-label={kind === "error" ? "Error" : "Warning"} />
      <div className="notice-body">
        <span className="notice-title">{title}</span>
        {fix && <span>{fix}</span>}
        {children}
      </div>
    </div>
  );
}

export function Problem({ error }: { error: ApiError }) {
  return (
    <div role="alert">
      <Notice title={error.message} fix={error.fix} />
    </div>
  );
}

export function Empty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <p className="muted">{children}</p>
      {action}
    </div>
  );
}

/** A project file. Long paths wrap after a slash, or before the ending, never inside a name. */
export function FilePath({ path, line = null }: { path: string; line?: number | null }) {
  return (
    <span className="mono">
      {path.split("/").map((part, index) => (
        <Fragment key={index}>
          {index > 0 && (
            <>
              /<wbr />
            </>
          )}
          {part.split(/(?=\.\w+\.yaml$)/).map((piece, at) => (
            <Fragment key={at}>
              {at > 0 && <wbr />}
              {piece}
            </Fragment>
          ))}
        </Fragment>
      ))}
      {line !== null && (
        <>
          , <span className="unbroken">line {line}</span>
        </>
      )}
    </span>
  );
}

/** Label and value pairs, for details that are read rather than edited. */
export function Facts({ children }: { children: ReactNode }) {
  return <dl className="facts">{children}</dl>;
}

/** `wide` for a value that needs the whole width, below its label. */
export function Fact(props: { label: string; wide?: boolean; children: ReactNode }) {
  const { label, wide = false, children } = props;
  return (
    <div className={wide ? "fact-wide" : undefined}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
