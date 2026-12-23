import { useId } from "react";

import type { Point } from "../lib/graph";
import { WARP_GAP } from "../theme/tokens";

/** A piece of cloth on the loom, in canvas coordinates. */
export type Piece = Point & { width: number; height: number };

interface WarpProps {
  x?: number;
  y?: number;
  zoom?: number;
  /** Where the workflow is. The weft is only woven in there. */
  cloth?: Piece | null;
}

/**
 * The loom every screen sits on. Bare warp threads run down the whole canvas, one every 24 px
 * (steps snap to them). Where the workflow is, weft passes over and under them: that is the
 * cloth, and it grows with the workflow.
 */
export function Warp({ x = 0, y = 0, zoom = 1, cloth = null }: WarpProps) {
  const id = useId();
  // Zoomed far out, draw every other thread (then every fourth) so they stay faint.
  const gap = WARP_GAP * zoom * (zoom < 0.4 ? 4 : zoom < 0.75 ? 2 : 1);
  // One repeat of a plain weave: two warp and two weft threads, each over then under. The cloth
  // is twice as close as the bare warp.
  const half = gap / 2;
  const [first, second] = [half / 2, half + half / 2];
  const thick = half * 0.56;
  // Where a thread passes under another it stops just short of it.
  const over = thick / 2 + half * 0.1;
  const weave = [
    `M${String(first)} 0V${String(second - over)}M${String(first)} ${String(second + over)}V${String(gap)}`,
    `M${String(second)} 0V${String(first - over)}M${String(second)} ${String(first + over)}V${String(gap)}`,
    `M0 ${String(first)}H${String(first - over)}M${String(first + over)} ${String(first)}H${String(gap)}`,
    `M0 ${String(second)}H${String(second - over)}M${String(second + over)} ${String(second)}H${String(gap)}`,
  ].join("");
  const box = cloth && {
    x: Math.round(cloth.x * zoom + x) + 0.5,
    y: Math.round(cloth.y * zoom + y) + 0.5,
    width: Math.round(cloth.width * zoom),
    height: Math.round(cloth.height * zoom),
  };
  return (
    <svg className="warp" aria-hidden width="100%" height="100%">
      <pattern id={id} x={x % gap} width={gap} height="8" patternUnits="userSpaceOnUse">
        <path className="warp-thread" d="M0.5 0V8" />
      </pattern>
      <rect width="100%" height="100%" fill={`url(#${id})`} />
      {box && (
        <>
          <pattern
            id={`${id}-cloth`}
            // So that each bare warp thread runs on into one of the cloth's.
            x={(x - first) % gap}
            y={(y - first) % gap}
            width={gap}
            height={gap}
            patternUnits="userSpaceOnUse"
          >
            <path className="weave" d={weave} strokeWidth={thick} />
          </pattern>
          <rect className="cloth" {...box} />
          <rect {...box} fill={`url(#${id}-cloth)`} />
          <rect className="cloth-edge" {...box} />
          {[box.x + 4, box.x + box.width - 4].map((at) => (
            <path
              key={at}
              className="cloth-selvedge"
              d={`M${String(at)} ${String(box.y)}v${String(box.height)}`}
            />
          ))}
        </>
      )}
    </svg>
  );
}
