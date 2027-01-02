/**
 * Reading the JSON Schema the server publishes for flow and agent files (`/api/schema/{kind}`),
 * so the forms follow the same models as `texo lint` and `run()`.
 */

import { readable } from "./graph";
import { TOO_LARGE } from "./numbers";
import { own } from "./own";
import type { Json } from "./types";

export interface Schema {
  type?: string;
  anyOf?: Schema[];
  $ref?: string;
  $defs?: Record<string, Schema>;
  properties?: Record<string, Schema>;
  required?: string[];
  additionalProperties?: Schema | boolean;
  items?: Schema;
  enum?: Json[];
  const?: Json;
  default?: Json;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  maxLength?: number;
  description?: string;
}

/** Follows `$ref` into `$defs`. */
export function resolve(schema: Schema, root: Schema): Schema {
  if (schema.$ref) {
    const name = schema.$ref.split("/").pop() ?? "";
    return resolve(root.$defs?.[name] ?? {}, root);
  }
  return schema;
}

/** `X | None` in the models: the schema of X, and whether the value may be left out. */
export function unwrap(schema: Schema, root: Schema): { schema: Schema; optional: boolean } {
  const branches = schema.anyOf;
  if (branches) {
    const real = branches.filter((branch) => branch.type !== "null");
    if (real.length === 1 && real[0] && real.length < branches.length) {
      return { schema: resolve(real[0], root), optional: true };
    }
  }
  return { schema: resolve(schema, root), optional: false };
}

/** The node types, each with its own schema, from the flow schema. */
export function nodeSchemas(flow: Schema): Map<string, Schema> {
  const found = new Map<string, Schema>();
  for (const definition of Object.values(flow.$defs ?? {})) {
    const kind = definition.properties?.type?.const;
    if (typeof kind === "string") {
      found.set(kind, definition);
    }
  }
  return found;
}

export type Control =
  | "hidden"
  | "text"
  | "long"
  | "model"
  | "number"
  | "switch"
  | "choice"
  | "names"
  | "lines"
  | "group"
  | "fields"
  | "value"
  | "json";

/** Text people write at length: prompts, tasks, instructions and messages. */
const LONG = new Set([
  "prompt",
  "system",
  "task",
  "instructions",
  "message",
  "template",
  "description",
]);
const MODELS = new Set(["model", "fallback_model"]);
/** Values that may be a reference like `$classify.category`. */
const VALUES = new Set(["input", "body", "query", "set"]);

/** Which control edits a setting. `choices` names the lists of known values there are. */
export function controlOf(key: string, schema: Schema, root: Schema, choices: Set<string>): Control {
  if (schema.const !== undefined) {
    return "hidden";
  }
  if (schema.enum) {
    return "choice";
  }
  switch (schema.type) {
    case "string":
      return MODELS.has(key) ? "model" : LONG.has(key) ? "long" : "text";
    case "integer":
    case "number":
      return "number";
    case "boolean":
      return "switch";
    case "array":
      if (schema.items?.type === "string" && !schema.items.enum) {
        return choices.has(key) ? "names" : "lines";
      }
      return "json";
    case "object": {
      if (schema.properties) {
        return "group";
      }
      const each = schema.additionalProperties;
      if (typeof each === "object" && resolve(each, root).properties?.enum) {
        return "fields"; // a map of field types, like output_schema
      }
      return "json";
    }
    default:
      return VALUES.has(key) ? "value" : "json";
  }
}

const LABELS: Record<string, string> = {
  max_rounds: "Most rounds",
  max_items: "Most items",
  max_steps: "Most steps",
  max_cost_usd: "Most cost (US dollars)",
  max_delegations: "Most hand-offs",
  max_bytes: "Largest answer (bytes)",
  on_reject: "If rejected",
  output_schema: "Answer fields",
  input_schema: "Input fields",
  fallback_model: "Backup model",
  timeout_s: "Time limit (seconds)",
  backoff_s: "Wait between tries (seconds)",
  over: "For each item in",
  until: "Stop when",
  system: "System prompt",
  color: "Colour",
  url: "Address",
  private_network: "Allow addresses on this network",
  network: "Hosts it may reach",
  read: "Files it may read",
  write: "Files it may write",
  secrets: "Keys it may use",
};

export function labelOf(key: string): string {
  return own(LABELS, key) ?? readable(key);
}

const HINTS: Record<string, string> = {
  input: "What this step gets: a value like $classify.category, plain text, or JSON.",
  prompt: "What the model should do. Use {{ field }} to place a field of the input.",
  task: "What the agent must produce each time it runs.",
  instructions: "The agent's system prompt, or a file such as prompts/writer.md.",
  message: "Shown to the person who approves.",
  description: "One sentence, shown on the card. Routers read it to choose an agent.",
  tools: "Only tools listed in texo.toml can be chosen.",
  skills: "Instructions in .agents/skills that the agent loads when its work calls for them.",
  network: "One host per line, like api.example.com or *.example.com.",
  read: "One pattern per line, like data/*.md.",
  write: "One pattern per line, like out/**.",
  secrets: "Names of keys stored with texo secrets set.",
  over: "A list from an earlier step or the inputs, like $inputs.tickets.",
  until: "A condition checked after each round, like $critic.approved. Empty: every round runs.",
  temperature: "0 gives the same answer for the same input wherever the model allows it.",
};

export function hintOf(key: string): string | undefined {
  return own(HINTS, key);
}

/** The numbers a setting accepts, for the form and its error message. */
function boundsOf(schema: Schema): { min?: number; max?: number; above?: number } {
  return {
    ...(schema.minimum === undefined ? {} : { min: schema.minimum }),
    ...(schema.maximum === undefined ? {} : { max: schema.maximum }),
    ...(schema.exclusiveMinimum === undefined ? {} : { above: schema.exclusiveMinimum }),
  };
}

/** What is wrong with a number for this setting, if anything. */
export function numberProblem(value: number, schema: Schema): string | undefined {
  const { min, max, above } = boundsOf(schema);
  if (!Number.isFinite(value)) {
    return "Enter a number.";
  }
  if (schema.type === "integer" && !Number.isInteger(value)) {
    return "Enter a whole number.";
  }
  if (Number.isInteger(value) && !Number.isSafeInteger(value)) {
    return TOO_LARGE;
  }
  if (above !== undefined && value <= above) {
    return `Enter a number above ${String(above)}.`;
  }
  if (min !== undefined && value < min) {
    return `Enter ${String(min)} or more.`;
  }
  if (max !== undefined && value > max) {
    return `Enter ${String(max)} or less.`;
  }
  return undefined;
}
