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

export interface Flow {
  name: string;
  file: string;
  revision: string;
  spec: FlowSpec | null;
  layout: { positions: Record<string, { x: number; y: number }> };
  diagnostics: Diagnostic[];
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
  output_schema?: Record<string, FieldSpec>;
  limits?: Limits;
  permissions?: Permissions;
  color?: string;
}

export interface Agent {
  id: string;
  file: string;
  spec: AgentSpec | null;
  used_in: string[];
  diagnostics: Diagnostic[];
}

export interface Template {
  name: string;
  title: string;
  description: string;
  flow: string;
}

export interface Project {
  name: string;
  folder: string;
  version: string;
  models: { alias: string; target: string }[];
  diagnostics: Diagnostic[];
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

export interface RunEntry {
  run_id: string;
  flow: string;
  status: RunStatus;
  cost_usd: number;
  started: number;
  updated: number;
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
  /** Proves which value was on screen when the answer was given. */
  seal: string;
}

export interface Run extends RunEntry {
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
