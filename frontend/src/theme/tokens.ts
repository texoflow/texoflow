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

export type Thread = (typeof THREADS)[number];

/** The colour of a thread that belongs to no agent. */
export const UNDYED = "var(--thread-undyed)";

export function dye(thread: string | undefined): string {
  return THREADS.some((t) => t === thread) ? `var(--thread-${thread ?? ""})` : UNDYED;
}

/** Canvas geometry in pixels. Positions snap to the warp lines. */
export const WARP_GAP = 24;
export const CARD = { width: 216, height: 128 } as const;
export const PILL = { width: 168, height: 48 } as const;
export const GAP = { x: 48, y: 24 } as const;
