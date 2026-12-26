/** The bar on top: which workflow is open, how it is shown, its problems, and Save and Run. */

import {
  ChevronDown,
  CircleAlert,
  CircleCheck,
  CircleDashed,
  FileCode,
  Keyboard,
  ListTree,
  LoaderCircle,
  Monitor,
  Moon,
  Play,
  Plus,
  Save,
  Square,
  Sun,
  TriangleAlert,
  Workflow,
} from "lucide-react";

import { plural } from "../lib/format";
import { readable } from "../lib/graph";
import { type Theme, useTheme } from "../lib/theme";
import type { Diagnostic, FlowEntry } from "../lib/types";
import { Button, ICON, IconButton, Segments } from "../ui";

export type View = "canvas" | "outline";

const VIEWS = [
  {
    value: "canvas" as const,
    label: "Canvas",
    icon: <Workflow size={ICON} aria-hidden />,
  },
  {
    value: "outline" as const,
    label: "Outline",
    icon: <ListTree size={ICON} aria-hidden />,
  },
];
const THEMES = [
  {
    value: "light" as const,
    label: "Light theme",
    icon: <Sun size={ICON} aria-hidden />,
  },
  {
    value: "dark" as const,
    label: "Dark theme",
    icon: <Moon size={ICON} aria-hidden />,
  },
  {
    value: "system" as const,
    label: "Same as system",
    icon: <Monitor size={ICON} aria-hidden />,
  },
];

interface TopBarProps {
  flows: FlowEntry[];
  flow: string | null;
  onFlow: (name: string) => void;
  view: View;
  onView: (view: View) => void;
  /** null until the workflow has loaded. */
  diagnostics: Diagnostic[] | null;
  /** The last change is still being checked. */
  checking: boolean;
  /** It could not be checked. */
  unchecked: boolean;
  /** Settings whose text cannot be used yet. They are errors too, and stop a save. */
  unfinished: number;
  onProblems: () => void;
  /** The workflow can be drawn, so there are views to choose from. */
  viewable: boolean;
  running: boolean;
  /** Null when the run on screen cannot be stopped from here. */
  onStop: (() => void) | null;
  /** Another button on screen is the next thing to press. */
  quiet: boolean;
  /** Nothing but the start of a workflow yet: running it is possible, but not what comes next. */
  empty: boolean;
  onRun: () => void;
  onExport: () => void;
  /** There are changes on screen that are not in the file yet. */
  dirty: boolean;
  saving: boolean;
  onSave: () => void;
  /** A new workflow is being named: nothing here can be run or saved yet. */
  creating: boolean;
  /** The file changed on disk under unsaved changes: saving is refused. */
  outdated: boolean;
  onNewFlow: () => void;
  onShortcuts: () => void;
}

