import type { CSSProperties } from "react";

import type { EdgeState, Point } from "../lib/graph";
import { dye } from "../theme/tokens";

interface ThreadProps {
  path: string;
  /** Where the thread is tied to the two steps. */
  ends?: Point[];
  color: string | undefined;
  state: EdgeState;
  selected?: boolean;
}

/**
 * One thread between two steps, in the colour of the agent it leaves. While the step after it
 * works, a saffron thread travels along it; with reduced motion it simply turns saffron.
 */
export function Thread({ path, ends = [], color, state, selected = false }: ThreadProps) {
  return (
    <g style={{ "--dye": dye(color) } as CSSProperties}>
      <path d={path} className="thread-over" />
      <path d={path} className="thread-hit" />
      <path
        d={path}
        className={`thread thread-${state}${selected ? " thread-selected" : ""}`}
      />
      {state === "live" && <path d={path} className="thread-travel" pathLength={100} />}
      {ends.map(({ x, y }, index) => (
        <circle key={index} className="thread-knot" cx={x} cy={y} r={5} />
      ))}
    </g>
  );
}
