/** The dotted background of the canvas and the pages. */

import { useId } from "react";

import { GRID } from "../theme/tokens";

/** The dots that steps snap to. They move and scale with the canvas. */
export function Grid({ x = 0, y = 0, zoom = 1 }: { x?: number; y?: number; zoom?: number }) {
  const id = useId();
  // Zoomed out, every other dot (then every fourth), so they stay a quiet texture.
  const gap = GRID * zoom * (zoom < 0.4 ? 4 : zoom < 0.7 ? 2 : 1);
  return (
    <svg className="grid" aria-hidden width="100%" height="100%">
      <pattern id={id} x={x % gap} y={y % gap} width={gap} height={gap} patternUnits="userSpaceOnUse">
        <circle className="grid-dot" cx="1" cy="1" r="1" />
      </pattern>
      <rect width="100%" height="100%" fill={`url(#${id})`} />
    </svg>
  );
}
