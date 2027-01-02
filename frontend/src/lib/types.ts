/** What the Studio API returns (src/texoflow/studio). */

export type NodeType =
  | "agent"
  | "router"
  | "parallel"
  | "merge"
  | "loop"
  | "llm"
  | "tool"
  | "http"
  | "branch"
  | "map"
  | "transform"
  | "human_approval"
  | "input"
  | "output";

export type Json = string | number | boolean | null | Json[] | { [key: string]: Json };

export interface FieldSpec {
  type?: "string" | "number" | "integer" | "boolean" | "array" | "object" | "any";
  description?: string;
  enum?: (string | number | boolean | null)[];
  required?: boolean;
  default?: Json;
  trust?: "trusted" | "untrusted";
  sensitivity?: "public" | "private";
  from?: string;
}

/** A step as written in the file. Settings differ by type, so they are read by name. */
export interface NodeSpec {
  type: NodeType;
  description?: string;
  [setting: string]: Json | undefined;
}

export type Edge = [string, string];

export interface Limits {
  max_steps?: number;
  max_cost_usd?: number;
  timeout_s?: number;
}

export interface Permissions {
  network?: string[];
  private_network?: boolean;
  files?: { read?: string[]; write?: string[] };
  secrets?: string[];
}

export interface FlowSpec {
  name: string;
  description?: string;
  inputs?: Record<string, FieldSpec>;
  outputs?: Record<string, FieldSpec>;
  nodes: Record<string, NodeSpec>;
  edges?: Edge[];
  limits?: Limits;
  permissions?: Permissions;
}

export interface Diagnostic {
  message: string;
  fix: string;
  severity: "error" | "warning";
  code: string;
  file: string | null;
  line: number | null;
  node: string | null;
}

interface Determinism {
  /** 0 to 100: how much of the workflow gives the same result for the same input. */
  score: number;
  fixed: number;
  bounded: number;
  agentic: number;
}

export interface Flow {
  name: string;
  file: string;
  revision: string;
  spec: FlowSpec | null;
  layout: { positions: Record<string, { x: number; y: number }> };
  diagnostics: Diagnostic[];
  determinism: Determinism | null;
}

/** What the server finds in a workflow that is not saved yet. */
export interface Check {
  diagnostics: Diagnostic[];
  determinism: Determinism | null;
}

export interface FlowEntry {
  name: string;
  description: string;
  steps: number;
  problem: string | null;
}

export interface AgentSpec {
  id: string;
  name: string;
  description: string;
  task: string;
  instructions?: string;
  model: string;
  tools?: string[];
  delegates?: string[];
  skills?: string[];
  input_schema?: Record<string, FieldSpec>;
  output_schema?: Record<string, FieldSpec>;
  limits?: Limits;
  permissions?: Permissions;
  color?: string;
  icon?: string;
}

export interface Agent {
  id: string;
  file: string;
  revision: string;
  spec: AgentSpec | null;
  used_in: string[];
  diagnostics: Diagnostic[];
}

export interface Template {
  name: string;
  title: string;
  description: string;
  flow: string;
  /** Enough of its workflow to draw it before it is in the project. */
  nodes: Record<string, NodeSpec>;
  edges: Edge[];
  /** The thread colour of each of its agents. */
  colors: Record<string, string>;
  /** The icons its agents' files name; the others get one that fits their name. */
  icons: Record<string, string>;
}

/** The offline wizard (src/texoflow/advisor). */
export interface Question {
  id: string;
  text: string;
  options: { value: string; label: string }[];
}

export interface Advice {
  pattern: string;
  template: string;
  why: string[];
  next: string[];
}

export interface Tool {
  name: string;
  description: string;
  /** The MCP server it belongs to, or null for a Python function of the project. */
  server: string | null;
  untrusted: boolean;
  reads_private: boolean;
  outbound: boolean;
}

export interface Server {
  name: string;
  /** What it is, such as "npx, a program on this computer". */
  what: string;
  state: "trusted" | "not trusted" | "cannot start";
  why: string;
  fix: string;
  /** What to type to look at it and decide. Null when that would not help. */
  command: string | null;
}

export interface Project {
  name: string;
  folder: string;
  version: string;
  models: { alias: string; target: string }[];
  tools: Tool[];
  /** The MCP servers, and whether they could be used on this computer. */
  servers: Server[];
  /** The folders of instructions that agents can be given. */
  skills: { name: string; description: string; problem: string | null }[];
  /** The SDKs a workflow can be exported for. */
  export_targets: { name: string; title: string }[];
  diagnostics: Diagnostic[];
}

/** A workflow as a Python file, before it is written. */
export interface ExportedFile {
  path: string;
  text: string;
  /** Identifies the text: only the version that was shown is written. */
  revision: string;
  /** What Texo Flow does for a run and the file does not. */
  losses: { code: string; title: string; detail: string }[];
  commands: string[];
  /** The environment variables it reads keys from. */
  environment: { name: string; purpose: string }[];
  /** An earlier export is there, and would be replaced. */
  replaces: boolean;
}

export interface ExportPreview {
  /** The SDK it is for. Null when the workflow cannot be read. */
  target: string | null;
  /** Null when this workflow cannot be exported; the problems say why. */
  file: ExportedFile | null;
  problems: Diagnostic[];
}

/** One answer from "Try it". */
export interface Trial {
  output: Json;
  steps: number;
  cost_usd: number;
  seconds: number;
  tool_calls: { name: string; ok: boolean }[];
  /** What the agent's permissions refused, one line each. */
  blocked: string[];
  untrusted: boolean;
}

/** Agent fields drafted by a model, for the person to review. */
export interface AgentDraft {
  draft: Pick<AgentSpec, "name" | "description" | "task" | "instructions" | "model" | "tools" | "color">;
  left_out: string[];
  cost_usd: number;
}

export type RunStatus = "running" | "completed" | "paused" | "failed" | "rejected";
/**
 * Some are ours: "waiting" and "unreached" are steps without a result, before and after the run
 * ended; "approved" and "rejected" are finished approvals.
 */
export type StepStatus =
  | "waiting"
  | "running"
  | "completed"
  | "skipped"
  | "failed"
  | "pending"
  | "unreached"
  | "approved"
  | "rejected";

interface RunSummary {
  run_id: string;
  flow: string;
  status: RunStatus;
  cost_usd: number;
  started: number;
  updated: number;
}

export interface RunEntry extends RunSummary {
  /** It waits for an answer, but the workflow has changed since, so none can continue it. */
  stale: boolean;
}

export interface RunNode {
  node_id: string;
  status: "completed" | "skipped" | "failed" | "pending";
  output: Json;
  cost_usd: number;
  duration_s: number;
  error: string | null;
  meta: Record<string, Json>;
}

export interface Pending {
  node: string;
  message: string;
  value: Json;
  /** The value as written by the server: a browser rounds large whole numbers. */
  text: string;
  /** Proves which value was on screen when the answer was given. */
  seal: string;
}

export interface Run extends RunSummary {
  inputs: Record<string, Json>;
  outputs: Record<string, Json>;
  error: string | null;
  active: boolean;
  /** Steps working right now: a result is only saved once its step ends. */
  working: string[];
  nodes: Record<string, RunNode>;
  pending: Pending[];
}

export type StudioEvent =
  | {
      type: "files";
      flows: string[];
      agents: string[];
      config: boolean;
      prompts: boolean;
    }
  | { type: "run"; kind: string; run_id: string; node: string | null };
