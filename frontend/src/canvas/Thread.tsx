/** One thread between two steps, in any of its states. */

import type { EdgeState, Point } from "../lib/graph";
import { dyed } from "../theme/tokens";

interface ThreadProps {
  path: string;
  /** Where to draw its ports. On the canvas the steps draw them, on top of their border. */
  ends?: Point[];
  color: string | undefined;
  state: EdgeState;
  selected?: boolean;
  /** The last bit, where it lies on threads of other agents. */
  shared?: string | undefined;
}

/**
 * One thread between two steps, in the colour of the agent it leaves. While the step after it
 * works, a bright length travels along it; with reduced motion it simply turns bright.
 */
export function Thread(props: ThreadProps) {
  const { path, ends = [], color, state, selected = false, shared } = props;
  return (
    <g style={dyed(color)}>
      <path d={path} className="thread-hit" />
      <path
        d={path}
        className={`thread thread-${state}${selected ? " thread-selected" : ""}`}
      />
      {shared && !selected && <path d={shared} className="thread-shared" />}
      {state === "live" && <path d={path} className="thread-travel" pathLength={100} />}
      {ends.map(({ x, y }, index) => (
        <circle key={index} className="thread-port" cx={x} cy={y} r={4.5} />
      ))}
    </g>
  );
}
