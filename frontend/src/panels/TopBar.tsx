import {
  ChevronDown,
  CircleAlert,
  CircleCheck,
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
  onProblems: () => void;
  /** The workflow can be drawn, so there are views to choose from. */
  viewable: boolean;
  running: boolean;
  /** Null when the run on screen cannot be stopped from here. */
  onStop: (() => void) | null;
  /** Another button on screen is the next thing to press. */
  quiet: boolean;
  onRun: () => void;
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
  const { creating, outdated, onShortcuts } = props;
  const errors = diagnostics?.filter((d) => d.severity === "error").length ?? 0;
  return (
    <header className="topbar on-beam">
      <div className="topbar-side">
        <Mark />
        {/* With no workflow open there is no other name on the bar. */}
        <h1 className={flow === null ? "wordmark" : "hidden-text"}>Texo Flow Studio</h1>
        {flow !== null && (
          <div className="picker">
            <select
              aria-label="Workflow"
              value={flow}
              onChange={(event) => {
                onFlow(event.target.value);
              }}
            >
              {flows.map(({ name }) => (
                <option key={name} value={name}>
                  {readable(name)}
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
      {flow === null || !viewable ? (
        <span />
      ) : (
        <Segments label="View" options={VIEWS} value={view} onChange={onView} />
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
        {diagnostics && !creating && <LintStatus diagnostics={diagnostics} onClick={onProblems} />}
        {flow !== null && viewable && (
          <Button
            kind={dirty && !quiet && !outdated ? "primary" : "plain"}
            className="topbar-save"
            onClick={onSave}
            disabled={!dirty || saving || outdated}
            aria-keyshortcuts="Control+S"
            title={
              outdated
                ? "The file changed on disk: load its version before saving"
                : "Save (Ctrl+S)"
            }
          >
            {saving ? <LoaderCircle size={ICON} aria-hidden /> : <Save size={ICON} aria-hidden />}
            {saving ? "Saving" : dirty ? "Save" : "Saved"}
          </Button>
        )}
        {flow !== null && !creating && (
          // One button that turns into the other, so it keeps the keyboard focus. While a run
          // starts or stops it only says that it is unavailable: a disabled button loses the focus.
          <Button
            kind={onStop || quiet || dirty ? "plain" : "run"}
            className="topbar-run"
            onClick={onStop ?? (running ? undefined : onRun)}
            aria-disabled={running && !onStop}
            disabled={!running && (dirty || errors > 0 || diagnostics === null)}
            title={
              running
                ? undefined
                : dirty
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
              <Play size={ICON} aria-hidden />
            )}
            {onStop ? "Stop" : running ? "Running" : "Run"}
          </Button>
        )}
      </div>
      <Stitch />
    </header>
  );
}

function LintStatus({ diagnostics, onClick }: { diagnostics: Diagnostic[]; onClick: () => void }) {
  const errors = diagnostics.filter((d) => d.severity === "error").length;
  const kind = errors > 0 ? "error" : diagnostics.length > 0 ? "warning" : "ok";
  const Icon = { error: CircleAlert, warning: TriangleAlert, ok: CircleCheck }[kind];
  const words = {
    error: plural(errors, "error"),
    warning: plural(diagnostics.length, "warning"),
    ok: "Checks passed",
  }[kind];
  return (
    <Button kind="quiet" className={`topbar-checks lint-${kind}`} onClick={onClick}>
      <Icon size={ICON} aria-hidden />
      {words}
    </Button>
  );
}

export function ThemeSwitch() {
  const [theme, setTheme] = useTheme();
  return (
    <Segments<Theme> label="Theme" options={THEMES} value={theme} onChange={setTheme} iconsOnly />
  );
}

/** Topstitching along the edge of the beam, as on indigo denim. */
export function Stitch() {
  return (
    <svg className="stitch" aria-hidden width="100%" height="2">
      <path d="M4 1H10000" />
    </svg>
  );
}

/** Two warp and two weft threads, over and under. */
export function Mark() {
  return (
    <svg className="mark" viewBox="0 0 24 24" aria-hidden>
      <path className="mark-warp" d="M5 2h4v4H5zM5 13h4v9H5zM15 2h4v9h-4zM15 18h4v4h-4z" />
      <path className="mark-weft" d="M2 7h11v4H2zM20 7h2v4h-2zM2 13h2v4H2zM11 13h11v4H11z" />
    </svg>
  );
}
