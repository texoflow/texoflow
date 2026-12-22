import {
  Braces,
  GitFork,
  Globe,
  LogIn,
  LogOut,
  type LucideIcon,
  MessageSquareText,
  Merge,
  Repeat,
  Rows3,
  Spool,
  Split,
  UserRoundCheck,
  Waypoints,
  Wrench,
} from "lucide-react";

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
  icon: LucideIcon;
  family: Family;
}

export const KINDS: Record<NodeType, Kind> = {
  agent: {
    label: "Agent",
    blurb: "Runs an agent from the library.",
    icon: Spool,
    family: "agent",
  },
  router: {
    label: "Router",
    blurb: "Picks one agent by rules, or by reading their descriptions.",
    icon: Waypoints,
    family: "agent",
  },
  llm: {
    label: "Model call",
    blurb: "Asks a model once, for text or for set fields.",
    icon: MessageSquareText,
    family: "model",
  },
  tool: {
    label: "Tool",
    blurb: "Calls a Python function from your project.",
    icon: Wrench,
    family: "fixed",
  },
  http: {
    label: "Web request",
    blurb: "Calls an address on an allowed host.",
    icon: Globe,
    family: "fixed",
  },
  branch: {
    label: "Branch",
    blurb: "Chooses the next step from a condition.",
    icon: Split,
    family: "fixed",
  },
  parallel: {
    label: "Parallel",
    blurb: "Starts several steps at the same time.",
    icon: GitFork,
    family: "fixed",
  },
  merge: {
    label: "Merge",
    blurb: "Waits for several steps and combines them.",
    icon: Merge,
    family: "fixed",
  },
  map: {
    label: "For each",
    blurb: "Repeats one step for every item in a list.",
    icon: Rows3,
    family: "fixed",
  },
  loop: {
    label: "Loop",
    blurb: "Repeats a few steps, up to a set number of rounds.",
    icon: Repeat,
    family: "fixed",
  },
  transform: {
    label: "Transform",
    blurb: "Fills in a template or reshapes data.",
    icon: Braces,
    family: "fixed",
  },
  input: {
    label: "Input",
    blurb: "Where the workflow's inputs come in.",
    icon: LogIn,
    family: "fixed",
  },
  output: {
    label: "Output",
    blurb: "Sets what the workflow returns.",
    icon: LogOut,
    family: "fixed",
  },
  human_approval: {
    label: "Approval",
    blurb: "Pauses until a person approves or rejects.",
    icon: UserRoundCheck,
    family: "person",
  },
};

export const KIND_LIST = Object.entries(KINDS) as [NodeType, Kind][];
