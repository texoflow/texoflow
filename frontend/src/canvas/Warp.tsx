import { useId } from "react";

import { WARP_GAP } from "../theme/tokens";

/** The warp: faint vertical lines every 24 px, the ground every screen is woven on. */
export function Warp({ x = 0, zoom = 1 }: { x?: number; zoom?: number }) {
  const id = useId();
  // Zoomed far out, draw every other line (then every fourth) so they stay faint.
  const gap = WARP_GAP * zoom * (zoom < 0.4 ? 4 : zoom < 0.75 ? 2 : 1);
  return (
    <svg className="warp" aria-hidden width="100%" height="100%">
      <pattern id={id} x={x % gap} width={gap} height="8" patternUnits="userSpaceOnUse">
        <path d="M0.5 0V8" />
      </pattern>
      <rect width="100%" height="100%" fill={`url(#${id})`} />
    </svg>
  );
}
