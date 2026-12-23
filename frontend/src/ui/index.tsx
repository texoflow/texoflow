/** The base components. Every one is shown in both themes on the style guide page. */

import {
  Ban,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  CircleSlash,
  CircleX,
  Hand,
  LoaderCircle,
  Search,
  TriangleAlert,
} from "lucide-react";
import {
  type ButtonHTMLAttributes,
  Fragment,
  type InputHTMLAttributes,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
  type SelectHTMLAttributes,
  useId,
  useRef,
} from "react";

import type { ApiError } from "../lib/api";
import type { StepStatus } from "../lib/types";
import { dye } from "../theme/tokens";

export const ICON = 16;

// ------------------------------------------------------------------ buttons

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** "run" is only for the button that starts a run. */
  kind?: "plain" | "primary" | "quiet" | "run";
  ref?: Ref<HTMLButtonElement>;
}

export function Button({ kind = "plain", className = "", ...rest }: ButtonProps) {
  return <button type="button" className={`button button-${kind} ${className}`} {...rest} />;
}

/** A button that shows only an icon. `label` names it for everyone who cannot see the icon. */
export function IconButton({ label, ...rest }: ButtonProps & { label: string }) {
  return <Button kind="quiet" className="button-icon" aria-label={label} title={label} {...rest} />;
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
}

/** One choice out of a few. Built on radio buttons, so arrow keys work without extra code. */
export function Segments<T extends string>(props: SegmentsProps<T>) {
  const { label, options, value, onChange, iconsOnly = false } = props;
  const name = useId();
  return (
    <fieldset className="segments">
      <legend className="hidden-text">{label}</legend>
      {options.map((option) => (
        <label
          key={option.value}
          className={iconsOnly ? "segment segment-icon" : "segment"}
          title={iconsOnly ? option.label : undefined}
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
          <span className={iconsOnly ? "hidden-text" : undefined}>{option.label}</span>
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

export function statusWord(value: StepStatus): string {
  return STATUSES[value].word;
}

/** A state as an icon, a word and a colour; never colour alone. */
export function Status({ value, word }: { value: keyof typeof STATUSES; word?: string }) {
  const { word: usual, icon: Icon } = STATUSES[value];
  return (
    <span className={`status status-${value}`}>
      <Icon size={14} aria-hidden />
      {word ?? usual}
    </span>
  );
}

/** Two letters on the agent's thread colour. The name is always next to it. */
export function Monogram({ name, color }: { name: string; color: string | undefined }) {
  const words = name.split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? words.slice(0, 2).map((w) => w.charAt(0)) : [name.slice(0, 2)];
  return (
    <span
      className="monogram"
      aria-hidden
      style={{ "--dye": color ? dye(color) : "var(--ink-muted)" } as React.CSSProperties}
    >
      {letters.map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join("")}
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

/** A project file. Long paths wrap after a slash, never inside a name. */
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
          {part}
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

export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
