/** The kinds of step, in words, and the families they come in. */

import type { NodeType } from "../lib/types";

/** How predictable a step is (SPEC "Three node types, clearly marked"). */
export type Family = "agent" | "model" | "fixed" | "person";

export const FAMILIES: Record<Family, { label: string; blurb: string }> = {
  agent: {
    label: "Agent steps",
    blurb: "A model works in steps and chooses tools, within its limits.",
  },
  model: {
    label: "One model call",
    blurb: "The answer is checked against the fields you set.",
  },
  fixed: {
    label: "Fixed steps",
    blurb: "The same input always gives the same result.",
  },
  person: {
    label: "People",
    blurb: "Nothing continues until somebody answers.",
  },
};

interface Kind {
  label: string;
  blurb: string;
  family: Family;
}

export const KINDS: Record<NodeType, Kind> = {
  agent: {
    label: "Agent",
    blurb: "Runs an agent from the library.",
    family: "agent",
  },
  router: {
    label: "Router",
    blurb: "Picks one agent by rules, or by reading their descriptions.",
    family: "agent",
  },
  llm: {
    label: "Model call",
    blurb: "Asks a model once, for text or for set fields.",
    family: "model",
  },
  tool: {
    label: "Tool",
    blurb: "Calls a Python function from your project.",
    family: "fixed",
  },
  http: {
    label: "Web request",
    blurb: "Calls an address on an allowed host.",
    family: "fixed",
  },
  branch: {
    label: "Branch",
    blurb: "Chooses the next step from a condition.",
    family: "fixed",
  },
  parallel: {
    label: "Parallel",
    blurb: "Starts several steps at the same time.",
    family: "fixed",
  },
  merge: {
    label: "Merge",
    blurb: "Waits for several steps and combines them.",
    family: "fixed",
  },
  map: {
    label: "For each",
    blurb: "Repeats one step for every item in a list.",
    family: "fixed",
  },
  loop: {
    label: "Loop",
    blurb: "Repeats a few steps, up to a set number of rounds.",
    family: "fixed",
  },
  transform: {
    label: "Transform",
    blurb: "Fills in a template or reshapes data.",
    family: "fixed",
  },
  input: {
    label: "Input",
    blurb: "Where the workflow's inputs come in.",
    family: "fixed",
  },
  output: {
    label: "Output",
    blurb: "Sets what the workflow returns.",
    family: "fixed",
  },
  human_approval: {
    label: "Approval",
    blurb: "Pauses until a person approves or rejects.",
    family: "person",
  },
};

export const KIND_LIST = Object.entries(KINDS) as [NodeType, Kind][];
