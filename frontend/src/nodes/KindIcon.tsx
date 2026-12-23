import type { NodeType } from "../lib/types";
import { ICON } from "../ui";
import { KINDS } from "./kinds";

/**
 * A step's icon on a disc. The more dye on the disc, the more a model decides: none for fixed
 * steps, a light wash for one model call, full indigo for agents. A person's step is saffron.
 */
export function KindIcon({ type }: { type: NodeType }) {
  const { icon: Icon, family } = KINDS[type];
  return (
    <span className={`disc disc-${family}`} aria-hidden>
      <Icon size={ICON} />
    </span>
  );
}
