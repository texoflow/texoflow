/**
 * Keeping the keyboard focus on something. When what has it leaves the page, a browser moves it
 * to the page as a whole, and somebody without a mouse has to start again from the top.
 */

import { type RefObject, useLayoutEffect } from "react";

/** Nothing on the page has the focus. */
function focusIsLost(): boolean {
  return document.activeElement === document.body || document.activeElement === null;
}

/** Move the focus once the page has changed, if it was lost by then. */
export function whenLost(find: () => HTMLElement | null | undefined): void {
  window.setTimeout(() => {
    if (focusIsLost()) {
      find()?.focus();
    }
  });
}

/**
 * Every button does this by itself; a form whose fields can go away needs it too.
 *
 * When `box` leaves the page with the focus in it, the focus goes to the heading of its panel.
 * In the middle of the page it goes to the first place to add a step, or to the inspector.
 */
export function useHandOver(box: RefObject<HTMLElement | null>): void {
  useLayoutEffect(() => {
    const element = box.current;
    const panel = element?.closest(".panel");
    return () => {
      if (!element?.contains(document.activeElement)) {
        return;
      }
      whenLost(
        () =>
          panel?.querySelector<HTMLElement>("h2") ??
          document.querySelector<HTMLElement>("main [data-add], main .panel h2"),
      );
    };
  }, [box]);
}
