import type { CSSProperties } from "react";

/** Token names that TypeScript code needs. The values live in tokens.css. */

export const THREADS = [
  "indigo",
  "teal",
  "plum",
  "slate",
  "madder",
  "weld",
  "saffron",
  "moss",
] as const;

/** The colour as the tokens name it; "undyed" when it belongs to no agent. */
function named(thread: string | undefined): string {
  return THREADS.find((known) => known === thread) ?? "undyed";
}

export function dye(thread: string | undefined): string {
  return `var(--thread-${named(thread)})`;
}

/** An agent's three colours, for everything drawn inside the element that gets this style. */
export function dyed(thread: string | undefined): CSSProperties {
  const name = named(thread);
  return {
    "--dye": `var(--thread-${name})`,
    "--dab": `var(--dab-${name})`,
    "--wash": `var(--wash-${name})`,
  } as CSSProperties;
}

/** The colour that fewest of `used` have, so a new agent can be told from the others. */
export function freeColour(used: string[]): string {
  const times = (thread: string) => used.filter((color) => color === thread).length;
  return THREADS.reduce((best, thread) => (times(thread) < times(best) ? thread : best));
}

/** Canvas geometry in pixels. Positions snap to the grid. */
export const GRID = 24;
export const CARD = { width: 216, height: 140 } as const;
export const PILL = { width: 168, height: 56 } as const;
export const GAP = { x: 48, y: 24 } as const;
