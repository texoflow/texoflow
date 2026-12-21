import type { CSSProperties } from "react";

import type { EdgeState } from "../lib/graph";
import { dye } from "../theme/tokens";

interface ThreadProps {
  path: string;
  color: string | undefined;
  state: EdgeState;
}

/** One thread between two steps, in the colour of the agent it leaves. */
export function Thread({ path, color, state }: ThreadProps) {
  return (
    <path
      d={path}
      className={`thread thread-${state}`}
      style={{ "--dye": dye(color) } as CSSProperties}
    />
  );
}