export function TopBar(props: TopBarProps) {
  const { flows, flow, onFlow, view, onView, diagnostics, onProblems } = props;
  const { viewable, running, onStop, quiet, onRun, dirty, saving, onSave, onNewFlow } = props;
  const { onExport, creating, outdated, onShortcuts, checking, unchecked, unfinished, empty } = props;
  const errors = unfinished + (diagnostics?.filter((d) => d.severity === "error").length ?? 0);
  const unsaved = dirty || unfinished > 0;
  return (
    <header className="topbar">
      <div className="topbar-side">
        <Mark />
        {/* With no workflow open there is no other name on the bar. */}
        <h1 className={flow === null ? "wordmark" : "hidden-text"}>Texo Flow Studio</h1>
        {flow !== null && (
          <div className="picker">
            <select
              aria-label="Workflow"
              value={creating ? "" : flow}
              onChange={(event) => {
                onFlow(event.target.value);
              }}
            >
              {creating && (
                <option value="" hidden>
                  New workflow
                </option>
              )}
              {!flows.some(({ name }) => name === flow) && (
                <option value={flow}>{readable(flow)}</option> // its file is gone
              )}
              {flows.map(({ name, problem }) => (
                <option key={name} value={name}>
                  {problem === null ? readable(name) : `${readable(name)} (has a problem)`}
                </option>
              ))}
            </select>
            <ChevronDown size={ICON} aria-hidden />
          </div>
        )}
        {flows.length > 0 && (
          <IconButton label="New workflow" onClick={onNewFlow}>
            <Plus size={ICON} aria-hidden />
          </IconButton>
        )}
      </div>
      {flow === null || creating ? (
        <span />
      ) : (
        <Segments
          label="View"
          options={VIEWS}
          value={view}
          onChange={onView}
          disabled={!viewable}
        />
      )}
      <div className="topbar-side">
        <IconButton
          label="Keyboard shortcuts"
          aria-keyshortcuts="Control+/"
          onClick={onShortcuts}
        >
          <Keyboard size={ICON} aria-hidden />
        </IconButton>
        <ThemeSwitch />
        {/* What is about this workflow stands apart from what is about the Studio. */}
        {diagnostics && !creating && (
          <LintStatus
            errors={errors}
            warnings={diagnostics.length + unfinished - errors}
            checking={checking}
            unchecked={unchecked}
            onClick={onProblems}
          />
        )}
        {flow !== null && !creating && (
          <IconButton
            label="Export as Python"
            onClick={onExport}
            disabled={unsaved || errors > 0 || diagnostics === null}
            title={
              unsaved
                ? "Save your changes first: the saved file is exported"
                : errors > 0
                  ? "Fix the errors before exporting"
                  : "Export as Python"
            }
          >
            <FileCode size={ICON} aria-hidden />
          </IconButton>
        )}
        {flow !== null && !creating && (
          <Button
            kind={dirty && !quiet && !outdated && unfinished === 0 ? "primary" : "plain"}
            className="topbar-save"
            onClick={onSave}
            disabled={!dirty || saving || outdated || unfinished > 0}
            aria-keyshortcuts="Control+S"
            title={
              outdated
                ? "The file changed on disk: load its version before saving"
                : unfinished > 0
                  ? "Fix the setting marked in red before saving"
                  : "Save (Ctrl+S)"
            }
          >
            {saving ? <LoaderCircle size={ICON} aria-hidden /> : <Save size={ICON} aria-hidden />}
            <span className="roomy">{saving ? "Saving" : unsaved ? "Save" : "Saved"}</span>
          </Button>
        )}
        {flow !== null && !creating && (
          // One button that turns into the other, so it keeps the keyboard focus. While a run
          // starts or stops it only says that it is unavailable: a disabled button loses the focus.
          <Button
            kind={onStop || quiet || unsaved || empty ? "plain" : "run"}
            className="topbar-run"
            onClick={onStop ?? (running ? undefined : onRun)}
            aria-disabled={running && !onStop}
            disabled={!running && (unsaved || errors > 0 || diagnostics === null)}
            title={
              running
                ? undefined
                : unsaved
                ? "Save your changes first: a run uses the saved file"
                : errors > 0
                  ? "Fix the errors before running"
                  : undefined
            }
          >
            {onStop ? (
              <Square size={12} aria-hidden />
            ) : running ? (
              <LoaderCircle size={ICON} aria-hidden />
            ) : (
              <Play size={ICON} className="run-mark" aria-hidden />
            )}
            {onStop ? "Stop" : running ? "Running" : "Run"}
          </Button>
        )}
      </div>
    </header>
  );
}

interface LintStatusProps {
  errors: number;
  warnings: number;
  checking: boolean;
  unchecked: boolean;
  onClick: () => void;
}

function LintStatus({ errors, warnings, checking, unchecked, onClick }: LintStatusProps) {
  // "Passed" is only said of what is on the screen.
  const passed = checking ? "checking" : unchecked ? "unknown" : "ok";
  const kind = errors > 0 ? "error" : warnings > 0 ? "warning" : passed;
  const Icon = {
    error: CircleAlert,
    warning: TriangleAlert,
    checking: LoaderCircle,
    unknown: CircleDashed,
    ok: CircleCheck,
  }[kind];
  const words = {
    error: plural(errors, "error"),
    warning: plural(warnings, "warning"),
    checking: "Checking",
    unknown: "Not checked",
    ok: "Checks passed",
  }[kind];
  return (
    <Button kind="quiet" className={`topbar-checks lint-${kind}`} title={kind === "unknown" ? "The Studio could not check the last change" : words} onClick={onClick}>
      <Icon size={ICON} aria-hidden />
      <span className="roomy">{words}</span>
    </Button>
  );
}

export function ThemeSwitch() {
  const [theme, setTheme] = useTheme();
  return (
    <Segments<Theme> label="Theme" options={THEMES} value={theme} onChange={setTheme} iconsOnly />
  );
}

/** Two warp and two weft threads, over and under: texo is "I weave". */
export function Mark() {
  return (
    <svg className="mark" viewBox="0 0 32 32" aria-hidden>
      <rect className="mark-tile" width="32" height="32" rx="9.5" />
      <path className="mark-warp" d="M9.5 6.5h4v4.5h-4zM9.5 16.5h4v9h-4zM18.5 6.5h4v9h-4zM18.5 21h4v4.5h-4z" />
      <path className="mark-weft" d="M6.5 11.75h10.75v4H6.5zM23.25 11.75h2.25v4h-2.25zM6.5 16.25h2.25v4H6.5zM14.75 16.25H25.5v4H14.75z" />
    </svg>
  );
}
