/** The coloured tile an agent or a kind of step is recognised by. */

import type { ReactNode } from "react";

import type { NodeType } from "../lib/types";
import { dyed } from "../theme/tokens";
import { AgentMark, glyphOf, StepGlyph } from "./glyphs";
import { KINDS } from "./kinds";

/** 24 px in a row of small things, 32 in a list, 40 on the canvas, 48 as a heading. */
type Size = 24 | 32 | 40 | 48;

interface AgentTileProps {
  agent: {
    name: string;
    description?: string | undefined;
    icon?: string | undefined;
    color?: string | undefined;
  };
  size?: Size;
  /** While it works its icon moves, and the bright thread runs round its tile. */
  working?: boolean;
}

/** An agent's face: the icon for its work, on its own colour. Its name is always beside it. */
export function AgentTile({ agent, size = 32, working = false }: AgentTileProps) {
  return (
    <span
      className={`tile tile-agent tile-${String(size)}${working ? " tile-working" : ""}`}
      style={dyed(agent.color)}
      aria-hidden
    >
      <AgentMark glyph={glyphOf(agent)} />
      {working && <Orbit />}
    </span>
  );
}

/** Any agent, when it is about the kind of step and not about one of them. */
const SOMEBODY = { name: "Agent", icon: "spool", color: "indigo" };

interface KindIconProps {
  type: NodeType;
  size?: Size;
  working?: boolean;
}

/**
 * A step's icon. The stronger the tile, the more a model decides: grey for fixed steps, light
 * blue for one model call, a colour of its own for an agent and black for a router, which picks
 * among them. A person's step is amber.
 */
export function KindIcon({ type, size = 32, working = false }: KindIconProps) {
  if (type === "agent") {
    return <AgentTile agent={SOMEBODY} size={size} working={working} />;
  }
  const { family } = KINDS[type];
  const look = family === "agent" ? "solid" : family;
  return (
    <span
      className={`tile tile-${look} tile-${String(size)}${working ? " tile-working" : ""}`}
      aria-hidden
    >
      <StepGlyph type={type} />
      {working && <Orbit />}
    </span>
  );
}

/** The bright thread, once round the tile and again. */
function Orbit(): ReactNode {
  return (
    <svg className="orbit" viewBox="0 0 100 100">
      <rect className="orbit-track" x="3" y="3" width="94" height="94" rx="31" />
      <rect className="orbit-thread" x="3" y="3" width="94" height="94" rx="31" pathLength={100} />
    </svg>
  );
}
