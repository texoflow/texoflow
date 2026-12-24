/** The style guide (/styleguide): every token and base component in both themes. */

import "../canvas/canvas.css";
import "../panels/panels.css";
import "./styleguide.css";

import { Cpu, Play, Plus, Settings } from "lucide-react";
import { type CSSProperties, useState } from "react";

import { Grid } from "../canvas/Grid";
import { Thread } from "../canvas/Thread";
import type { EdgeState } from "../lib/graph";
import type { Agent, AgentSpec, NodeSpec, RunStatus, StepStatus } from "../lib/types";
import { AGENT_GLYPHS } from "../nodes/glyphs";
import { KIND_LIST } from "../nodes/kinds";
import { StepCard } from "../nodes/StepCard";
import { AgentTile, KindIcon } from "../nodes/Tile";
import { Mark, ThemeSwitch } from "../panels/TopBar";
import { THREADS } from "../theme/tokens";
import {
  Button,
  Chip,
  Empty,
  Fact,
  Facts,
  Field,
  ICON,
  IconButton,
  Notice,
  SearchField,
  Segments,
  Select,
  Status,
  Tabs,
} from "../ui";

const COLOURS = [
  "ground",
  "canvas",
  "grid",
  "track",
  "surface",
  "surface-quiet",
  "surface-hover",
  "raised",
  "line",
  "line-mid",
  "line-strong",
  "ink",
  "ink-muted",
  "indigo",
  "indigo-soft",
  "action",
  "action-strong",
  "on-action",
  "saffron",
  "saffron-text",
  "saffron-soft",
  "madder",
  "madder-soft",
  "weld",
  "run",
  "live",
  "live-deep",
  "live-line",
];
const SIZES = ["28", "20", "16", "14", "12"];
const STEP_STATES: StepStatus[] = [
  "waiting",
  "running",
  "completed",
  "pending",
  "skipped",
  "failed",
  "unreached",
];
const RUN_STATES: RunStatus[] = ["paused", "rejected"];
const THREAD_STATES: [EdgeState, string][] = [
  ["still", "No run: the source agent's colour"],
  ["waiting", "Waiting"],
  ["live", "The next step is running"],
  ["done", "Finished"],
];

function agent(id: string, name: string, description: string, more: Partial<AgentSpec>): Agent {
  const spec = { id, name, description, task: "", model: "fast", ...more };
  return { id, file: "", revision: "", spec, used_in: [], diagnostics: [] };
}

const AGENTS = new Map(
  [
    agent("billing", "Billing agent", "Answers questions about charges, refunds and invoices.", {
      color: "teal",
    }),
    agent("tech", "Tech agent", "Finds the likely cause of a bug and the next step to try.", {
      color: "plum",
      model: "smart",
      tools: ["search_docs", "read_file"],
    }),
  ].map((a) => [a.id, a]),
);
const NODES: [string, NodeSpec, StepStatus | undefined][] = [
  ["tech", { type: "agent", agent: "tech" }, undefined],
  ["route", { type: "router", agents: ["billing", "tech"] }, undefined],
  ["billing", { type: "agent", agent: "billing" }, "running"],
  ["approve", { type: "human_approval", message: "Send this reply?" }, "pending"],
  ["classify", { type: "llm", model: "fast" }, undefined],
  [
    "improve",
    {
      type: "loop",
      max_rounds: 3,
      nodes: { tech: { type: "agent", agent: "tech" }, billing: { type: "agent", agent: "billing" } },
    },
    undefined,
  ],
  ["merge", { type: "merge" }, "completed"],
  ["look_up", { type: "tool", tool: "tools.stock:look_up" }, undefined],
];

/** Every base component in light and dark, side by side. */
export function Styleguide() {
  return (
    <main className="guide">
      <header>
        <Mark />
        <h1>Style guide</h1>
        <ThemeSwitch />
      </header>
      <div className="guide-pair">
        {(["light", "dark"] as const).map((theme) => (
          <div key={theme} className="guide-side themed" data-theme={theme}>
            <Foundations theme={theme} />
            <Controls theme={theme} />
            <Pieces />
          </div>
        ))}
      </div>
    </main>
  );
}

function Foundations({ theme }: { theme: "light" | "dark" }) {
  return (
    <>
      <section>
        <h2>{theme === "light" ? "Light" : "Dark"}</h2>
        <div className="swatches">
          {COLOURS.map((name) => (
            <Swatch key={name} name={name} />
          ))}
        </div>
      </section>
      <section>
        <h2>Agents and steps</h2>
        <div className="guide-surface">
        <p className="muted">One icon for each kind of work, in any of eight colour pairs.</p>
        <div className="guide-row">
          {AGENT_GLYPHS.map((icon, index) => (
            <span key={icon} className="guide-tile">
              <AgentTile
                agent={{ name: icon, icon, color: THREADS[index % THREADS.length] }}
                size={48}
              />
              {icon}
            </span>
          ))}
        </div>
        <h3>At work</h3>
        <div className="guide-row">
          {THREADS.map((color, index) => (
            <AgentTile
              key={color}
              agent={{ name: color, icon: AGENT_GLYPHS[index * 3] ?? "spool", color }}
              size={40}
              working
            />
          ))}
        </div>
        <h3>Other steps</h3>
        <div className="guide-row">
          {KIND_LIST.filter(([type]) => type !== "agent").map(([type, { label }]) => (
            <span key={type} className="guide-tile">
              <KindIcon type={type} size={48} />
              {label}
            </span>
          ))}
        </div>
        </div>
      </section>
      <section>
        <h2>Type</h2>
        {SIZES.map((size) => (
          <p key={size} style={{ fontSize: `var(--text-${size})` }}>
            Threads become workflows, {size} px
          </p>
        ))}
        <p className="guide-row">
          {["regular", "medium", "strong"].map((weight) => (
            <span key={weight} style={{ fontWeight: `var(--weight-${weight})` }}>
              Weight {weight}
            </span>
          ))}
        </p>
        <p className="mono">classify: {"{type: llm, model: fast}"} $0.0042</p>
      </section>
    </>
  );
}

function Controls({ theme }: { theme: "light" | "dark" }) {
  const [view, setView] = useState("canvas");
  const [tab, setTab] = useState("agents");
  return (
    <>
      <section>
        <h2>Buttons and switches</h2>
        <div className="guide-row">
          <Button kind="run">
            <Play size={ICON} className="run-mark" aria-hidden />
            Run
          </Button>
          <Button kind="primary">Approve</Button>
          <Button>Reject</Button>
          <Button kind="quiet">Cancel</Button>
          <IconButton label="Settings">
            <Settings size={ICON} aria-hidden />
          </IconButton>
          <Button kind="primary" disabled>
            Run
          </Button>
          <Button disabled>
            <Plus size={ICON} aria-hidden />
            Add
          </Button>
        </div>
        <div className="guide-row">
          <Segments
            label="View"
            options={[
              { value: "canvas", label: "Canvas" },
              { value: "outline", label: "Outline" },
            ]}
            value={view}
            onChange={setView}
          />
        </div>
      </section>
      <section>
        <h2>Keyboard focus</h2>
        <div className="guide-row guide-focus">
          <Button>Reject</Button>
          <IconButton label="Settings, focused">
            <Settings size={ICON} aria-hidden />
          </IconButton>
          <SearchField label="Search, focused" />
        </div>
      </section>
      <section>
        <h2>Fields</h2>
        <div className="guide-surface">
          <Field label="Name" hint="Shown on the canvas and in the library.">
            {(ids) => <input {...ids} className="input" defaultValue="Billing agent" />}
          </Field>
          <Field label="Ticket" error="Fill this in to run the workflow.">
            {(ids) => <textarea {...ids} className="input" rows={2} />}
          </Field>
          <Field label="Model">
            {(ids) => (
              <Select {...ids}>
                <option>fast</option>
                <option>smart</option>
              </Select>
            )}
          </Field>
          <label className="check">
            <input type="checkbox" defaultChecked />
            Urgent
          </label>
          <SearchField label="Search agents" />
        </div>
      </section>
      <section>
        <h2>Tabs, details and empty states</h2>
        <div className="guide-surface">
          <Tabs
            label={`Sample, ${theme}`}
            tabs={[
              { value: "agents", label: "Details" },
              { value: "steps", label: "Empty" },
            ]}
            value={tab}
            onChange={setTab}
          >
            {tab === "agents" ? (
              <Facts>
                <Fact label="Model">
                  <span className="mono">fast</span>
                </Fact>
                <Fact label="Tools">
                  <span className="chips">
                    <Chip>search_docs</Chip>
                    <Chip>read_file</Chip>
                  </span>
                </Fact>
              </Facts>
            ) : (
              <Empty action={<Button>See templates</Button>}>
                No agents yet. Start from a template.
              </Empty>
            )}
          </Tabs>
        </div>
      </section>
    </>
  );
}

function Pieces() {
  return (
    <>
      <section>
        <h2>Statuses and chips</h2>
        <div className="guide-surface">
          <div className="guide-row">
            {[...STEP_STATES, ...RUN_STATES, "error" as const, "warning" as const].map((status) => (
              <Status key={status} value={status} />
            ))}
          </div>
          <div className="guide-row">
            <Chip icon={<Cpu size={12} aria-hidden />}>fast</Chip>
            <Chip icon={<Cpu size={12} aria-hidden />}>smart</Chip>
          </div>
        </div>
      </section>
      <section>
        <h2>Messages</h2>
        <Notice title="No OpenAI key found." fix="Run texo secrets set openai in your terminal." />
        <Notice
          kind="warning"
          title="This flow accepts the risk of sending private data."
          fix="Add an approval before the web request to remove the risk."
        />
      </section>
      <section>
        <h2>Steps on the canvas</h2>
        <div className="guide-canvas">
          <Grid />
          {NODES.map(([id, node, status]) => (
            <StepCard
              key={id}
              id={id}
              node={node}
              agents={AGENTS}
              status={status}
              selected={id === "tech"}
              problem={id === "look_up" ? "error" : id === "classify" ? "warning" : undefined}
            />
          ))}
        </div>
      </section>
      <section>
        <h2>Threads</h2>
        <svg className="guide-threads" role="img" aria-label="The four states of a thread">
          {THREAD_STATES.map(([state, words], index) => (
            <g key={state} transform={`translate(0 ${String(index * 32 + 6)})`}>
              <Thread
                path="M8 4H78a8 8 0 0 1 8 8a8 8 0 0 0 8 8H172"
                ends={[
                  { x: 8, y: 4 },
                  { x: 172, y: 20 },
                ]}
                color="teal"
                state={state}
              />
              <text x="192" y="24">
                {words}
              </text>
            </g>
          ))}
        </svg>
      </section>
    </>
  );
}

function Swatch({ name }: { name: string }) {
  return (
    <div className="swatch">
      <span style={{ "--dye": `var(--${name})` } as CSSProperties} />
      <span>{name}</span>
    </div>
  );
}
